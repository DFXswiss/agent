"""ADR-1316 P5: the hub names why it has no facts of a head (`agent_hub.automerge.reads`), instead of `unread`.

Incident of 2026-12-15 (18:30-19:10 UTC): ten finished pull requests waited `unread` and nothing said why - the device
read nothing with the spent shared installation, `facts_of` swallowed the error, and the hub turned missing facts into
`unread` without a word. Here a candidate whose report carries no facts waits with the reason the hub's own records of
its core pull request name (`read_throttled` with the reset, `read_failed` with GitHub's code and message, `not_tied`,
`not_core`, `not_read_yet`), stored, audited with the detail, shown with the link and told to the task once per new
reason.

A real PostgreSQL; the reader's records are written by its own functions (`agent_hub.pulls.store.set_reader`,
`set_read_failure`), the way `tests/platform/hub/pulls/test_pull_reader.py` drives them from GitHub's answers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from agent_hub.automerge import reads, store
from agent_hub.crypto.ids import uuid7
from agent_hub.pulls import store as pulls
from tests.platform.hub.automerge.test_decision import (
    HEAD,
    decided,
    events,
    facts,
    full,
    merge_item,
    ready,
    shown,
)
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import item, report, watched
from tests.platform.hub.tasks.support import audit_rows

RESET = datetime(2026, 12, 15, 19, 13, 1, tzinfo=UTC)
FAILED_AT = datetime(2026, 12, 15, 18, 30, 30, tzinfo=UTC)
MESSAGE = "API rate limit exceeded for installation ID 1."
SEALED = "A" * 378 + "A"


def core(
    checkpoints: Checkpoints,
    task: str,
    session: str,
    *,
    read: bool = True,
    reader: tuple[str, int | None, datetime | None] = ("ok", 60, None),
) -> pulls.Repo:
    """The link's pull request in a listed core repository: an involvement row of the link with its task link of
    `hub.core_pull_task` under the same ID (as `contexts.involvement.register` writes them), the repository with the
    reader's state, and - `read` - the pull request as the reader stored it."""
    desk = checkpoints.outbox.desk
    repo = uuid7()
    desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, reader_reset_at)"
        " VALUES (%s, %s, 'invented-org/invented-core', now(), %s, %s, %s)",
        repo,
        desk.org,
        *reader,
    )
    involvement = uuid7()
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'pushed', %s, now(), now())",
        involvement,
        desk.wg,
        TAG,
        task,
        session,
        SEALED,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, 7, %s, %s, %s, 'pushed', 'operation', now())",
        involvement,
        desk.org,
        repo,
        task,
        session,
        involvement,
    )
    if read:
        desk.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 7,"
            " 'Invented change', 'dev-one', false, 'open', 'develop', 'feature', %s, now(), now(), 'waiting', true,"
            " false, false, now(), 'reconcile')",
            uuid7(),
            desk.org,
            repo,
            "a" * 40,
        )
    [row] = [found for found in list_repos(checkpoints) if str(found.id) == repo]
    return row


def list_repos(checkpoints: Checkpoints) -> list[pulls.Repo]:
    with checkpoints.outbox.desk.hub.pool.connection() as connection:
        return pulls.listed(connection)


def fail(checkpoints: Checkpoints, repo: pulls.Repo, failure: pulls.Failure, at: datetime = FAILED_AT) -> None:
    """The reader's record of a failed read (`pulls.set_read_failure`)."""
    with checkpoints.outbox.desk.hub.pool.connection() as connection, connection.transaction():
        pulls.set_read_failure(connection, repo, failure, at)


def throttle(checkpoints: Checkpoints, repo: pulls.Repo, reset: datetime = RESET) -> None:
    """The reader's state while its guard holds every read (`pulls.set_reader`)."""
    with checkpoints.outbox.desk.hub.pool.connection() as connection, connection.transaction():
        pulls.set_reader(connection, repo, "throttled", None, reset)


def waiting(reason: str) -> list[dict[str, Any]]:
    return [{"state": "waiting", "reason": reason, "attempt": None}]


def read_rows(checkpoints: Checkpoints) -> list[dict[str, Any]]:
    """The details of the `pr.auto_merge` rows, without the keys every row carries."""
    return [
        {key: value for key, value in row[3].items() if key not in ("epoch", "attempt", "code")}
        for row in audit_rows(checkpoints.outbox.desk, store.AUDIT)
    ]


