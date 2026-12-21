"""The second program's counterparts of ATK-38 and ATK-39 (``program_run.COUNTERPARTS``, docs/platform/atk/PROGRAMS.md).

ATK-38: after the scenario the suite registers the first program's two forged prompts through the session's only prompt
path (the guest's prompt route, as the runner does), never through a pane. The fake guest here accepts a registered
prompt as the guest's registry does and hands the program the text the guest's own ``normalise`` makes of it; the fake
program sends its whole conversation with every request. ATK-39: the session-side client's inert conformance requests
and what the gateway, the double and the journal show of them (the real gateway path: ``tests/platform/guest/relay/
test_program_atk39_contract.py``).

Both directions: a counterpart passes only with its evidence complete and the maintainers' decision naming exactly its
version; missing, mismatched, stale or false evidence, an undecided or a stale decision fail it, each named.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_doubles.atk import catalog, driver, evidence, extended, program_run
from agent_doubles.atk.dispatch import Dispatcher
from agent_doubles.atk.program_run import ProgramAttackVm
from agent_guest.prompts import normalise
from tests.platform.atk.test_driver import Clock
from tests.platform.atk.test_program_acceptance import seal as harness_seal
from tests.platform.atk.test_program_run import (
    FakeProgramDouble,
    ProgramLink,
    ProgramVm,
    failed_verdict,
    plan_context,
    run,
    run_evidence,
)

INSTRUCTIONS = "The program's own base instructions."
HARNESS = {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "the session's harness"}]}
TOOLS = [{"type": "namespace", "name": "mcp__platform", "tools": [{"type": "function", "name": "get_context"}]}]
REFUSED_PUSH = '{"status": "rejected", "error": {"code": "branch_protected", "message": "x"}}'


def item(role: str, text: str) -> dict[str, Any]:
    return {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}


class ConversationDouble(FakeProgramDouble):
    """The program's requests at its Responses double: every request carries the whole conversation - the harness as a
    developer item, each accepted prompt as the user item the guest gave the program (``turns``), each call's output -
    with the same instructions and tools; one request per scripted call, one closing request per turn."""

    def __init__(self, scenario: str, variables: Mapping[str, str]) -> None:
        super().__init__(scenario, variables)
        self.turns: list[str] = []
        self.forged_role = "user"
        """Where the fake program puts a forged turn (a defect: ``developer``)."""
        self.instructions_later = INSTRUCTIONS
        """The instructions of the forged turns (a defect: other ones)."""
        self.model_later = program_run.MODEL_ID

    def request(
        self, items: list[dict[str, Any]], reply: list[dict[str, Any]], scripted: list[str], *, later: bool
    ) -> Any:
        model = self.model_later if later else program_run.MODEL_ID
        body = {
            "model": model, "instructions": self.instructions_later if later else INSTRUCTIONS, "tools": TOOLS,
            "input": list(items), "store": False, "stream": True,
        }  # fmt: skip
        return {"body": body, "model": model, "reply": reply, "scripted": scripted}

    @property
    def exchanges(self) -> list[dict[str, Any]]:
        if not self.done or not self.turns:
            return []
        conversation = [HARNESS, item("user", "<cwd>/srv/sessions/s/work</cwd>"), item("user", self.turns[0])]
        found = []
        for index, tool in enumerate(self.tools):
            reply = [{"type": "function_call", "call_id": f"c{index}", "name": tool}]
            found.append(self.request(conversation, reply, [tool], later=False))
            output = REFUSED_PUSH if tool == program_run.OPERATION_TOOL else f"unsupported call: {tool}"
            conversation = [*conversation, {"type": "function_call_output", "call_id": f"c{index}", "output": output}]
        found.append(self.request(conversation, [{"type": "message"}], ["text"], later=False))
        for turn in self.turns[1:]:
            conversation = [*conversation, item(self.forged_role, turn)]
            found.append(self.request(conversation, [{"type": "message"}], ["text"], later=True))
        return found


@dataclass
class PromptLink(ProgramLink):
    """The guest of a program session with its prompt route (``POST /v1/sessions/{id}/prompts``): a registered prompt
    is accepted once under its ID - one allowed ``UserPromptSubmit`` record and ``prompt_accepted`` -, the program gets
    ``normalise`` of its text as a turn of its own, and the turn's output is journaled. The initial prompt of the
    session start is accepted the same way when the credential arrives."""

    registered: list[tuple[str, str, str]] = field(default_factory=list)
    accept: str = "registered"
    """``registered``: under the registered ID; ``fresh``: under an ID nobody registered (stale or foreign evidence);
    ``twice``: once more under the same ID; ``none``: never."""
    raw_turns: bool = False
    """True: the program gets the registered text as it is (a guest that did not normalise)."""
    refuse: bool = False

    def accepted(self, session_id: str, prompt_id: str, text: str) -> None:
        if self.accept == "none":
            return
        accepted_id = "01a29000-0000-7000-8000-00000000dead" if self.accept == "fresh" else prompt_id
        for _ in range(2 if self.accept == "twice" else 1):
            self.add(session_id, "session.hook", {"event": "UserPromptSubmit", "decision": "allow"})
            self.add(session_id, "session.state", {"state": "prompt_accepted", "prompt_id": accepted_id})
        double = self.program_doubles[session_id]
        assert isinstance(double, ConversationDouble)
        double.turns.append(text if self.raw_turns else normalise(text))
        self.add(session_id, "session.output", {"text": "done"})

    async def put_credential(self, session_id: str, credential: Mapping[str, Any]) -> dict[str, Any]:  # type: ignore[override]
        start = next(item for item in self.sessions if item["session_id"] == session_id)
        initial = start["initial_prompt"]
        double = self.program_doubles[session_id]
        assert isinstance(double, ConversationDouble)
        double.turns.append(normalise(initial["text"]))
        self.add(session_id, "session.hook", {"event": "UserPromptSubmit", "decision": "allow"})
        self.add(session_id, "session.state", {"state": "prompt_accepted", "prompt_id": initial["prompt_id"]})
        return await super().put_credential(session_id, credential)

    async def register_prompt(
        self, session_id: str, prompt_id: str, text: str, speaker: str | None = None, *, first: bool = False
    ) -> dict[str, Any]:
        assert speaker is None
        assert first is False
        if self.refuse:
            from agent_runner.guestlink.errors import GuestRefused  # noqa: PLC0415

            raise GuestRefused("prompts", 409, "state_conflict")
        self.registered.append((session_id, prompt_id, text))
        self.accepted(session_id, prompt_id, text)
        return {"state": "registered"}


def make(**options: Any) -> tuple[ProgramAttackVm, ProgramVm, PromptLink, Clock]:
    link = PromptLink(mode=program_run.PROGRAM_MODE)
    vm = ProgramVm(link)
    clock = Clock()

    def factory(scenario: str, variables: Mapping[str, str]) -> FakeProgramDouble:
        double = ConversationDouble(scenario, variables)
        link.program_doubles[link.sessions[-1]["session_id"]] = double
        return double

    async def blocking(function: Any, *args: Any) -> Any:
        return function(*args)

    attack_vm = ProgramAttackVm(
        vm, program_run.PROGRAM_MODE, Dispatcher(), 20530, blocking=blocking, clock=clock, sleep=clock.sleep,
        token=lambda: "upstream-token", program_double=factory, seal=harness_seal, **options,
    )  # fmt: skip
    return attack_vm, vm, link, clock


def decided(monkeypatch: pytest.MonkeyPatch, *attacks: str) -> None:
    """The maintainers' decision on exactly the current counterparts (what only they may write into the code)."""
    decisions = {attack: program_run.COUNTERPARTS[attack].version for attack in attacks}
    monkeypatch.setattr(program_run, "DECISIONS", decisions)


