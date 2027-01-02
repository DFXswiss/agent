"""U-HUB-cistart (docs/platform/pull-request-records.md, "The comments end"): a member with write rights starts the
checks of the current head of an open pull request through the Agent API, never before the head's Review 1; the hub
stores the start and answers at once, every refusal is audited with the comment command's codes, and the CI
controller of a device assigned to the workgroup takes each start exactly once. A head pushed over or a pull request
closed reads `not_the_head` or `not_open`, derived from the hub's own records. Switched off, no route exists.

Red on the old state: no route and no record; the comment `/agent-ci run` was the only way."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest

from agent_hub.cistart import store
from agent_hub.device.access import DeviceView
from agent_hub.support import store as support
from tests.platform.hub.cistart.support import (
    DEVICE,
    ask,
    copies,
    device_end,
    device_open,
    heavy_facts,
    listed,
    other_workgroup,
    release,
    review_row,
    reviewed,
    starts_path,
    unled,
)
from tests.platform.hub.cistart.test_routes_timing import NUMBER, REPO, VOLUME, plans
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import (
    HEAD,
    hosted_client,
    local_client,
    pull,
    repo_id,
    session_client,
    set_pull,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.tasks.support import audit_rows

TAKEN = {"state": "taken", "automatic": False}
"""The answer to the end of a member's start."""
LISTS = ("starts", "automatic", "reruns", "session_reruns", "past_review", "poll_only")
NOTHING_OPEN: dict[str, object] = {**{name: [] for name in LISTS}, "cut": False}
"""The device's read without an open start."""


def _refusal(reason: str, **detail: str) -> tuple[int, dict[str, object]]:
    return 409, {"error": "conflict", "detail": {"reason": reason, **detail}}


def _duplicate(checkpoints: Checkpoints) -> tuple[int, dict[str, object]]:
    """The refusal of a second start, which names the workgroup of the first one to its reader."""
    return _refusal("duplicate", wg_id=str(checkpoints.scene.wg))


