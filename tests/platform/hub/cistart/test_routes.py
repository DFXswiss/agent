"""U-HUB-cistart (docs/platform/pull-request-records.md, "The comments end"): a member with write rights starts the
heavy checks of the current head of an open pull request through the Agent API, never before the head's Review 1; the
hub stores the start and answers at once, every refusal is audited with the comment command's codes, and the CI
controller of a device of the organization takes each start exactly once. Switched off, no route exists.

Red on the old state: no route and no record; the comment `/agent-ci run` was the only way."""

from __future__ import annotations

from datetime import timedelta

from agent_hub.cistart import store
from tests.platform.hub.cistart.support import (
    ask,
    device_end,
    device_open,
    listed,
    reviewed,
    starts_path,
)
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import HEAD, hosted_client, local_client, pull, session_client, set_pull
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows


def _refusal(reason: str) -> tuple[int, dict[str, object]]:
    return 409, {"error": "conflict", "detail": {"reason": reason}}


def test_a_writer_starts_the_heavy_checks_of_the_reviewed_head(checkpoints: Checkpoints) -> None:
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    reviewed(checkpoints, 41)
    status, body = ask(checkpoints, writer, 41, checks=["e2e", "browser", "e2e"])
    assert status == 200, body
    assert (body["repo"], body["number"], body["head_sha"], body["state"]) == ("dfxswiss/agent", 41, HEAD, "open")
    assert (body["checks"], body["actor_id"], body["reason"], body["ended_at"]) == (
        ["browser", "e2e"],
        writer.id,
        None,
        None,
    )
    assert [row[3] for row in audit_rows(desk, store.AUDIT)] == [
        {"event": "requested", "state": "open", "reason": None, "checks": 2}
    ]
    status, page = listed(checkpoints, checkpoints.scene.reader, 41)
    assert status == 200, page
    assert ([item["id"] for item in page["starts"]], page["cut"]) == ([body["id"]], False)


def test_every_refusal_of_the_hub_is_answered_at_once_and_audited(checkpoints: Checkpoints) -> None:
    """The comment command's codes: `not_open`, `not_the_head`, `review1_missing`, and `duplicate` for an open start of
    the head; each one audited `denied`, no start stored."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    pull(checkpoints, 42)
    assert ask(checkpoints, writer, 42) == _refusal("review1_missing")
    set_pull(checkpoints, 42, review1_result="defects", review1_head_sha=HEAD, review1_count=1)
    assert ask(checkpoints, writer, 42) == _refusal("review1_missing")
    set_pull(checkpoints, 42, review1_result="no_defect", review1_head_sha="d" * 40)
    assert ask(checkpoints, writer, 42) == _refusal("review1_missing")  # a Review 1 of another head
    set_pull(checkpoints, 42, review1_head_sha=HEAD)
    assert ask(checkpoints, writer, 42, head_sha="e" * 40) == _refusal("not_the_head")
    status, first = ask(checkpoints, writer, 42)
    assert status == 200, first
    assert ask(checkpoints, writer, 42) == _refusal("duplicate")
    set_pull(checkpoints, 42, state="closed")
    assert ask(checkpoints, writer, 42) == _refusal("not_open")
    rows = audit_rows(desk, store.AUDIT)
    assert [(row[3]["event"], row[3]["reason"]) for row in rows] == [
        ("refused", "review1_missing"),
        ("refused", "review1_missing"),
        ("refused", "review1_missing"),
        ("refused", "not_the_head"),
        ("requested", None),
        ("refused", "duplicate"),
        ("refused", "not_open"),
    ]
    results = desk.rows("SELECT result FROM hub.audit WHERE action = %s ORDER BY seq", store.AUDIT)
    assert [row[0] for row in results] == ["denied"] * 4 + ["ok"] + ["denied"] * 2
    assert desk.rows("SELECT count(*) FROM hub.ci_start") == [(1,)]


def test_a_reader_a_session_and_an_unknown_pull_request_are_refused(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    reviewed(checkpoints, 43)
    status, body = ask(checkpoints, scene_.reader, 43)
    assert (status, body["error"]) == (403, "forbidden")
    assert ask(checkpoints, session_client(checkpoints, scene_.writer.id), 43) == (
        403,
        {"error": "mode_needs_instruction"},
    )
    pull(checkpoints, 44, org=new_id())  # the same repository name, held by another organization
    assert ask(checkpoints, scene_.writer, 44) == (404, {"error": "not_found"})
    assert ask(checkpoints, scene_.writer, 45) == (404, {"error": "not_found"})  # unknown to the reader
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]


def test_a_local_agent_and_the_hosted_orchestrator_start_alike(checkpoints: Checkpoints) -> None:
    """The same user and input give a local agent and the hosted orchestrator the same answer."""
    writer = checkpoints.scene.writer.id
    reviewed(checkpoints, 46)
    reviewed(checkpoints, 47)
    local_status, local_body = ask(checkpoints, local_client(checkpoints, writer), 46)
    hosted_status, hosted_body = ask(checkpoints, hosted_client(checkpoints, writer), 47)
    assert (local_status, hosted_status) == (200, 200), (local_body, hosted_body)
    assert local_body["actor_id"] == hosted_body["actor_id"] == writer
    assert ask(checkpoints, local_client(checkpoints, writer), 46) == ask(
        checkpoints, hosted_client(checkpoints, writer), 46
    )


def test_the_controller_takes_a_start_once(checkpoints: Checkpoints) -> None:
    """The device reads the open start and ends it `taken`; the same end again answers the same state and audits
    nothing, another end is `ended`, and the start is no longer open."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    reviewed(checkpoints, 48)
    status, made = ask(checkpoints, writer, 48, checks=["e2e"])
    assert status == 200, made
    status, page = device_open(checkpoints)
    assert status == 200, page
    assert page["cut"] is False
    assert [(item["id"], item["repo"], item["number"], item["checks"]) for item in page["starts"]] == [
        (made["id"], "dfxswiss/agent", 48, ["e2e"])
    ]
    assert device_end(checkpoints, made["id"], "taken") == (200, {"state": "taken"})
    assert device_end(checkpoints, made["id"], "taken") == (200, {"state": "taken"})
    assert device_end(checkpoints, made["id"], "refused", "unknown_check") == _refusal("ended")
    assert device_open(checkpoints) == (200, {"starts": [], "cut": False})
    events = [row[3]["event"] for row in audit_rows(desk, store.AUDIT)]
    assert events == ["requested", "taken"]
    assert listed(checkpoints, writer, 48)[1]["starts"][0]["state"] == "taken"
    # taken, a new start of the same head may be asked again
    assert ask(checkpoints, writer, 48)[0] == 200


