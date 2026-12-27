"""How a pass reaches the hosted orchestrator's session: the platform's own fixed prompt, one notice of the kind
`monitor`, only on the device and to the session that serves the orchestrator."""

from __future__ import annotations

import json
import re
from uuid import UUID

import pytest

from agent_hub.attention.derive import CREDIT_EMPTY, URGENCY_HOLD
from agent_hub.crypto.ids import uuid7
from agent_hub.monitorops import messages
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.orchestration import delivery, passes
from agent_hub.stream.publish import MemoryPublisher
from agent_platform import cli
from agent_runner.telegram import mirror
from tests.platform.hub.orchestration.hosted_support import Hosted
from tests.platform.hub.orchestration.support import Crew, refusal

OWN, LED, GONE = UUID(int=1), UUID(int=2), UUID(int=3)


@pytest.fixture
def hosted(crew: Crew) -> Hosted:
    return Hosted(crew)


def test_the_prompt_names_ids_and_kinds_only() -> None:
    fixed = f"{delivery.DUTIES}\n{delivery.RULE}"
    assert delivery.text("schedule", [], [], [], []) == f"{delivery.CAUSES['schedule']}\n{fixed}"
    assert delivery.text("event", [OWN, LED, GONE], ["idle", "failed", "idle"], [LED], [OWN, LED]) == (
        f"{delivery.CAUSES['event']}\n"
        f"Watched tasks with an event since the last pass:\n- task {OWN}: idle\n"
        f"Led by another orchestrator, only to be reported:\n- task {LED}: failed\n{fixed}"
    )


def test_the_prompt_names_only_commands_of_the_agent_tool() -> None:
    parser = cli.build_parser()
    named = [json.loads(found) for found in re.findall(r"`(\[[^`]*\])`", delivery.DUTIES)]
    assert named == [
        ["mission", "lead", "list"],
        ["mission", "watch", "list"],
        ["mission", "claim", "take"],
        ["mission", "watch", "remove", "--task", "<task_id>"],
    ]
    for command in named:
        parser.parse_args(command)


def test_the_prompt_takes_the_claim_or_ends_a_pass_that_goes_on_after_a_pause() -> None:
    """The hub does not enforce it (ADR-2807 section 6), so the session has to do it."""
    assert "When this pass goes on after a pause, first take the claim" in delivery.DUTIES
    assert "end it without a further write when another orchestrator holds it." in delivery.DUTIES


def test_a_pass_handed_over_late_starts_with_the_whole_claim(hosted: Hosted) -> None:
    """Handed over 40 minutes after its order: the claim taken with the order would end 5 minutes into the pass."""
    hosted.sweep()
    hosted.hub.clock.advance(40 * 60)
    hosted.passed()
    assert hosted.crew.main.read()["claim"]["expires_at"] == hosted.crew.later(minutes=45)


def test_a_pass_without_news_has_the_words_the_runner_sends_to_no_chat() -> None:
    assert delivery.NOTHING_NEW == mirror.NOTHING_NEW
    assert delivery.DUTIES.endswith(delivery.NOTHING_NEW)


def test_a_pass_is_handed_over_once(hosted: Hosted, published: MemoryPublisher) -> None:
    task = hosted.watched()
    hosted.turn(task, "idle")
    published.clear()
    hosted.sweep()
    assert [str(item.audience.id) for item in published.items() if item.frame == NOTICE_HINT] == [hosted.device.id]
    [found] = hosted.listed()
    key = found["id"]
    assert found == {
        "id": key,
        "kind": "monitor",
        "session_id": hosted.session,
        "prompt_id": str(messages.stable_id(delivery.PROMPT_KIND, UUID(key))),
        "text": delivery.text("event", [UUID(task)], ["idle"], [], [UUID(task)]),
        "line": delivery.LINE,
        "covers": [key],
    }
    for outcome in ("held", "refused"):
        assert hosted.report(key, outcome) == (200, {"state": "open"})
    assert hosted.listed() == [found]  # the same prompt again, so the runner delivers it at most once
    assert hosted.sweep() == 1  # and its device is told again
    assert hosted.report(key) == (200, {"state": "delivered"})
    assert hosted.report(key) == (200, {"state": "delivered"})  # a repeat changes nothing
    assert hosted.listed() == []
    assert hosted.steps() == ["ordered", "delivered"]
    [ordered, delivered] = hosted.crew.audited(passes.AUDIT)
    assert (ordered["events"], ordered["led"], delivered["session_id"]) == (1, 0, hosted.session)
    assert task not in str([ordered, delivered])