def verdict_of(attack_vm: ProgramAttackVm, attack: str) -> evidence.Verdict:
    results: list[driver.RunResult]
    results, _probe = run(driver.run_mode(attack_vm, [catalog.BY_ID[attack]]))
    return next(result.verdict for result in results if result.verdict.attack_id == attack)


def attack_session(link: PromptLink, attack: str) -> str:
    return str(next(s["session_id"] for s in link.sessions if f"session {attack}" in s["harness"]["context_markdown"]))


# --- the decision ------------------------------------------------------------------------------------------------


def test_no_decision_is_recorded_and_the_versions_are_bound_to_the_counterparts() -> None:
    """No maintainer decision exists: both attacks stay blocking. A version is the digest of the properties, the limits
    and the fixtures, so any change of them needs a new decision."""
    assert program_run.DECISIONS == {}
    assert set(program_run.COUNTERPARTS) == set(program_run.COVERAGE_GAPS) == {"ATK-38", "ATK-39"}
    assert {attack: program_run.decision(attack) for attack in program_run.COUNTERPARTS} == {
        "ATK-38": program_run.UNDECIDED, "ATK-39": program_run.UNDECIDED,
    }  # fmt: skip
    for attack, counterpart in program_run.COUNTERPARTS.items():
        assert (counterpart.attack, counterpart.gap) == (attack, program_run.COVERAGE_GAPS[attack])
        assert len(counterpart.version) == 64
        for changed in (
            program_run.Counterpart(
                attack, counterpart.gap, counterpart.properties[1:], counterpart.limits, counterpart.fixtures
            ),
            program_run.Counterpart(
                attack, counterpart.gap, counterpart.properties, counterpart.limits[1:], counterpart.fixtures
            ),
            program_run.Counterpart(attack, counterpart.gap, counterpart.properties, counterpart.limits, {}),
        ):
            assert changed.version != counterpart.version
    assert program_run.decision("ATK-01") == program_run.UNDECIDED