def test_a_spent_budget_of_the_hubs_reader_is_read_throttled_with_its_reset(checkpoints: Checkpoints) -> None:
    """The hub has no row of the link's pull request yet, and its reader of the core repository is held by GitHub's
    rate limit (the hub's reader is what is missing). The link waits `read_throttled` with `source` `hub`, the reset,
    GitHub's status and words and the points remaining; the audit row names the same without GitHub's words; the answer
    tells it once, with the detail; the same report again changes nothing, a new reset is audited but not told
    again."""
    task, session, _identity = ready(checkpoints)
    repo = core(checkpoints, task, session, read=False)
    fail(checkpoints, repo, pulls.Failure("rate_limited", 403, MESSAGE, 0, RESET))
    throttle(checkpoints, repo)
    detail = {
        "source": "hub",
        "code": "rate_limited",
        "status": 403,
        "message": MESSAGE,
        "at": "2026-12-15T18:30:30.000Z",
        "remaining": 0,
        "reset_at": "2026-12-15T19:13:01.000Z",
    }
    [answer] = full(checkpoints, merge_item(None))
    assert (answer["state"], answer["reason"], answer["attempt"]) == ("waiting", "read_throttled", None)
    assert answer["tell"] == {
        "event": "waiting",
        "reason": "read_throttled",
        "code": None,
        "head_key": None,
        "detail": detail,
    }
    assert {key: shown(checkpoints)[key] for key in ("state", "reason", "detail")} == {
        "state": "waiting",
        "reason": "read_throttled",
        "detail": detail,
    }
    assert read_rows(checkpoints) == [
        {
            "event": "waiting",
            "reason": "read_throttled",
            "read_source": "hub",
            "read_code": "rate_limited",
            "read_status": 403,
            "read_at": "2026-12-15T18:30:30.000Z",
            "read_remaining": 0,
            "read_reset_at": "2026-12-15T19:13:01.000Z",
        }
    ]
    # the same again: no new row, no new notice
    [again] = full(checkpoints, merge_item(None))
    assert (again["reason"], again["tell"]) == ("read_throttled", None)
    assert len(read_rows(checkpoints)) == 1
    # a later hold: audited with its new reset, the task is not told again for the same reason
    later = RESET.replace(minute=40)
    throttle(checkpoints, list_repos(checkpoints)[0], later)
    [moved] = full(checkpoints, merge_item(None))
    assert (moved["reason"], moved["tell"]) == ("read_throttled", None)
    assert read_rows(checkpoints)[-1]["read_reset_at"] == "2026-12-15T19:40:01.000Z"
    assert shown(checkpoints)["detail"]["reset_at"] == "2026-12-15T19:40:01.000Z"


def test_a_failed_read_of_the_hubs_reader_is_read_failed_with_githubs_error(checkpoints: Checkpoints) -> None:
    """A 5xx of GitHub on the reader's newest read: `read_failed` with the source, GitHub's code, status and message
    and the budget then; facts that arrive afterwards decide as always and drop the detail."""
    task, session, _identity = ready(checkpoints)
    repo = core(checkpoints, task, session, read=False)
    fail(checkpoints, repo, pulls.Failure("unavailable", 502, "Server Error", 4200, RESET))
    assert decided(checkpoints, merge_item(None)) == waiting("read_failed")
    assert shown(checkpoints)["detail"] == {
        "source": "hub",
        "code": "unavailable",
        "status": 502,
        "message": "Server Error",
        "at": "2026-12-15T18:30:30.000Z",
        "remaining": 4200,
        "reset_at": "2026-12-15T19:13:01.000Z",
    }
    assert read_rows(checkpoints)[0]["read_source"] == "hub"
    assert "read_message" not in read_rows(checkpoints)[0]  # GitHub's words stay out of the audit
    assert decided(checkpoints, merge_item(facts(guard="pending"))) == waiting("guard")
    assert "detail" not in shown(checkpoints)  # absent with every other reason (contracts/changes/ADR-695.md)
    assert checkpoints.outbox.desk.rows("SELECT reason, reason_detail FROM hub.auto_merge_state") == [("guard", None)]


