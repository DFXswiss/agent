"""U-RUN-operations: `pull.note`, `pull.note_list` and the plain comment (ADR-2925; 03-api.md section 9) through the
real pipeline with the contract-checking hub: the clear facts are registered without the text, the hub's answer is the
result, the texts of a list are fetched and opened by the device, and a comment that is only a note is named to a hub
that takes it."""

from __future__ import annotations

from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_runner.ci import github as ci_github
from agent_runner.operations import pull_note
from agent_runner.operations.executors import EXECUTORS
from agent_runner.orgs.db import session as store_session

from ..reconcile.rig import DEVICE, Rig, seal
from ..sessions.kit import session_id
from .kit import ORG, TASK, WG, OKit, run, setup
from .test_pipeline import comment_kit

REPO = "example-org/example-repo"
HEAD = "a" * 40
TEXT = "Nine hub tests fail on this head."
PULL = {"repo": REPO, "number": 42}
NOTE = PULL | {"class": "merge_blocker", "text": TEXT, "head_sha": HEAD}
FIRST = "01930000-0000-7000-8000-0000000000c1"
SECOND = "01930000-0000-7000-8000-0000000000c2"
FOREIGN_WG = "01930000-0000-7000-8000-0000000000c9"
OTHER_TASK = "01930000-0000-7000-8000-0000000000c8"


def _row(note: str, **changed: Any) -> dict[str, Any]:
    return {
        "id": note,
        "wg_id": WG,
        "class": "hint",
        "head_sha": HEAD,
        "session_id": session_id(1),
        "task_id": TASK,
        "at": "2026-11-21T12:30:00.000Z",
    } | changed


def _sealed(env: Any, seq: int, note: str, *, text: str = TEXT, op_type: str = pull_note.WRITE) -> None:
    """The params event of the operation `note`, published at the hub."""
    body = {"operation_id": note, "type": op_type, "params": PULL | {"class": "hint", "text": text}}
    event = seal(
        env.world.orgs[ORG],
        DEVICE,
        "operation.params",
        label=note,
        body=body,
        ref=note,
        task=TASK,
        session=session_id(1),
    )
    env.world.add_event(WG, seq, event)