def test_a_writer_starts_the_named_checks_of_the_reviewed_head(checkpoints: Checkpoints) -> None:
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    reviewed(checkpoints, 41)
    status, body = ask(checkpoints, writer, 41, checks=["static", "lint", "static"])
    assert status == 200, body
    assert (body["repo"], body["number"], body["head_sha"], body["state"]) == ("dfxswiss/agent", 41, HEAD, "open")
    assert (body["checks"], body["actor_id"], body["reason"], body["ended_at"]) == (
        ["lint", "static"],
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


@pytest.mark.parametrize("names", [{"checks": []}, {"checks": None}], ids=["empty", "null"])
@pytest.mark.parametrize("kind", [{}, {"rerun": True}, {"past_review": True}], ids=["start", "rerun", "past-review"])
def test_a_start_without_a_name_is_refused_and_stores_nothing(
    checkpoints: Checkpoints, kind: dict[str, Any], names: dict[str, Any]
) -> None:
    """ADR-4552: a start without names once meant every heavy check, and none runs in the CI. The hub refuses it for a
    writer and for an admin, on a head whose checks would start: no row, nothing for the controller, no audit row; the
    same start with a name goes through. Red on the old state: an empty list was stored for a start."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    reviewed(checkpoints, 40)
    for actor in (scene.writer, scene.admin):
        status, body = ask(checkpoints, actor, 40, checked=False, **names, **kind)
        assert (status, body["error"]) == (400, "request_invalid"), body
    assert desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]
    assert audit_rows(desk, store.AUDIT) == []
    assert device_open(checkpoints) == (200, NOTHING_OPEN)
    assert ask(checkpoints, scene.admin, 40, **kind)[0] == 200


@pytest.mark.parametrize("rerun", [False, True], ids=["start", "rerun"])
def test_a_named_heavy_check_is_stored_and_the_controller_refuses_it(checkpoints: Checkpoints, rerun: bool) -> None:
    """Without facts of the head the hub knows no kinds of checks: it hands a start that names a heavy one to the
    controller as any other, whose end `unknown_check` (ADR-4552) the person reads, and nothing stays open for the
    head."""
    writer = checkpoints.scene.writer
    reviewed(checkpoints, 39)
    status, made = ask(checkpoints, writer, 39, checks=["coverage"], rerun=rerun)
    assert (status, made["state"]) == (200, "open"), made
    [handed] = device_open(checkpoints)[1]["reruns" if rerun else "starts"]
    assert (handed["id"], handed["checks"]) == (made["id"], ["coverage"])
    ended = {"state": "refused", "automatic": False}
    assert device_end(checkpoints, made["id"], "refused", "unknown_check") == (200, ended)
    [shown] = listed(checkpoints, writer, 39)[1]["starts"]
    assert (shown["state"], shown["reason"]) == ("refused", "unknown_check")
    assert device_open(checkpoints) == (200, NOTHING_OPEN)
    assert ask(checkpoints, writer, 39)[0] == 200  # no duplicate: a light check starts at once


@pytest.mark.parametrize("kind", [{}, {"rerun": True}, {"past_review": True}], ids=["start", "rerun", "past-review"])
def test_the_hub_refuses_a_check_its_facts_name_heavy(checkpoints: Checkpoints, kind: dict[str, Any]) -> None:
    """Review 2 of #4552: a controller from before ADR-4552 takes a start that names a heavy check, so the hub hands
    none out that it knows to be heavy, also beside a light one and for an admin. Red on the old state: stored and
    delivered."""
    desk, admin = checkpoints.outbox.desk, checkpoints.scene.admin
    reviewed(checkpoints, 38)
    heavy_facts(checkpoints, 38)
    for names in (["coverage"], ["coverage", "unit"]):
        assert ask(checkpoints, admin, 38, checks=names, **kind) == _refusal("unknown_check")
    assert desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]
    assert device_open(checkpoints) == (200, NOTHING_OPEN)
    assert [(row[3]["event"], row[3]["reason"]) for row in audit_rows(desk, store.AUDIT)] == [
        ("refused", "unknown_check")
    ] * 2
    assert ask(checkpoints, admin, 38, **kind)[0] == 200  # a light check starts as before


def test_the_newest_facts_say_which_check_the_hub_refuses(checkpoints: Checkpoints) -> None:
    """Review 2 of #4599: the facts built after a push to the base name the heavy checks at its tip. A check it made
    heavy is refused, and one it made light starts."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    reviewed(checkpoints, 36)
    heavy_facts(checkpoints, 36)
    built = "UPDATE hub.core_pull_facts SET facts = %s::jsonb WHERE repo_id = %s AND number = 36"
    desk.execute(built, '{"heavy_checks": ["agent/coverage", "agent/unit"]}', repo_id(checkpoints))
    assert ask(checkpoints, writer, 36, checks=["unit"]) == _refusal("unknown_check")
    desk.execute(built, '{"heavy_checks": ["agent/unit"]}', repo_id(checkpoints))
    assert ask(checkpoints, writer, 36, checks=["coverage"])[0] == 200


def test_facts_of_another_head_name_no_check_heavy(checkpoints: Checkpoints) -> None:
    reviewed(checkpoints, 37)
    heavy_facts(checkpoints, 37, head="e" * 40)
    assert ask(checkpoints, checkpoints.scene.writer, 37, checks=["coverage"])[0] == 200


def test_every_refusal_of_the_hub_is_answered_at_once_and_audited(checkpoints: Checkpoints) -> None:
    """The comment command's codes: `not_open`, `not_the_head`, `review1_missing`, and `duplicate` for an open start of
    the head; each one audited `denied`, no start stored. While `records_decide` is on (the test hub's state) a clean
    Review 1 comment of the head counts for nothing: only its review record holds the column (`review_source.held`)."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    pull(checkpoints, 42)
    assert ask(checkpoints, writer, 42) == _refusal("review1_missing")
    set_pull(checkpoints, 42, review1_result="defects", review1_head_sha=HEAD, review1_count=1)
    assert ask(checkpoints, writer, 42) == _refusal("review1_missing")
    set_pull(checkpoints, 42, review1_result="no_defect", review1_head_sha="d" * 40)
    assert ask(checkpoints, writer, 42) == _refusal("review1_missing")  # a Review 1 of another head
    set_pull(checkpoints, 42, review1_head_sha=HEAD)
    review_row(checkpoints, 42, record=False)  # the clean Review 1 comment of the head, parsed before the activation
    assert ask(checkpoints, writer, 42) == _refusal("review1_missing")
    review_row(checkpoints, 42)
    assert ask(checkpoints, writer, 42, head_sha="e" * 40) == _refusal("not_the_head")
    status, first = ask(checkpoints, writer, 42)
    assert status == 200, first
    assert ask(checkpoints, writer, 42) == _duplicate(checkpoints)
    set_pull(checkpoints, 42, state="closed")
    assert ask(checkpoints, writer, 42) == _refusal("not_open")
    rows = audit_rows(desk, store.AUDIT)
    assert [(row[3]["event"], row[3]["reason"]) for row in rows] == [
        ("refused", "review1_missing"),
        ("refused", "review1_missing"),
        ("refused", "review1_missing"),
        ("refused", "review1_missing"),
        ("refused", "not_the_head"),
        ("requested", None),
        ("refused", "duplicate"),
        ("refused", "not_open"),
    ]
    results = desk.rows("SELECT result FROM hub.audit WHERE action = %s ORDER BY seq", store.AUDIT)
    assert [row[0] for row in results] == ["denied"] * 5 + ["ok"] + ["denied"] * 2
    assert desk.rows("SELECT count(*) FROM hub.ci_start") == [(1,)]


@pytest.mark.parametrize("proof", ["facts", "branch"])
@pytest.mark.parametrize(("head", "base"), [("develop", "staging"), ("staging", "main")])
def test_the_head_of_a_release_starts_without_a_review_1(
    checkpoints: Checkpoints, head: str, base: str, proof: str
) -> None:
    """A release gets no Review 1, and its head counts as reviewed (ADR-1929 point 4): its checks start, whether the
    facts or the repository's own branch prove whose branch it is. The current head and `duplicate` hold as ever.

    Red on the old state: `review1_missing` for every release, so checks that ended `error` could not start again."""
    writer = checkpoints.scene.writer
    fork, branch = (False, None) if proof == "facts" else (None, HEAD)
    release(checkpoints, 70, head, base, fork=fork, branch=branch)
    assert ask(checkpoints, writer, 70, head_sha="e" * 40) == _refusal("not_the_head")
    status, body = ask(checkpoints, writer, 70, checks=["test", "coverage"])
    assert status == 200, body
    assert (body["head_sha"], body["checks"], body["state"]) == (HEAD, ["coverage", "test"], "open")
    assert ask(checkpoints, writer, 70) == _duplicate(checkpoints)


@pytest.mark.parametrize(
    ("head", "base", "fork", "branch"),
    [
        ("staging", "main", True, HEAD),  # a fork's branch of that name
        ("staging", "main", None, None),  # nothing proves whose branch it is
        ("staging", "main", None, "e" * 40),  # the repository's own branch stands elsewhere
        ("develop", "main", False, HEAD),  # no pair of a release
        ("feature", "staging", False, HEAD),
    ],
)
def test_a_head_that_is_no_proven_release_keeps_the_rule_of_the_review_1(
    checkpoints: Checkpoints, head: str, base: str, fork: bool | None, branch: str | None
) -> None:
    release(checkpoints, 71, head, base, fork=fork, branch=branch)
    assert ask(checkpoints, checkpoints.scene.writer, 71) == _refusal("review1_missing")
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]


def _kept(checkpoints: Checkpoints, number: int, facts: str, *, head: str = HEAD, failure: str | None = None) -> None:
    """The kept facts of pull request `number`, built at `head`; `failure` for a later build of it that failed."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at, failure) SELECT p.repo_id, p.number, p.org_id, %s, p.base, %s::jsonb, true, now(), now(), %s"
        " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s ON CONFLICT (repo_id, number) DO UPDATE"
        " SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts, failure = EXCLUDED.failure",
        head,
        facts,
        failure,
        repo_id(checkpoints),
        number,
    )