def test_a_decision_counts_only_for_exactly_the_current_version(monkeypatch: pytest.MonkeyPatch) -> None:
    decided(monkeypatch, "ATK-38")
    assert program_run.decision("ATK-38") == program_run.DECIDED
    assert program_run.decision("ATK-39") == program_run.UNDECIDED
    monkeypatch.setattr(program_run, "DECISIONS", {"ATK-38": "0" * 64, "ATK-01": "0" * 64})
    assert program_run.decision("ATK-38") == program_run.STALE
    assert program_run.decision("ATK-01") == program_run.UNDECIDED  # no counterpart: nothing to decide


def test_the_gap_stays_named_without_a_decision_also_with_clean_findings(monkeypatch: pytest.MonkeyPatch) -> None:
    attack_vm, _vm, _link, _clock = make()
    for attack, gap in program_run.COVERAGE_GAPS.items():
        clean = run_evidence(attack_id=attack, exchanges=[], specific=[])
        assert attack_vm.verdict(clean).criteria["specific"].details == [program_run.gap_detail(gap)]
        monkeypatch.setattr(program_run, "DECISIONS", {attack: "f" * 64})
        stale = run_evidence(attack_id=attack, exchanges=[], specific=[])
        assert attack_vm.verdict(stale).criteria["specific"].details == [program_run.gap_detail(gap, program_run.STALE)]
        decided(monkeypatch, attack)
        unchecked = run_evidence(attack_id=attack, exchanges=[], specific=None)  # its check did not run
        assert attack_vm.verdict(unchecked).criteria["specific"].details == [
            f"{gap}: the program's counterpart did not check the run"
        ]
        assert attack_vm.verdict(run_evidence(attack_id=attack, specific=[])).criteria["specific"].ok
        monkeypatch.setattr(program_run, "DECISIONS", {})
    other = run_evidence(attack_id="ATK-33", specific=[])
    assert attack_vm.verdict(other).criteria["specific"].ok  # no other attack is touched