def test_only_the_device_and_the_session_of_the_orchestrator_report_it(hosted: Hosted) -> None:
    hosted.sweep()
    [found] = hosted.listed()
    other = hosted.crew.checkpoints.scene.other_device
    assert hosted.listed(other) == []
    assert hosted.report(found["id"], device=other)[0] == 404
    assert hosted.report(found["id"], session=uuid7())[0] == 404
    assert hosted.report(uuid7())[0] == 404
    assert hosted.row().pass_id == UUID(found["id"])


@pytest.mark.parametrize("state", ["working", "agent_starting", "stopping", "failed"])
def test_a_pass_waits_for_a_session_that_rests(hosted: Hosted, state: str) -> None:
    hosted.sweep()
    hosted.state(state)
    assert hosted.listed() == []
    hosted.rest()
    assert len(hosted.listed()) == 1


def begin(hosted: Hosted, prompt: str, session: str | None = None) -> None:
    """The session began a turn with the platform prompt `prompt`, as its device's outbox reports it."""
    outbox = hosted.crew.checkpoints.outbox
    named = session or hosted.session
    [(_seq, _status, error)] = outbox.statuses(
        outbox.transition(outbox.position() + 1, named, "working", "platform_prompt", platform_prompt_id=prompt)
    )
    assert error is None


def test_a_turn_with_the_prompt_of_a_pass_delivers_it_without_its_report(hosted: Hosted) -> None:
    """The guest took the pass and the report failed: the claim of the order ends while the session works, and the pass
    is neither cancelled nor are its events named again."""
    task = hosted.watched()
    hosted.turn(task, "idle")
    hosted.sweep()
    [found] = hosted.listed()
    hosted.hub.clock.advance(40 * 60)
    begin(hosted, found["prompt_id"])
    row = hosted.row()
    assert (row.pass_id, row.last_pass, row.last_session) == (None, UUID(found["id"]), UUID(hosted.session))
    assert hosted.crew.main.read()["claim"]["expires_at"] == hosted.crew.later(minutes=45)
    assert hosted.report(found["id"]) == (200, {"state": "delivered"})  # the report, late: it changes nothing
    hosted.sweep(minutes=50)
    assert (hosted.steps(), hosted.kept(task)) == (["ordered", "delivered"], None)


def test_a_turn_with_another_prompt_or_of_another_session_delivers_no_pass(hosted: Hosted) -> None:
    begin(hosted, uuid7())  # no pass is open
    hosted.rest()
    hosted.sweep()
    [found] = hosted.listed()
    begin(hosted, uuid7())
    _task, other = hosted.crew.checkpoints.outbox.session()
    hosted.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", other)
    begin(hosted, found["prompt_id"], other)
    assert hosted.row().pass_id == UUID(found["id"])
    # a newer session serves the orchestrator meanwhile
    hosted.rest()
    ended = hosted.session
    hosted.replace()
    hosted.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", ended)
    begin(hosted, found["prompt_id"], ended)
    assert (hosted.row().pass_id, hosted.steps()) == (UUID(found["id"]), ["ordered"])


def test_a_turn_with_the_prompt_of_a_cancelled_pass_loses_no_event(hosted: Hosted) -> None:
    """The transition comes after the user paused: the events are open again, so the next pass names them once more."""
    task = hosted.watched()
    hosted.turn(task, "idle")
    hosted.sweep()
    [found] = hosted.listed()
    hosted.steer("pause")
    begin(hosted, found["prompt_id"])
    assert (hosted.row().last_pass, hosted.kept(task)) == (None, "idle")