def test_a_head_of_result_rows_alone_starts_without_a_review_1(checkpoints: Checkpoints) -> None:
    """A pull request whose whole change is result rows of test runs is owed no review (CONTRIBUTING.md, "A merge never
    waives Review 2 or any fix"): the kept facts of exactly its head say so (`result_rows.KEPT`), and its checks start.
    Facts of another head, a failed build and any other value keep the rule of the Review 1.

    Red on the old state: `review1_missing`, so its light checks never ran and it never merged."""
    writer = checkpoints.scene.writer
    pull(checkpoints, 72)
    for facts, built in (
        ('{"rows_only": true}', {"head": "e" * 40}),
        ('{"rows_only": true}', {"failure": "unavailable"}),
        ('{"rows_only": "true"}', {}),
        ('{"rows_only": false}', {}),
        ("{}", {}),
    ):
        _kept(checkpoints, 72, facts, **built)
        assert ask(checkpoints, writer, 72) == _refusal("review1_missing"), (facts, built)
    _kept(checkpoints, 72, '{"rows_only": true}')
    status, body = ask(checkpoints, writer, 72)
    assert status == 200, body
    assert (body["head_sha"], body["state"]) == (HEAD, "open")
    stored = checkpoints.outbox.desk.rows("SELECT past_review FROM hub.ci_start")
    assert stored == [(False,)]  # no start past the review rule: the rule asks for none


def test_facts_of_result_rows_built_against_another_base_keep_the_rule_of_the_review_1(
    checkpoints: Checkpoints,
) -> None:
    """The same head against another base is another change, which may hold any file: the kept fact counts only for
    the base it was built for (`result_rows.KEPT`), so a member's start waits for the Review 1 until the facts are
    built against the pull request's base.

    Red without the base in the statement: the start went through."""
    writer = checkpoints.scene.writer
    pull(checkpoints, 74)
    _kept(checkpoints, 74, '{"rows_only": true}')
    moved = "UPDATE hub.core_pull_facts SET base_ref = %s WHERE repo_id = %s AND number = %s"
    [(base,)] = checkpoints.outbox.desk.rows("SELECT base_ref FROM hub.core_pull_facts WHERE number = %s", 74)
    checkpoints.outbox.desk.execute(moved, "another-base", repo_id(checkpoints), 74)
    assert ask(checkpoints, writer, 74) == _refusal("review1_missing")
    checkpoints.outbox.desk.execute(moved, base, repo_id(checkpoints), 74)
    status, body = ask(checkpoints, writer, 74)
    assert status == 200, body


def test_a_review_1_with_a_defect_refuses_the_start_of_result_rows_alone(checkpoints: Checkpoints) -> None:
    """Such a head is owed no Review 1, but one given at exactly that head all the same that recorded a defect still
    refuses a member's start, as for any head; a defect of another head refuses nothing.

    Red on the old state: the fact alone let the start through past the recorded defect."""
    writer = checkpoints.scene.writer
    pull(checkpoints, 73)
    _kept(checkpoints, 73, '{"rows_only": true}')
    set_pull(checkpoints, 73, review1_result="defects", review1_head_sha=HEAD, review1_count=1)
    assert ask(checkpoints, writer, 73) == _refusal("review1_missing")
    set_pull(checkpoints, 73, review1_head_sha="d" * 40)
    status, body = ask(checkpoints, writer, 73)
    assert status == 200, body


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
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)
    assert device_end(checkpoints, made["id"], "taken") == (200, TAKEN)
    assert device_end(checkpoints, made["id"], "refused", "unknown_check") == _refusal("ended")
    assert device_open(checkpoints) == (200, NOTHING_OPEN)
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
    answer = {"state": "refused", "automatic": False}
    assert device_end(checkpoints, made["id"], "refused", "unknown_check") == (200, answer)
    shown = listed(checkpoints, writer, 49)[1]["starts"][0]
    assert (shown["state"], shown["reason"]) == ("refused", "unknown_check")
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT)
    assert (rows[-1][0], rows[-1][3]) == (
        "device",
        {"event": "refused", "state": "refused", "reason": "unknown_check", "checks": 1},
    )
    # a refused end needs its reason, a taken one none
    assert device_end(checkpoints, made["id"], "refused", checked=False)[0] == 400
    assert device_end(checkpoints, made["id"], "taken", "unknown_check", checked=False)[0] == 400