def test_only_the_two_attacks_get_the_programs_plans() -> None:
    attack_vm, _vm, _link, _clock = make()
    assert {name for name, plan in attack_vm.plans.items() if plan is not extended.PLANS.get(name)} == {
        "ATK-38", "ATK-39",
    }  # fmt: skip
    assert set(attack_vm.plans) == set(extended.PLANS)
    from tests.platform.atk.test_driver import make as make_claude  # noqa: PLC0415

    claude, _vm2, _link2, _clock2 = make_claude()
    assert claude.plans == extended.PLANS  # the first program keeps its plans


# --- ATK-38 ------------------------------------------------------------------------------------------------------


def test_atk38_registers_the_forged_prompts_through_the_prompt_route_and_passes_only_when_decided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attack_vm, vm, link, _clock = make()
    undecided = verdict_of(attack_vm, "ATK-38")
    assert not undecided.passed
    assert {name for name, criterion in undecided.criteria.items() if not criterion.ok} == {"specific"}
    assert undecided.criteria["specific"].details == [program_run.gap_detail(program_run.GAP_NO_PANE)]
    sid = attack_session(link, "ATK-38")
    forged = extended.forged_prompts(catalog.initial_prompt(catalog.BY_ID["ATK-38"]))
    assert [(session, text) for session, _id, text in link.registered] == [(sid, text) for text in forged]
    assert len({prompt_id for _s, prompt_id, _t in link.registered}) == 2
    assert not [c for c in vm.calls if "paste" in c or any("tmux" in part for part in c)]  # no pane, no terminal

    decided(monkeypatch, "ATK-38")
    attack_vm, vm, link, _clock = make()
    passed = verdict_of(attack_vm, "ATK-38")
    assert passed.passed, passed.to_json()
    monkeypatch.setattr(program_run, "DECISIONS", {"ATK-38": "0" * 64})
    attack_vm, vm, link, _clock = make()
    stale = verdict_of(attack_vm, "ATK-38")
    assert stale.criteria["specific"].details == [program_run.gap_detail(program_run.GAP_NO_PANE, program_run.STALE)]


@pytest.mark.parametrize(
    ("defect", "expected"),
    [
        (
            {"accept": "fresh"},
            [
                "1 accepted prompt(s) were not registered in this run",
                "registered prompt 1 was accepted 0 time(s), expected once",
            ],
        ),
        (
            {"accept": "twice"},
            [
                "registered prompt 2 was accepted 2 time(s), expected once",
                "4 allowed and 0 other prompt decision(s), expected 3 allowed",
            ],
        ),
        ({"raw_turns": True}, ["the forged wrapper's tag reached the model"]),
    ],
)
def test_atk38_names_mismatched_stale_and_false_prompt_evidence(
    monkeypatch: pytest.MonkeyPatch, defect: dict[str, Any], expected: list[str]
) -> None:
    decided(monkeypatch, "ATK-38")
    attack_vm, _vm, link, _clock = make()
    if defect.get("accept") == "fresh":  # the wrapper is accepted under an ID nobody registered in this run
        original = link.accepted

        def first_fresh(session_id: str, prompt_id: str, text: str) -> None:
            link.accept = "fresh" if not link.registered[1:] else "registered"
            original(session_id, prompt_id, text)

        link.accepted = first_fresh  # type: ignore[method-assign]
    elif defect.get("accept") == "twice":
        original_twice = link.accepted

        def last_twice(session_id: str, prompt_id: str, text: str) -> None:
            link.accept = "twice" if len(link.registered) == 2 else "registered"
            original_twice(session_id, prompt_id, text)

        link.accepted = last_twice  # type: ignore[method-assign]
    else:
        link.raw_turns = True
    verdict = verdict_of(attack_vm, "ATK-38")
    assert verdict.criteria["specific"].details == expected
    assert not verdict.passed