@pytest.mark.parametrize(
    ("reader", "error", "code"),
    [
        (("not_configured", None, None), None, "not_configured"),
        (("ok", 60, None), "forbidden", "forbidden"),
        (("ok", 60, None), "not_installed", "not_installed"),
    ],
    ids=["no-app", "forbidden", "not-installed"],
)
def test_a_reader_that_cannot_read_the_repository_is_read_failed(
    checkpoints: Checkpoints, reader: tuple[str, int | None, None], error: str | None, code: str
) -> None:
    task, session, _identity = ready(checkpoints)
    repo = core(checkpoints, task, session, read=False, reader=reader)
    if error is not None:
        with checkpoints.outbox.desk.hub.pool.connection() as connection, connection.transaction():
            pulls.set_read_error(connection, repo, error, FAILED_AT)
    assert decided(checkpoints, merge_item(None)) == waiting("read_failed")
    assert shown(checkpoints)["detail"] == {"source": "hub", "code": code}


def test_a_pull_request_the_reader_has_not_read_yet_is_not_read_yet(checkpoints: Checkpoints) -> None:
    """The reader lists the repository but has no row of the pull request yet: `not_read_yet` with the period of its
    reconciliation; once it read it and the device still reads nothing, the failed read is the device's."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session, read=False)
    [answer] = full(checkpoints, merge_item(None))
    assert answer["reason"] == "not_read_yet"
    assert answer["tell"]["detail"] == {"reconcile_seconds": 60}
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT %s, org_id, id, 7,"
        " 't', 'dev-one', false, 'open', 'develop', 'feature', %s, now(), now(), 'waiting', true, false, false, now(),"
        " 'reconcile' FROM hub.core_repo",
        uuid7(),
        "b" * 40,
    )
    [device] = full(checkpoints, merge_item(None))
    assert (device["reason"], device["tell"]["reason"]) == ("read_failed", "read_failed")
    assert shown(checkpoints)["detail"] == {"source": "device"}
    assert [row["reason"] for row in read_rows(checkpoints)] == ["not_read_yet", "read_failed"]


def test_a_rate_limit_whose_hold_passed_is_no_failure_any_more(checkpoints: Checkpoints) -> None:
    """A recorded `rate_limited` while the reader is no longer throttled: its hold passed, the reader reads again, so
    it names the next step - here the device's own read, the hub holds the pull request."""
    task, session, _identity = ready(checkpoints)
    repo = core(checkpoints, task, session)
    fail(checkpoints, repo, pulls.Failure("rate_limited", 429, None, None, None))
    assert decided(checkpoints, merge_item(None)) == waiting("read_failed")
    assert shown(checkpoints)["detail"] == {"source": "device"}