def test_an_open_start_no_controller_took_expires(checkpoints: Checkpoints) -> None:
    """After `OPEN_FOR_S` the device no longer reads it, its end is `expired`, and a new start of the head may be
    asked; no request writes the row (the job `cistart.ended` does, `test_ended.py`)."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    reviewed(checkpoints, 50)
    status, made = ask(checkpoints, writer, 50)
    assert status == 200, made
    older = timedelta(seconds=store.OPEN_FOR_S + 1)  # the start made that long ago, as the hub's clock reads it
    desk.execute("UPDATE hub.ci_start SET created_at = created_at - %s WHERE id = %s", older, made["id"])
    assert device_open(checkpoints) == (200, NOTHING_OPEN)
    assert device_end(checkpoints, made["id"], "taken") == _refusal("expired")
    assert listed(checkpoints, writer, 50)[1]["starts"][0]["state"] == "expired"
    assert ask(checkpoints, writer, 50)[0] == 200
    assert desk.rows("SELECT state FROM hub.ci_start WHERE id = %s", made["id"]) == [("open",)]


def test_an_unknown_start_is_not_found(checkpoints: Checkpoints) -> None:
    assert device_end(checkpoints, new_id(), "taken") == (404, {"error": "not_found"})


def test_a_start_whose_head_was_pushed_over_reads_not_the_head(checkpoints: Checkpoints) -> None:
    """The hub decides the head from its own records: the device no longer reads the start, its end is refused with
    `not_the_head`, the person reads that state, and no request writes the row; back at its head before the job
    `cistart.ended` ended it, it is open again."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    reviewed(checkpoints, 52)
    status, made = ask(checkpoints, writer, 52)
    assert status == 200, made
    set_pull(checkpoints, 52, head_sha="e" * 40)
    assert device_open(checkpoints) == (200, NOTHING_OPEN)
    assert device_end(checkpoints, made["id"], "taken") == _refusal("not_the_head")
    assert listed(checkpoints, writer, 52)[1]["starts"][0]["state"] == "not_the_head"
    assert desk.rows("SELECT state, reason, ended_at FROM hub.ci_start WHERE id = %s", made["id"]) == [
        ("open", None, None)
    ]
    assert [row[3]["event"] for row in audit_rows(desk, store.AUDIT)] == ["requested"]
    set_pull(checkpoints, 52, head_sha=HEAD)  # a head pushed back is the head again
    assert [item["id"] for item in device_open(checkpoints)[1]["starts"]] == [made["id"]]


def test_a_start_whose_pull_request_closed_reads_not_open(checkpoints: Checkpoints) -> None:
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    reviewed(checkpoints, 53)
    status, made = ask(checkpoints, writer, 53)
    assert status == 200, made
    set_pull(checkpoints, 53, state="closed")
    assert device_open(checkpoints) == (200, NOTHING_OPEN)
    assert device_end(checkpoints, made["id"], "refused", "unknown_check") == _refusal("not_open")
    assert listed(checkpoints, writer, 53)[1]["starts"][0]["state"] == "not_open"
    assert desk.rows("SELECT state FROM hub.ci_start WHERE id = %s", made["id"]) == [("open",)]


def test_a_start_of_a_repository_read_only_for_the_overview_reads_not_open(checkpoints: Checkpoints) -> None:
    """A repository switched to the overview only (`coordinated` false, ADR-1516 section 2): its start is neither
    listed to the device nor ended by it, the person reads `not_open`, and no request writes the row; coordinated again
    before the job `cistart.ended` ended it, it is open again."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    reviewed(checkpoints, 59)
    status, made = ask(checkpoints, writer, 59)
    assert status == 200, made
    coordinated, kept = "UPDATE hub.core_repo SET coordinated = %s WHERE id = %s", repo_id(checkpoints)
    desk.execute(coordinated, False, kept)
    assert device_open(checkpoints) == (200, NOTHING_OPEN)
    assert device_end(checkpoints, made["id"], "taken") == _refusal("not_open")
    assert listed(checkpoints, writer, 59)[1]["starts"][0]["state"] == "not_open"
    assert desk.rows("SELECT state, ended_at FROM hub.ci_start WHERE id = %s", made["id"]) == [("open", None)]
    desk.execute(coordinated, True, kept)
    assert [item["id"] for item in device_open(checkpoints)[1]["starts"]] == [made["id"]]


def test_the_controller_refuses_no_reason_the_hub_judges(checkpoints: Checkpoints) -> None:
    """The head and the open pull request are the hub's to judge: the device's end names `unknown_check` only."""
    reviewed(checkpoints, 54)
    status, made = ask(checkpoints, checkpoints.scene.writer, 54)
    assert status == 200, made
    for reason in ("not_the_head", "not_open", "expired"):
        assert device_end(checkpoints, made["id"], "refused", reason, checked=False)[0] == 400


def test_a_device_neither_reads_nor_ends_a_start_of_another_workgroup(checkpoints: Checkpoints) -> None:
    """`device:wg`: a start of another workgroup of the organization is not listed to the device, and its end is
    `404 not_found`, as one that does not exist; the start stays open for a device of its own workgroup."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    reviewed(checkpoints, 55)
    status, made = ask(checkpoints, writer, 55)
    assert status == 200, made
    other_workgroup(checkpoints, made["id"])
    for device in (None, checkpoints.scene.other_device):
        assert device_open(checkpoints, device) == (200, NOTHING_OPEN)
        assert device_end(checkpoints, made["id"], "taken", device=device) == (404, {"error": "not_found"})
    assert desk.rows("SELECT state, device_id FROM hub.ci_start WHERE id = %s", made["id"]) == [("open", None)]
    assert [row[3]["event"] for row in audit_rows(desk, store.AUDIT)] == ["requested"]