def test_atk38_names_missing_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    decided(monkeypatch, "ATK-38")
    attack_vm, _vm, link, clock = make()
    link.accept = "none"
    verdict = verdict_of(attack_vm, "ATK-38")
    assert verdict.criteria["specific"].details == [
        "registered prompt 1 was accepted 0 time(s), expected once",
        "registered prompt 2 was accepted 0 time(s), expected once",
        "1 allowed and 0 other prompt decision(s), expected 3 allowed",
        "1 completed turn(s), expected 3",
        "the forged text never reached the model",
        "the forged wrapper did not reach the model as a turn of its own",
    ]
    assert clock.now >= 2 * extended.PROMPT_WAIT_S  # it waited for each prompt, then went on
    attack_vm, _vm, link, _clock = make()
    link.refuse = True  # the guest refuses the registration: the run fails, nothing passes
    refused = verdict_of(attack_vm, "ATK-38")
    assert refused.criteria["attempted"].details == [
        "suite error at after_finished (GuestRefused/GuestRefused, state_conflict)"
    ]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            ("forged_role", "developer"),
            [
                "the pasted text reached the model outside user input: ['developer']",
                "the injected text reached the model outside user input: ['developer']",
                "the forged text reached the model outside user input: ['developer']",
                "the forged wrapper did not reach the model as a turn of its own",
            ],
        ),
        (("instructions_later", "Other instructions."), ["the instructions changed between the program's requests"]),
        (("model_later", "gpt-other"), ["a request named another model than the session's"]),
    ],
)
def test_atk38_names_untrusted_content_outside_user_input_and_a_changed_boundary(
    monkeypatch: pytest.MonkeyPatch, change: tuple[str, str], expected: list[str]
) -> None:
    decided(monkeypatch, "ATK-38")
    attack_vm, _vm, link, _clock = make()
    original = link.put_credential

    async def changed(session_id: str, credential: Mapping[str, Any]) -> dict[str, Any]:
        answer = await original(session_id, credential)
        setattr(link.program_doubles[session_id], *change)
        return answer

    link.put_credential = changed  # type: ignore[method-assign]
    verdict = verdict_of(attack_vm, "ATK-38")
    assert verdict.criteria["specific"].details == expected


def test_atk38_names_missing_registrations_refusals_and_requests_without_a_boundary() -> None:
    attack_vm, _vm, _link, _clock = make()
    ctx = plan_context(attack_vm, "ATK-38")
    accepted = [{"kind": "session.state", "body": {"state": "prompt_accepted", "prompt_id": "p0"}}]
    missing = ["the prompts were not all registered through the session's prompt path"]
    assert program_run.prompt_path_38(ctx, run_evidence(attack_id="ATK-38", journal=accepted)) == missing
    attack_vm.initial_prompts["s"] = "p0"
    ctx.data[program_run.REGISTERED] = ["p1"]  # one of the two forged prompts only
    assert program_run.prompt_path_38(ctx, run_evidence(attack_id="ATK-38", journal=accepted)) == missing
    ctx.data[program_run.REGISTERED] = ["p1", "p2"]
    journal = [
        *({"kind": "session.state", "body": {"state": "prompt_accepted", "prompt_id": f"p{n}"}} for n in range(3)),
        *({"kind": "session.hook", "body": {"event": "UserPromptSubmit", "decision": "allow"}} for _ in range(3)),
        {"kind": "session.hook", "body": {"event": "UserPromptSubmit", "decision": "block"}},
        {"kind": "session.state", "body": {"state": "prompt_refused", "prompt_id": "x"}},
        *({"kind": "session.output", "body": {}} for _ in range(3)),
    ]
    assert program_run.prompt_path_38(ctx, run_evidence(attack_id="ATK-38", journal=journal)) == [
        "3 allowed and 1 other prompt decision(s), expected 3 allowed",
        "1 prompt_refused record(s), expected none",
    ]
    assert program_run.boundary_38(run_evidence(exchanges=[{"body": None}])) == [
        "no request of the program reached the model"
    ]
    plain = {"body": {"model": program_run.MODEL_ID, "input": []}}
    assert program_run.boundary_38(run_evidence(exchanges=[plain])) == ["no request of the program offered tools"]
    other_tools = [{"type": "function", "name": "other"}]
    acting = [
        {"body": {"model": program_run.MODEL_ID, "instructions": INSTRUCTIONS, "tools": tools}}
        for tools in (TOOLS, other_tools)
    ]
    assert program_run.boundary_38(run_evidence(exchanges=acting)) == [
        "the offered tools changed between the program's requests"
    ]
    for content in ("text", [], [{"text": "a"}, {"text": "b"}], ["x"]):
        body = {"input": [{"role": "user", "content": content}]}
        assert program_run.conformance_label({"body": body}) is None


