"""U-GST-delivery (ADR-5761, decision 7): no notice of a common text is lost and none runs twice, whatever comes between
any two steps of its hand-over.

The interleavings are enumerated, not picked. One run hands over three notices that wait together. Its steps are the
``POSITIONS``; at each of them an event of ``EVENTS`` may happen. ``ACTIONS`` are all events at all positions where they
make a difference, and the test runs each action alone, each ordered pair of them, and each ordered triple of the
``HAZARDS``, those that take a delivery or a hook away. An action waits for the next time its position is reached, so
the second one of a pair also meets the retry the first one caused. Afterwards the run is left to settle and the
invariants are checked (``Run.check``).

The journal, the session cache, the registry, the delivery and the hook's op are the guest's own; the pane, the
program behind it and the runner are simulated here, and time does not pass.
"""

from __future__ import annotations

import itertools
import json
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from agent_guest import delivery, tmux
from agent_guest import prompts as guest_prompts
from agent_guest.apisock import token_sha256
from agent_guest.control import ControlContext
from agent_guest.control_routes import prompts as control_prompts
from agent_guest.prompts import PromptRegistry
from agent_guest.state import State
from tests.platform.guest.conftest import make_session

NOTICES = [f"01a1ee56-5e00-7007-8f1b-340691d99f{number:02x}" for number in range(0x20, 0x24)]
"""Three notices that wait together, and one that arrives later."""
PERSON = "01a1ee56-5e00-7007-8f1b-340691d99f30"
TEXTS = {prompt_id: f"Notice {index} of the platform.\nIts facts." for index, prompt_id in enumerate(NOTICES)}
TEXTS[PERSON] = "A person asks.\nIn two lines."
ALICE = 'agent.dfx.swiss instruction from: "Alice" (member 01a1ee56-6000-7003-8f1b-340691d99f20).'
RULE = "─" * 40

POSITIONS = ("waiting", "prepared", "typed", "submitted", "entered", "hooked")
"""The steps of a hand-over: the prompts wait; the text is prepared and not in the input yet; it stands in the input;
it is marked as submitted and ``Enter`` is pressed; the program took it and its hook has not asked yet; the hook is
answered."""
ANYWHERE = ("kill", "stop", "withdraw_first", "withdraw_second", "person", "notice")
"""Events of their own time: the control process dies or stops in order, and the next one starts on the same journal;
a notice is withdrawn; a person's prompt or a further notice arrives."""
ONCE = {
    "late_typed": "submitted",
    "late_submitted": "submitted",
    "late_end": "submitted",
    "twice": "submitted",
    "closed": "submitted",
    "bypassed": "submitted",
    "mixed": "submitted",
    "fail": "prepared",
}
"""Events that say how a step goes, with that step: the hook of the submission asks only once the next text stands in
the input, once that one is marked as submitted, or after everything else; it asks twice; it was answered closed before
the check, which then names no text, or never comes; the submitted text is mixed with other text; the pane fails."""
ACTIONS = [(position, event) for event in ANYWHERE for position in POSITIONS]
ACTIONS += [(position, event) for event, position in ONCE.items()]
HAZARDS = [(position, "kill") for position in POSITIONS[1:]]
HAZARDS += [(ONCE[event], event) for event in ("late_typed", "late_submitted", "late_end", "closed", "bypassed", "fail")]
Action = tuple[str, str]


class Killed(BaseException):
    """The control process died at this step: nothing of it runs on."""


class Broken(BaseException):
    """An invariant does not hold. No ``Exception``: the delivery's worker handles those."""


class Loud:
    """In place of ``traceback`` in the delivery: what its worker would only print ends the test."""

    @staticmethod
    def print_exc(file: object) -> None:
        raise Broken("the delivery failed") from sys.exc_info()[1]


def expect(holds: bool, what: str) -> None:
    if not holds:
        raise Broken(what)


