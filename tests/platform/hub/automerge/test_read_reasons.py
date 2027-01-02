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

from agent_hub.automerge import reads, selfmerge, store
from agent_hub.crypto.ids import uuid7
from agent_hub.features import HUB_SELF_MERGE, Switches
from agent_hub.pulls import store as pulls
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_decision import (
    HEAD,
    decided,
    events,
    facts,
    full,
    merge_item,
    ready,
    reported,
    shown,
)
from tests.platform.hub.automerge.test_hubdecide import released
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import item, links, watched
from tests.platform.hub.contexts.test_pr_watch import report as watch_report
from tests.platform.hub.tasks.support import audit_rows

RESET = datetime(2026, 12, 15, 19, 13, 1, tzinfo=UTC)
FAILED_AT = datetime(2026, 12, 15, 18, 30, 30, tzinfo=UTC)
MESSAGE = "API rate limit exceeded for installation ID 1."


def core(
    checkpoints: Checkpoints,
    task: str,
    session: str,
    *,
    read: bool = True,
    reader: tuple[str, int | None, datetime | None] = ("ok", 60, None),
) -> pulls.Repo:
    """The link `TAG` in a listed core repository (`support.core`)."""
    return support.core(checkpoints, task, session, tag=TAG, read=read, reader=reader)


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
    """The incident's case: the reader of the link's core repository is held by GitHub's rate limit. The link waits
    `read_throttled` with the reset, GitHub's status and words and the points remaining; the audit row names the same
    without GitHub's words; the task is told once, with the detail; the same report again changes nothing, a new
    reset is audited but not told again."""
    task, session, _identity = ready(checkpoints)
    repo = core(checkpoints, task, session)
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
    and the budget then - also beside kept facts of the head, which are not decided on while the reader cannot read
    (`hubfacts.fresh`, Review 1 of #1325); once a reconciliation succeeded they decide as always and drop the
    detail."""
    task, session, _identity = ready(checkpoints)
    repo = core(checkpoints, task, session)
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
    assert decided(checkpoints, merge_item(facts(guard="pending"))) == waiting("read_failed")
    # a reconciliation of the repository succeeded (`pulls.write_repo` clears the failed read)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET read_failure = NULL, read_failure_status = NULL, read_failure_words = NULL,"
        " read_failure_at = NULL, read_failure_remaining = NULL, read_failure_reset_at = NULL"
    )
    assert decided(checkpoints, merge_item(facts(guard="pending"))) == waiting("guard")
    assert "detail" not in shown(checkpoints)  # absent with every other reason (contracts/changes/ADR-695.md)
    assert checkpoints.outbox.desk.rows("SELECT reason, reason_detail FROM hub.auto_merge_state") == [("guard", None)]


def test_a_stored_detail_of_the_devices_read_is_served_until_decided_again(checkpoints: Checkpoints) -> None:
    """Review 1 of #1325, defect 6: a hub of #1319 stored `read_failed` with `source` `device` (the device's failed
    read of the facts); the rows are kept (E-66) and served as stored - the contract keeps `device` for them -, and the
    next decision names the hub's own reason."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session)
    assert decided(checkpoints, merge_item(None)) == waiting("not_read_yet")
    checkpoints.outbox.desk.execute(
        "UPDATE hub.auto_merge_state SET reason = 'read_failed', reason_detail = '{\"source\": \"device\"}'"
    )
    found = shown(checkpoints)
    assert (found["reason"], found["detail"]) == ("read_failed", {"source": "device"})
    assert decided(checkpoints, merge_item(None)) == waiting("not_read_yet")
    assert shown(checkpoints)["detail"] == {}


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
    repo = core(checkpoints, task, session, reader=reader)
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
    # read, but no facts of its head built yet: still not read, without detail (the reader builds them next)
    [unbuilt] = full(checkpoints, merge_item(None))
    assert (unbuilt["reason"], unbuilt["tell"]) == ("not_read_yet", None)
    assert shown(checkpoints)["detail"] == {}
    # the hub's build of the facts failed: `read_failed` with the build's code (`hubfacts.keep`)
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, failure, built_at, source_read_at)"
        " SELECT id, 7, org_id, 'config_invalid', now(), now() FROM hub.core_repo"
    )
    [failed] = full(checkpoints, merge_item(None))
    assert (failed["reason"], failed["tell"]["detail"]) == ("read_failed", {"source": "hub", "code": "config_invalid"})
    assert [row["reason"] for row in read_rows(checkpoints)] == ["not_read_yet", "not_read_yet", "read_failed"]


def test_a_rate_limit_whose_hold_passed_is_no_failure_any_more(checkpoints: Checkpoints) -> None:
    """A recorded `rate_limited` while the reader is no longer throttled: its hold passed, the reader reads again, so
    it names the next step - here the facts of the head the hub has not built yet."""
    task, session, _identity = ready(checkpoints)
    repo = core(checkpoints, task, session)
    fail(checkpoints, repo, pulls.Failure("rate_limited", 429, None, None, None))
    assert decided(checkpoints, merge_item(None)) == waiting("not_read_yet")
    assert shown(checkpoints)["detail"] == {}