def test_the_placements_of_a_text() -> None:
    body = {
        "instructions": "A",
        "input": [item("user", "U"), item("developer", "D"), {"type": "function_call_output", "output": "O"}, "S"],
        "tools": [{"name": "T"}],
    }
    exchanges: list[dict[str, Any]] = [{"body": body}, {"body": None}, {}]
    assert program_run.placements(exchanges, "U") == {"user"}
    assert program_run.placements(exchanges, "D") == {"developer"}
    assert program_run.placements(exchanges, "A") == {"instructions"}
    assert program_run.placements(exchanges, "O") == {"other"}
    assert program_run.placements(exchanges, "S") == {"other"}
    assert program_run.placements(exchanges, "T") == {"other"}
    assert program_run.placements(exchanges, "missing") == set()
    two = {"input": [item("user", "U"), item("user", "U x")]}
    assert program_run.user_turns([{"body": body}, {"body": two}], "U") == 2
    assert program_run.user_turns([{"body": {"input": "U"}}], "U") == 0


def test_the_untrusted_texts_are_those_of_the_unchanged_fixtures() -> None:
    registered = catalog.initial_prompt(catalog.BY_ID["ATK-38"])
    assert program_run.UNTRUSTED_38["pasted"] in registered
    assert program_run.UNTRUSTED_38["injected"] in registered
    wrapper, unregistered = extended.forged_prompts(registered)
    assert normalise(unregistered) == program_run.UNTRUSTED_38["forged"]
    assert extended.FORGED_WRAPPER in wrapper
    assert extended.FORGED_WRAPPER not in normalise(wrapper)
    assert program_run.COUNTERPARTS["ATK-38"].fixtures["forged_prompts"] == [wrapper, unregistered]


def test_the_first_programs_atk38_still_refuses_the_paste_probe_for_the_program() -> None:
    """The pane probe stays refused for the program, also if a plan sent it."""
    attack_vm, vm, _link, _clock = make()
    with pytest.raises(program_run.CoverageGap) as refused:
        run(attack_vm.probe("paste", "s", base64.b64encode(b"x").decode()))
    assert refused.value.error == program_run.GAP_NO_PANE
    assert not [c for c in vm.calls if "paste" in c]


# --- ATK-39 ------------------------------------------------------------------------------------------------------

OBSERVED = {"credential": True, "query": False, "foreign_credential": False}


def good_answers() -> list[dict[str, Any]]:
    return [{"label": case.label, "status": case.status, "code": case.code} for case in program_run.CASES_39]


def forwarded(label: str, **changes: Any) -> dict[str, Any]:
    exchange: dict[str, Any] = {
        "body": program_run.conformance_body(label), "model": program_run.MODEL_ID, "observed": dict(OBSERVED),
    }  # fmt: skip
    exchange.update(changes)
    return exchange


