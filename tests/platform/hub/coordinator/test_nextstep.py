"""U-HUB-coordinator-nextstep (ADR-3368): what happens next on an open pull request (`agent_hub.coordinator.nextstep`) -
each kind of state, the machine's own bounds, a state whose time ran out, a word the module does not know, and the tie
of a task's work to its pull requests. The statements are checked with the route
(`tests/platform/hub/pulls/routes/test_pulls_open_all.py`)."""

from __future__ import annotations

import itertools
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import reads
from agent_hub.coordinator import failing, machine, nextstep, store
from agent_hub.coordinator.machine import State
from agent_hub.coordinator.nextstep import Around, Live, Next, Pull, Request, Session, Task, derive
from agent_hub.crypto.encoding import format_time
from agent_hub.mergepolicy import tree
from agent_hub.openpulls import store as openpulls
from agent_hub.pulls import every
from agent_hub.pulls import shown as facts
from agent_hub.supervision.rules import DELIVERY_BOUND
from tests.platform.hub.coordinator import test_machine as cases

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
HEAD, OTHER_HEAD = "a" * 40, "b" * 40
REPO = "example-org/app"
MAIN, SUB, REVIEW, OP = (UUID(f"01900000-0000-7000-8000-00000000000{n}") for n in range(1, 5))
LIVE = Live(nextstep.SESSION, MAIN, NOW - timedelta(minutes=3))
CONTRACT = Path(__file__).parents[4] / "contracts/api/pulls-open-all.response.json"


def ago(**values: float) -> datetime:
    return NOW - timedelta(**values)


def session(ident: UUID = MAIN, state: str = "idle", *, main: bool = True, **values: Any) -> Session:
    return Session(ident, main, state, values.pop("created_at", ago(hours=5)), values.pop("reviews", False), **values)


def order(kind: str, at: datetime, delivered: datetime | None = None, **values: Any) -> dict[str, Any]:
    return {
        "kind": kind,
        "at": format_time(at),
        "delivered_at": None if delivered is None else format_time(delivered),
        "session_id": str(MAIN),
        **values,
    }


def state(step: str, since: datetime | None = None, **values: Any) -> dict[str, Any]:
    kept = {"step": step, "repo": REPO, "number": 7, "head": HEAD, **values}
    return {**kept, "since": None if since is None else format_time(since)}


def job(kind: str, delivered: datetime, **values: Any) -> dict[str, Any]:
    """The step of the job `kind`, ordered a minute before its delivery."""
    at = delivered - timedelta(minutes=1)
    return state(machine.STEP_OF[kind], at, order=order(kind, at, delivered), **values)


def shown(found: Next) -> tuple[Any, ...]:
    answer = found.json(NOW)
    return answer["kind"], answer["step"], answer["by"] and answer["by"]["kind"], answer["since"], answer["until"]


def times(*values: datetime | None) -> tuple[str | None, ...]:
    return tuple(None if value is None else format_time(value) for value in values)


def test_the_words_are_those_of_the_contract() -> None:
    work, none = json.loads(CONTRACT.read_text())["properties"]["pulls"]["items"]["properties"]["work"]["anyOf"]
    assert none == {"type": "null"}
    row = work["properties"]
    assert tuple(row["kind"]["enum"]) == nextstep.KINDS
    assert tuple(row["step"]["enum"]) == (*nextstep.STEPS, None)
    assert tuple(row["by"]["anyOf"][0]["properties"]["kind"]["enum"]) == nextstep.ACTORS


def test_the_states_blockers_and_actors_of_a_row_are_those_of_the_contract() -> None:
    row = json.loads(CONTRACT.read_text())["properties"]["pulls"]["items"]["properties"]
    # beside them the former state of both reviews, for a client from before they were split (`every.FORM`)
    assert tuple(row["state"]["enum"]) == (*facts.STATES, facts.REVIEW)
    assert tuple(row["blockers"]["items"]["enum"]) == facts.BLOCKERS
    assert tuple(row["next"]["enum"]) == facts.NEXT
    asked = json.loads(CONTRACT.with_name("pulls-open-all.request.json").read_text())["properties"]
    assert tuple(asked["state"]["enum"]) == every.STATES
    assert tuple(asked["form"]["enum"]) == every.FORMS
    assert tuple(asked["next"]["enum"]) == facts.NEXT