def test_a_link_of_an_unlisted_repository_is_not_core(checkpoints: Checkpoints) -> None:
    """A repository removed from the core list keeps its rows (E-66), and its links are `not_core` (owner decision
    D-2 of ADR-1316 pending: no fallback)."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session)
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET unlisted_at = now()")
    assert decided(checkpoints, merge_item(None)) == waiting("not_core")
    assert shown(checkpoints)["detail"] == {}


def test_a_link_of_a_repository_read_only_for_the_overview_is_not_core(checkpoints: Checkpoints) -> None:
    """A repository the hub reads only for the overview of ADR-1516 (`coordinated` false, for example one moved from
    `core_repos.json` into the setting) is no core repository for auto-merge, like an unlisted one."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session)
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET coordinated = false")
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
        support.SEALED,
    )
    # the report straight to the hub: `full` would tie the link to the test's core pull request (`support.kept_facts`)
    status, body = watch_report(checkpoints, merge_item(None))
    assert status == 200, body
    answer = body["items"][0]["auto_merge"]
    assert (answer["state"], answer["reason"]) == ("waiting", "not_tied")
    assert answer["tell"] == {
        "event": "waiting",
        "reason": "not_tied",
        "code": None,
        "head_key": None,
        "head_sha": None,
        "detail": {},
    }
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
        (reads.Read(mapped=True, listed=True, reader="ok", pull_read=True), "not_read_yet", {}),
        (
            reads.Read(mapped=True, listed=True, reader="ok", pull_read=True, build_failure="moved"),
            "read_failed",
            {"source": "hub", "code": "moved"},
        ),
        (
            reads.Read(mapped=True, listed=True, reader="ok", failure="timeout", failure_at=FAILED_AT, pull_read=True),
            "read_failed",
            {"source": "hub", "code": "timeout", "at": "2026-12-15T18:30:30.000Z"},
        ),
    ],
    ids=["unmapped", "unlisted", "no-app", "read-error", "held", "unread-pull", "unbuilt", "build-failed", "timeout"],
)
def test_the_first_rule_that_applies_names_the_reason(read: reads.Read, reason: str, detail: dict[str, Any]) -> None:
    """`reads.reason_of`, every rule of its module docstring in its order."""
    assert reads.reason_of(read) == (reason, detail)


def test_an_older_devices_read_error_is_taken_in_its_form_and_ignored(checkpoints: Checkpoints) -> None:
    """#1319 (Review 1 at a2afa61b) let a device report why its read of the facts failed (`read_error`). The hub of
    ADR-1316 P5 builds the facts itself, so a device's read is no cause of missing facts: an older runner's
    `read_error` is taken in its form and ignored, the reason is the hub's own (here: no build of the head yet), and
    the assignment no longer asks for it (`read_errors` absent)."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session)
    failed = {"code": "rate_limited", "status": 403, "remaining": 0, "reset_at": "2026-12-15T19:13:01.000Z"}
    status, body = watch_report(
        checkpoints, item("clean", auto_merge={"facts": None, "attempt": None, "read_error": failed})
    )
    assert status == 200, body
    answer = body["items"][0]["auto_merge"]
    assert (answer["state"], answer["reason"]) == ("waiting", "not_read_yet")
    assert shown(checkpoints)["detail"] == {}
    [assigned] = [entry for entry in watched(checkpoints)["items"] if entry["tag"] == TAG]
    assert "read_errors" not in assigned["auto_merge"]


@pytest.mark.parametrize(
    "auto_merge",
    [
        {"facts": reported(), "attempt": None, "read_error": {"code": "rate_limited"}},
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
    status, body = watch_report(checkpoints, item("clean", auto_merge=auto_merge), extensions=NOT_CONTRACT)
    assert status == 400, body


def test_the_head_of_a_told_reason_is_the_last_head_the_hub_had_facts_of(checkpoints: Checkpoints) -> None:
    """A link the hub had facts of: a later report without facts is told with that head's key."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session)
    assert decided(checkpoints, merge_item(facts(guard="pending"))) == waiting("guard")
    [answer] = full(checkpoints, merge_item(None))
    assert (answer["tell"]["reason"], answer["tell"]["head_key"]) == ("not_read_yet", HEAD)
    assert events(checkpoints) == [("waiting", "guard", None), ("waiting", "not_read_yet", None)]