@dataclass
class Run:
    """One session with its pane and its runner, and the plan of what comes between the steps."""

    context: ControlContext
    session_id: str
    plan: list[Action]
    engine: delivery.Delivery = field(init=False)
    works: list[Callable[[], object]] = field(default_factory=list)
    given: list[str] = field(default_factory=list)
    """Every prompt the runner handed over, in the order of arrival."""
    shown: set[str] = field(default_factory=set)
    """The notices a text was prepared with: from then on the guest answers for them, also after a restart."""
    withdrawn: set[str] = field(default_factory=set)
    again: int = 0
    """How many refusals ``delivery_failed`` the runner has answered with a new hand-over."""
    box: str = ""
    due: list[str] = field(default_factory=list)
    """Submissions whose hook is about to ask."""
    late: dict[str, list[str]] = field(default_factory=lambda: {"typed": [], "submitted": [], "end": []})
    """Submissions whose hook asks only later, by the time they wait for."""
    flags: set[str] = field(default_factory=set)
    common: list[str] = field(default_factory=list)
    """Every common text that was submitted."""

    # -- the control process ------------------------------------------------------------------------------------

    def start(self) -> None:
        session = replace(
            make_session(self.session_id, token=self.session_id, state="idle"),
            token_sha256=token_sha256(self.session_id),
        )
        self.context.state.save_session(session)
        self.process()
        for prompt_id in NOTICES[:3]:
            self.hand(prompt_id)

    def process(self) -> None:
        """A new delivery with an empty queue, as every control process begins."""
        self.works.clear()
        options: dict[str, Any] = {"sleep": self.pause, "spawn": self.works.append, "poll": 1.0}
        self.engine = delivery.install(self.context, delivery.Delivery(self.context, self, **options))

    def restart(self) -> None:
        """The next control process: new objects on the same journal, and its start-up hook. Hooks that were about to
        ask reach it. The runner hands over again what has no result, as far as the guest does not answer for it."""
        self.context.state = State(self.context.journal)
        self.process()
        control_prompts.startup(self.context)
        self.answer()
        for prompt_id in self.unused():
            if prompt_id not in self.shown:
                self.submit(prompt_id)

    def work(self) -> None:
        """Every worker of the delivery until none has anything to do."""
        while self.works:
            try:
                self.at("waiting")
                if self.works:
                    self.works.pop(0)()
            except Killed:
                self.restart()
            if self.engine._closed.is_set():
                self.restart()
            self.pause(0)

    def pause(self, _seconds: float) -> None:
        """Time passes: a turn that runs ends."""
        session = self.context.state.session(self.session_id)
        if session is not None and session.state == "working":
            self.context.state.save_session(replace(session, state="idle"))

    def settle(self) -> None:
        """Left alone: the runner hands over again what was refused to it, and the hooks that are still out ask."""
        while True:
            self.work()
            refused = [body["prompt_id"] for body in self.records("prompt_refused") if body["prompt_id"] in TEXTS]
            if len(refused) > self.again:
                for prompt_id in refused[self.again :]:
                    self.shown.discard(prompt_id)
                    self.hand(prompt_id)
                self.again = len(refused)
            elif any(self.late.values()):
                for when in self.late:
                    self.overdue(when)
            else:
                return

    # -- the runner -----------------------------------------------------------------------------------------------

    def hand(self, prompt_id: str) -> None:
        registry = PromptRegistry(self.context.journal, self.context.state)
        registry.register(self.session_id, prompt_id, TEXTS[prompt_id], ALICE if prompt_id == PERSON else None)
        if prompt_id in self.given:
            self.given.remove(prompt_id)  # refused and handed over again: it arrives anew
        self.given.append(prompt_id)
        self.submit(prompt_id)

    def submit(self, prompt_id: str) -> None:
        self.engine.submit(self.session_id, prompt_id, TEXTS[prompt_id], shared=prompt_id != PERSON)

    def unused(self) -> list[str]:
        """The registrations that are not settled, in the order of arrival."""
        with self.context.journal.transaction() as db:
            rows = db.execute(
                "SELECT prompt_id FROM prompt_registry WHERE session_id = ? AND used_at IS NULL ORDER BY rowid",
                (self.session_id,),
            )
            return [str(row[0]) for row in rows]

    def records(self, state: str) -> list[dict[str, Any]]:
        with self.context.journal.transaction() as db:
            rows = db.execute(
                "SELECT body FROM journal WHERE session_id = ? AND kind = 'session.state' ORDER BY seq",
                (self.session_id,),
            ).fetchall()
        return [body for body in (json.loads(row[0]) for row in rows) if body["state"] == state]

    # -- the events -----------------------------------------------------------------------------------------------

    def at(self, position: str) -> None:
        while self.plan and self.plan[0][0] == position:
            _position, event = self.plan.pop(0)
            if event in ONCE:
                self.flags.add(event)
            elif event == "kill":
                raise Killed
            elif event == "stop":
                self.engine.close()
            elif event in ("person", "notice"):
                prompt_id = PERSON if event == "person" else NOTICES[3]
                if prompt_id not in self.given:
                    self.hand(prompt_id)
            else:
                self.withdraw(NOTICES[0 if event == "withdraw_first" else 1])

    def withdraw(self, prompt_id: str) -> None:
        with self.context.journal.transaction() as db:
            if guest_prompts.withdraw(db, self.session_id, prompt_id):
                self.withdrawn.add(prompt_id)

    def flag(self, event: str) -> bool:
        """Whether ``event`` was planned for this step; it happens once."""
        found = event in self.flags
        self.flags.discard(event)
        return found

    # -- the pane and the program ----------------------------------------------------------------------------------

    def capture(self, _name: str) -> str:
        shown = f"[Pasted text #1 +{self.box.count(chr(10))} lines]" if "\n" in self.box else self.box
        return "\n".join(["Welcome", RULE, f"\u276f {shown}", RULE])

    def paste(self, _name: str, text: str) -> None:
        together = [prompt_id for prompt_id in self.given if TEXTS[prompt_id] in text]
        self.shown |= {prompt_id for prompt_id in together if prompt_id != PERSON}
        waiting = [prompt_id for prompt_id in self.unused() if prompt_id not in self.withdrawn]
        expect(together == waiting[: len(together)], f"the order of arrival: {together} of {waiting}")
        expect(PERSON not in together or len(together) == 1, "a person's prompt has a turn of its own")
        self.at("prepared")
        if self.flag("fail"):
            raise tmux.TmuxError("gone")
        self.box += text
        self.overdue("typed")
        self.at("typed")

    def send_keys(self, _name: str, *keys: str, literal: bool = False) -> None:
        expect(not literal, "every text here has two lines and is pasted")
        for key in keys:
            if key == "C-u":
                self.box = ""
            elif key == "Enter":
                self.enter()

    def enter(self) -> None:
        self.overdue("submitted")
        self.at("submitted")
        text, self.box = self.box, ""
        if text.startswith("2 notices") or text.startswith("3 notices") or text.startswith("4 notices"):
            self.common.append(text)
        when = next((when for when in self.late if self.flag(f"late_{when}")), None)
        if self.flag("mixed"):
            text += " mixed"
        (self.due if when is None else self.late[when]).append(text)
        self.at("entered")
        self.answer()
        self.at("hooked")

    def answer(self) -> None:
        """The hooks that are about to ask do so."""
        while self.due:
            text = self.due.pop(0)
            if self.flag("bypassed"):
                continue  # the program got the closed answer and the control process was never asked
            if self.flag("closed"):
                expect(not self.ask(None), "a hook without a text runs nothing")
                continue
            self.ask(text)
            if self.flag("twice") and text in self.common:
                expect(not self.ask(text), "a hook that asks twice runs nothing twice")

    def overdue(self, when: str) -> None:
        waiting, self.late[when] = self.late[when], []
        for text in waiting:
            self.ask(text)

    def ask(self, text: str | None) -> bool:
        """The op of the hook. Whatever a submission runs is a notice or a person's prompt the runner handed over; only
        a text that is none of the guest's own, here one mixed with other text, is typed text (E-52)."""
        before = len(self.records("prompt_accepted"))
        answer = control_prompts.check(self.context, {"session_id": self.session_id, "prompt": text})
        taken = [body["prompt_id"] for body in self.records("prompt_accepted")][before:]
        expect(answer["accepted"] is bool(taken), "the answer is the one of the journal")
        if text is not None and not text.endswith(" mixed") and text != TEXTS[PERSON]:
            expect(set(taken) <= set(NOTICES), "no notice runs as the text of a person")
            expect(answer["speaker"] is None, "no notice has the sender of a person")
        return bool(taken)

    # -- the invariants --------------------------------------------------------------------------------------------

    def check(self) -> None:
        taken = [body["prompt_id"] for body in self.records("prompt_accepted") if body["prompt_id"] in TEXTS]
        expected = [prompt_id for prompt_id in self.given if prompt_id not in self.withdrawn]
        assert sorted(taken) == sorted(expected), "every prompt that was not withdrawn runs exactly once"
        for text in self.common:
            assert not self.ask(text), "a hook that comes after all runs nothing"
        assert self.works == []
        assert self.unused() == []
        with self.context.journal.transaction() as db:
            rows = db.execute("SELECT key, value FROM guest_meta WHERE key LIKE ?", (f"%:{self.session_id}%",))
            kept = {str(key): str(value) for key, value in rows}
        assert not [key for key in kept if key.startswith(("bundle:", "notice:"))], "no settled notice is kept"
        assert not [prompt_id for prompt_id in TEXTS for value in kept.values() if prompt_id in value]