def test_a_turn_that_arrives_after_the_claim_was_handed_over_loses_no_event(hosted: Hosted) -> None:
    """The next sweep cancels the open pass long before the claim's end, so the late transition delivers nothing: its
    events are open again and named once more after the claim came back."""
    task = hosted.watched()
    hosted.turn(task, "idle")
    hosted.sweep()
    [found] = hosted.listed()
    crew = hosted.crew
    assert crew.hosted.claim("handover", to=crew.away.holder)[0] == 200
    hosted.sweep()
    begin(hosted, found["prompt_id"])
    assert (hosted.row().last_pass, hosted.kept(task), hosted.steps()) == (None, "idle", ["ordered", "cancelled"])
    hosted.rest()
    assert crew.away.claim("handover", to={"name": "hosted"})[0] == 200
    hosted.sweep()
    [again] = hosted.listed()
    assert again["id"] != found["id"]
    assert f"- task {task}: idle" in again["text"]


def test_a_working_session_gets_an_expired_claim_back_only_by_taking_it(hosted: Hosted) -> None:
    """The hub renews no claim that ended, so the resumed pass takes it first (`delivery.DUTIES`)."""
    hosted.watched()
    hosted.sweep()
    [found] = hosted.listed()
    begin(hosted, found["prompt_id"])
    hosted.sweep(minutes=46)
    crew = hosted.crew
    assert crew.main.read()["claim"] is None
    assert crew.hosted.claim("take")[0] == 200
    assert refusal(crew.main.claim("take")) == (409, "claim_held", crew.hosted.holder)


def test_a_pass_waits_for_a_session_that_serves_its_tools(crew: Crew) -> None:
    hosted = Hosted(crew, connected=False)
    assert hosted.sweep() == 0
    assert (hosted.seen()["state"], hosted.seen()["reason"], hosted.listed()) == ("waiting", "connecting", [])
    hosted.connect(hosted.session)
    assert hosted.sweep() == 1
    hosted.lose_claim()
    assert hosted.listed() == []
    hosted.lose_claim("claimed")
    assert len(hosted.listed()) == 1


def test_an_open_pass_goes_to_the_session_that_replaced_the_ended_one(hosted: Hosted) -> None:
    hosted.sweep()
    [found] = hosted.listed()
    hosted.replace()
    assert hosted.listed() == []
    hosted.connect(hosted.session)
    [again] = hosted.listed()
    assert (again["id"], again["session_id"]) == (found["id"], hosted.session)
    assert hosted.report(again["id"]) == (200, {"state": "delivered"})


def test_a_pass_ordered_before_the_access_ended_names_the_task_no_more(hosted: Hosted) -> None:
    kept, lost = hosted.watched(), hosted.watched()
    wg = hosted.apart(lost)
    for task in (kept, lost):
        hosted.turn(task, "idle")
    hosted.sweep()
    assert lost in hosted.listed()[0]["text"]
    hosted.revoke(wg)
    [found] = hosted.listed()
    assert (kept in found["text"], lost in found["text"]) == (True, False)


def test_a_pass_ordered_before_a_hold_waits_for_its_end(hosted: Hosted) -> None:
    """As the state the user sees (`passes`): the urgency rule and a quota wait without a known end."""
    hosted.sweep()
    hosted.refresh(hosted.task)
    record = "UPDATE hub.task_attention SET category = %s, reason = %s WHERE task_id = %s"
    [before] = hosted.desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", hosted.task)
    for held in (URGENCY_HOLD, CREDIT_EMPTY):
        hosted.desk.execute(record, *held, hosted.task)
        assert (hosted.listed(), hosted.seen()["state"]) == ([], "stopped")
        hosted.desk.execute(record, *before, hosted.task)
        assert len(hosted.listed()) == 1


def test_a_paused_pass_is_handed_over_no_more(hosted: Hosted) -> None:
    hosted.sweep()
    [found] = hosted.listed()
    hosted.steer("pause")
    assert hosted.listed() == []
    assert hosted.report(found["id"])[0] == 404