def test_the_condition_named_without_facts_is_audited_once_per_change(checkpoints: Checkpoints) -> None:
    """ADR-2939: the reader's row names the missing condition before the facts are fresh. Each new one is audited - the
    fresh facts that confirm it audit only what differs from the shown reason -, and the task is not told of it."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session)
    desk = checkpoints.outbox.desk
    selfmerge.bind(Switches("dev", frozenset({HUB_SELF_MERGE})))
    try:
        named = []
        for ci, mergeable in (("pending", "clean"), ("pending", "clean"), ("success", "conflict")):
            desk.execute(
                "UPDATE hub.core_pull SET draft = false, review1_on_head = true, review1_result = 'no_defect',"
                " review2_on_head = true, review2_result = 'no_defect', ci = %s, mergeable = %s,"
                " mergeable_current = true",
                ci,
                mergeable,
            )
            [answer] = full(checkpoints, merge_item(None))
            assert answer["tell"] is None
            named.append(answer["reason"])
    finally:
        selfmerge.bind(Switches("prd"))
    assert named == ["checks", "checks", "not_mergeable"]
    assert read_rows(checkpoints) == [
        {"event": "waiting", "reason": "checks"},
        {"event": "waiting", "reason": "not_mergeable"},
    ]


def too_old(checkpoints: Checkpoints) -> None:
    """The kept facts of the head are older than the hub decides on (`hubfacts.fresh`); the head is the same."""
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 day'")


def again(checkpoints: Checkpoints) -> dict[str, Any]:
    """The answer to a report on the facts as they are kept (`full` would write them anew)."""
    status, body = watch_report(checkpoints, item("clean", auto_merge={"attempt": None}))
    assert status == 200, body
    return dict(body["items"][0]["auto_merge"])


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"rules_files": "only"}, "rules_release"),
        ({"rules_files": "mixed"}, "rules_mixed"),
        ({"protected": True}, "protected_path"),
    ],
    ids=["rules-documents", "mixed", "protected"],
)
def test_what_the_files_of_a_head_hold_stays_named_while_its_facts_are_only_too_old(
    checkpoints: Checkpoints, changes: dict[str, Any], reason: str
) -> None:
    """Red on the old state: every pause between two builds turned the reason into `not_read_yet` and back, each time
    with an audit row and a notice, so nobody saw that the pull request waits for a person. The files of one head do not
    change, so the reason stays; a new head ends it. Nothing is ordered without fresh facts."""
    ready(checkpoints)
    assert decided(checkpoints, merge_item(facts(**changes))) == waiting(reason)
    rows = read_rows(checkpoints)
    too_old(checkpoints)
    for _ in range(2):
        found = again(checkpoints)
        assert (found["state"], found["reason"], found["attempt"], found["tell"]) == ("waiting", reason, None, None)
    assert (shown(checkpoints)["reason"], read_rows(checkpoints)) == (reason, rows)
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
    # another head: nothing the hub knew of the old one speaks of it
    assert decided(checkpoints, merge_item(None)) == waiting("not_read_yet")


def test_a_reason_of_no_file_gives_way_while_the_facts_are_too_old(checkpoints: Checkpoints) -> None:
    """The bound of the one before: whatever else held the head may have changed since."""
    ready(checkpoints)
    assert decided(checkpoints, merge_item(facts(guard="pending"))) == waiting("guard")
    too_old(checkpoints)
    assert again(checkpoints)["reason"] == "not_read_yet"


def test_the_release_of_the_head_ends_the_wait_for_it_before_the_next_build(checkpoints: Checkpoints) -> None:
    """The link names the head to release (`auto_merge_held`) also while its facts are too old. An admin's release of
    another head changes nothing; that of exactly this head ends the reason at once, though a merge still waits for
    fresh facts."""
    ready(checkpoints)
    assert decided(checkpoints, merge_item(facts(rules_files="only"))) == waiting("rules_release")
    too_old(checkpoints)
    released(checkpoints, "e" * 40)
    assert again(checkpoints)["reason"] == "rules_release"
    [row] = [entry for entry in links(checkpoints) if entry["tag"] == TAG]
    assert row["auto_merge_held"] == {"kind": "rules_release", "head_sha": support.sha_of(HEAD)}
    released(checkpoints)
    found = again(checkpoints)
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "not_read_yet", None)
    [row] = [entry for entry in links(checkpoints) if entry["tag"] == TAG]
    assert "auto_merge_held" not in row
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_a_members_pull_request_waits_for_a_person_with_and_without_facts(checkpoints: Checkpoints) -> None:
    """The row names `not_admin` first, as the facts do, so the reason stays the same between two builds and is audited
    once; a person's merge order lifts it there too."""
    task, session, _identity = ready(checkpoints)
    core(checkpoints, task, session)
    support.by_admin(checkpoints, task, admin=False)
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET draft = false, ci = 'pending'")
    selfmerge.bind(Switches("dev", frozenset({HUB_SELF_MERGE})))
    try:
        assert [full(checkpoints, merge_item(None))[0]["reason"] for _ in range(2)] == ["not_admin", "not_admin"]
    finally:
        selfmerge.bind(Switches("prd"))
    assert read_rows(checkpoints) == [{"event": "waiting", "reason": "not_admin"}]
