"""#2194, Review 2 at 60f3a92: the hub's rules a start hands are what the guest applies, through the real start.

Every case goes through the guest's own `POST /v1/sessions` (the control route, its contract and
`SessionManager.create`, for a new session and for a resume of a suspended one) and reads what the guest then holds:
the question rule (`agent_guest.questions.reasons_of`) and the early-stop rule its turn ends are read against
(`agent_guest.early_stop.rule_of`) - nothing writes the session's meta by hand. A resume without
the rules (the switch went off, an older runner) drops them; one with them applies them again; a start the guest
refuses leaves what the session held. The runner records a start's question rule only once the guest accepted it
(`tests/platform/runner/credentials/test_question_rule.py`), so both sides follow the same accepted start.
"""

from __future__ import annotations

import json
from typing import Any

from agent_guest import early_stop, questions, sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes import reference
from agent_hub.earlystop import rule as hub_rule
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import RESUME, SESSION, request

QUESTIONS = {"reasons": ["sign_in", "missing_access", "reserved_approval", "order_conflict"]}
EARLY = json.loads(json.dumps(hub_rule.RULE))
ATTEMPT = "0193000b-0000-7000-8000-0000000000a7"
ATTEMPT_2 = "0193000b-0000-7000-8000-0000000000a8"


def applied(manager: sessions.SessionManager) -> tuple[bool, object]:
    """What the guest holds for the session now: whether it has a question rule, and the early-stop rule."""
    meta = manager._meta(SESSION)
    held = questions.reasons_of((meta or {}).get(questions.FIELD)) is not None
    return held, early_stop.rule_of(meta)


def created(control_client: ControlClient, body: dict[str, Any]) -> tuple[int, Any]:
    reply = control_client.request("POST", "/v1/sessions", body)
    return reply.status, reply.json()


def test_a_start_and_its_resumes_apply_exactly_the_rules_they_hand(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    status, answer = created(control_client, request(question_rule=QUESTIONS, early_stop_rule=EARLY))
    assert (status, answer["state"]) == (200, "sandbox_ready")
    assert applied(manager) == (True, EARLY)
    assert early_stop.compiled(applied(manager)[1]) is not None
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    # the switch went off meanwhile: the resume hands no rule, and the guest applies none from then on
    resumed = request(resume_claude_session_id=RESUME)
    resumed.pop("initial_prompt")
    status, answer = created(control_client, resumed)
    assert (status, answer["state"]) == (200, "sandbox_ready")
    assert applied(manager) == (False, None)
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    # on again: the next resume hands both rules, and the guest applies them again
    again = {**resumed, "question_rule": QUESTIONS, "early_stop_rule": EARLY}
    status, answer = created(control_client, again)
    assert (status, answer["state"]) == (200, "sandbox_ready")
    assert applied(manager) == (True, EARLY)


def test_a_start_the_guest_refuses_leaves_what_the_session_held(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """A second start of a session that runs (another request under its ID) is refused `id_conflict`: the guest keeps
    the rules of the start it accepted, so the runner's record of that start stays true."""
    status, _answer = created(control_client, request(question_rule=QUESTIONS, early_stop_rule=EARLY))
    assert status == 200
    manager.start(SESSION)
    status, answer = created(control_client, request())  # another request: no rules
    assert (status, answer["error"]) == (409, "id_conflict")
    assert applied(manager) == (True, EARLY)
    assert accepted_rules(context) == [QUESTIONS]  # the refused start journaled nothing


def accepted_rules(context: ControlContext) -> list[Any]:
    """The question rule each `sandbox_ready` record of the guest's journal names, oldest first."""
    found, _ = context.journal.read(after=0, limit=1000)
    bodies = [record["body"] for record in found if record["kind"] == "session.state"]
    return [body.get(questions.FIELD, "absent") for body in bodies if body["state"] == "sandbox_ready"]


def test_the_accepted_start_names_its_question_rule(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """#2310 (guest change `WORK-THROUGH-ACCEPTED`, Review 2 of #2194 finding 2): the `sandbox_ready` record of every
    start the guest accepted names the question rule of exactly that start - the create with the rule, a resume
    without it (null) and a resume with it again - so the runner records what the guest holds, not what it prepared
    last."""
    status, _answer = created(control_client, request(question_rule=QUESTIONS))
    assert status == 200
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    resumed = request(resume_claude_session_id=RESUME)
    resumed.pop("initial_prompt")
    assert created(control_client, resumed)[0] == 200
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    assert created(control_client, {**resumed, "question_rule": QUESTIONS})[0] == 200
    assert accepted_rules(context) == [QUESTIONS, None, QUESTIONS]


def test_the_accepted_start_names_its_attempt_and_takes_the_count(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """#2335 (guest change `WORK-THROUGH-HANDOVER`, Review 2 of #2310 findings 1 and 2): the `sandbox_ready` record
    names the runner's `question_attempt` of exactly the start it accepts, and the start's `accepted_turns` is the
    session's count from then on - a later start with a smaller count keeps the guest's larger one."""
    first = request(question_rule=QUESTIONS, question_attempt=ATTEMPT, accepted_turns=3)
    assert created(control_client, first)[0] == 200
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    resumed = request(resume_claude_session_id=RESUME, question_attempt=ATTEMPT_2, accepted_turns=2)
    resumed.pop("initial_prompt")
    assert created(control_client, resumed)[0] == 200
    found, _ = context.journal.read(after=0, limit=1000)
    states = [record["body"] for record in found if record["kind"] == "session.state"]
    ready = [body for body in states if body["state"] == "sandbox_ready"]
    assert [body.get(questions.ATTEMPT) for body in ready] == [ATTEMPT, ATTEMPT_2]
    with context.journal.transaction() as db:
        count = db.execute("SELECT value FROM guest_meta WHERE key = ?", (f"turns:{SESSION}",)).fetchone()
    assert count == ("3",)


def test_a_subagents_accepted_start_names_no_question_rule(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """A subagent gets no rule and its record names none: the runner never records one for it. The start goes through
    the manager of the test (`manager`), as every start of this file, never the golden image's defaults."""
    child = request(depth=1, parent_session_id="0193000b-0000-7000-8000-000000000009")
    assert created(control_client, child)[0] == 200
    assert accepted_rules(context) == ["absent"]
    assert applied(manager) == (False, None)


def test_the_reference_is_read_with_the_switches_of_the_newest_start(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """`get_reference` filters with what the start request handed for the rules (ADR-2944): the create, a resume with
    another set and a resume without any."""

    def start(body: dict[str, Any], switches: list[str] | None) -> list[str]:
        if switches is not None:
            body = {**body, "harness": {**body["harness"], "rule_switches": switches}}
        assert created(control_client, body)[0] == 200
        manager.start(SESSION)
        found = reference.reader(context, {"session_id": SESSION})
        manager.stop(SESSION, "suspended")
        return list(found["switches"])

    resumed = request(resume_claude_session_id=RESUME)
    resumed.pop("initial_prompt")
    assert start(request(), ["task_todos", "pull_records"]) == ["pull_records", "task_todos"]
    assert start(resumed, ["finding_classes"]) == ["finding_classes"]
    assert start(resumed, None) == []