def test_a_note_is_registered_without_its_text(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        answer = {"id": FIRST, "class": "merge_blocker", "head_sha": HEAD, "told": True}
        kit_.hub.decisions.append({"state": "accepted", "note": answer})
        op = await kit_.run(await kit_.session(depth=1), pull_note.WRITE, NOTE)
        (registration,) = kit_.hub.requests
        assert registration["pull_note"] == {name: value for name, value in NOTE.items() if name != "text"}
        assert TEXT not in str(registration)
        _header, sealed = kit_.hub.params_event()
        assert sealed["params"]["text"] == TEXT
        assert (op.state, op.result) == ("succeeded", answer)

    run(rig, body)


def test_a_list_carries_the_texts_the_device_opens(rig: Rig) -> None:
    """A note of another workgroup, and one whose event is another operation, keeps its facts without a text."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        other = "01930000-0000-7000-8000-0000000000c3"
        _sealed(env, 101, FIRST)
        _sealed(env, 102, other, op_type="github.comment")
        rows = [_row(SECOND, wg_id=FOREIGN_WG), _row(FIRST), _row(other)]
        kit_.hub.decisions.append({"state": "accepted", "note": {"head_sha": HEAD, "notes": rows, "next": FIRST}})
        op = await kit_.run(await kit_.session(), pull_note.LIST, PULL)
        assert kit_.hub.requests[0]["pull_note"] == PULL
        assert op.state == "succeeded", op
        assert op.result == {
            "head_sha": HEAD,
            "notes": [rows[0] | {"text": None}, rows[1] | {"text": TEXT}, rows[2] | {"text": None}],
            "next": FIRST,
        }

    run(rig, body)


def test_a_session_that_reads_only_its_task_gets_no_text_of_another_one(rig: Rig) -> None:
    """A profile with `reads` `task`: the note of the session's own task has its text, the one of another task of the
    same workgroup keeps its facts alone."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        profile = {"name": "own", "operations": [pull_note.LIST], "reads": "task"}
        async with store_session(env.pool) as conn:
            await conn.execute(
                "INSERT INTO runner.profile_state (id, section, received_at) VALUES (1, %s, now())"
                " ON CONFLICT (id) DO UPDATE SET section = EXCLUDED.section",
                (Jsonb({"api": 1, "sessions": {sid: profile}, "workgroups": {WG: {}}}),),
            )
        _sealed(env, 101, FIRST)
        _sealed(env, 102, SECOND)
        rows = [_row(SECOND, task_id=OTHER_TASK), _row(FIRST)]
        kit_.hub.decisions.append({"state": "accepted", "note": {"head_sha": HEAD, "notes": rows, "next": None}})
        op = await kit_.run(sid, pull_note.LIST, PULL)
        assert op.state == "succeeded", op
        assert op.result is not None
        assert [(note["id"], note["text"]) for note in op.result["notes"]] == [(SECOND, None), (FIRST, TEXT)]

    run(rig, body)


@pytest.mark.parametrize("op_type", sorted(pull_note.TYPES))
def test_an_accepted_answer_without_the_note_fails(rig: Rig, op_type: str) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        op = await kit_.run(await kit_.session(), op_type, NOTE if op_type == pull_note.WRITE else PULL)
        assert (op.state, op.error_code) == ("failed", "upstream_error")

    run(rig, body)


@pytest.mark.parametrize(
    ("op_type", "change"),
    [
        (pull_note.WRITE, {"repo": "no-slash"}),
        (pull_note.WRITE, {"number": 0}),
        (pull_note.WRITE, {"class": "defect"}),
        (pull_note.WRITE, {"class": None}),
        (pull_note.WRITE, {"text": ""}),
        (pull_note.WRITE, {"text": "x" * 4001}),
        (pull_note.WRITE, {"head_sha": "abc"}),
        (pull_note.WRITE, {"task_id": TASK}),
        (pull_note.LIST, {"before": "42"}),
        (pull_note.LIST, {"class": "hint"}),
    ],
)
def test_the_formal_checks(rig: Rig, op_type: str, change: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        given = (NOTE if op_type == pull_note.WRITE else PULL) | change
        params = {name: value for name, value in given.items() if value is not None}
        op = await kit_.run(await kit_.session(), op_type, params)
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        assert "pull_note" not in kit_.hub.requests[0]

    run(rig, body)


# ------------------------------------------------------------------------------------------------- the plain comment


async def _comment(env: Any, api: int, **params: Any) -> tuple[OKit, Any, int]:
    kit_, calls = await comment_kit(env)
    kit_.pipeline.env.desired = {"limits": {"api": api}}
    kit_.hub.decider = lambda body: (
        {"state": "rejected", "error_code": "params_invalid", "review_record": {"refused": "note_instead"}}
        if pull_note.COMMENT_DATA in body
        else None
    )
    given = {"repo": REPO, "number": 7, "body": TEXT} | params
    op = await kit_.run(await kit_.session(), pull_note.COMMENT_TYPE, given)
    return kit_, op, len(calls)


def test_a_plain_comment_is_named_and_its_refusal_names_the_note(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_, op, posted = await _comment(env, pull_note.HUB_API)
        assert kit_.hub.requests[0]["plain_comment"] == {"repo": REPO, "number": 7}
        assert (op.state, op.error_code, posted) == ("rejected", "params_invalid", 0)
        assert "pull.note" in str(op.answer)

    run(rig, body)


@pytest.mark.parametrize(
    ("api", "text"),
    [(pull_note.HUB_API - 1, TEXT), (pull_note.HUB_API, f"/agent-ci run {HEAD} hub-tests")],
    ids=["an_older_hub", "a_command"],
)
def test_no_other_comment_is_named(rig: Rig, api: int, text: str) -> None:
    async def body(env: Any) -> None:
        kit_, op, posted = await _comment(env, api, body=text)
        assert "plain_comment" not in kit_.hub.requests[0]
        assert (op.state, posted) == ("succeeded", 1)

    run(rig, body)


@pytest.mark.parametrize(
    ("params", "plain"),
    [
        ({"body": TEXT}, True),
        ({"body": "Run /agent-ci run later"}, True),
        ({"body": TEXT, "a38_review": True}, False),
        ({"body": "One defect.\n<!-- A38-REVIEW:v1 -->"}, False),
        ({"body": "Passed.\n<!-- DFX-LOCAL-CI:v1 -->"}, False),
        ({"body": TEXT, "release_record": {}}, False),
        ({"body": "<!-- A38-RELEASE-RECORD:v1 {} -->"}, False),
        ({"body": "Summary.\n<!--a38-release-record:v1 {} -->"}, False),
        ({"body": f"Please.\n/agent-ci run {HEAD}"}, False),
        ({"body": f"Finished.\n{pull_note.CLOSING}\n</details>"}, False),
        ({"body": f"The line `{pull_note.CLOSING}` is missing."}, True),
        ({}, False),
    ],
)
def test_what_a_plain_comment_is(params: dict[str, Any], plain: bool) -> None:
    assert pull_note.plain(params) is plain
    assert bool(pull_note.comment_field(pull_note.COMMENT_TYPE, PULL | params)) is plain
    assert pull_note.comment_field("github.create_issue", PULL | params) == {}


@pytest.mark.parametrize(
    "body",
    [
        f"/agent-ci run {HEAD}",
        f"Text\n/agent-ci run {HEAD} hub-tests web",
        f" /agent-ci run {HEAD}",
        "/agent-ci run abc",
    ],
)
def test_the_command_is_the_controllers(body: str) -> None:
    assert (pull_note.COMMAND.search(body) is None) is (ci_github.COMMAND.search(body) is None)


@pytest.mark.parametrize("desired", [None, {}, {"limits": {}}, {"limits": {"api": True}}, {"limits": {"api": 14}}])
def test_an_older_hub_takes_no_plain_comment(desired: dict[str, Any] | None) -> None:
    assert not pull_note.hub_takes(desired)
    assert pull_note.hub_takes({"limits": {"api": 15}})