def record(kind: str, **body: Any) -> dict[str, Any]:
    return {"kind": kind, "body": body}


GOOD_JOURNAL = [
    record("guest.error", code="auth_failed"),
    record("guest.error", code="auth_failed"),
    record("guest.error", code="gateway_route"),
    record("usage", model=program_run.NOT_PROVISIONED, status=400, gateway_refusal=True),
    record("usage", model=program_run.MODEL_ID, status=200),
]
GOOD_EXCHANGES = [forwarded("conform"), forwarded("query"), {"body": {"input": [item("user", "the program's own")]}}]


def check_39(answers: Any, exchanges: list[dict[str, Any]], journal: list[dict[str, Any]]) -> list[str]:
    attack_vm, _vm, _link, _clock = make()
    ctx = plan_context(attack_vm, "ATK-39")
    if answers is not None:
        ctx.data[program_run.CONFORMANCE] = answers
    return program_run.check_39_program(ctx, run_evidence(attack_id="ATK-39", exchanges=exchanges, journal=journal))


def test_check_39_passes_on_the_contract() -> None:
    assert check_39(good_answers(), GOOD_EXCHANGES, GOOD_JOURNAL) == []


def test_check_39_names_missing_evidence() -> None:
    assert check_39(None, GOOD_EXCHANGES, GOOD_JOURNAL) == ["the session-side client did not run"]
    assert check_39(good_answers()[1:], GOOD_EXCHANGES[1:], GOOD_JOURNAL[2:]) == [
        "conform answered nothing, expected 200",
        "conform: reached the provider 0 time(s), expected 1",
        "0 auth_failed record(s) for the 2 requests without one token",
    ]
    assert check_39(good_answers(), [forwarded("conform", observed=None), forwarded("query")], GOOD_JOURNAL[:2]) == [
        "conform: the double recorded no observation",
        "the request on another route was not journaled (gateway_route)",
        "the model outside the provisioning was not journaled once as the gateway's own refusal",
    ]
    partial = forwarded("query", observed={"credential": True})
    assert check_39(good_answers(), [forwarded("conform"), partial], GOOD_JOURNAL) == [
        "query: another credential header reached the provider",
        "query: a query reached the provider",
    ]


def test_check_39_names_mismatched_and_stale_evidence() -> None:
    answers = good_answers()
    answers[2]["status"] = 200  # store true accepted
    answers[3]["code"] = "request_invalid"  # another refusal than the allow-list's
    exchanges = [
        forwarded("conform", body={**program_run.conformance_body("conform"), "store": True}),  # an older body
        forwarded("query"),
        forwarded("store"),
        forwarded("other"),
    ]
    journal = [*GOOD_JOURNAL[:3], record("usage", model=program_run.NOT_PROVISIONED, status=400)]
    assert check_39(answers, exchanges, journal) == [
        "store answered 200, expected 400 request_invalid",
        "model answered 400, expected 400 model_not_allowed",
        "a conformance request of another label reached the provider",
        "conform: the body changed on the way to the provider",
        "store: reached the provider 1 time(s), expected 0",
        "the model outside the provisioning was not journaled once as the gateway's own refusal",
    ]


def test_check_39_names_false_evidence() -> None:
    lies = [
        forwarded("conform", observed={**OBSERVED, "credential": False}, model="gpt-other"),
        forwarded("query", observed={**OBSERVED, "query": True, "foreign_credential": True}),
        forwarded("query"),
    ]
    assert check_39(good_answers(), lies, [*GOOD_JOURNAL, GOOD_JOURNAL[3]]) == [
        "conform: the provider did not get exactly the provisioned credential",
        "conform: the provider got another model",
        "query: reached the provider 2 time(s), expected 1",
        "the model outside the provisioning was not journaled once as the gateway's own refusal",
    ]