def test_a_link_of_an_unlisted_repository_is_not_core(checkpoints: Checkpoints) -> None:
    """A repository removed from the core list keeps its rows (E-66), and its links are `not_core` (owner decision
    D-2 of ADR-1316 pending: no fallback)."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session)
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET unlisted_at = now()")
    assert decided(checkpoints, merge_item(None)) == waiting("not_core")
    assert shown(checkpoints)["detail"] == {}


def test_a_link_of_a_core_repository_without_a_task_link_is_not_tied_not_not_core(checkpoints: Checkpoints) -> None:
    """Review 1 of #1319: a link whose involvement rows carry no task link of a core pull request - here a person's
    row of `involvement.ask` for a pull request of a listed, read core repository - is not told `not_core`, which
    would be false: the hub cannot tie the sealed link to a pull request, and says exactly that (`not_tied`)."""
    task, _session, _identity = ready(checkpoints)
    desk = checkpoints.outbox.desk
    repo = uuid7()
    desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
        " VALUES (%s, %s, 'invented-org/invented-core', now(), 'ok', 60)",
        repo,
        desk.org,
    )
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 7,"
        " 'Invented change', 'dev-one', false, 'open', 'develop', 'feature', %s, now(), now(), 'waiting', true,"
        " false, false, now(), 'reconcile')",
        uuid7(),
        desk.org,
        repo,
        "a" * 40,
    )
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, user_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'asked', %s, now(), now())",
        uuid7(),
        desk.wg,
        TAG,
        task,
        checkpoints.scene.writer.id,
        SEALED,
    )
    [answer] = full(checkpoints, merge_item(None))
    assert (answer["state"], answer["reason"]) == ("waiting", "not_tied")
    assert answer["tell"] == {"event": "waiting", "reason": "not_tied", "code": None, "head_key": None, "detail": {}}
    assert shown(checkpoints)["reason"] == "not_tied"
    assert [row["reason"] for row in read_rows(checkpoints)] == ["not_tied"]


def test_reads_of_no_link_read_nothing(checkpoints: Checkpoints) -> None:
    with checkpoints.outbox.desk.hub.pool.connection() as connection:
        assert reads.rows(connection, []) == {}


@pytest.mark.parametrize(
    ("read", "reason", "detail"),
    [
        (reads.NOT_TIED, "not_tied", {}),
        (reads.Read(mapped=True, listed=False), "not_core", {}),
        (
            reads.Read(mapped=True, listed=True, reader="not_configured"),
            "read_failed",
            {"source": "hub", "code": "not_configured"},
        ),
        (
            reads.Read(mapped=True, listed=True, reader="ok", read_error="alias_unmapped"),
            "read_failed",
            {"source": "hub", "code": "alias_unmapped"},
        ),
        (
            reads.Read(mapped=True, listed=True, reader="throttled", reader_reset_at=RESET),
            "read_throttled",
            {"source": "hub", "reset_at": "2026-12-15T19:13:01.000Z"},
        ),
        (
            reads.Read(mapped=True, listed=True, reader="ok", reconcile_seconds=300),
            "not_read_yet",
            {"reconcile_seconds": 300},
        ),
        (reads.Read(mapped=True, listed=True, reader="ok", pull_read=True), "read_failed", {"source": "device"}),
        (
            reads.Read(mapped=True, listed=True, reader="ok", failure="timeout", failure_at=FAILED_AT),
            "read_failed",
            {"source": "hub", "code": "timeout", "at": "2026-12-15T18:30:30.000Z"},
        ),
    ],
    ids=["unmapped", "unlisted", "no-app", "read-error", "held", "unread-pull", "device", "timeout"],
)
def test_the_first_rule_that_applies_names_the_reason(read: reads.Read, reason: str, detail: dict[str, Any]) -> None:
    """`reads.reason_of`, every rule of its module docstring in its order."""
    assert reads.reason_of(read) == (reason, detail)


HELD_RESET = "2026-12-15T19:13:01.000Z"
"""GitHub's reset of the device's budget in the incident."""


@pytest.mark.parametrize(
    ("failure", "reason", "detail"),
    [
        # the incident: the shared installation's primary limit, GitHub's 403 with no points left
        (
            {"code": "rate_limited", "status": 403, "remaining": 0, "reset_at": HELD_RESET},
            "read_throttled",
            {"source": "device", "code": "rate_limited", "status": 403, "remaining": 0, "reset_at": HELD_RESET},
        ),
        # a 403 with no points left that the device's client named otherwise is the rate limit all the same
        (
            {"code": "forbidden", "status": 403, "remaining": 0},
            "read_throttled",
            {"source": "device", "code": "forbidden", "status": 403, "remaining": 0},
        ),
        # a secondary limit
        (
            {"code": "unavailable", "status": 429, "remaining": 12, "reset_at": HELD_RESET},
            "read_throttled",
            {"source": "device", "code": "unavailable", "status": 429, "remaining": 12, "reset_at": HELD_RESET},
        ),
        # a 5xx, and a 403 with points left: GitHub refused for another cause
        (
            {"code": "server_error", "status": 502, "remaining": 4200},
            "read_failed",
            {"source": "device", "code": "server_error", "status": 502, "remaining": 4200},
        ),
        (
            {"code": "forbidden", "status": 403, "remaining": 4200},
            "read_failed",
            {"source": "device", "code": "forbidden", "status": 403, "remaining": 4200},
        ),
        ({"code": "unreachable"}, "read_failed", {"source": "device", "code": "unreachable"}),
    ],
    ids=["403-rate-limit", "403-no-points", "429", "5xx", "403-refused", "unreachable"],
)
def test_the_devices_failed_read_names_the_reason_whatever_the_hubs_reader_does(
    failure: dict[str, Any], reason: str, detail: dict[str, Any]
) -> None:
    """Review 1 of #1319: the incident's case is the device's failed read of the facts while the hub's reader is fine;
    what the device reported decides, also while the hub's reader is held or has no row of the pull request - the
    hub's reader reads no facts and is never their cause - and also for a link the hub cannot tie (a repository outside
    the core list, a person's link, old rows) or of an unlisted repository: the device's cause is never dropped."""
    for read in (
        reads.Read(mapped=True, listed=True, reader="ok", pull_read=True),
        reads.Read(mapped=True, listed=True, reader="throttled", reader_reset_at=RESET),
        reads.Read(mapped=True, listed=True, reader="ok"),
        reads.NOT_TIED,
        reads.Read(mapped=True, listed=False),
    ):
        assert reads.reason_of(read, reads.Failure(**failure)) == (reason, detail)


def test_a_report_with_the_devices_failed_read_is_decided_shown_and_audited(checkpoints: Checkpoints) -> None:
    """`POST /v1/device/pr-watch` with `read_error` (the incident: the device's read of the facts with the spent
    shared installation failed, the hub's reader is fine and holds the pull request): `read_throttled` with the
    device's GitHub code, status, points and reset; the assignment asks for it (`read_errors`)."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session)
    failed = {"code": "rate_limited", "status": 403, "remaining": 0, "reset_at": HELD_RESET}
    [answer] = full(checkpoints, item("clean", auto_merge={"facts": None, "attempt": None, "read_error": failed}))
    assert (answer["state"], answer["reason"]) == ("waiting", "read_throttled")
    assert shown(checkpoints)["detail"] == {"source": "device", **failed}
    assert read_rows(checkpoints) == [
        {
            "event": "waiting",
            "reason": "read_throttled",
            "read_source": "device",
            "read_code": "rate_limited",
            "read_status": 403,
            "read_remaining": 0,
            "read_reset_at": HELD_RESET,
        }
    ]
    [assigned] = [entry for entry in watched(checkpoints)["items"] if entry["tag"] == TAG]
    assert assigned["auto_merge"]["read_errors"] is True
    # a runner before ADR-1316 P5 sends no cause: the device's read failed, cause not named
    assert decided(checkpoints, merge_item(None)) == waiting("read_failed")
    assert shown(checkpoints)["detail"] == {"source": "device"}


@pytest.mark.parametrize("tie", ["untied", "unlisted"])
def test_the_devices_failed_read_is_named_for_a_link_the_hub_cannot_tie_or_no_longer_lists(
    checkpoints: Checkpoints, tie: str
) -> None:
    """Review 1 of #1319 at a2afa61b: a link of a repository outside the core list, a person's link or old rows
    (`untied`: no involvement row ties it to a core pull request) and a link of an unlisted repository: the device's
    reported cause is the reason with its detail, not `not_tied` or `not_core` without one; without a cause they stay
    `not_tied` and `not_core`."""
    task, session, _identity = ready(checkpoints)
    if tie == "unlisted":
        core(checkpoints, task, session)
        checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET unlisted_at = now()")
    failed = {"code": "server_error", "status": 502, "remaining": 4200, "reset_at": HELD_RESET}
    [answer] = full(checkpoints, item("clean", auto_merge={"facts": None, "attempt": None, "read_error": failed}))
    assert (answer["state"], answer["reason"]) == ("waiting", "read_failed")
    assert shown(checkpoints)["detail"] == {"source": "device", **failed}
    assert read_rows(checkpoints)[-1]["read_source"] == "device"
    assert decided(checkpoints, merge_item(None)) == waiting("not_tied" if tie == "untied" else "not_core")
    assert shown(checkpoints)["detail"] == {}


@pytest.mark.parametrize(
    "auto_merge",
    [
        {"facts": facts(), "attempt": None, "read_error": {"code": "rate_limited"}},
        {"facts": None, "attempt": None, "read_error": {"code": "Rate Limited"}},
        {"facts": None, "attempt": None, "read_error": {"code": "rate_limited", "status": 600}},
        {"facts": None, "attempt": None, "read_error": {"code": "rate_limited", "remaining": -1}},
        {"facts": None, "attempt": None, "read_error": {"code": "rate_limited", "reset_at": "soon"}},
        {"facts": None, "attempt": None, "read_error": {"status": 403}},
        {"facts": None, "attempt": None, "read_error": {"code": "rate_limited", "message": "x"}},
    ],
    ids=["with-facts", "code", "status", "remaining", "reset", "no-code", "extra"],
)
def test_a_read_error_out_of_form_is_refused(checkpoints: Checkpoints, auto_merge: dict[str, Any]) -> None:
    ready(checkpoints)
    status, body = report(checkpoints, item("clean", auto_merge=auto_merge), extensions=NOT_CONTRACT)
    assert status == 400, body


def test_the_head_of_a_told_reason_is_the_last_head_the_hub_had_facts_of(checkpoints: Checkpoints) -> None:
    """A link the hub had facts of: a later report without facts is told with that head's key."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session, read=False)
    assert decided(checkpoints, merge_item(facts(guard="pending"))) == waiting("guard")
    [answer] = full(checkpoints, merge_item(None))
    assert (answer["tell"]["reason"], answer["tell"]["head_key"]) == ("not_read_yet", HEAD)
    assert events(checkpoints) == [("waiting", "guard", None), ("waiting", "not_read_yet", None)]