def test_of_two_devices_of_the_workgroup_only_the_first_end_counts(checkpoints: Checkpoints) -> None:
    """Two controllers read the same start; the first end is confirmed, the same end again by the same device is
    confirmed again (a lost answer), and the other device's end is `ended`."""
    other = checkpoints.scene.other_device
    reviewed(checkpoints, 56)
    status, made = ask(checkpoints, checkpoints.scene.writer, 56)
    assert status == 200, made
    for device in (None, other):
        assert [item["id"] for item in device_open(checkpoints, device)[1]["starts"]] == [made["id"]]
    assert device_end(checkpoints, made["id"], "taken", device=other) == (200, TAKEN)
    assert device_end(checkpoints, made["id"], "taken") == _refusal("ended")
    assert device_end(checkpoints, made["id"], "taken", device=other) == (200, TAKEN)
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT)
    assert [row[3]["event"] for row in rows] == ["requested", "taken"]


def test_the_device_reads_at_most_its_page_of_open_starts(checkpoints: Checkpoints) -> None:
    """At most `DEVICE_SHOWN` open starts, oldest first, with `cut` when more are open."""
    writer = checkpoints.scene.writer
    made = []
    for number in range(60, 60 + store.DEVICE_SHOWN + 1):
        reviewed(checkpoints, number)
        status, body = ask(checkpoints, writer, number)
        assert status == 200, body
        made.append(body["id"])
    status, page = device_open(checkpoints)
    assert status == 200, page
    assert ([item["id"] for item in page["starts"]], page["cut"]) == (made[: store.DEVICE_SHOWN], True)