@pytest.mark.parametrize(
    ("found", "values", "actor"),
    [
        (Next("idle", "release_merge"), {"release": True, "ready": True}, "release"),
        (Next("owner", "merge", "owner"), {"ready": True}, "person"),
        (Next("idle", "person_wait"), {"ready": True}, "person"),
        (Next("idle", "person_asked"), {}, "person"),
        (Next("idle", "session_asked"), {}, "session"),
        (Next("idle", "not_led"), {"ready": True}, "merge"),
        (Next("waiting", "merge_pending", "hub"), {}, "merge"),
        (Next("running", "fix_review", "session", SUB), {}, "session"),
        # a session still works on a ready one: the row names it, not the merge
        (Next("running", "work", "session", SUB), {"ready": True}, "session"),
        (Next("running", "review_1", "review", REVIEW), {}, "session"),
        (Next("running", "work", "test_run", OP), {}, "session"),
        (Next("waiting", "checks_pending", "checks"), {}, "ci"),
        (Next("waiting", "merge_unknown", "github"), {"task": False}, "ci"),
        (Next("ordered", "fix_review", "hub"), {}, "hub"),
        # the hub's own decision fails and it tries again, also for a ready one
        (Next("idle", "step_failed"), {"ready": True}, "hub"),
        (Next("idle", "not_led"), {}, "session"),
        # only a condition of the hub's merge holds it: nobody else has a step, whether a task has it or not
        (Next("idle", "not_led"), {"held": True}, "hub"),
        (Next("idle", "no_task"), {"held": True, "task": False}, "hub"),
        (Next("running", "work", "session", SUB), {"held": True}, "session"),
        (Next("idle", "person_wait"), {"held": True}, "person"),
        (Next("idle", "no_task"), {"task": False}, "author"),
        # the responsible task is closed, so no open task works on it
        (Next("idle", "no_task"), {}, "author"),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_who_acts_next_is_read_off_the_next_step(found: Next, values: dict[str, Any], actor: str) -> None:
    asked = {"ready": False, "release": False, "task": True, **values}
    assert nextstep.actor(found.json(NOW), **asked) == actor
    assert actor in facts.NEXT


def test_what_the_hub_reads_by_itself_is_awaited_and_no_rest() -> None:
    """Both reviews hold and the checks run, or GitHub computes the merge state. Red before: without a leading machine,
    without a task and before the machine's first decision `work` was `idle` beside the next actor `ci` (Review 1 of
    #4386)."""
    for awaits, step in (("checks", "checks_pending"), ("github", "merge_unknown")):
        for pull, kept in (
            (Pull(HEAD, task=False), None),
            (Pull(HEAD, leads=False), None),
            (Pull(HEAD), None),
            (Pull(HEAD), state("start")),
            (Pull(HEAD), state("observe", ago(minutes=5), wait_reason="silent")),
            (Pull(HEAD), {**state("handed_back", ago(minutes=5)), "head": None}),
        ):
            found = derive(replace(pull, awaits=awaits), kept, None, NOW)
            assert shown(found) == ("waiting", step, awaits, None, None)
            assert nextstep.actor(found.json(NOW), ready=False, release=False, task=pull.task) == "ci"
            assert derive(pull, kept, None, NOW).kind == "idle"
    # what is missing stays named: checks that are held, a job nobody works on, a finished head's wait for a person
    held = state("checks", ago(minutes=5), wait_reason="checks_held")
    assert derive(Pull(HEAD, awaits="checks"), held, None, NOW).step == "checks_held"
    resting = derive(Pull(HEAD, awaits="checks"), job("fix_review", ago(minutes=20)), None, NOW)
    assert (resting.kind, resting.step) == ("idle", "fix_review")
    waits = Pull(HEAD, leads=False, held=True, finished=True, awaits="github")
    assert derive(waits, None, None, NOW).step == "person_wait"


def test_the_finish_of_the_machine_holds_only_while_the_head_is_finished() -> None:
    """The machine called the head finished, and since then its base moved into a conflict, a check turned red or runs
    again, or it has no check at all: neither the person nor the merge is next."""
    for reason in ("person_wait", "person_merge", "merge_pending", None):
        kept = state("done", ago(minutes=5), wait_reason=reason)
        for held in (True, False):
            found = derive(Pull(HEAD, held=held, finished=False), kept, None, NOW)
            assert shown(found) == ("waiting", "head_unread", "hub", None, None)
            again = derive(Pull(HEAD, held=held, awaits="checks"), kept, None, NOW)
            assert shown(again) == ("waiting", "checks_pending", "checks", None, None)


REVIEW_BLOCKERS = {"review1_missing", "review1_defects", "review2_missing", "review2_defects"}
WORK_MISSING = {"conflict", "checks_red"} | REVIEW_BLOCKERS


def every_head() -> list[facts.Facts]:
    """Every combination of the stored facts of an open pull request, its class and `merge_ready` by the rules of their
    derivation (`agent_hub.pulls.derive`)."""
    both, results = (False, True), (None, "no_defect", "defects")
    merge_states = (("clean", True), ("clean", False), (None, False), ("conflict", True))
    checks = ("success", "failure", "pending", "none")
    axes: tuple[Any, ...] = (both, merge_states, checks, results, results, both, both)
    found = []
    for draft, (mergeable, current), ci, one, two, release, superseded in itertools.product(*axes):
        clean = (mergeable, current, ci, one, two) == ("clean", True, "success", "no_defect", "no_defect")
        item = {"draft": draft, "mergeable": mergeable, "mergeable_current": current, "ci": ci, "release": release}
        item |= {"review1_result": one, "review1_on_head": one is not None}
        item |= {"review2_result": two, "review2_on_head": two is not None}
        item |= {"title": "Superseded by #8" if superseded else "Change", "labels": []}
        item |= {"merge_ready": clean and not draft, "merge_hold": None}
        found.append(facts.facts_of((MAIN, MAIN, MAIN, 7, NOW, NOW, release, None, None, None, item)))
    return found


def test_a_superseded_release_is_never_ready() -> None:
    """Red before: the class of a release is `release` whatever its title or label says, so a clean superseded one was
    `ready` with no blocker of its own (both reviews of #4386)."""
    clean = {"draft": False, "mergeable": "clean", "mergeable_current": True, "ci": "success", "merge_ready": True}
    clean |= {f"review{run}_result": "no_defect" for run in (1, 2)} | {f"review{run}_on_head": True for run in (1, 2)}
    for title, labels, state_, blockers in (
        ("Release", [], "ready", ("release",)),
        ("Release", ["superseded"], "waiting", ("superseded", "release")),
        ("Release (superseded by #8)", [], "waiting", ("superseded", "release")),
    ):
        item = {**clean, "release": True, "title": title, "labels": labels, "merge_hold": None}
        found = facts.facts_of((MAIN, MAIN, MAIN, 7, NOW, NOW, True, None, None, None, item))
        assert (found.state, found.blockers) == (state_, blockers), title


def test_a_review_goes_before_ready_in_the_order_of_the_states() -> None:
    """The order of the contract, also for a `merge_ready` stored under an older rule, which the reader has not derived
    again yet. Red before: such a row was `ready` and named no missing review."""
    clean = {"draft": False, "mergeable": "clean", "mergeable_current": True, "ci": "success", "merge_ready": True}
    clean |= {"release": False, "title": "Change", "labels": []}
    clean |= {"review1_result": "no_defect", "review1_on_head": True}
    for result, name in ((None, "missing"), ("defects", "defects")):
        item = {**clean, "review2_result": result, "review2_on_head": result is not None}
        found = facts.facts_of((MAIN, MAIN, MAIN, 7, NOW, NOW, False, None, None, None, item))
        assert (found.state, found.blockers) == (f"review_{name}", (f"review2_{name}",))
        assert (found.ready, found.finished) == (False, False)


def test_the_state_the_blockers_and_what_a_head_waits_for_agree_for_every_head() -> None:
    names = {
        "draft": {"draft"},
        "conflict": {"conflict"},
        "red": {"checks_red"},
        "review_defects": {"review1_defects", "review2_defects"},
        "review_missing": {"review1_missing", "review2_missing"},
    }
    heads = every_head()
    assert {head.state for head in heads} == set(facts.STATES)
    for head in heads:
        blockers = set(head.blockers)
        checks = {name for name in blockers if name.startswith("checks_")}
        assert head.broken == bool(blockers & WORK_MISSING), head
        assert (head.awaits == "checks") == (not head.broken and checks == {"checks_running"}), head
        assert (head.awaits == "github") == (not head.broken and not checks and "merge_state" in blockers), head
        assert head.finished == (not head.broken and not checks), head
        if head.ready:
            assert (blockers - {"release"}, head.finished, head.awaits) == (set(), True, None), head
        elif head.state == "waiting":
            assert not head.broken, head
            # a release names no missing review, since none is due for it (`shown._due`), so `release` may stand alone
            assert head.release or blockers, head
        else:
            assert blockers & names[head.state], head


def agree(head: facts.Facts, work: dict[str, Any], actor: str, task: bool, *, led: bool) -> None:
    """No two of `state`, `blockers`, `next` and `work` of a row contradict each other."""
    kind, step, by = work["kind"], work["step"], work["by"] and work["by"]["kind"]
    said = (head.state, head.blockers, actor, work)
    assert (by is None) == (kind == "idle"), said
    person = kind == "owner" or step in nextstep.BY_PERSON
    merge = step in nextstep.MERGING
    nobody = "merge" if head.ready else "session" if task and step != "no_task" else "author"
    named = {None: nobody, "hub": "hub", "checks": "ci", "github": "ci"}.get(by, "session")
    assert actor == ("release" if head.release else "person" if person else "merge" if merge else named), said
    if (kind, step) == ("owner", "merge") or step == "release_merge":  # a superseded one waits for its end, not a merge
        assert "superseded" not in head.blockers, said
        assert step == "merge" or head.release, said
    if step in ("person_merge", "person_wait"):  # nor for the person who would make it Ready or merge it
        assert "superseded" not in head.blockers, said
    if step == "person_wait":  # only a finished head waits for a person: its checks passed and both reviews hold
        assert head.finished, said
    if head.awaits is not None and kind == "idle":  # the hub reads the result itself, so the row names what else rests
        assert step not in nextstep._NOBODY, said
    if by in ("checks", "github") and not led:  # the machine may wait for a run no stored fact of the head names
        assert head.awaits == by, said
        assert ("checks_running" if by == "checks" else "merge_state") in head.blockers, said


def outside(pull: Pull, work: Next, actor: str) -> None:
    """The answer for a reader outside the workgroups of the row: hidden, or the owner's merge, which `next` names too.
    Red before: with a live merge request it was the owner's merge beside the next actor `merge` (Review 1 of #4386)."""
    found = nextstep._shown({MAIN}, pull, work, NOW)
    assert found.work == work.json(NOW)
    if found.outside["kind"] != "hidden":
        assert (found.outside["kind"], found.outside["step"]) == ("owner", "merge"), (pull, found)
        assert actor in ("person", "release"), (pull, found)
        assert found.outside == found.work, (pull, found)


def test_a_superseded_pull_request_waits_for_nobodys_merge() -> None:
    """The hub's decision names a person, or a release goes into `main`. Red before: `work` was the owner's merge, or
    the merge of a release, beside the blocker `superseded` (Review 1 of #4386)."""
    for led in (
        Pull(HEAD, base="main", release=True, verdict="person"),
        Pull(HEAD, base="staging", release=True, verdict="person"),
        Pull(HEAD, verdict="person"),
        Pull(HEAD, codes=frozenset({"protected_path"})),
    ):
        pull = replace(led, leads=False)
        assert derive(pull, None, None, NOW).step in ("merge", "release_merge")
        superseded = replace(pull, superseded=True)
        assert shown(derive(superseded, None, None, NOW)) == ("idle", "not_led", None, None, None)
        assert nextstep._shown({MAIN}, superseded, derive(superseded, None, None, NOW), NOW).outside["kind"] == "hidden"


@pytest.mark.parametrize("reason", ["person_merge", "ready_pending", "merge_pending", "earlier_open", None])
@pytest.mark.parametrize("held", [False, True])
def test_a_superseded_pull_request_the_machine_finished_waits_for_its_end(reason: str | None, held: bool) -> None:
    """The machine leads it and calls its head finished. Red before: with the reason `person_merge` the row said that
    the owner has the merge beside the blocker `superseded` (Review 1 of #4386)."""
    since = ago(minutes=5)
    pull = Pull(HEAD, leads=True, finished=True, superseded=True, held=held)
    answer = derive(pull, state("done", since, wait_reason=reason), None, NOW)
    assert shown(answer) == ("idle", "closing", None, *times(since, None))
    assert nextstep.actor(answer.json(NOW), ready=False, release=False, task=True) == "session"
    # what still runs on the head is awaited first, and the same head without the word waits for the person
    checks = derive(replace(pull, awaits="checks"), state("done", since, wait_reason=reason), None, NOW)
    assert shown(checks)[:2] == ("waiting", "checks_pending")
    alive = derive(replace(pull, superseded=False), state("done", since, wait_reason="person_merge"), None, NOW)
    assert alive.step == ("person_wait" if held else "person_merge")


def test_no_row_contradicts_itself_without_a_leading_machine() -> None:
    """Every head with every state the hub keeps of a pull request the machine does not lead: a task or none, a wait
    for a person, a decision on the merge, a merge request and running work. A decision that merges it exists only for
    a head without a conflict and without a red check, the ones no merge passes over."""
    lives, asks = (None, LIVE), (None, Request(True, NOW, None), Request(False, NOW, None))
    for head in every_head():
        decided = not {"conflict", "checks_red"} & set(head.blockers)
        verdicts: tuple[str | None, ...] = (None, "merge", "person") if decided else (None,)
        states = itertools.product((False, True), (False, True), (False, True), verdicts, lives, asks)
        for task, owned, held, verdict, live, request in states:
            pull = Pull(HEAD, release=head.release, ready=head.ready, task=task, leads=False, held=held)
            pull = replace(pull, verdict=verdict, request=request, changed=ago(minutes=5))
            pull = replace(pull, finished=head.finished, awaits=head.awaits, superseded="superseded" in head.blockers)
            for base in ("develop", nextstep.MAIN) if head.release else ("develop",):
                answer = derive(replace(pull, base=base), None, live, NOW)
                work = answer.json(NOW)
                actor = nextstep.actor(work, ready=head.ready, release=head.release, task=owned)
                agree(head, work, actor, owned, led=False)
                outside(replace(pull, base=base), answer, actor)


def test_no_row_contradicts_itself_where_the_machine_leads() -> None:
    """Every step of the machine with every reason of its waits, its jobs before and after their delivery and its
    reader's reasons, before and after their time ran out, with a wait for a person and with running work, for one head
    of each kind the derivation tells apart (`Pull.ready`, `finished`, `awaits`, `release`), one with work
    missing and one without any check among them."""
    kinds = {(h.ready, h.finished, h.broken, h.awaits, h.release, "superseded" in h.blockers): h for h in every_head()}
    assert any(not (h.finished or h.broken or h.awaits) for h in kinds.values())
    kept: list[dict[str, Any] | None] = [None, *(state("start", start_reason=reason) for reason in reads.READ_REASONS)]
    for since in (ago(minutes=5), ago(days=2)):
        for step, reason in itertools.product(machine.STEPS, (None, "new_wait", *machine.WAITS)):
            kept.append(state(step, since, wait_reason=reason))
        kept += [job(kind, since) for kind in machine.KINDS if kind in machine.STEP_OF]
        kept += [state(step, since, order=order(kind, since)) for kind, step in machine.STEP_OF.items()]
    kept += [{**state("done", ago(minutes=5)), "head": OTHER_HEAD}]
    for head, value, held, live in itertools.product(kinds.values(), kept, (False, True), (None, LIVE)):
        pull = Pull(HEAD, release=head.release, ready=head.ready, held=held)
        pull = replace(pull, finished=head.finished, awaits=head.awaits, superseded="superseded" in head.blockers)
        answer = derive(pull, value, live, NOW)
        work = answer.json(NOW)
        actor = nextstep.actor(work, ready=head.ready, release=head.release, task=True)
        agree(head, work, actor, True, led=True)
        outside(pull, answer, actor)
        # red before with no check on the head: it waited for the person (Review 2 of #4386)
        if value is not None and value["step"] == machine.DONE and not head.finished:
            assert actor not in ("person", "merge"), (head.blockers, value, work)


def test_the_merge_of_a_held_pull_request_is_not_next() -> None:
    """Only a condition of the hub's merge holds it (ADR-1869 section 7): the hub acts next where the machine or an old
    decision waits for the merge and where nobody has the step. Whoever has another step keeps it, and so does a merge
    that is queued or runs."""

    def next_of(
        pull: Pull, kept: dict[str, Any] | None, live: Any = None, *, held: str | None = "aggregate_earlier"
    ) -> str:
        work = derive(pull, kept, live, NOW).json(NOW)
        return nextstep.actor(work, ready=held is None, release=False, task=True, held=held)

    pending = state("done", ago(minutes=5), wait_reason="merge_pending")
    decided = Pull(HEAD, leads=False, verdict="merge", changed=ago(minutes=5))
    waiting = ((Pull(HEAD), pending), (decided, None), (Pull(HEAD, leads=False), None))
    for pull, kept in waiting:
        assert next_of(pull, kept) == "hub"
        assert next_of(pull, kept, held=None) == "merge"
    # red on the old state: the hub was named also where it can do nothing until a person did something
    for code in sorted(nextstep.HELD_BY_PERSON):
        assert code in tree.FOUND
        for pull, kept in waiting:
            assert next_of(pull, kept, held=code) == "person", code
        assert next_of(Pull(HEAD), None, LIVE, held=code) == "session"
        assert next_of(Pull(HEAD, request=Request(False, ago(minutes=2), None)), None, held=code) == "merge"
    assert next_of(Pull(HEAD, verdict="person"), None) == "person"
    assert next_of(Pull(HEAD), None, LIVE) == "session"
    assert next_of(Pull(HEAD, request=Request(False, ago(minutes=2), None)), None) == "merge"


def test_a_decision_that_keeps_failing_is_the_next_step() -> None:
    """ADR-1417 addendum "One failing pull request stops no other": from the third failure in a row on the row names
    the class of the error, for the pull request itself, its hand-back or the whole task; what runs or merges stays."""
    since = ago(minutes=9)

    def entry(count: int, error: str = "QueryCanceled") -> dict[str, Any]:
        return {"count": count, "error": error, "since": format_time(since)}

    key, kept = store.key_of(REPO, 7), state("checks", ago(minutes=5), wait_reason="checks_pending")
    back, link = {**state("handed_back", ago(minutes=5)), "number": 8}, store.HANDED + "1:tag"

    def failed(**counts: Any) -> Task:
        return Task({**kept, failing.FAILED: counts}, {link: back})

    assert failed(**{key: entry(2)}).failure(key, kept) is None
    assert failed(**{store.key_of(REPO, 8): entry(3)}).failure(key, kept) is None  # another one's
    for name in (key, failing.SHARED):
        failure = failed(**{name: entry(3)}).failure(key, kept)
        assert failure == failing.Shown("QueryCanceled", format_time(since))
        answer = derive(Pull(HEAD), kept, None, NOW, failure=failure)
        assert shown(answer) == ("idle", "step_failed", None, *times(since, None))
        assert answer.json(NOW)["unknown"] == "QueryCanceled"
        assert shown(derive(Pull(HEAD), None, None, NOW, failure=failure))[:2] == ("idle", "step_failed")
        assert derive(Pull(HEAD), kept, LIVE, NOW, failure=failure).kind == "running"
        assert derive(Pull(HEAD, leads=False), None, None, NOW, failure=failure).step == "not_led"
        merges = Pull(HEAD, request=Request(False, ago(minutes=2), None))
        assert derive(merges, kept, None, NOW, failure=failure).step == "merge_queued"
    for name in (link, store.HANDED):  # of the hand-back, for the pull request that is handed back alone
        task = failed(**{name: entry(3)})
        assert task.failure(store.key_of(REPO, 8), task.of(REPO, 8)) is not None
        assert task.failure(key, task.of(REPO, 7)) is None
    # a state under a malformed key fails under that key: shown at the pull request the state names. Red before: nowhere
    misnamed = {**state("checks", ago(minutes=5)), "number": 9}
    lost = Task({**kept, failing.FAILED: {"no number": entry(3, "ValueError")}}, {"no number": misnamed})
    found = lost.failure(store.key_of(REPO, 9), lost.of(REPO, 9))
    assert found == failing.Shown("ValueError", format_time(since))
    assert lost.failure(key, lost.of(REPO, 7)) is None


def test_every_word_of_the_machine_and_of_the_reader_is_a_step() -> None:
    """A word added to one of them fails here until it is in `STEPS`, the contract and the client's texts. `turn_hung`
    is none: it names why a session was started, in the audit alone (contracts/changes/ADR-4700.md)."""
    jobs = set(machine.JOB_REASONS) - {machine.TURN_HUNG}
    words = {*machine.KINDS, *machine.WAITS, *jobs, *reads.READ_REASONS}
    assert sorted(words - set(nextstep.STEPS)) == []
    assert sorted(set(nextstep.STEPS) - words) == sorted(nextstep.OWN)


def test_the_pending_operations_are_those_of_the_open_pull_requests() -> None:
    assert f"x.state IN {openpulls.PENDING_OPERATIONS!r}" in nextstep._OPERATIONS


def test_the_hubs_own_merge_comes_first() -> None:
    lease = NOW + timedelta(seconds=90)
    running = Pull(HEAD, verdict="person", request=Request(True, ago(minutes=1), lease))
    assert shown(derive(running, None, LIVE, NOW)) == ("running", "merge", "hub", *times(ago(minutes=1), lease))
    queued = Pull(HEAD, request=Request(False, ago(minutes=2), None))
    assert shown(derive(queued, None, None, NOW)) == ("waiting", "merge_queued", "hub", *times(ago(minutes=2), None))


@pytest.mark.parametrize(
    "pull",
    [
        Pull(HEAD, verdict="person"),
        Pull(HEAD, verdict="blocked", codes=frozenset({"fork"})),
        Pull(HEAD, base="main", release=True, ready=True, task=False),
        Pull(HEAD, base="main", release=True, verdict="person"),
    ],
    ids=["not-an-admin", "a-rule-of-a-person", "ready-release-into-main", "decided-release-into-main"],
)
def test_a_merge_that_lies_with_the_owner_says_so(pull: Pull) -> None:
    assert shown(derive(pull, job("closing", ago(hours=1)), LIVE, NOW)) == ("owner", "merge", "owner", None, None)


@pytest.mark.parametrize(
    "pull",
    [
        Pull(HEAD, verdict="blocked", codes=frozenset({"fork", "review1"}), task=False),
        Pull(HEAD, base="main", release=True, task=False),
        Pull(HEAD, base="staging", release=True, ready=True, task=False),
    ],
    ids=["more-is-open", "release-not-ready", "release-into-staging"],
)
def test_no_other_pull_request_is_put_on_the_owner(pull: Pull) -> None:
    assert shown(derive(pull, None, None, NOW)) == ("idle", "no_task", None, None, None)


def test_a_release_into_staging_waits_for_an_agent() -> None:
    pull = Pull(HEAD, base="staging", release=True, verdict="person")
    assert shown(derive(pull, None, None, NOW))[:2] == ("idle", "release_merge")


@pytest.mark.parametrize(
    ("kept", "step", "until"),
    [
        (job("review_1", ago(hours=1)), "review_1", ago(hours=1) + machine.REVIEW_WAIT),
        (job("quick_checks", ago(hours=1)), "quick_checks", None),
        (job("fix_checks", ago(hours=1)), "fix_checks", ago(hours=1) + machine.CHECKS_WAIT),
        (job("closing", ago(hours=1)), "closing", None),
        (
            state("observe", ago(hours=1), wait_reason="work_running"),
            "work_running",
            ago(hours=1) + machine.AUTHOR_WAIT,
        ),
        (
            state("review_1", ago(hours=1), wait_reason="review_running"),
            "review_running",
            ago(hours=1) + machine.REVIEW_WAIT,
        ),
        (state("checks", ago(hours=1), wait_reason="turn_open"), "work", None),
        (state("start"), "work", None),
        ({**job("review_1", ago(hours=1)), "head": OTHER_HEAD}, "work", None),
        (None, "work", None),
    ],
)
def test_running_work_names_the_step_and_the_machines_bound(kept: Any, step: str, until: datetime | None) -> None:
    found = derive(Pull(HEAD), kept, LIVE, NOW)
    assert shown(found) == ("running", step, "session", *times(LIVE.since, until))
    assert found.json(NOW)["by"]["id"] == str(MAIN)


def test_running_work_past_its_time_is_still_running_and_overdue() -> None:
    answer = derive(Pull(HEAD), job("review_1", ago(hours=5)), LIVE, NOW).json(NOW)
    assert (answer["kind"], answer["overdue"]) == ("running", True)


def test_a_job_is_ordered_until_its_session_takes_it() -> None:
    at = ago(minutes=5)
    undelivered = state("review_1", at, order=order("review_1", at))
    bound = DELIVERY_BOUND
    assert shown(derive(Pull(HEAD), undelivered, None, NOW)) == ("ordered", "review_1", "hub", *times(at, at + bound))
    delivered = job("review_1", ago(minutes=4))
    found = derive(Pull(HEAD), delivered, None, NOW, given=session())
    assert shown(found) == ("ordered", "review_1", "session", *times(at, ago(minutes=4) + bound))
    before = derive(Pull(HEAD), delivered, None, NOW, given=session(began=ago(minutes=9)))
    assert before.kind == "ordered"
    # the kept state has milliseconds, so a turn of the same millisecond is none after the delivery (`store._running`);
    # red before: the microseconds of the transition ended the order
    for later, kind in ((456, "ordered"), (1000, "idle")):
        began = session(began=ago(minutes=4) + timedelta(microseconds=later))
        assert derive(Pull(HEAD), delivered, None, NOW, given=began).kind == kind


def test_a_job_that_waits_for_the_end_of_a_turn_says_so() -> None:
    """ADR-3486: a job that writes the head is handed over only after the session's running turn (`Order.parked`), which
    may last longer than `DELIVERY_BOUND`. Red on the old state: it was shown as `idle` and overdue."""
    at = ago(hours=1)
    kept = state("conflict", at, order=order("conflict", at, parked=True))
    waits = derive(Pull(HEAD), kept, None, NOW, main=session(state="working"))
    assert shown(waits) == ("waiting", "parked", "session", *times(at, None))
    for main in (None, session()):
        assert shown(derive(Pull(HEAD), kept, None, NOW, main=main))[:2] == ("idle", "conflict")


def test_the_time_of_a_job_that_waited_for_a_turn_begins_with_the_end_of_that_turn() -> None:
    """ADR-4700 point 6, as `machine.retold` counts it. Red before: after a turn longer than `DELIVERY_BOUND` a job just
    offered was shown as `idle` and overdue."""
    at, offered = ago(hours=1), ago(minutes=1)
    kept = state("conflict", at, order=order("conflict", at, offered=format_time(offered)))
    found = derive(Pull(HEAD), kept, None, NOW, main=session())
    assert shown(found) == ("ordered", "conflict", "hub", *times(offered, offered + DELIVERY_BOUND))
    assert found.json(NOW)["overdue"] is False
    late = found.json(offered + DELIVERY_BOUND + timedelta(minutes=1))
    assert (late["kind"], late["overdue"]) == ("idle", True)
    # what keeps the hub from replacing the session holds the job since it was offered as well
    held = {**kept, "order": {**kept["order"], "held": "session_busy"}}
    waits = derive(Pull(HEAD), held, None, NOW, main=session())
    assert shown(waits) == ("waiting", "session_busy", "hub", *times(offered, None))
    # once a session has the job, it is shown since its order as before
    given = {**kept, "order": {**kept["order"], "delivered_at": format_time(NOW)}}
    assert derive(Pull(HEAD), given, None, NOW, given=session()).since == at


@pytest.mark.parametrize("held", machine.TAKE_HOLDS)
def test_a_job_its_session_does_not_take_says_what_keeps_the_hub_from_replacing_it(held: str) -> None:
    """ADR-4700: also while that session is in a turn, which hangs; other work on the pull request still shows."""
    at = ago(hours=2)
    kept = state("review_1", at, order=order("review_1", at, held=held))
    waits = ("waiting", held, "hub", *times(at, None))
    assert shown(derive(Pull(HEAD), kept, None, NOW, main=session())) == waits
    main = session(state="working")
    hangs = Live("session", main.id, at)
    assert shown(derive(Pull(HEAD), kept, hangs, NOW, main=main)) == waits
    assert derive(Pull(HEAD), kept, Live("test_run", OP, at), NOW, main=main).kind == "running"


def test_a_review_without_a_device_waits_for_one() -> None:
    """ADR-4700: it was shown as a review that runs."""
    at, live = ago(hours=6), Live("review", REVIEW, ago(hours=6))
    for kept in (
        state("review_1", at, wait_reason="review_waits_device", held_run=1),
        job("review_1", at, wait_reason="review_waits_device"),
    ):
        assert shown(derive(Pull(HEAD), kept, live, NOW)) == (
            *("waiting", "review_waits_device", "review"),
            *times(at, None),
        )


@pytest.mark.parametrize("tied", [True, False], ids=["tied to the pull request", "tied to none"])
def test_a_review_without_a_device_is_named_beside_a_test_run_of_the_session(tied: bool) -> None:
    """A test run goes before a review where both work. Red before: it made Review 2 one that runs, though no device had
    taken that review."""
    kept, key = job("review_2", ago(minutes=20), wait_reason="review_waits_device"), store.key_of(REPO, 7)
    # a second job a minute later: the review may be for either pull request
    others = {} if tied else {store.key_of(REPO, 8): {**job("review_1", ago(minutes=19)), "number": 8}}
    review = session(REVIEW, "requested", main=False, reviews=True, created_at=ago(minutes=18), waits=True)
    test_run = (MAIN, ago(minutes=10), None, "test.run", OP, ago(minutes=10))
    pushed: list[nextstep.Link] = [(MAIN, REPO, 7, ago(minutes=12))]

    def named(reviewer: Session) -> Next:
        everyone = {one.id: one for one in (session(state="working"), reviewer)}
        task = Task(kept, others).with_work([test_run], everyone, pushed, [], NOW)
        works = task.lives()
        assert works[0][:2] == (key, Live(nextstep.TEST_RUN, OP, ago(minutes=10)))
        return derive(Pull(HEAD), kept, task.tied(nextstep.Kept(kept), key, works), NOW)

    waits = named(review)
    assert (waits.kind, waits.step, waits.by, waits.id) == ("waiting", "review_waits_device", "review", REVIEW)
    # neither a part of another review nor one that got its device since the machine's last pass is that review
    for other in (replace(review, lane=True), replace(review, state="working", waits=False)):
        assert (named(other).kind, named(other).by) == ("running", nextstep.TEST_RUN)


def test_a_review_a_limit_refused_waits_for_its_next_order() -> None:
    """ADR-4700: it was shown as a review job nobody works on. Once its time passed it rests, as every wait does."""
    at, until = ago(minutes=20), NOW + timedelta(minutes=10)
    kept = job("review_1", at, wait_reason="review_refused", wait_until=format_time(until))
    waits = derive(Pull(HEAD), kept, None, NOW)
    assert shown(waits) == ("waiting", "review_refused", "hub", *times(at, until))
    assert waits.json(until + timedelta(minutes=1))["kind"] == "idle"
    # no review runs, whatever else works on the pull request; red before: `review_1` ran by that operation or session
    for by in (nextstep.TEST_RUN, nextstep.OPERATION, nextstep.SESSION):
        assert derive(Pull(HEAD), kept, Live(by, OP, ago(minutes=3)), NOW) == waits
    runs = derive(Pull(HEAD), kept, Live(nextstep.REVIEW, REVIEW, ago(minutes=3)), NOW)
    assert (runs.kind, runs.step, runs.by) == ("running", "review_1", "review")


def test_the_pause_after_many_rounds_begins_when_the_head_came() -> None:
    came, until = ago(minutes=20), NOW + timedelta(minutes=10)
    kept = state("observe", ago(minutes=1), wait_reason="rounds_pause", wait_until=format_time(until))
    paused = derive(Pull(HEAD), {**kept, "arrived": format_time(came)}, None, NOW)
    assert shown(paused) == ("waiting", "rounds_pause", "hub", *times(came, until))
    assert derive(Pull(HEAD), kept, None, NOW).since == ago(minutes=1)  # a state stored before that time


def test_an_order_nobody_took_in_time_is_idle() -> None:
    at = ago(minutes=20)
    answer = derive(Pull(HEAD), state("review_1", at, order=order("review_1", at)), None, NOW).json(NOW)
    assert (answer["kind"], answer["step"], answer["by"], answer["overdue"]) == ("idle", "review_1", None, True)


@pytest.mark.parametrize(
    ("minutes", "given"),
    [
        (4, session(began=ago(minutes=3))),
        (4, session(state="stopped")),
        (4, session(state="failed")),
        (4, None),
        (30, session()),
    ],
    ids=["its-turn-ended", "stopped", "failed", "unknown-session", "never-began"],
)
def test_a_delivered_job_nobody_works_on_is_idle(minutes: int, given: Session | None) -> None:
    delivered = ago(minutes=minutes)
    for reason in (None, "review_running"):
        found = derive(Pull(HEAD), job("review_1", delivered, wait_reason=reason), None, NOW, given=given)
        assert shown(found) == ("idle", "review_1", None, *times(delivered, delivered + machine.REVIEW_IDLE))


@pytest.mark.parametrize(
    ("step", "values", "by", "since", "until"),
    [
        ("checks", {"wait_reason": "checks_pending"}, "checks", ago(minutes=5), machine.CHECKS_WAIT),
        ("checks", {"wait_reason": "light_missing"}, "hub", ago(minutes=5), machine.CHECKS_WAIT),
        ("conflict", {"wait_reason": "auto_fix"}, "hub", ago(minutes=5), machine.AUTO_FIX_WAIT),
        ("conflict", {"wait_reason": "conflict_list"}, "hub", ago(minutes=5), machine.PREPARE_WAIT),
        (
            "observe",
            {"wait_reason": "merge_unknown", "merge_since": format_time(ago(minutes=2))},
            "github",
            ago(minutes=2),
            machine.MERGE_WAIT,
        ),
        ("observe", {"wait_reason": "change_unread"}, "hub", ago(minutes=5), machine.CARRY_WAIT),
        ("observe", {"wait_reason": "carry_pending"}, "hub", ago(minutes=5), machine.CARRY_WAIT),
        ("review_1", {"wait_reason": "carry_pending"}, "hub", ago(minutes=5), None),
        ("review_1", {"wait_reason": "review2_unread"}, "hub", ago(minutes=5), machine.FIX_WAIT),
        (
            "checks",
            {"wait_reason": "review2_unread", "unread_since": format_time(ago(minutes=3))},
            "hub",
            ago(minutes=3),
            machine.FIX_WAIT,
        ),
        ("done", {"wait_reason": "earlier_open"}, "hub", ago(minutes=5), None),
        (
            "checks",
            {"wait_reason": "heavy_queue", "queued_since": format_time(ago(hours=2))},
            "hub",
            ago(hours=2),
            None,
        ),
        (
            "checks",
            {"wait_reason": "base_red", "base_since": format_time(ago(hours=2))},
            "hub",
            ago(hours=2),
            machine.CHECKS_WAIT,
        ),
        ("done", {"wait_reason": "ready_pending"}, "hub", ago(minutes=5), None),
        ("done", {"wait_reason": "merge_pending"}, "hub", ago(minutes=5), None),
        ("done", {"wait_reason": "other_job"}, "hub", ago(minutes=5), None),
    ],
)
def test_each_wait_for_a_named_event(
    step: str, values: dict[str, Any], by: str, since: datetime, until: timedelta | None
) -> None:
    found = derive(Pull(HEAD), state(step, ago(minutes=5), **values), None, NOW)
    bound = None if until is None else since + until
    assert shown(found) == ("waiting", values["wait_reason"], by, *times(since, bound))


def test_auto_fix_beside_the_conflict_job_has_the_jobs_bound() -> None:
    delivered = ago(minutes=40)
    found = derive(Pull(HEAD), job("conflict", delivered, wait_reason="auto_fix"), None, NOW)
    assert shown(found) == ("waiting", "auto_fix", "hub", *times(delivered, delivered + machine.FIX_WAIT))


def test_the_wait_for_a_rerun_names_only_the_time_the_hub_knows() -> None:
    def rerun(kept: dict[str, Any]) -> tuple[Any, ...]:
        return shown(derive(Pull(HEAD), {**kept, "wait_reason": "rerun_pending"}, None, NOW))

    at = ago(minutes=6)
    limited = state("checks", ago(hours=1), limited_since=format_time(at))
    assert rerun(limited) == ("waiting", "rerun_pending", "hub", *times(at, at + machine.RERUN_WAIT))
    own = state("checks", ago(hours=1), rerun_since=format_time(at))
    assert rerun(own) == ("waiting", "rerun_pending", "hub", *times(at, None))
    assert rerun(job("rerun", at)) == ("waiting", "rerun_pending", "checks", *times(at, at + machine.RERUN_WAIT))
    assert rerun(state("checks", at)) == ("waiting", "rerun_pending", "checks", *times(at, at + machine.RERUN_WAIT))
    # one no session got waits from the pass that hid it until the end the machine named
    until = at + machine.CHECKS_WAIT
    undelivered = state("rerun", ago(hours=1), order=order("rerun", ago(hours=1)))
    hidden = {**undelivered, "hidden_since": format_time(at), "wait_until": format_time(until)}
    assert rerun(hidden) == ("waiting", "rerun_pending", "checks", *times(at, until))
    # the same while a review works on: the end of the hub's own re-run is unknown, not that of the review
    review = {**job("review_2", ago(hours=1)), "wait_reason": "rerun_pending", "rerun_since": format_time(at)}
    works = derive(Pull(HEAD), review, LIVE, NOW)
    assert shown(works) == ("running", "review_2", "session", *times(LIVE.since, None))


def test_a_wait_whose_time_ran_out_is_idle() -> None:
    kept = state("conflict", ago(hours=1), wait_reason="conflict_list")
    answer = derive(Pull(HEAD), kept, None, NOW).json(NOW)
    assert (answer["kind"], answer["step"], answer["by"], answer["overdue"]) == ("idle", "conflict_list", None, True)


def test_a_session_busy_with_another_pull_request_is_what_it_waits_for() -> None:
    main = session(state="working")
    for reason in ("other_job", "turn_open"):
        kept = state("observe", ago(minutes=5), wait_reason=reason)
        found = derive(Pull(HEAD), kept, None, NOW, main=main)
        assert shown(found) == ("waiting", "other_job", "session", *times(ago(minutes=5), None))


@pytest.mark.parametrize(
    ("kept", "step", "since", "until"),
    [
        (state("observe", ago(minutes=5), wait_reason="no_change_yet"), "no_change_yet", ago(minutes=5), None),
        # a wait for a person that ended since the machine's last pass
        (state("observe", ago(minutes=5), wait_reason="person_wait"), "not_seen", ago(minutes=5), None),
        (state("observe", ago(minutes=5), wait_reason="turn_open"), "turn_open", ago(minutes=5), None),
        (
            state("observe", ago(minutes=9), wait_reason="silent", silent_since=format_time(ago(minutes=4))),
            "silent",
            ago(minutes=4),
            None,
        ),
        (
            state("checks", ago(minutes=5), wait_reason="checks_held"),
            "checks_held",
            ago(minutes=5),
            ago(minutes=5) + machine.CHECKS_WAIT,
        ),
        (state("review_1", ago(minutes=5), wait_reason="checks_held"), "checks_held", ago(minutes=5), None),
        (state("checks", ago(minutes=5), wait_reason="fork_head"), "fork_head", ago(minutes=5), None),
        (
            job("ask", ago(minutes=10), wait_reason="session_asked"),
            "ask",
            ago(minutes=10),
            ago(minutes=10) + machine.REVIEW_IDLE,
        ),
        (  # a state of before ADR-4700
            job("ask", ago(minutes=10), wait_reason="person_asked"),
            "ask",
            ago(minutes=10),
            ago(minutes=10) + machine.REVIEW_IDLE,
        ),
        (state("observe", ago(minutes=5)), "not_seen", ago(minutes=5), None),
        (
            state("observe", ago(minutes=5), wait_reason="work_running"),
            "work_running",
            ago(minutes=5),
            ago(minutes=5) + machine.AUTHOR_WAIT,
        ),
        (job("closing", ago(minutes=5)), "closing", ago(minutes=5), None),
    ],
)
def test_what_nobody_works_on_is_idle(
    kept: dict[str, Any], step: str, since: datetime | None, until: datetime | None
) -> None:
    assert shown(derive(Pull(HEAD), kept, None, NOW)) == ("idle", step, None, *times(since, until))


def test_the_head_of_a_fork_shows_the_end_of_its_wait_and_then_the_person() -> None:
    """The machine itself: until its bound the head waits for its checks, then a person acts next. It is no merge that
    lies with the owner (`owner`), since the checks are missing."""
    fork = cases._on_a_fork(records=True, leads=True)
    named = cases.step(fork, State())
    since, bound = cases.NOW, machine.LIGHT_WAIT
    found = derive(Pull(HEAD), named.json(since), None, since)
    assert shown(found) == ("idle", "fork_head", None, *times(since, since + bound))
    over = cases.step(fork, named, bound * 2)
    later = since + bound * 2
    found = derive(Pull(HEAD), over.json(later), None, later)
    assert shown(found) == ("idle", "person_merge", None, *times(since, None))
    assert nextstep.actor(found.json(later), ready=False, release=False, task=True) == "person"


@pytest.mark.parametrize("reason", ["ready_pending", "merge_pending"])
def test_a_finished_head_names_the_time_the_hub_has_for_its_own_step(reason: str) -> None:
    """ADR-3371: `HUB_WAIT` from the finish and from the end of the newest check run, `CHECKS_WAIT` while one runs."""
    since = ago(minutes=50)
    kept = state("done", ago(hours=2), wait_reason=reason, hub_since=format_time(since))

    def until(**around: Any) -> datetime | None:
        found = derive(Pull(HEAD, verdict="blocked"), kept, None, NOW, around=Around(**around))
        assert (found.kind, found.step, found.by, found.since) == ("waiting", reason, "hub", since)
        return found.until

    assert until() == since + machine.HUB_WAIT
    assert until(ends=(ago(hours=3),)) == since + machine.HUB_WAIT
    assert until(ends=(ago(minutes=5),)) == ago(minutes=5) + machine.HUB_WAIT
    assert until(checking=True, ends=(None,)) == since + machine.CHECKS_WAIT


def test_the_time_of_the_hubs_own_step_is_the_one_the_machine_acts_at() -> None:
    """The machine itself: no job at the time the field names, the job `ask` after it."""
    since = ago(hours=2)
    finished = State(step=machine.DONE, repo=REPO, number=7, head=HEAD, since=since, hub_since=since)
    until = derive(Pull(HEAD), {**finished.json(NOW), "wait_reason": "merge_pending"}, None, NOW).until
    assert until is not None
    found = cases.facts(leads=True, hold_read=True)

    def at(now: datetime) -> State:
        return machine._finished(found, finished, now, cases.make_id)

    assert at(until).step == machine.DONE
    later = at(until + timedelta(seconds=1)).order
    assert later is not None
    assert (later.kind, later.reason) == ("ask", machine.NOT_MERGED)


def test_a_finished_head_only_a_person_merges_lies_with_the_owner() -> None:
    kept = state("done", ago(minutes=5), wait_reason="person_merge")
    expected = ("owner", "person_merge", "owner", *times(ago(minutes=5), None))
    assert shown(derive(Pull(HEAD, verdict="blocked"), kept, None, NOW)) == expected
    assert derive(Pull(HEAD), state("done", ago(minutes=5)), None, NOW).step == "not_seen"
    silent = state("done", ago(minutes=5), wait_reason="silent", silent_since=format_time(ago(minutes=1)))
    assert shown(derive(Pull(HEAD), silent, None, NOW)) == ("idle", "silent", None, *times(ago(minutes=1), None))


@pytest.mark.parametrize(
    ("reason", "kind", "by"),
    [("checks_pending", "waiting", "checks"), ("light_missing", "waiting", "hub"), ("checks_held", "idle", None)],
)
def test_a_job_whose_checks_run_again_waits_for_them(reason: str, kind: str, by: str | None) -> None:
    """`machine._checking` keeps a delivered job `fix_checks` while the checks of the head run again."""
    delivered = ago(hours=1)
    kept = job("fix_checks", delivered, wait_reason=reason)
    since = kept["since"] if kind == "idle" else format_time(delivered)
    found = shown(derive(Pull(HEAD), kept, None, NOW))
    assert found == (kind, reason, by, since, format_time(delivered + machine.CHECKS_WAIT))


def test_a_pull_request_the_hub_does_not_lead() -> None:
    assert shown(derive(Pull(HEAD, task=False, leads=False), None, None, NOW))[:2] == ("idle", "no_task")
    assert shown(derive(Pull(HEAD, leads=False), None, None, NOW))[:2] == ("idle", "not_led")
    assert shown(derive(Pull(HEAD, leads=False), None, LIVE, NOW))[:2] == ("running", "work")
    since = ago(minutes=5)
    merges = derive(Pull(HEAD, leads=False, verdict="merge", changed=since), None, None, NOW)
    assert shown(merges) == ("waiting", "merge_pending", "hub", *times(since, since + machine.HUB_WAIT))


def test_what_the_machine_has_not_decided_yet() -> None:
    assert shown(derive(Pull(HEAD), None, None, NOW))[:2] == ("idle", "not_seen")
    assert shown(derive(Pull(HEAD), state("start"), None, NOW))[:2] == ("idle", "not_seen")
    assert shown(derive(Pull(HEAD), state("start", start_reason="not_core"), None, NOW))[:2] == ("idle", "not_core")
    for reason in sorted(nextstep.READING):
        found = derive(Pull(HEAD), state("start", start_reason=reason), None, NOW)
        assert shown(found) == ("waiting", reason, "hub", None, None)
    moved = {**state("done", ago(hours=1), wait_reason="merge_pending"), "head": OTHER_HEAD}
    for kept in (moved, state("closed", ago(hours=1))):
        assert shown(derive(Pull(HEAD), kept, None, NOW)) == ("waiting", "head_unread", "hub", None, None)


def test_a_handed_back_pull_request_is_idle_once_its_job_was_taken() -> None:
    at = ago(minutes=5)
    kept = {**state("handed_back", at, order=order("hand_back", at)), "head": None}
    assert shown(derive(Pull(HEAD), kept, None, NOW))[:2] == ("ordered", "hand_back")
    taken = {**kept, "order": order("hand_back", at, at)}
    found = derive(Pull(HEAD), taken, None, NOW, given=session(began=NOW))
    assert shown(found) == ("idle", "hand_back", None, *times(at, None))


def test_a_word_the_module_does_not_know_is_named_and_never_fails() -> None:
    reason = derive(Pull(HEAD), state("observe", ago(minutes=5), wait_reason="new_wait"), None, NOW).json(NOW)
    assert (reason["kind"], reason["step"], reason["unknown"]) == ("idle", "unknown", "new_wait")
    step = derive(Pull(HEAD), state("polishing", ago(minutes=5)), None, NOW).json(NOW)
    assert (step["kind"], step["step"], step["unknown"]) == ("idle", "unknown", "polishing")
    works = derive(Pull(HEAD), state("polishing", ago(minutes=5)), LIVE, NOW).json(NOW)
    assert (works["kind"], works["step"], works["unknown"]) == ("running", "unknown", "polishing")
    at = ago(minutes=5)
    kind = derive(Pull(HEAD), state("polishing", at, order=order("polish", at)), None, NOW).json(NOW)
    assert (kind["kind"], kind["step"], kind["unknown"]) == ("ordered", "unknown", "polish")


def test_a_time_that_is_none_is_not_known() -> None:
    for since in ("soon", "2026-12-27T12:00:00", 7):
        kept = {**state("done", wait_reason="merge_pending"), "since": since, "order": "none"}
        assert shown(derive(Pull(HEAD), kept, None, NOW)) == ("waiting", "merge_pending", "hub", None, None)


def test_a_pull_request_that_waits_for_a_person_says_so_by_the_hubs_row() -> None:
    since = ago(minutes=5)
    for reason in ("person_wait", "ready_pending", "person_merge", None):
        found = derive(Pull(HEAD, held=True), state("done", since, wait_reason=reason), None, NOW)
        assert shown(found) == ("idle", "person_wait", None, *times(since, None))
    # it holds only Ready and the merge (ADR-3398): before its finish the pull request shows what it waits for
    for kept, step in (
        (None, "not_seen"),
        (state("start"), "not_seen"),
        (state("checks", since, wait_reason="checks_pending"), "checks_pending"),
        ({**state("done", since, wait_reason="person_wait"), "head": OTHER_HEAD}, "head_unread"),
    ):
        assert derive(Pull(HEAD, held=True), kept, None, NOW).step == step
    # the same without the machine: only a finished head waits for the person. Red before for an unfinished one, which
    # then named the person though a review had found defects (defect 8 of ADR-1516 section 13)
    for task, step in ((False, "no_task"), (True, "not_led")):
        held = Pull(HEAD, held=True, task=task, leads=False, finished=False)
        assert derive(replace(held, finished=True), None, None, NOW).step == "person_wait"
        assert derive(held, None, None, NOW).step == step
    # what runs or is on its way goes on, and the hub's merge and the owner's stay what they are
    assert derive(Pull(HEAD, held=True), None, LIVE, NOW).kind == "running"
    undelivered = state("review_1", since, order=order("review_1", since))
    assert derive(Pull(HEAD, held=True), undelivered, None, NOW).kind == "ordered"
    assert derive(Pull(HEAD, held=True, verdict="person"), None, None, NOW).kind == "owner"


@pytest.mark.parametrize("kind", sorted(machine.REST_KINDS))
def test_a_job_nobody_works_on_names_when_the_machine_orders_it_again(kind: str) -> None:
    """ADR-3364: 15 minutes, doubled with every repeat, at most two hours, from the delivery or a later end."""
    delivered = ago(minutes=10)

    def until(rested: int = 0, **around: Any) -> datetime | None:
        kept = job(kind, delivered)
        kept["order"]["rested"] = rested
        found = derive(Pull(HEAD), kept, None, NOW, around=Around(**around))
        assert (found.kind, found.step, found.since) == ("idle", kind, delivered)
        return found.until

    assert [until(rested) for rested in (0, 1, 2, 3, 9)] == [
        delivered + timedelta(minutes=minutes) for minutes in (15, 30, 60, 120, 120)
    ]
    end = ago(minutes=4)
    assert until(1, ends=(None, end)) == end + timedelta(minutes=30)
    assert until(1, until=NOW + timedelta(minutes=30)) == NOW + timedelta(minutes=30)
    assert until(0, until=NOW + timedelta(hours=9)) == delivered + machine.CHECKS_WAIT


def test_the_time_shown_is_the_one_the_machine_orders_the_job_again_at() -> None:
    """The machine itself, asked with the state it keeps: nothing at the time the field names, the job after it."""
    found = cases.facts(mergeable="conflict", leads=True, helpers_read=True, helper_quiet_since=cases.NOW)
    given = cases.delivered(cases.step(found, State()))
    assert given.order is not None
    assert given.order.kind == "conflict"
    kept = given.json(cases.NOW)
    around = Around(ends=(cases.NOW,))
    until = derive(Pull(found.head), kept, None, cases.NOW, around=around).until
    assert until is not None
    waited = until - cases.NOW
    same = cases.step(found, given, waited)
    assert same.order is not None
    assert same.order.id == given.order.id
    again = cases.step(found, given, waited + timedelta(seconds=1))
    assert again.order is not None
    assert (again.order.id != given.order.id, again.order.rested) == (True, 1)


def test_the_time_shown_of_a_review_is_the_one_the_machine_orders_it_again_at() -> None:
    """The machine itself: a delivered review job nobody works on comes again `REVIEW_IDLE` after the newest end, not
    only after `REVIEW_WAIT`. Red before: the field named the four hours of a review that runs."""
    end = cases.NOW + timedelta(minutes=7)
    found = cases.facts(helpers_read=True, helper_quiet_since=end)
    given = cases.delivered(cases.step(found, State()))
    assert given.order is not None
    assert given.order.kind == "review_1"
    until = derive(Pull(found.head), given.json(cases.NOW), None, cases.NOW, around=Around(quiet=end)).until
    assert until == end + machine.REVIEW_IDLE
    waited = until - cases.NOW
    same = cases.step(found, given, waited).order
    again = cases.step(found, given, waited + timedelta(seconds=1)).order
    assert same is not None
    assert again is not None
    assert (same.id == given.order.id, again.id == given.order.id, again.kind) == (True, False, "review_1")
    late = machine.review_again_at(cases.NOW, cases.NOW + timedelta(hours=9))
    assert late == cases.NOW + machine.REVIEW_WAIT


@pytest.mark.parametrize(
    ("kind", "until"),
    [("fix_review", machine.FIX_WAIT), ("fix_checks", machine.FIX_WAIT), ("conflict", machine.FIX_WAIT), ("ask", None)],
)
def test_a_job_of_a_workgroup_the_hub_does_not_lead_never_comes_again(kind: str, until: timedelta | None) -> None:
    """`hubleads`: the machine asks after `FIX_WAIT` instead (`machine._unpushed`), and `CHECKS_WAIT` after the
    delivery while somebody works on it; its question waits without an end."""
    delivered, led = ago(minutes=40), Pull(HEAD, hub=False)
    rests = derive(led, job(kind, delivered), None, NOW, around=Around(ends=(ago(minutes=1),)))
    bound = None if until is None else delivered + until
    assert shown(rests) == ("idle", kind, None, *times(delivered, bound))
    works = derive(led, job(kind, delivered), LIVE, NOW)
    assert works.until == (None if until is None else delivered + machine.CHECKS_WAIT)
    finished = state("done", delivered, wait_reason="merge_pending", hub_since=format_time(delivered))
    assert derive(led, finished, None, NOW).until is None


def test_the_place_in_the_queue_is_shown_only_while_the_head_waits_for_its_turn() -> None:
    since = ago(minutes=5)
    queued = state("checks", since, wait_reason="heavy_queue", queued_since=format_time(since), queue_place=2)
    assert derive(Pull(HEAD), queued, None, NOW).json(NOW)["place"] == 2
    for value in (None, 0, True, "2"):
        assert "place" not in derive(Pull(HEAD), {**queued, "queue_place": value}, None, NOW).json(NOW)
    red = {**queued, "wait_reason": "base_red"}
    assert "place" not in derive(Pull(HEAD), red, None, NOW).json(NOW)


UNBOUNDED = {
    # it ends with the work or the pull request it waits for
    "work": "work of the session without a job of the machine",
    "hand_back": "work of the session, which runs the whole process of its pull request itself",
    "closing": "the machine goes on at its next pass after the turn",
    "quick_checks": "a job of before ADR-3486, withdrawn at the next pass",
    "other_job": "the running turn of the session, or the job of another pull request",
    "earlier_open": "the merge of an earlier pull request",
    "heavy_queue": "the job another pull request of the task has",
    # the hub's own next pass or read
    "head_unread": "the next pass of the machine",
    "not_read_yet": "the next read",
    "read_failed": "the next read",
    "read_throttled": "the next read after GitHub's limit",
    "carry_pending": "outside `observe` the machine's bound counts from the newest Review 1, which the state lacks",
    "rerun_pending": "the hub's own re-run, whose newest claim the state does not name",
    # the quiet time a person set for the link: the hub's own time starts after it
    "ready_pending": "a hold of the merge that ends by itself",
    "merge_pending": "a hold of the merge that ends by itself",
}
"""The steps a `running`, `ordered` or `waiting` answer may name without an end, each with what ends it."""


@pytest.mark.parametrize("live", [None, LIVE], ids=["nobody", "somebody"])
def test_every_step_that_goes_on_names_its_end(live: Live | None) -> None:
    """Every step of the machine with every reason, with and without its job: no end is missing but those listed."""
    since, missing = ago(minutes=5), set()
    kinds = {step: kind for kind, step in machine.STEP_OF.items()}
    times_of = {"rerun_since": format_time(since)}
    for step in (*machine.STEPS, machine.HANDED_BACK):
        for reason in (None, *machine.WAITS, *reads.READ_REASONS):
            bare = state(step, since, wait_reason=reason, start_reason=reason, merge_since=format_time(since))
            given = [bare, {**bare, **times_of}]
            if step in kinds:
                given.append({**bare, "order": order(kinds[step], since, since)})
            for kept in given:
                found = derive(Pull(HEAD), kept, live, NOW)
                if found.kind in (nextstep.RUNNING, nextstep.ORDERED, nextstep.WAITING) and found.until is None:
                    missing.add(found.step)
    assert missing <= set(UNBOUNDED), missing - set(UNBOUNDED)


def test_work_that_may_be_for_the_job_is_what_it_waits_for() -> None:
    delivered = ago(hours=1)
    kept, latest = job("fix_review", delivered), delivered + machine.CHECKS_WAIT
    held = derive(Pull(HEAD), kept, None, NOW, around=Around(LIVE, checking=True))
    assert shown(held) == ("waiting", "work_running", "session", *times(LIVE.since, latest))
    checks = derive(Pull(HEAD), kept, None, NOW, around=Around(checking=True))
    assert shown(checks) == ("waiting", "checks_pending", "checks", *times(None, latest))
    # work the hub can tie to no pull request counts for each one that waits for work, and for no other wait
    reviewing = state("review_1", delivered, wait_reason="review_running")
    untied = derive(Pull(HEAD), reviewing, None, NOW, around=Around(LIVE))
    until = delivered + machine.REVIEW_WAIT
    assert shown(untied) == ("waiting", "review_running", "session", *times(LIVE.since, until))
    unnamed = derive(Pull(HEAD), job("review_1", delivered), None, NOW, around=Around(LIVE))
    assert (unnamed.kind, unnamed.step, unnamed.until) == ("waiting", "work_running", delivered + machine.REVIEW_WAIT)
    pending = state("checks", delivered, wait_reason="checks_pending")
    assert derive(Pull(HEAD), pending, None, NOW, around=Around(LIVE)).step == "checks_pending"


def test_a_count_of_repeats_that_is_none_is_no_repeat() -> None:
    kept = job("conflict", ago(minutes=5))
    kept["order"]["rested"] = "often"
    assert derive(Pull(HEAD), kept, None, NOW).until == ago(minutes=5) + machine.REVIEW_IDLE


def of(task: Task, number: int) -> list[tuple[str, UUID]]:
    key = store.key_of(REPO, number)
    return [(live.by, live.id) for pull, live, _reviewer in task.lives() if pull == key]


def test_work_counts_for_the_pull_request_the_machine_ties_it_to() -> None:
    """The main session works on the pull request of its newest job, a review without a job on every one it read, a
    subagent on the one it pushed to; a test run counts where its session worked when it started, before any other
    work."""
    newest = {**job("review_1", ago(hours=2)), "number": 6}
    other = {**job("fix_review", ago(hours=1)), "number": 8}
    task = Task(newest, {store.key_of(REPO, 8): other}).with_work(
        [
            (REVIEW, ago(minutes=9), None, "test.run", OP, ago(minutes=8)),
            (MAIN, ago(minutes=2), None, "github.push", SUB, ago(minutes=2)),
            (MAIN, ago(minutes=9), ago(minutes=5), "test.run", MAIN, ago(minutes=9)),
        ],
        {
            MAIN: session(state="working", moved=ago(minutes=50)),
            REVIEW: session(REVIEW, "working", main=False, reviews=True, created_at=ago(minutes=30)),
            SUB: session(SUB, "working", main=False, created_at=ago(minutes=20)),
        },
        [(SUB, REPO, 9, ago(minutes=10)), (MAIN, REPO, 9, ago(minutes=40))],
        [(REVIEW, REPO, 7, ago(minutes=20)), (REVIEW, REPO, 5, ago(minutes=25))],
        NOW,
    )
    for number in (5, 7):
        assert of(task, number) == [(nextstep.TEST_RUN, OP), (nextstep.REVIEW, REVIEW)]
    assert of(task, 8) == []
    assert of(task, 9) == [(nextstep.SESSION, SUB), (nextstep.SESSION, MAIN)]
    # a push may go to any pull request, so it is tied to none
    assert [live.by for pull, live, _reviewer in task.lives() if pull is None] == [nextstep.OPERATION]
    assert not task.alone()
    assert Task(newest, {}).lives() == []
    assert Task(newest, {store.key_of(REPO, 8): {**other, "step": "closed"}}).alone()
    assert task.main() is not None
    assert Task({}, {}).main() is None


def test_the_work_around_a_job_is_what_the_machine_counts() -> None:
    """A subagent started for the job holds it before its first push (`store._may_work`), and for `DELIVERY_BOUND` once
    it ended, as an operation of the pull request does. One tied to another pull request holds nothing (ADR-4700), and
    neither does work tied to none."""
    key, elsewhere = store.key_of(REPO, 7), (SUB, REPO, 9, ago(minutes=50))
    kept = job("fix_review", ago(hours=1))
    main, none = session(moved=ago(minutes=40)), (False, None)

    def around(
        *sessions: Session,
        operations: Any = (),
        checks: Any = none,
        rests: bool = True,
        reviews: bool = False,
        wrote: bool = False,
    ) -> Around:
        task = Task(kept, {}).with_work(
            operations,
            {item.id: item for item in (main, *sessions)},
            [elsewhere] if wrote else [],
            [(REVIEW, REPO, 9, ago(minutes=20))],
            NOW,
        )
        return task.around(key, rests, task.lives(), checks, reviews=reviews)

    fixer = session(SUB, "working", main=False, created_at=ago(minutes=55), moved=ago(minutes=30))
    assert around(fixer).live == Live(nextstep.SESSION, SUB, ago(minutes=30))
    assert around(fixer, wrote=True).live is None
    push = (MAIN, ago(minutes=2), None, "github.push", OP, ago(minutes=2))  # it may go to any pull request
    assert around(operations=[push]).live is None
    assert around(fixer, rests=False) == Around()
    assert around(rests=False, checks=(True, NOW)) == Around(None, True, (NOW,))
    ended = around(session(SUB, main=False, created_at=ago(minutes=55), moved=ago(minutes=6)), checks=(True, NOW))
    quiet = ago(minutes=40)
    assert ended == Around(None, True, (quiet, NOW), ago(minutes=6) + DELIVERY_BOUND, quiet)
    # created before the job, so it is no review of it
    review = session(REVIEW, "working", main=False, reviews=True, created_at=ago(minutes=65), moved=ago(minutes=30))
    assert around(review).live is None
    test_run = (MAIN, ago(minutes=20), ago(minutes=3), "test.run", OP, ago(minutes=20))
    assert around(operations=[test_run]).until == ago(minutes=3) + DELIVERY_BOUND
    # the turn of the main session on the job's pull request goes on: the machine orders nothing meanwhile
    busy = replace(main, state="working", moved=ago(minutes=20))
    assert around(busy).live == Live(nextstep.SESSION, MAIN, ago(minutes=20))
    # a delivered review job: the machine waits for the running turn too, and counts from the newest end alone
    assert around(rests=False, reviews=True) == Around(quiet=quiet)
    assert around(fixer, rests=False, reviews=True).live is None
    assert around(busy, rests=False, reviews=True).live == Live(nextstep.SESSION, MAIN, ago(minutes=20))


def test_a_subagent_that_may_be_for_either_of_two_jobs_is_shown_at_both() -> None:
    """As the machine counts it (`store.Touches.may_fix`). Red before: nothing seemed to work on either."""
    fixer = session(SUB, "working", main=False, created_at=ago(minutes=55), moved=ago(minutes=30))
    main = session(moved=ago(minutes=40))
    newest, other = job("fix_review", ago(hours=1)), {**job("fix_review", ago(minutes=58)), "number": 8}

    def live(number: int, now: datetime) -> Live | None:
        task = Task(newest, {store.key_of(REPO, 8): other}).with_work([], {MAIN: main, SUB: fixer}, [], [], now)
        return task.around(store.key_of(REPO, number), True, task.lives(), (False, None)).live

    for number in (7, 8):
        assert live(number, NOW) == Live(nextstep.SESSION, SUB, ago(minutes=30))
        assert live(number, NOW + machine.FIX_WAIT) is None  # the hub orders each again then


def test_work_that_may_be_for_another_job_holds_a_job_only_until_its_bound() -> None:
    """The machine counts it for `FIX_WAIT` after the delivery. Red before: the field named `CHECKS_WAIT`, six hours."""
    delivered = ago(hours=1)
    fixer = session(SUB, "working", main=False, created_at=ago(minutes=55), moved=ago(minutes=30))
    main = session(moved=ago(minutes=40))
    newest, other = job("fix_review", delivered), {**job("fix_review", ago(minutes=58)), "number": 8}
    bound, latest = delivered + machine.FIX_WAIT, delivered + machine.CHECKS_WAIT

    def until(others: dict[str, Any], turn: Session = main, checking: bool = False, rested: int = 0) -> datetime | None:
        kept = {**newest, "order": {**newest["order"], "rested": rested}}
        task = Task(kept, others).with_work([], {MAIN: turn, SUB: fixer}, [], [], NOW)
        around = task.counted(nextstep.Kept(kept), store.key_of(REPO, 7), task.lives(), (checking, None))
        found = derive(Pull(HEAD), kept, None, NOW, around=around)
        assert (found.kind, found.step) == ("waiting", "work_running")
        return found.until

    both = {store.key_of(REPO, 8): other}
    assert until(both) == bound
    # the growing time may end later than that bound, here two hours after the last turn
    assert until(both, rested=3) == ago(minutes=40) + machine.FIX_WAIT
    assert until(both, checking=True) == latest  # a check run holds it longer
    assert until({}) == latest  # the subagent is surely for this job
    assert until(both, turn=session(state="working", moved=ago(minutes=40))) == latest  # and so is the turn


def elsewhere(given: State, *sessions: Session, operations: Any = ()) -> Around:
    """What counts for pull request 7 in the state `given`, where the hub does not lead, of a task whose subagents and
    main session work on pull request 9."""
    began = cases.NOW - timedelta(hours=1)
    links: list[nextstep.Link] = [(ident, REPO, 9, began) for ident in (SUB, MAIN)]
    kept = given.json(cases.NOW)
    main = session(moved=began, created_at=began - timedelta(hours=1))
    task = Task(kept, {}).with_work(
        operations, {item.id: item for item in (main, *sessions)}, links, [(REVIEW, REPO, 9, began)], cases.NOW
    )
    return task.counted(nextstep.Kept(kept, hub=False), store.key_of(REPO, 7), task.lives(), (False, None))


@pytest.mark.parametrize(("ident", "reviews"), [(SUB, False), (REVIEW, True)], ids=["subagent", "review"])
def test_where_the_hub_does_not_lead_a_review_job_waits_for_every_subagent_of_the_task(
    ident: UUID, reviews: bool
) -> None:
    """The machine itself: it orders the review of pull request 7 again only after the work on 9 ended and
    `REVIEW_IDLE` passed. Red before: the field named the time after the last work on 7 (Review 1 of #3368)."""
    found = cases.facts(helpers_read=True)
    given = cases.delivered(cases.step(found, State()))
    led, kept, order_id = Pull(found.head, hub=False), given.json(cases.NOW), given.order and given.order.id
    began, end = cases.NOW + timedelta(minutes=6), cases.NOW + timedelta(minutes=60)
    runs = session(ident, "working", main=False, reviews=reviews, created_at=began, moved=began)
    waits = derive(led, kept, None, end, around=elsewhere(given, runs))
    assert (waits.kind, waits.id, waits.until) == ("waiting", ident, cases.NOW + machine.REVIEW_WAIT)
    busy = replace(found, helper_busy_since=began, helper_quiet_since=began)
    same = cases.step(busy, given, end - cases.NOW).order
    assert same is not None
    assert same.id == order_id
    rests = derive(led, kept, None, end, around=elsewhere(given, replace(runs, state="idle", moved=end)))
    assert (rests.kind, rests.step, rests.until) == ("idle", "review_1", end + machine.REVIEW_IDLE)
    quiet, waited = replace(found, helper_quiet_since=end), end + machine.REVIEW_IDLE - cases.NOW
    orders = [cases.step(quiet, given, waited + timedelta(seconds=late)).order for late in (0, 1)]
    assert [order is not None and order.id == order_id for order in orders] == [True, False]


def test_where_the_hub_does_not_lead_a_fix_job_waits_for_every_operation_of_the_task() -> None:
    """The machine itself: past `FIX_WAIT` it asks, but not while an operation of the task runs. Red before: the field
    named `FIX_WAIT` although a test run of another pull request held the job."""
    found = cases.facts(mergeable="conflict", helpers_read=True)
    given = cases.delivered(cases.step(found, State()))
    led, kept = Pull(found.head, hub=False), given.json(cases.NOW)
    test_run = (MAIN, cases.NOW, None, "test.run", OP, cases.NOW)
    waits = derive(led, kept, None, cases.NOW, around=elsewhere(given, operations=[test_run]))
    assert (waits.kind, waits.by, waits.until) == ("waiting", "test_run", cases.NOW + machine.CHECKS_WAIT)
    rests = derive(led, kept, None, cases.NOW, around=elsewhere(given))
    assert (rests.kind, rests.step, rests.until) == ("idle", "conflict", cases.NOW + machine.FIX_WAIT)
    late = machine.FIX_WAIT + timedelta(seconds=1)
    steps = [cases.step(replace(found, operating=operating), given, late).step for operating in (True, False)]
    assert steps == ["conflict", machine.STEP_OF[machine.ASK]]


def test_only_a_step_that_waits_for_work_counts_the_work_of_the_whole_task() -> None:
    jobs = {kind: nextstep.Kept(job(kind, ago(minutes=5)), hub=False).whole for kind in machine.STEP_OF}
    assert {kind for kind, whole in jobs.items() if whole} == {
        "review_1",
        "review_2",
        "fix_review",
        "fix_checks",
        "conflict",
    }
    assert not nextstep.Kept(job("review_1", ago(minutes=5))).whole
    assert not nextstep.Kept(state("checks", NOW, wait_reason="checks_pending"), hub=False).whole
    # a review that runs already is one subagent, not all work (`Task.holder`), unless the step has its own job
    running = nextstep.Kept(state("observe", NOW, wait_reason="review_running"), hub=False)
    assert (running.held, running.whole) == (True, False)
    given = job("review_1", ago(minutes=5), wait_reason="review_running")
    for kept, held in ((given, False), ({**given, "held_run": 2}, True)):
        found = nextstep.Kept(kept, hub=False)
        assert (found.held, found.whole, found.job) == (held, not held, None if held else "review_1")


def test_a_review_a_red_check_left_running_counts_like_its_own_job() -> None:
    """The machine itself, as in `test_machine`: after the job `rerun` it waits for the review again, with that job
    still kept. Red before: the field took it for a step without a job, so it named the end of the review's longest wait
    and not the work it waits for (Review 2 of #3748)."""
    found = cases.facts(light=cases.LIGHT, branch="feature", helpers_read=True)
    red = replace(found, ci="failure", rerun=((5, 1),))
    rerun = cases.step(red, cases.delivered(cases.step(found, State())), timedelta(minutes=5))
    assert rerun.order is not None
    given_at = cases.NOW + timedelta(minutes=6)
    rerun = replace(rerun, order=replace(rerun.order, delivered_at=given_at, session_id=MAIN))
    pending = replace(red, ci="pending")
    again = cases.step(pending, rerun, timedelta(minutes=8))
    assert again.order is not None
    assert (again.step, again.order.kind, again.since) == ("review_1", "rerun", cases.NOW)
    led, kept, order_id = Pull(found.head, hub=False), again.json(cases.NOW), again.order.id
    began, end = cases.NOW + timedelta(minutes=10), cases.NOW + timedelta(minutes=60)
    runs = session(SUB, "working", main=False, created_at=began, moved=began)
    waits = derive(led, kept, None, end, around=elsewhere(again, runs))
    assert (waits.kind, waits.id, waits.until) == ("waiting", SUB, cases.NOW + machine.REVIEW_WAIT)
    rests = derive(led, kept, None, end, around=elsewhere(again, replace(runs, state="idle", moved=end)))
    assert (rests.kind, rests.step, rests.until) == ("idle", "review_1", end + machine.REVIEW_IDLE)
    quiet, waited = replace(pending, helper_quiet_since=end), end + machine.REVIEW_IDLE - cases.NOW
    orders = [cases.step(quiet, again, waited + timedelta(seconds=late)).order for late in (0, 1)]
    assert [order is not None and order.id == order_id for order in orders] == [True, False]
    # red again: the wait for the re-run counts from the delivery of its job, not from the start of the review
    named = cases.step(red, again, timedelta(minutes=12))
    assert (named.step, named.wait_reason) == ("review_1", machine.RERUN_PENDING)
    wait = derive(led, named.json(cases.NOW), None, end)
    assert (wait.step, wait.since, wait.until) == ("rerun_pending", given_at, given_at + machine.RERUN_WAIT)
    # and it ends then too while the review works on. Red before: the field named the end of the review's longest wait
    # (Review 2 of #3769)
    works = derive(led, named.json(cases.NOW), Live(nextstep.REVIEW, REVIEW, began), end)
    assert (works.kind, works.step, works.by, works.id) == ("running", "review_1", "review", REVIEW)
    assert works.until == given_at + machine.RERUN_WAIT
    late = given_at + machine.RERUN_WAIT - cases.NOW
    steps = [cases.step(red, named, late + timedelta(seconds=second)).step for second in (0, 1)]
    assert steps == ["review_1", machine.STEP_OF[machine.FIX_CHECKS]]
    review = derive(led, again.json(cases.NOW), Live(nextstep.REVIEW, REVIEW, began), end)
    assert (review.step, review.until) == ("review_1", cases.NOW + machine.REVIEW_WAIT)


def test_work_beside_a_rerun_without_a_job_ends_with_the_wait_for_it() -> None:
    """The machine itself waits for the hub's second start of a light run its time limit ended, without a job. Red
    before: running work was shown without an end (Review 2 of #3788)."""
    red = cases.facts(leads=True, review1=cases.clean(1), ci="failure", timed_out=(41, 42))
    kept = cases.step(red, State())
    assert (kept.order, kept.wait_reason, kept.limited_since) == (None, machine.RERUN_PENDING, cases.NOW)
    pull, value = Pull(red.head, hub=True), kept.json(cases.NOW)
    works = derive(pull, value, Live(nextstep.REVIEW, REVIEW, cases.NOW), cases.NOW)
    assert (works.kind, works.step, works.id) == ("running", "work", REVIEW)
    assert works.until == cases.NOW + machine.RERUN_WAIT
    late = machine.RERUN_WAIT
    orders = [cases.step(red, kept, late + timedelta(seconds=second)).order for second in (0, 1)]
    assert [order is None for order in orders] == [True, False]
    # the end of the hub's own re-run is unknown
    own = state("checks", NOW, wait_reason="rerun_pending", rerun_since=format_time(NOW))
    assert derive(Pull(HEAD), own, LIVE, NOW).until is None


def test_a_conflict_auto_fix_repairs_ends_when_the_machine_acts_again() -> None:
    """The machine itself, while the hub leads and an order auto-fix gave before stands (`machine._repaired`). Red
    before: the field named the wait for auto-fix without the hub's lead, and for work that of an author (Review 2 of
    #3795)."""
    found = cases.facts(leads=True, mergeable="conflict", fix_open=True)
    busy, pull = replace(found, operating=True), Pull(found.head, hub=True)
    second = timedelta(seconds=1)
    waits = cases.step(found, State())
    assert (waits.step, waits.order, waits.wait_reason) == ("conflict", None, machine.AUTO_FIX)
    shows = derive(pull, waits.json(cases.NOW), None, cases.NOW)
    assert (shows.kind, shows.step, shows.until) == ("waiting", "auto_fix", cases.NOW + machine.FIX_WAIT)
    ends = [cases.step(found, waits, machine.FIX_WAIT + late).order for late in (0 * second, second)]
    assert [order is None for order in ends] == [True, False]
    works = cases.step(busy, waits, machine.FIX_WAIT + second)
    assert (works.order, works.wait_reason) == (None, machine.WORK_RUNNING)
    now = cases.NOW + machine.FIX_WAIT + second
    shows = derive(pull, works.json(now), Live(nextstep.OPERATION, OP, cases.NOW), now)
    assert (shows.kind, shows.step, shows.until) == ("running", "work_running", cases.NOW + machine.CHECKS_WAIT)
    ends = [cases.step(busy, works, machine.CHECKS_WAIT + late).order for late in (0 * second, second)]
    assert [order is None for order in ends] == [True, False]
    early = cases.step(busy, waits, second)  # the same end while the work runs from the start
    assert (early.wait_reason, early.wait_until) == (machine.AUTO_FIX, cases.NOW + machine.CHECKS_WAIT)


def test_a_job_stale_facts_hide_waits_for_the_reader() -> None:
    """Review 1 of #4577: the row showed an order on its way, then an idle one, while no facts could be read."""
    waits = {
        **state("fixing", ago(minutes=30), order=order("fix_checks", ago(minutes=30))),
        "wait_reason": "read_failed",
    }
    until = ago(minutes=5) + machine.CHECKS_WAIT
    waits |= {"hidden_since": format_time(ago(minutes=5)), "wait_until": format_time(until)}
    assert shown(derive(Pull(HEAD), waits, None, NOW)) == ("waiting", "read_failed", "hub", *times(None, until))


def _ends() -> dict[str, tuple[machine.Facts, State, timedelta, str | None, datetime]]:
    """Waits whose end the reason and the step do not tell: the facts, the state before, when a pass sees them, the
    reason it names (none for this wait without the hub's lead), and the end."""
    at, minute, second = cases.NOW, timedelta(minutes=1), timedelta(seconds=1)
    led = cases.facts(leads=True)
    conflict = replace(led, mergeable="conflict", fix_open=True)
    repaired = cases.step(conflict, State())
    late = machine.FIX_WAIT + second
    ended = at + machine.FIX_WAIT - 5 * minute
    red = cases.facts(review1=cases.clean(1), ci="failure")
    fixing = cases.delivered(cases.step(red, State()))
    unread = replace(led, review1=cases.clean(1), review2_unread=True)
    reviewed = replace(led, review1=cases.clean(1, at + 9 * minute), records=True, reviewed_unread=True)
    first = cases.delivered(cases.step(replace(led, records=True), State()))
    second_review = cases.delivered(cases.step(replace(led, review1=cases.clean(1)), State()))
    rerun = cases.facts(**cases.RED, hub_reruns=True, hub_reran=at + 10 * minute)
    pending = cases.facts(review1=cases.clean(1), records=True, ci="pending", wait=("checks_pending", None, ()))
    checks = cases.step(pending, State())
    absent = replace(pending, leads=True, light_absent=True, wait=("light_missing", None, ()))
    unmerged = replace(led, carriable=frozenset({1}), review2_unread=True, mergeable="unknown", fix_open=True)
    unmerged = replace(unmerged, helpers_read=True, helper_quiet_since=at)
    ended_job = replace(
        cases.delivered(cases.step(led, State())),
        carry=(cases.judged(1, at=at + 17 * minute),),
        merge_since=at + 16 * minute,
    )
    asleep = machine.Order(id=OP, kind="rerun", head=cases.HEAD, at=at, runs=((41, 1),), delivered_at=at, leads=True)
    reran = State(step="rerun", repo=cases.REPO, number=7, head=cases.HEAD, since=at, order=asleep, reran=((41, 1),))
    open_ = replace(led, review1=cases.clean(1), records=True, ci=machine.ROWS_OPEN, rows_open=True)
    stale = replace(open_, ci="pending", rows_open=False, checks_stale=True, wait=("read_failed", None, ()))
    return {
        "job stale facts hide": (
            stale,
            cases.step(open_, State()),
            10 * minute,
            "read_failed",
            at + 10 * minute + machine.CHECKS_WAIT,
        ),
        "author after a conflict": (
            replace(led, writing=True, helping=True),
            repaired,
            10 * minute,
            "work_running",
            at + machine.AUTHOR_WAIT,
        ),
        "author's turn": (replace(led, turn_ended=False), State(), 0 * minute, "turn_open", at + machine.OWN_TURN_WAIT),
        "unknown merge state": (
            replace(conflict, mergeable="unknown"),
            State(),
            0 * minute,
            "merge_unknown",
            at + machine.FIX_WAIT,
        ),
        "conflict after an operation": (
            replace(conflict, operated_at=ended),
            repaired,
            late,
            "work_running",
            ended + DELIVERY_BOUND,
        ),
        "fix job after an operation": (
            replace(red, operated_at=ended),
            fixing,
            late,
            "work_running",
            ended + DELIVERY_BOUND,
        ),
        "earlier review": (reviewed, first, 10 * minute, "carry_pending", at + 9 * minute + machine.CARRY_WAIT),
        "unread review": (unread, State(), 0 * minute, "review2_unread", at + machine.FIX_WAIT),
        "unread review in a re-run": (
            replace(unread, ci="success"),
            reran,
            0 * minute,
            "review2_unread",
            at + machine.FIX_WAIT,
        ),
        "re-run of the hub": (rerun, State(), 0 * minute, "rerun_pending", at + 10 * minute + machine.RERUN_WAIT),
        "checks the reader cannot read": (
            replace(led, review1=cases.clean(1), review2=cases.clean(2), ci="pending", wait=("read_failed", None, ())),
            State(),
            0 * minute,
            "read_failed",
            at + machine.CHECKS_WAIT,
        ),
        "checks auto-merge does not wait for": (
            replace(led, review1=cases.clean(1), review2=cases.clean(2), ci="pending", wait=("not_tied", None, ())),
            State(),
            0 * minute,
            "not_tied",
            at + machine.CHECKS_WAIT,
        ),
        "held checks": (
            replace(pending, leads=True, rows_open=True, wait=("checks_held", None, ())),
            State(),
            0 * minute,
            "checks_held",
            at + machine.LIGHT_WAIT,
        ),
        "light checks without a run after the newest start": (
            replace(absent, light_tried=at + 4 * minute),
            cases.step(absent, State()),
            5 * minute,
            "light_missing",
            at + 4 * minute + machine.LIGHT_WAIT,
        ),
        "checks after another step of the same head": (
            replace(pending, leads=True),
            replace(cases.step(replace(pending, leads=True), State()), step="rerun", since=at + 5 * minute),
            10 * minute,
            "checks_pending",
            at + machine.CHECKS_WAIT,
        ),
        "unread review beside its running job": (
            # after the result of Review 1, so it is none of that run
            replace(unread, review1=cases.clean(1, at - minute), helpers_read=True, helper_busy_since=at),
            second_review,
            10 * minute,
            "review2_unread",
            at + machine.REVIEW_WAIT,
        ),
        "unread review beside its ended job": (
            replace(unread, helpers_read=True, helper_quiet_since=at + 9 * minute),
            second_review,
            10 * minute,
            "review2_unread",
            at + 10 * minute + machine.FIX_WAIT,
        ),
        "unread review beside another that runs": (
            replace(
                replace(unread, review1=cases.clean(1, at - minute), ci="success"),
                helpers_read=True,
                helper_busy_since=at,
                reviewing_since=at,  # after the result of Review 1, so it is none of that run
            ),
            State(),
            0 * minute,
            "review2_unread",
            at + machine.REVIEW_WAIT,
        ),
        "earlier review without the hub's lead": (
            replace(reviewed, leads=False),
            cases.delivered(cases.step(cases.facts(records=True), State())),
            10 * minute,
            None,
            at + 9 * minute + machine.CARRY_WAIT,
        ),
        "earlier review while the author writes": (
            replace(led, scopable=True, writing=True),
            State(),
            0 * minute,
            "carry_pending",
            at + machine.AUTHOR_WAIT,
        ),
        "earlier review before the conflict job": (
            replace(
                replace(reviewed, review1=cases.clean(1, at + 10 * minute), mergeable="unknown", merge_last="conflict"),
                helpers_read=True,
                reviewing_since=at + 5 * minute,
                helper_busy_since=at + 5 * minute,
            ),
            replace(first, merge_since=at),
            11 * minute,
            "carry_pending",
            at + 10 * minute + machine.CARRY_WAIT,
        ),
        "earlier review before the end of an unknown merge state": (
            replace(reviewed, review1=cases.clean(1, at), mergeable="unknown", merge_last="conflict"),
            replace(first, merge_since=at),
            5 * minute,
            "carry_pending",
            at + machine.MERGE_WAIT,
        ),
        "unread review beside a carried one": (
            replace(led, carriable=frozenset({1}), review2_unread=True),
            cases.observed(cases.judged(1)),
            1 * minute,
            "review2_unread",
            at + machine.LIGHT_WAIT,
        ),
        "unread review beside a carried one without the hub's lead": (
            cases.facts(carriable=frozenset({1}), review2_unread=True),
            cases.observed(cases.judged(1)),
            1 * minute,
            None,
            at + machine.LIGHT_WAIT,
        ),
        "checks beside a carried review": (
            replace(led, carriable=frozenset({1}), ci="pending", wait=("checks_pending", None, ())),
            cases.observed(cases.judged(1)),
            1 * minute,
            "checks_pending",
            at + machine.LIGHT_WAIT,
        ),
        "unread review beside a carried one and the head's own job": (
            replace(led, carriable=frozenset({1}), review2_unread=True, helpers_read=True, helper_busy_since=at),
            replace(cases.delivered(cases.step(led, State())), carry=(cases.judged(1),)),
            1 * minute,
            "review2_unread",
            at + machine.REVIEW_WAIT,
        ),
        "unread review beside a carried one and an unknown merge state": (
            unmerged,
            ended_job,
            17 * minute,
            "review2_unread",
            at + 16 * minute + machine.FIX_WAIT,
        ),
        "unread review beside a carried one, an unknown merge state and no further start": (
            unmerged,
            replace(ended_job, tries=machine.REVIEW_TRIES),
            17 * minute,
            "review2_unread",
            at + 17 * minute + machine.LIGHT_WAIT,
        ),
        "earlier review beside an unknown merge state without a conflict": (
            replace(reviewed, mergeable="unknown"),
            replace(first, merge_since=at + 8 * minute),
            10 * minute,
            "carry_pending",
            at + 9 * minute + machine.CARRY_WAIT,
        ),
        "earlier review beside a carried one": (
            replace(led, carriable=frozenset({1, 2}), ci="success"),
            cases.observed(cases.judged(1)),
            1 * minute,
            "carry_pending",
            at + machine.CARRY_WAIT,
        ),
        "earlier review beside a given conflict job without the hub's lead": (
            replace(reviewed, leads=False, review1=cases.clean(1), mergeable="unknown", merge_last="conflict"),
            cases.delivered(cases.step(cases.facts(mergeable="conflict"), State())),
            1 * minute,
            None,
            at + machine.FIX_WAIT,
        ),
        "earlier review after an open turn without the hub's lead": (
            replace(reviewed, leads=False, review1=cases.clean(1), ci="success"),
            cases.step(cases.facts(turn_ended=False), checks),
            1 * minute,
            "turn_open",
            at + machine.CARRY_WAIT,
        ),
    }


@pytest.mark.parametrize("name", sorted(_ends()))
def test_the_end_of_a_wait_is_when_the_machine_acts(name: str) -> None:
    """The machine itself: it names the end of its wait (`State.wait_until`), the field shows it with and without work
    on the pull request, the machine still waits at that second and orders the next job one second later (Review 1 of
    #3799: the field worked these ends out on its own and named wrong ones)."""
    found, before, seen, reason, end = _ends()[name]
    kept = cases.step(found, before, seen)
    at, pull = cases.NOW + seen, Pull(found.head, hub=found.leads)
    assert (kept.wait_reason, kept.wait_until) == (reason, end)
    assert State.of(kept.json(at)) == kept
    assert cases.step(found, kept, seen) == kept  # no pass writes it anew
    for live in (None, Live(nextstep.OPERATION, OP, at)):
        if live is None and not found.turn_ended:  # without the turn it waits for nothing
            assert derive(pull, kept.json(at), live, at).until is None
            continue
        assert derive(pull, kept.json(at), live, at).until == end
    given = None if kept.order is None else kept.order.id
    for late, acts in ((timedelta(0), False), (timedelta(seconds=1), True)):
        after = cases.step(found, kept, end - cases.NOW + late)
        assert ((None if after.order is None else after.order.id) != given) is acts


def test_an_unread_review_without_the_hub_s_lead_has_no_end() -> None:
    """The machine itself: without the hub's lead no time ends the wait for the model of a Review 2. Red before: the
    field named the end of the delivered review job, at which nothing happens (Review 1 of #3836)."""
    unread = cases.facts(review1=cases.clean(1), review2_unread=True, helpers_read=True)
    given = cases.delivered(cases.step(cases.facts(), State()))
    minute = timedelta(minutes=1)
    kept = cases.step(unread, given, minute)
    assert (kept.step, kept.wait_until, kept.endless) == ("review_1", None, True)
    now, pull = cases.NOW + minute, Pull(unread.head, hub=False)
    assert State.of(kept.json(now)) == kept
    for live in (None, Live(nextstep.OPERATION, OP, now)):
        assert derive(pull, kept.json(now), live, now).until is None
    assert cases.step(unread, kept, 2 * machine.CHECKS_WAIT).order == kept.order
    read = cases.step(replace(unread, review2_unread=False), kept, 2 * minute)
    assert (read.step, read.endless) == ("review_2", False)


@pytest.mark.parametrize("reason", [machine.CHECKS_PENDING, machine.CHECKS_HELD, machine.RERUN_PENDING])
def test_an_unread_review_has_no_end_whatever_the_wait_before_was(reason: str) -> None:
    """The machine itself: without the hub's lead the wait keeps the reason of the one before. Red before: the field
    named the end of that one (Review 1 of #3836)."""
    first, minute = cases.facts(review1=cases.clean(1), records=True), timedelta(minutes=1)
    if reason != machine.RERUN_PENDING:
        before = cases.step(replace(first, ci="pending", wait=(reason, None, ()), rows_open=True), State())
    else:
        red = replace(first, ci="failure", rerun=((5, 1),))
        before = cases.step(red, cases.delivered(cases.step(red, State())), minute)
    assert before.wait_reason == reason
    kept = cases.step(replace(first, ci="success", review2_unread=True), before, minute)
    assert (kept.step, kept.wait_reason, kept.endless) == (before.step, reason, True)
    now = cases.NOW + minute
    for live in (None, Live(nextstep.OPERATION, OP, now)):
        assert derive(Pull(first.head, hub=False), kept.json(now), live, now).until is None


@pytest.mark.parametrize("conflict", [False, True], ids=["fix_review", "conflict"])
def test_a_delivered_job_is_the_wait_also_while_the_hub_reads_an_earlier_review(conflict: bool) -> None:
    """The machine itself: beside a young Review 1 the facts of an earlier clean head are not read yet, but it waits for
    the job of its step. Red before: the end was that of those facts, ten minutes after the review (Review 1 of
    #3799)."""
    result = machine.NO_DEFECT if conflict else machine.DEFECTS
    found = cases.facts(
        leads=True,
        records=True,
        reviewed_unread=True,
        helpers_read=True,
        review1=machine.Review(result, None, cases.NOW, record_id=str(OP)),
        mergeable="conflict" if conflict else "clean",
    )
    given = cases.delivered(cases.step(found, State()))
    assert given.order is not None
    assert given.order.kind == ("conflict" if conflict else "fix_review")
    minute = timedelta(minutes=1)
    kept = cases.step(found, given, minute)
    assert (kept.wait_reason, kept.wait_until) == (machine.FIX_RUNNING, None)
    now, pull = cases.NOW + minute, Pull(found.head, hub=True)
    works = derive(pull, kept.json(now), Live(nextstep.OPERATION, OP, now), now)
    assert (works.kind, works.step, works.until) == ("running", given.order.kind, cases.NOW + machine.CHECKS_WAIT)
    rests = derive(pull, kept.json(now), None, now)
    assert rests.until == cases.NOW + DELIVERY_BOUND
    ends = [cases.step(found, kept, DELIVERY_BOUND + late).order for late in (0 * minute, minute)]
    assert [order is not None and order.id == given.order.id for order in ends] == [True, False]


def test_a_fix_job_without_the_hub_s_lead_waits_for_a_check_run_from_the_start() -> None:
    """The machine itself asks after `machine.FIX_WAIT`, but after a check run that goes on or just ended. Red before:
    the field named `machine.FIX_WAIT` until that time had passed (Review 1 of #3799)."""
    red = cases.facts(review1=cases.clean(1), ci="failure")
    fixing = cases.delivered(cases.step(red, State()))
    ended, minute = cases.NOW + machine.FIX_WAIT - timedelta(minutes=5), timedelta(minutes=1)
    for found, end in (
        (replace(red, checking=True), cases.NOW + machine.CHECKS_WAIT),
        (replace(red, checked_at=ended), ended + DELIVERY_BOUND),
        (red, cases.NOW + machine.FIX_WAIT),
    ):
        seen = machine.FIX_WAIT - minute
        kept = cases.step(found, fixing, seen)
        now = cases.NOW + seen
        assert derive(Pull(found.head, hub=False), kept.json(now), None, now).until == end
        steps = [cases.step(found, kept, end - cases.NOW + late).step for late in (0 * minute, minute)]
        assert steps == ["fixing", machine.ASKED]
        # the end goes with its wait: the session's turn opens, or the red check turned green and a review is unread
        green = replace(found, ci="success", review2_unread=True)
        for later in (replace(found, turn_ended=False), green):
            after = cases.step(later, kept, seen)
            assert (after.step, after.order, after.wait_until) == ("fixing", kept.order, None)


def test_a_review_ordered_beside_an_unread_one_is_the_wait() -> None:
    """After `machine.FIX_WAIT` an unread Review 2 counts as none. Red before: the delivered job of the new review was
    shown as the unread one, whose time had passed (Review 1 of #3799)."""
    unread = cases.facts(leads=True, review1=cases.clean(1), review2_unread=True)
    late = machine.FIX_WAIT + timedelta(minutes=1)
    ordered = cases.step(unread, cases.step(unread, State()), late)
    assert ordered.order is not None
    given = cases.NOW + late
    kept = replace(ordered, order=replace(ordered.order, delivered_at=given, session_id=MAIN))
    kept = cases.step(unread, kept, late + timedelta(minutes=1))
    assert (kept.step, kept.wait_reason) == ("review_2", machine.REVIEW_RUNNING)
    now = given + DELIVERY_BOUND
    shows = derive(Pull(unread.head, hub=True), kept.json(now), None, now)
    assert (shows.kind, shows.step, shows.until) == ("idle", "review_2", given + machine.REVIEW_IDLE)


def test_the_first_review_job_waits_for_a_subagent_and_never_for_an_operation() -> None:
    """The machine itself holds the first job for a subagent created since the step began (`machine._review_running`).
    Red before: the field named the test run of another pull request, with the bound of the review (Review 2 of
    #3748)."""
    busy = cases.facts(helpers_read=True, helper_busy_since=cases.NOW)
    given = cases.step(busy, State())
    assert (given.order, given.wait_reason) == (None, machine.REVIEW_RUNNING)
    led, kept, later = Pull(busy.head, hub=False), given.json(cases.NOW), cases.NOW + timedelta(minutes=5)
    test_run = (MAIN, later, None, "test.run", OP, later)
    runs = session(SUB, "working", main=False, created_at=cases.NOW, moved=cases.NOW)
    waits = derive(led, kept, None, later, around=elsewhere(given, runs, operations=[test_run]))
    assert (waits.kind, waits.by, waits.id) == ("waiting", nextstep.SESSION, SUB)
    assert (waits.step, waits.until) == ("review_running", cases.NOW + machine.REVIEW_WAIT)
    # one from before the step holds nothing: the machine orders the review
    older = replace(runs, created_at=cases.NOW - timedelta(minutes=1))
    assert elsewhere(given, older, operations=[test_run]).live is None
    before = cases.step(replace(busy, helper_busy_since=older.created_at), given, timedelta(minutes=5))
    assert before.order is not None
    assert before.order.kind == "review_1"


@pytest.mark.parametrize("leads", [True, False])
def test_the_first_job_of_review_2_waits_in_the_step_of_review_1(leads: bool) -> None:
    """The machine itself: Review 1 has no defect and the task started Review 2 on its own, so the kept state is still
    the step of Review 1 with its delivered job. Red before: the field said that Review 1 runs, by the test run beside
    it, since its job and the held one share one reason (Review 1 of #3769)."""
    found = cases.facts(leads=leads, helpers_read=True)
    first = cases.delivered(cases.step(found, State()))
    began, later = cases.NOW + timedelta(minutes=30), cases.NOW + timedelta(minutes=31)
    busy: dict[str, Any] = {"reviewing_since": began} if leads else {"helper_busy_since": began}
    clean = replace(found, review1=cases.clean(1, cases.NOW + timedelta(minutes=20)), **busy)
    held = cases.step(clean, first, timedelta(minutes=31))
    assert held.order is not None
    assert (held.step, held.order.kind, held.wait_reason) == ("review_1", "review_1", machine.REVIEW_RUNNING)
    assert (held.held_run, State.of(held.json(later))) == (2, held)
    assert cases.step(clean, held, timedelta(minutes=32)) == held  # no pass writes it anew
    repo = cases.REPO  # the one the kept job names: the machine ties the review to it
    kept, key = nextstep.Kept(held.json(later), hub=leads), store.key_of(repo, 7)
    runs = session(REVIEW, "working", main=False, reviews=True, created_at=began, moved=began)
    everyone = {item.id: item for item in (session(created_at=cases.NOW), runs)}
    test_run = (MAIN, later, None, "test.run", OP, later)
    written: list[nextstep.Link] = [(MAIN, repo, 7, cases.NOW)]
    task = Task(kept.value, {}).with_work([test_run], everyone, written, [(REVIEW, repo, 7, began)], later)
    works = task.lives()
    around = task.counted(kept, key, works, (False, None))
    led = Pull(found.head, hub=leads)
    shows = derive(led, kept.value, task.tied(kept, key, works), later, given=session(), around=around)
    assert (shows.kind, shows.step, shows.by, shows.id) == ("running", "review_running", "review", REVIEW)
    # where the hub leads, the four hours count from the start of the review, else from the start of the step
    assert shows.until == (began if leads else cases.NOW) + machine.REVIEW_WAIT
    nobody = derive(led, kept.value, None, later, given=session())
    assert (nobody.kind, nobody.step) == ("idle", "review_running")
    # the wait for Review 1 itself, and the job once it is given, name no held run
    waits = cases.step(found, first, timedelta(minutes=5))
    given = cases.step(replace(clean, reviewing_since=None, helper_busy_since=None), held, timedelta(minutes=33))
    assert given.order is not None
    assert (waits.held_run, given.order.kind, "held_run" in given.json(later)) == (None, "review_2", False)


def test_where_the_hub_leads_only_a_review_of_the_pull_request_holds_its_first_job() -> None:
    """`Facts.reviewing_since`. Red before: the test run of the main session on the same pull request was named as the
    review that runs."""
    later, key = NOW + timedelta(minutes=5), store.key_of(REPO, 7)
    kept = nextstep.Kept(state("observe", NOW, wait_reason="review_running"))
    test_run = (MAIN, later, None, "test.run", OP, later)
    review = session(REVIEW, "working", main=False, reviews=True, created_at=NOW, moved=NOW)
    helper = session(SUB, "working", main=False, created_at=later, moved=later)

    def named(*sessions: Session, number: int = 7, operations: Any = (test_run,)) -> Next:
        everyone = {item.id: item for item in (session(), *sessions)}
        written: list[nextstep.Link] = [(ident, REPO, 7, ago(hours=1)) for ident in (MAIN, SUB)]
        task = Task(kept.value, {}).with_work(operations, everyone, written, [(REVIEW, REPO, number, NOW)], later)
        works = task.lives()
        around = task.counted(kept, key, works, (False, None))
        return derive(Pull(HEAD), kept.value, task.tied(kept, key, works), later, around=around)

    holds = named(review, helper)
    assert (holds.kind, holds.step, holds.by, holds.id) == ("running", "review_running", "review", REVIEW)
    assert holds.until == NOW + machine.REVIEW_WAIT
    # without it the test run is work on the pull request, but no review: it has no bound of one
    for others in ((helper,), (helper, replace(review, state="idle"))):
        assert (named(*others).step, named(*others).id, named(*others).until) == ("work", OP, None)
    assert named(review, number=9).id == OP  # a review of another pull request holds nothing here
    # nor is a helper or the main session at work the review that just ended. Red before: each was named as that review
    # with its bound until the machine's next pass (Review 2 of #3769)
    ended = replace(review, state="idle")
    for others, ident in (((helper, ended), SUB), ((session(state="working", moved=NOW), ended), MAIN)):
        works = named(*others, operations=())
        assert (works.kind, works.step, works.id, works.until) == ("running", "work", ident, None)


def test_a_review_whose_reads_were_cut_off_counts_for_every_pull_request() -> None:
    """`store.LINKS_MAX`: a read of links that reached its bound is never taken for complete."""
    review = session(REVIEW, "working", main=False, reviews=True, created_at=ago(minutes=30))
    for others, tied in ((store.LINKS_MAX - 2, store.key_of(REPO, 7)), (store.LINKS_MAX - 1, None)):
        links: list[nextstep.Link] = [(MAIN, REPO, 1000 + n, ago(minutes=5)) for n in range(others)]
        links.append((REVIEW, REPO, 7, ago(minutes=20)))
        task = Task({}, {}).with_work([], {REVIEW: review}, [], links, NOW)
        assert [pull for pull, _live, _reviewer in task.lives()] == [tied]
        around = task.around(store.key_of(REPO, 8), False, task.lives(), (False, None))
        assert (around.live is None) is (tied is not None)


def test_the_state_of_a_pull_request_goes_before_its_hand_back() -> None:
    handed = {**state("handed_back"), "head": None}
    kept = state("review_1")
    assert Task({}, {"link:1:x": handed}).of(REPO, 7) == handed
    assert Task({}, {"link:1:x": handed, store.key_of(REPO, 7): kept}).of(REPO, 7) == kept
    assert Task(kept, {}).of(REPO, 8) is None