def plans(first: Action) -> Iterator[list[Action]]:
    """Every plan that begins with ``first`` (module docstring)."""
    yield [first]
    yield from ([first, second] for second in ACTIONS)
    if first in HAZARDS:
        yield from ([first, *others] for others in itertools.product(HAZARDS, repeat=2))


def ran(context: ControlContext, number: int, plan: list[Action]) -> Run:
    run = Run(context, f"01a1ee56-5e00-7003-8f1b-{number:012x}", list(plan))
    run.start()
    run.settle()
    run.check()
    with context.journal.transaction() as db:
        guest_prompts.forget(db, run.session_id)
        context.state.forget_session(run.session_id, db)
        db.execute("DELETE FROM journal WHERE session_id = ?", (run.session_id,))
    return run


@pytest.fixture(autouse=True)
def simulated(monkeypatch: pytest.MonkeyPatch) -> None:
    """The early-stop rule's scope of an accepted instruction needs the files of a real session; an error of the
    delivery's worker ends the test (``Loud``)."""
    monkeypatch.setattr(control_prompts, "_note", lambda *_args: None)
    monkeypatch.setattr(delivery, "traceback", Loud)


def test_the_enumeration_is_complete() -> None:
    assert len(ACTIONS) == len(set(ACTIONS)) == len(ANYWHERE) * len(POSITIONS) + len(ONCE) == 44
    assert set(HAZARDS) < set(ACTIONS)
    assert sum(1 for first in ACTIONS for _plan in plans(first)) == 44 + 44**2 + 11**3 == 3311


def test_three_notices_that_wait_together_run_in_one_turn(context: ControlContext) -> None:
    run = ran(context, 1, [])
    assert len(run.common) == 1


@pytest.mark.parametrize("first", ACTIONS, ids=lambda action: f"{action[1]}-{action[0]}")
def test_no_interleaving_loses_or_repeats_a_notice(context: ControlContext, first: Action) -> None:
    """Review 2 of #5761 at 7d9fffc9: red before, among others for a retry that fails or is interrupted after a late
    hook, and for a hook that names no text to a control process that started since."""
    for number, plan in enumerate(plans(first), start=1):
        try:
            ran(context, number, plan)
        except BaseException as error:
            error.add_note(f"plan: {plan}")
            raise