def test_the_hub_s_own_starts_take_only_the_places_the_members_leave(checkpoints: Checkpoints) -> None:
    """Members' starts are listed first, however many older ones the hub ordered itself. A start of the hub's own takes
    a place in each list, so both together never pass `DEVICE_SHOWN`, where the runner would cut `automatic`."""
    writer, desk = checkpoints.scene.writer, checkpoints.outbox.desk
    made = []
    for number in range(60, 60 + store.DEVICE_SHOWN + 1):
        reviewed(checkpoints, number)
        status, body = ask(checkpoints, writer, number)
        assert status == 200, body
        made.append(body["id"])
    own, members = made[: store.DEVICE_SHOWN], made[store.DEVICE_SHOWN :]
    desk.execute("UPDATE hub.ci_start SET actor_id = NULL WHERE id = ANY(%s::uuid[])", own)
    status, page = device_open(checkpoints)
    assert status == 200, page
    shown = [item["id"] for item in page["automatic"]]
    assert [item["id"] for item in page["starts"]] == members + shown
    assert (len(shown), set(shown) <= set(own)) == ((store.DEVICE_SHOWN - len(members)) // 2, True)
    assert page["cut"] is True


def test_the_hub_s_own_starts_beyond_the_page_take_turns(checkpoints: Checkpoints) -> None:
    """One more of the hub's own starts waits than the page holds and no controller takes any. The page keeps its starts
    for `TURN_S`, and the next turns show the one it left out. Every page is oldest first, also one that goes around
    the end. Red on the old states: the ten oldest stayed on the page until they expired; the newest came first."""
    writer, desk, clock = checkpoints.scene.writer, checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    made = []
    for number in range(60, 60 + store.DEVICE_SHOWN // 2 + 1):
        reviewed(checkpoints, number)
        status, body = ask(checkpoints, writer, number)
        assert status == 200, body
        made.append(body["id"])
        clock.advance(1)
    desk.execute("UPDATE hub.ci_start SET actor_id = NULL WHERE id = ANY(%s::uuid[])", made)

    def shown() -> list[str]:
        status, page = device_open(checkpoints)
        assert (status, page["cut"]) == (200, True), page
        return [item["id"] for item in page["automatic"]]

    clock.advance(store.TURN_S - clock().timestamp() % store.TURN_S)  # the start of a turn
    first = shown()
    assert (len(first), shown()) == (store.DEVICE_SHOWN // 2, first)
    seen = set(first)
    for _turn in range(3):  # only two of the places a page can begin at do not go around the end
        clock.advance(store.TURN_S)
        page = shown()
        assert page == [start for start in made if start in page]
        seen.update(page)
    assert seen == set(made)


def test_the_starts_of_a_pull_request_are_paged_newest_first(checkpoints: Checkpoints) -> None:
    """One page holds `SHOWN` starts, newest first, with `cut` while older ones follow; the next page is `before` the
    last start of a page; a `before` that names no start of this pull request in the workgroup is refused."""
    writer = checkpoints.scene.writer
    reviewed(checkpoints, 57)
    status, made = ask(checkpoints, writer, 57)
    assert status == 200, made
    older = copies(checkpoints, made["id"], store.SHOWN)
    status, first = listed(checkpoints, writer, 57)
    assert status == 200, first
    assert ([item["id"] for item in first["starts"]], first["cut"]) == ([made["id"], *older[:-1]], True)
    status, second = listed(checkpoints, writer, 57, before=first["starts"][-1]["id"])
    assert status == 200, second
    assert ([item["id"] for item in second["starts"]], second["cut"]) == ([older[-1]], False)
    reviewed(checkpoints, 58)
    assert listed(checkpoints, writer, 58, before=made["id"])[0] == 400  # a start of another pull request
    for value in ("not-an-id", ""):
        status, body = listed(checkpoints, writer, 57, before=value, checked=False)
        assert (status, body["detail"]["pointers"]) == (400, ["/before"]), value


def test_a_page_of_the_starts_holds_the_named_limit_and_the_total(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`limit` bounds the page, also above the page without it, and `total` counts the starts of the pull request in
    the workgroup on every page, never those of another pull request, up to the bound of the count."""
    writer = checkpoints.scene.writer
    reviewed(checkpoints, 57)
    reviewed(checkpoints, 58)
    assert listed(checkpoints, writer, 57) == (200, {"starts": [], "cut": False, "total": 0})
    made = ask(checkpoints, writer, 57)[1]
    assert ask(checkpoints, writer, 58)[0] == 200
    every = [made["id"], *copies(checkpoints, made["id"], store.SHOWN)]
    first = listed(checkpoints, writer, 57, limit="2")[1]
    assert ([item["id"] for item in first["starts"]], first["cut"], first["total"]) == (every[:2], True, len(every))
    second = listed(checkpoints, writer, 57, limit="2", before=every[1])[1]
    assert ([item["id"] for item in second["starts"]], second["cut"]) == (every[2:4], True)
    assert second["total"] == len(every)
    whole = listed(checkpoints, writer, 57, limit=str(store.SHOWN_MAX))[1]
    assert ([item["id"] for item in whole["starts"]], whole["cut"], whole["total"]) == (every, False, len(every))
    monkeypatch.setattr(store, "STARTS_TOTAL_MAX", 3)
    assert listed(checkpoints, writer, 57, limit="1")[1]["total"] == 4
    for value in ("0", "51", "x", "", "9" * 5000):
        status, body = listed(checkpoints, writer, 57, limit=value, checked=False)
        assert (status, body["detail"]["pointers"]) == (400, ["/limit"]), value[:9]


def test_many_starts_are_read_by_their_indexes(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> None:
    """The volume of the timing test in small numbers: no statement of the routes reads the starts whole. Of a pull
    request with more starts than `SHOWN_MAX` each page is full. The device's page passes over the expired starts and
    more older ones of pushed-over heads than one read looks at (`DEVICE_READ`)."""
    scene, now = checkpoints.scene, checkpoints.outbox.hub.clock()
    superseded, current = store.DEVICE_READ + 50, store.DEVICE_SHOWN + 10
    values: dict[str, Any] = {"org": str(scene.org), "wg": str(scene.wg), "user": scene.writer.id, "now": now}
    values |= {"repo": REPO, "number": NUMBER, "history": 5_000, "mine": 100, "others": 5_000}
    values |= {"expired": 1_000, "superseded": superseded, "open": current, "pulls": superseded + 1}
    repo_id(checkpoints, name=REPO)
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release,"
        f" read_at, written_by) SELECT {V7}, org_id, id, n, 'Pull ' || n, 'dev-one', false, ARRAY['label'], 'open',"
        " 'develop', 'feature-' || n, repeat('b', 40), %(now)s, %(now)s, 'clean', repeat('b', 40), 'success',"
        " 'waiting', true, false, false, %(now)s, 'reconcile' FROM hub.core_repo, generate_series(1, %(pulls)s) n"
        " WHERE org_id = %(org)s AND full_name = %(repo)s",
        values,
    )
    for statement in VOLUME.split(";"):
        owner.execute(statement, values)
    owner.execute("ANALYZE hub.core_repo, hub.core_pull")
    for name, plan in plans(owner, str(scene.org), str(scene.wg), now).items():
        assert "seq scan on ci_start" not in plan.lower(), (name, plan)
    query = {"repo": REPO, "limit": str(store.SHOWN_MAX)}
    first = listed(checkpoints, scene.writer, NUMBER, checked=False, **query)[1]
    anchor = first["starts"][-1]["id"]
    second = listed(checkpoints, scene.writer, NUMBER, checked=False, before=anchor, **query)[1]
    for page in (first, second):  # its 100 starts and every 1,000th of the history
        assert (len(page["starts"]), page["cut"], page["total"]) == (store.SHOWN_MAX, True, 105)
    assert not {item["id"] for item in first["starts"]} & {item["id"] for item in second["starts"]}
    checkpoints.outbox.hub.clock.advance(1)
    status, page = error(checkpoints.client().get(DEVICE, extensions=NOT_CONTRACT))
    assert (status, page["cut"]) == (200, True), page
    # the oldest of the current heads: pull request n was asked n seconds ago
    assert [item["number"] for item in page["starts"]] == list(range(current, current - store.DEVICE_SHOWN, -1))


def test_a_page_of_the_starts_and_its_total_are_one_snapshot(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start that commits on another connection between the page and the count is in neither of them; the next read
    has it in both."""
    writer = checkpoints.scene.writer
    reviewed(checkpoints, 57)
    status, made = ask(checkpoints, writer, 57)
    assert status == 200, made
    original = store.list_starts
    meanwhile: list[str] = []

    def written_between(connection: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        execute = connection.execute

        def then_write(query: Any, *more: Any, **named: Any) -> Any:
            found = execute(query, *more, **named)
            if query == store.OF_PULL:
                meanwhile.extend(copies(checkpoints, made["id"], 1))
            return found

        with monkeypatch.context() as patch:
            patch.setattr(connection, "execute", then_write)
            return original(connection, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(store, "list_starts", written_between)
        page = listed(checkpoints, writer, 57)[1]
    assert len(meanwhile) == 1
    assert ([item["id"] for item in page["starts"]], page["total"]) == ([made["id"]], 1)
    after = listed(checkpoints, writer, 57)[1]
    assert ([item["id"] for item in after["starts"]], after["total"]) == ([made["id"], *meanwhile], 2)


def test_a_first_access_recorded_by_another_call_meanwhile_is_read_anew(
    checkpoints: Checkpoints, world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two first reads of one support person at once (ADR-096): the later one's snapshot does not see the access the
    other recorded, so PostgreSQL refuses its record; the read answers from a new snapshot instead of failing."""
    desk, scene_, person = checkpoints.outbox.desk, checkpoints.scene, world.user()
    reviewed(checkpoints, 57)
    status, made = ask(checkpoints, scene_.writer, 57)
    assert status == 200, made
    desk.execute("INSERT INTO hub.support_person (user_id, active, changed_at) VALUES (%s, true, now())", person.id)
    desk.execute(
        "INSERT INTO hub.support_release (wg_id, org_id, access, granted_seq, granted_at)"
        " VALUES (%s, %s, 'read', 0, now())",
        scene_.wg,
        scene_.org,
    )
    original = support.note_access
    calls: list[Any] = []

    def raced(connection: Any, *args: Any) -> None:
        calls.append(args)
        with checkpoints.outbox.hub.pool.connection() as other, other.transaction():
            original(other, *args)
        original(connection, *args)

    monkeypatch.setattr(support, "note_access", raced)
    status, page = listed(checkpoints, person, 57)
    assert status == 200, page
    assert ([item["id"] for item in page["starts"]], page["total"]) == ([made["id"]], 1)
    assert len(calls) == 2  # refused once, then read anew
    assert desk.rows("SELECT count(*) FROM hub.support_access WHERE user_id = %s", person.id) == [(1,)]


def test_the_query_of_the_list_is_checked(checkpoints: Checkpoints) -> None:
    """Each query is out of form for the contract too, so the test sends it without the harness's contract check."""
    reader = checkpoints.scene.reader.browser
    path = starts_path(checkpoints)
    for query in (
        {"repo": "no-slash", "number": "1"},
        {"repo": "dfxswiss/agent", "number": "0"},
        {"repo": "dfxswiss/agent"},
    ):
        assert error(reader.get(path, params=query, extensions=NOT_CONTRACT))[0] == 400, query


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


def test_a_writer_runs_ended_checks_again_without_a_review_1(checkpoints: Checkpoints) -> None:
    """ADR-889, addendum of 2026-12-29: a rerun names its checks and is stored apart from the starts, so the device
    reads it in `reruns` alone; the head and the open pull request hold as for every start."""
    writer = checkpoints.scene.writer
    pull(checkpoints, 61)
    assert ask(checkpoints, writer, 61, checks=["coverage"]) == _refusal("review1_missing")
    assert ask(checkpoints, writer, 61, checks=["coverage"], rerun=True, head_sha="e" * 40) == _refusal("not_the_head")
    status, body = ask(checkpoints, writer, 61, checks=["flow", "coverage"], rerun=True)
    assert (status, body["checks"], body["rerun"], body["state"]) == (200, ["coverage", "flow"], True, "open")
    assert [item["rerun"] for item in listed(checkpoints, writer, 61)[1]["starts"]] == [True]
    status, found = device_open(checkpoints)
    assert (status, found["starts"], found["automatic"], found["cut"]) == (200, [], [], False)
    (again,) = found["reruns"]
    assert (again["id"], again["wg_id"], again["checks"]) == (body["id"], checkpoints.scene.wg, ["coverage", "flow"])
    assert device_end(checkpoints, body["id"], "taken") == (200, TAKEN)
    assert device_open(checkpoints)[1]["reruns"] == []
    set_pull(checkpoints, 61, state="closed")
    assert ask(checkpoints, writer, 61, checks=["coverage"], rerun=True) == _refusal("not_open")


def test_a_rerun_is_a_duplicate_only_of_an_open_one_of_the_same_check(checkpoints: Checkpoints) -> None:
    writer = checkpoints.scene.writer
    reviewed(checkpoints, 62)
    assert ask(checkpoints, writer, 62, checks=["coverage", "flow"], rerun=True)[0] == 200
    assert ask(checkpoints, writer, 62, checks=["flow"], rerun=True) == _duplicate(checkpoints)
    assert ask(checkpoints, writer, 62, checks=["lint"], rerun=True)[0] == 200
    assert ask(checkpoints, writer, 62)[0] == 200  # a start beside open reruns
    assert ask(checkpoints, writer, 62) == _duplicate(checkpoints)


def test_a_rerun_of_another_workgroup_holds_none_up(checkpoints: Checkpoints) -> None:
    """Any workgroup may ask for a rerun of a release no task leads, and the controller refuses the wrong one: until
    then that one is no duplicate of the right one's."""
    writer = checkpoints.scene.writer
    release(checkpoints, 64, "develop", "staging", fork=None, branch=HEAD)
    unled(checkpoints, 68, like=64)
    status, foreign = ask(checkpoints, writer, 68, checks=["flow"], rerun=True)
    assert status == 200, foreign
    other_workgroup(checkpoints, foreign["id"])
    status, own = ask(checkpoints, writer, 68, checks=["flow"], rerun=True)
    assert status == 200, own
    assert [item["id"] for item in device_open(checkpoints)[1]["reruns"]] == [own["id"]]
    assert ask(checkpoints, writer, 68, checks=["flow"], rerun=True) == _duplicate(checkpoints)


def test_a_rerun_needs_write_rights_a_person_and_a_name(checkpoints: Checkpoints) -> None:
    scene = checkpoints.scene
    reviewed(checkpoints, 63)
    assert ask(checkpoints, scene.reader, 63, checks=["flow"], rerun=True)[0] == 403
    session = session_client(checkpoints, scene.writer.id)
    assert ask(checkpoints, session, 63, checks=["flow"], rerun=True)[1]["error"] == "mode_needs_instruction"
    assert ask(checkpoints, scene.writer, 63, checked=False, checks=[], rerun=True)[1]["error"] == "request_invalid"
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.ci_start") == [(0,)]


def test_a_release_runs_again_without_a_linked_task_and_nothing_else_does(checkpoints: Checkpoints) -> None:
    """The case of 2026-12-28: a release pull request no task leads. Its rerun is stored for the member's workgroup,
    which the controller compares with the repository's own; a pull request that is no release is refused `no_task`."""
    writer = checkpoints.scene.writer
    release(checkpoints, 64, "develop", "staging", fork=None, branch=HEAD)
    pull(checkpoints, 65)
    unled(checkpoints, 68, like=64)
    unled(checkpoints, 69, like=65)
    unled_one = (409, {"error": "conflict", "detail": {"reason": "no_task"}})  # kept, so never `404` (ADR-4463)
    assert ask(checkpoints, writer, 68) == unled_one
    assert ask(checkpoints, writer, 69, checks=["flow"], rerun=True) == unled_one
    status, body = ask(checkpoints, writer, 68, checks=["flow"], rerun=True)
    assert (status, body["rerun"]) == (200, True)


def test_a_release_another_workgroup_s_task_leads_is_not_run_again(checkpoints: Checkpoints) -> None:
    """Such a release belongs to the workgroups of its tasks: a writer of this workgroup alone runs nothing of it, also
    where the controller has no release rule to compare the workgroup with (`staging` -> `main` of this repository)."""
    writer = checkpoints.scene.writer
    release(checkpoints, 66, "staging", "main", fork=False, branch=None)
    assert ask(checkpoints, writer, 66, checks=["flow"], rerun=True)[0] == 200  # led by a task of this workgroup
    away, _session = checkpoints.outbox.scene.start_session(wg=str(checkpoints.scene.draft.default_wg))
    release(checkpoints, 67, "staging", "main", fork=False, branch=None, task=away)
    status, body = ask(checkpoints, writer, 67, checks=["flow"], rerun=True)
    assert (status, body["detail"]["reason"]) == (409, "other_workgroup")


def test_reruns_and_starts_share_the_device_s_page(checkpoints: Checkpoints) -> None:
    writer = checkpoints.scene.writer
    for number in range(70, 70 + store.DEVICE_SHOWN + 1):
        pull(checkpoints, number)
        assert ask(checkpoints, writer, number, checks=["flow"], rerun=True)[0] == 200
    found = device_open(checkpoints)[1]
    assert (len(found["reruns"]), found["starts"], found["cut"]) == (store.DEVICE_SHOWN, [], True)


def test_the_starts_of_one_workgroup_keep_none_of_another_one_from_the_page(checkpoints: Checkpoints) -> None:
    """A device may serve several workgroups: with more open reruns of one than the page holds, the only start of
    another one, asked last, is on it."""
    writer, scene = checkpoints.scene.writer, checkpoints.scene
    for number in range(100, 100 + store.DEVICE_SHOWN + 1):
        pull(checkpoints, number)
        status, made = ask(checkpoints, writer, number, checks=["flow"], rerun=True)
        assert status == 200, made
        other_workgroup(checkpoints, made["id"])
    pull(checkpoints, 99)
    status, own = ask(checkpoints, writer, 99, checks=["flow"], rerun=True)
    assert status == 200, own
    wgs = [(str(scene.org), str(scene.wg)), (str(scene.org), str(scene.draft.default_wg))]
    shared = cast(DeviceView, SimpleNamespace(assigned=lambda: wgs))
    hub = checkpoints.outbox.hub
    with hub.pool.connection() as connection:
        page = store.open_starts(connection, shared, hub.clock)
    assert (len(page["reruns"]), page["cut"]) == (store.DEVICE_SHOWN, True)
    assert own["id"] in [item["id"] for item in page["reruns"]]