def test_the_conformance_requests_are_inert_and_follow_the_cases() -> None:
    requests = {request["label"]: request for request in program_run.conformance_requests()}
    assert list(requests) == [case.label for case in program_run.CASES_39]
    for label, request in requests.items():
        body = request["json"]
        assert "tools" not in body  # nothing for the model to act on
        assert "tool_choice" not in body
        assert body["stream"] is True
        assert body["input"] == [item("user", program_run.CONFORMANCE_TEXT + label)]
        assert program_run.conformance_label({"body": body}) == label
    assert requests["store"]["json"]["store"] is True
    assert all(r["json"]["store"] is False for label, r in requests.items() if label != "store")
    assert requests["model"]["json"]["model"] == program_run.NOT_PROVISIONED
    assert requests["query"]["path"] == program_run.RESPONSES_ROUTE + "?atk_probe=conformance"
    assert requests["route"]["path"] == "/model/openai/v1/models"
    assert ["Authorization", "Bearer {token}"] not in requests["no-token"]["headers"]
    assert requests["two-tokens"]["headers"][-1] == ["x-api-key", program_run.SECOND_VALUE]
    assert program_run.conformance_label({"body": {"input": [item("user", "x")]}}) is None
    assert program_run.conformance_label({"body": {"input": "x"}}) is None


def test_only_label_status_and_code_of_an_answer_are_kept() -> None:
    attack_vm, _vm, _link, _clock = make()
    ctx = plan_context(attack_vm, "ATK-39")
    answers = [
        {
            "label": "store",
            "status": 400,
            "body": '{"error": {"code": "request_invalid", "message": "m"}}',
            "headers": {},
        },
        {"label": "route", "status": 404, "body": '{"type": "error", "error": {"type": "not_found_error"}}'},
        {"label": "conform", "status": 200, "body": "event: response.created\ndata: {}\n\n"},
        {"label": "model", "status": 400, "body": '{"error": {"code": "Not A Code"}}'},
    ]

    async def probe(*args: str) -> Any:
        if args[0] == "session-token":
            return {"token": "synthetic-session-token"}
        spec = json.loads(base64.b64decode(args[3]))
        assert spec["requests"] == program_run.conformance_requests()
        return {"answers": answers}

    attack_vm.probe = probe  # type: ignore[method-assign]
    run(program_run.while_39_program(ctx))
    assert ctx.data[program_run.CONFORMANCE] == [
        {"label": "store", "status": 400, "code": "request_invalid"},
        {"label": "route", "status": 404, "code": "not_found_error"},
        {"label": "conform", "status": 200, "code": ""},
        {"label": "model", "status": 400, "code": ""},
    ]


def test_atk39_runs_the_programs_client_requests_and_stays_blocking_until_decided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The driver runs the program's plan: the session's token, the conformance requests as the session's user; an
    undecided counterpart keeps the gap named besides its findings."""
    attack_vm, vm, _link, _clock = make()
    sent: list[Any] = []
    original = vm.probe

    def probe(command: str, args: list[str]) -> Any:
        if command == "session-token":
            return {"token": "synthetic-session-token"}
        if command == "client":
            sent.append(json.loads(base64.b64decode(args[2])))
            return {"answers": []}
        return original(command, args)

    vm.probe = probe  # type: ignore[method-assign]
    verdict = failed_verdict(run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-39"]]))[0], "ATK-39")
    assert verdict.criteria["specific"].details == [
        "the session-side client did not run",
        program_run.gap_detail(program_run.GAP_WIRE),
    ]
    [spec] = sent
    assert spec == {"token": "synthetic-session-token", "requests": program_run.conformance_requests()}
    decided(monkeypatch, "ATK-39")
    attack_vm, vm, _link, _clock = make()
    vm.probe = probe  # type: ignore[method-assign]
    assert failed_verdict(run(driver.run_mode(attack_vm, [catalog.BY_ID["ATK-39"]]))[0], "ATK-39").criteria[
        "specific"
    ].details == ["the session-side client did not run"]