def test_the_controller_refuses_with_its_own_reason(checkpoints: Checkpoints) -> None:
    writer = checkpoints.scene.writer
    reviewed(checkpoints, 49)
    status, made = ask(checkpoints, writer, 49, checks=["nonexistent"])
    assert status == 200, made
    assert device_end(checkpoints, made["id"], "refused", "unknown_check") == (200, {"state": "refused"})
    shown = listed(checkpoints, writer, 49)[1]["starts"][0]
    assert (shown["state"], shown["reason"]) == ("refused", "unknown_check")
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT)
    assert (rows[-1][0], rows[-1][3]) == (
        "device",
        {"event": "refused", "state": "refused", "reason": "unknown_check", "checks": 1},
    )
    # a refused end needs its reason, a taken one none
    assert device_end(checkpoints, made["id"], "refused")[0] == 400
    assert device_end(checkpoints, made["id"], "taken", "unknown_check")[0] == 400


def test_an_open_start_no_controller_took_expires(checkpoints: Checkpoints) -> None:
    """After `OPEN_FOR_S` the device no longer reads it, its end is `expired`, and a new start of the head may be
    asked; the hub changes nothing of the row."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    reviewed(checkpoints, 50)
    status, made = ask(checkpoints, writer, 50)
    assert status == 200, made
    older = timedelta(seconds=store.OPEN_FOR_S + 1)  # the start made that long ago, as the hub's clock reads it
    desk.execute("UPDATE hub.ci_start SET created_at = created_at - %s WHERE id = %s", older, made["id"])
    assert device_open(checkpoints) == (200, {"starts": [], "cut": False})
    assert device_end(checkpoints, made["id"], "taken") == _refusal("expired")
    assert listed(checkpoints, writer, 50)[1]["starts"][0]["state"] == "expired"
    assert ask(checkpoints, writer, 50)[0] == 200
    assert desk.rows("SELECT state FROM hub.ci_start WHERE id = %s", made["id"]) == [("open",)]


def test_an_unknown_start_is_not_found(checkpoints: Checkpoints) -> None:
    assert device_end(checkpoints, new_id(), "taken") == (404, {"error": "not_found"})


def test_the_query_of_the_list_is_checked(checkpoints: Checkpoints) -> None:
    reader = checkpoints.scene.reader.browser
    path = starts_path(checkpoints)
    assert error(reader.get(path, params={"repo": "no-slash", "number": "1"}))[0] == 400
    assert error(reader.get(path, params={"repo": "dfxswiss/agent", "number": "0"}))[0] == 400
    assert error(reader.get(path, params={"repo": "dfxswiss/agent"}))[0] == 400


@switched_off
def test_switched_off_no_route_exists(checkpoints: Checkpoints) -> None:
    """Off, every route answers `404` and nothing is stored: the comment command is the only way."""
    scene_ = checkpoints.scene
    reviewed(checkpoints, 51)
    assert ask(checkpoints, scene_.writer, 51)[0] == 404
    assert listed(checkpoints, scene_.reader, 51)[0] == 404
    assert device_open(checkpoints)[0] == 404
    assert device_end(checkpoints, new_id(), "taken")[0] == 404
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]
