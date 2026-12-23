"""The mirror's checks, statuses, workflow runs and jobs on a real PostgreSQL (ADR-2032 S4, `agent_hub.ghmirror.checks`,
`.checkstore` and `.ci`; plan section 8 "S4").

The payloads are written in GitHub's documented shape (webhook-facts.md tables E and F), with the invented repository of
`support.double`. Every sequence is applied in every order of its deliveries and over both kinds of hook and must end in
the same rows (plan section 5.2); the order rules of section 4.1, a re-run with a new attempt, a fork's check without a
pull request, the different actions of the two hook kinds (caps 9 and 10), the derived CI state of a head and what a
consumer reads of it (`unknown` while missing or not current) and the rebuild are each checked."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.ghmirror import ci, cli, projector, rebuild
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.ghmirror.support import (
    APP_HOOK,
    INSTALLATION,
    MARKER,
    Connection,
    Sent,
    one,
    stored,
)

NOW = FIXED_NOW
REPO_ID = 7
HEAD = "a" * 40
FORK_HEAD = "f" * 40
ACTIONS_APP = 15368
REPOSITORY = {
    "repository": {
        "id": REPO_ID,
        "name": "Mirror",
        "full_name": "Invented-Org/Mirror",
        "owner": {"login": "Invented-Org", "id": 70, "type": "Organization"},
        "updated_at": "2026-12-01T00:00:00Z",
    },
    "organization": {"login": "Invented-Org", "id": 70},
    "sender": {"login": "dev-one", "id": 5, "type": "User"},
}


def at(minute: int) -> str:
    return (datetime(2026, 12, 23, 10, 0, tzinfo=UTC) + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z")


def run(
    run_id: int,
    status: str,
    minute: int,
    *,
    conclusion: str | None = None,
    name: str = "lint",
    sha: str = HEAD,
    action: str | None = None,
    app: int = ACTIONS_APP,
    pulls: tuple[int, ...] = (12,),
) -> dict[str, Any]:
    """A `check_run` payload; its output holds a text the mirror must not keep."""
    completed = status == "completed"
    return {
        "action": action or ("completed" if completed else "created"),
        "check_run": {
            "id": run_id,
            "name": name,
            "head_sha": sha,
            "status": status,
            "conclusion": conclusion if completed else None,
            "started_at": at(minute - 1 if completed else minute),
            "completed_at": at(minute) if completed else None,
            "app": {"id": app, "slug": "github-actions" if app == ACTIONS_APP else "invented-app"},
            "check_suite": {"id": 500, "updated_at": at(minute)},
            "output": {"title": MARKER, "summary": MARKER, "text": MARKER, "annotations_count": 2},
            "pull_requests": [{"number": number, "id": 1200 + number} for number in pulls],
        },
        **REPOSITORY,
    }


def suite(status: str, minute: int, *, conclusion: str | None = None, action: str = "completed") -> dict[str, Any]:
    return {
        "action": action,
        "check_suite": {
            "id": 500,
            "head_sha": HEAD,
            "head_branch": "feature",
            "status": status,
            "conclusion": conclusion,
            "updated_at": at(minute),
            "created_at": at(0),
            "latest_check_runs_count": 2,
            "app": {"id": ACTIONS_APP, "slug": "github-actions"},
            "pull_requests": [{"number": 12, "id": 1212}],
        },
        **REPOSITORY,
    }


def status(status_id: int, state: str, minute: int, *, context: str = "agent/hub") -> dict[str, Any]:
    return {
        "id": status_id,
        "sha": HEAD,
        "context": context,
        "state": state,
        "description": MARKER,
        "target_url": f"https://example.invalid/{MARKER}",
        "created_at": at(minute),
        "updated_at": at(minute),
        "commit": {"sha": HEAD, "commit": {"message": MARKER}},
        **REPOSITORY,
    }


def workflow_run(
    attempt: int, action: str, minute: int, *, conclusion: str | None = None, fork: bool = False
) -> dict[str, Any]:
    status_of = {"requested": "queued", "in_progress": "in_progress", "completed": "completed"}[action]
    return {
        "action": action,
        "workflow_run": {
            "id": 900,
            "run_attempt": attempt,
            "run_number": 31,
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "workflow_id": 90,
            "event": "pull_request",
            "head_sha": FORK_HEAD if fork else HEAD,
            "head_branch": "feature",
            "head_repository": {"id": 8 if fork else REPO_ID},
            "check_suite_id": 500,
            "status": status_of,
            "conclusion": conclusion,
            "created_at": at(0),
            "run_started_at": at(minute),
            "updated_at": at(minute),
            "actor": {"login": "dev-one", "id": 5},
            "triggering_actor": {"login": "dev-one", "id": 5},
            "pull_requests": [] if fork else [{"number": 12, "id": 1212}],
        },
        **REPOSITORY,
    }


def job(job_id: int, attempt: int, action: str, minute: int, *, conclusion: str | None = None) -> dict[str, Any]:
    status_of = {"queued": "queued", "in_progress": "in_progress", "completed": "completed"}[action]
    return {
        "action": action,
        "workflow_job": {
            "id": job_id,
            "run_id": 900,
            "run_attempt": attempt,
            "head_sha": HEAD,
            "head_branch": "feature",
            "name": "lint",
            "workflow_name": "CI",
            "status": status_of,
            "conclusion": conclusion,
            "created_at": at(minute - 2),
            "started_at": at(minute - 1) if action != "queued" else None,
            "completed_at": at(minute) if action == "completed" else None,
            "check_run_url": f"https://api.github.invalid/repos/invented-org/mirror/check-runs/{job_id + 1}",
            "steps": [{"name": MARKER, "number": 1}],
        },
        **REPOSITORY,
    }


def doubled(sent: list[Sent]) -> list[Sent]:
    """Each delivery once through the organization's webhook and once through the App's."""
    found: list[Sent] = []
    for item in sent:
        found.append(item)
        payload = {**item.payload, "installation": {"id": INSTALLATION}}
        found.append(Sent(item.event, payload, APP_HOOK))
    return found


def project_all(writer: Connection, now: datetime = NOW) -> list[projector.Step]:
    steps: list[projector.Step] = []
    while (step := projector.project_one(writer, now, checks_on=True)) is not None:
        steps.append(step)
    return steps


def deliver(writer: Connection, sent: list[Sent], now: datetime = NOW) -> list[projector.Step]:
    for item in sent:
        stored(writer, item, now)
    return project_all(writer, now)


MIRROR = {
    "gh_check_suite": "SELECT id, repository_id, head_sha, head_ref, app_id, app_slug, status, conclusion,"
    " pull_numbers, runs_count, created_at, fact_digest, as_of, source FROM hub.gh_check_suite ORDER BY id",
    "gh_check_run": "SELECT id, repository_id, head_sha, name, suite_id, app_id, app_slug, status, conclusion,"
    " started_at, completed_at, pull_numbers, annotations, fact_digest, as_of, source FROM hub.gh_check_run"
    " ORDER BY id",
    "gh_status": "SELECT repository_id, sha, context, id, state, created_at, fact_digest,"
    " as_of, source FROM hub.gh_status ORDER BY repository_id, sha, context",
    "gh_workflow_run": "SELECT id, attempt, repository_id, head_sha, head_ref, head_repository_id, workflow_id, name,"
    " workflow_file, trigger_event, run_number, check_suite_id, status, conclusion, pull_numbers, actor_login,"
    " triggering_login, created_at, run_started_at, fact_digest, as_of, source FROM hub.gh_workflow_run"
    " ORDER BY id, attempt",
    "gh_workflow_job": "SELECT id, run_id, attempt, repository_id, head_sha, head_ref, name, workflow_name,"
    " check_run_id, status, conclusion, created_at, started_at, completed_at, fact_digest, as_of, source"
    " FROM hub.gh_workflow_job ORDER BY id",
    "gh_ci_head": "SELECT repository_id, head_sha, ci, ci_counts, runs, statuses, unsettled, as_of"
    " FROM hub.gh_ci_head ORDER BY repository_id, head_sha",
    "open_reasons": "SELECT kind, object_id, repository_id, cause, detail FROM hub.gh_sync_reason"
    " WHERE closed_at IS NULL ORDER BY kind, object_id, cause",
}
"""S4's rows without what depends on the order of arrival (`seq`, `written_at`)."""


def mirror(writer: Connection) -> dict[str, list[tuple[Any, ...]]]:
    return {name: [tuple(row) for row in writer.execute(query).fetchall()] for name, query in MIRROR.items()}


def in_order(writer: Connection, sent: list[Sent]) -> dict[str, list[tuple[Any, ...]]]:
    with writer.transaction(force_rollback=True):
        deliver(writer, sent)
        return mirror(writer)


def life() -> list[Sent]:
    """One head's checks: a run created and completed, a second run of the same name that fails and its re-run (a new
    run) that passes, a suite requested and completed, a status pending then passing, a workflow run's three actions
    and its job's."""
    return [
        Sent("check_run", run(1, "queued", 1)),
        Sent("check_run", run(1, "in_progress", 2)),
        Sent("check_run", run(1, "completed", 3, conclusion="success")),
        Sent("check_run", run(2, "completed", 4, conclusion="failure", name="test")),
        Sent("check_run", run(3, "completed", 6, conclusion="success", name="test", action="rerequested")),
        Sent("check_suite", suite("queued", 1, action="requested")),
        Sent("check_suite", suite("completed", 6, conclusion="success")),
        Sent("status", status(70, "pending", 1)),
        Sent("status", status(71, "success", 5)),
        Sent("workflow_run", workflow_run(1, "requested", 1)),
        Sent("workflow_run", workflow_run(1, "in_progress", 2)),
        Sent("workflow_run", workflow_run(1, "completed", 6, conclusion="success")),
        Sent("workflow_job", job(40, 1, "queued", 2)),
        Sent("workflow_job", job(40, 1, "completed", 5, conclusion="success")),
    ]


def test_a_head_s_life_ends_in_its_rows_and_ci_state(writer: Connection) -> None:
    rows = in_order(writer, life())
    assert [(row[0], row[7], row[8]) for row in rows["gh_check_run"]] == [
        (1, "completed", "success"),
        (2, "completed", "failure"),
        (3, "completed", "success"),
    ]
    assert rows["gh_check_run"][0][11:13] == ([12], 2)
    assert [(row[6], row[7], row[8]) for row in rows["gh_check_suite"]] == [("completed", "success", [12])]
    assert [(row[2], row[3], row[4]) for row in rows["gh_status"]] == [("agent/hub", 71, "success")]
    assert [(row[0], row[1], row[9], row[12]) for row in rows["gh_workflow_run"]] == [
        (900, 1, "pull_request", "completed")
    ]
    assert [(row[0], row[8], row[9], row[10]) for row in rows["gh_workflow_job"]] == [(40, 41, "completed", "success")]
    # the newest run of each App and name and the status: lint, the re-run of test and agent/hub
    assert [row[2:7] for row in rows["gh_ci_head"]] == [("success", {"success": 3}, 2, 1, 0)]
    assert rows["open_reasons"] == []


def test_every_order_of_a_head_s_life_over_both_hooks_ends_in_the_same_rows(writer: Connection) -> None:
    sent = life()
    expected = in_order(writer, sent)
    assert in_order(writer, doubled(sent)) == expected
    assert in_order(writer, list(reversed(doubled(sent)))) == expected
    for family in ("check_run", "status", "workflow_run", "workflow_job", "check_suite"):
        own = [item for item in sent if item.event == family]
        for order in itertools.permutations(own):
            assert in_order(writer, list(order)) == in_order(writer, own), family


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        (
            run(1, "completed", 3, conclusion="success"),
            run(1, "in_progress", 9),
        ),  # a higher rank wins over a later time
        (run(1, "in_progress", 2), run(1, "queued", 2)),
    ],
)
def test_a_run_s_rank_never_goes_back(writer: Connection, older: dict[str, Any], newer: dict[str, Any]) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", older), Sent("check_run", newer)])
        assert one(writer, "SELECT status FROM hub.gh_check_run WHERE id = 1") == (older["check_run"]["status"],)


def test_a_suite_follows_its_time_so_a_rerequest_resets_it(writer: Connection) -> None:
    rerequested = suite("queued", 9, action="rerequested")
    for order in ([suite("completed", 6, conclusion="failure"), rerequested], [rerequested, suite("completed", 6)]):
        with writer.transaction(force_rollback=True):
            deliver(writer, [Sent("check_suite", payload) for payload in order])
            assert one(writer, "SELECT status, conclusion FROM hub.gh_check_suite") == ("queued", None)


def test_a_status_follows_github_s_status_id_and_closes_the_reasons_of_the_one_it_replaced(writer: Connection) -> None:
    for order in (
        [status(71, "success", 5), status(70, "failure", 9)],
        [status(70, "failure", 9), status(71, "success", 5)],
    ):
        with writer.transaction(force_rollback=True):
            deliver(writer, [Sent("status", payload) for payload in order])
            assert one(writer, "SELECT id, state FROM hub.gh_status") == (71, "success")
    with writer.transaction(force_rollback=True):
        tied = status(70, "failure", 5)
        deliver(writer, [Sent("status", status(70, "success", 5)), Sent("status", tied)])
        assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason WHERE closed_at IS NULL") == (1,)
        assert one(writer, "SELECT unsettled FROM hub.gh_ci_head") == (1,)
        deliver(writer, [Sent("status", status(72, "success", 6))])
        assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason WHERE closed_at IS NULL") == (0,)
        assert one(writer, "SELECT unsettled, ci FROM hub.gh_ci_head") == (0, "success")


def test_a_re_run_is_a_new_attempt_beside_the_earlier_one(writer: Connection) -> None:
    sent = [
        Sent("workflow_run", workflow_run(1, "completed", 3, conclusion="failure")),
        Sent("workflow_job", job(40, 1, "completed", 3, conclusion="failure")),
        Sent("workflow_run", workflow_run(2, "requested", 4)),
        Sent("workflow_run", workflow_run(2, "completed", 6, conclusion="success")),
        Sent("workflow_job", job(41, 2, "completed", 6, conclusion="success")),
    ]
    for order in itertools.permutations(sent):
        rows = in_order(writer, list(order))
        assert [(row[1], row[12], row[13]) for row in rows["gh_workflow_run"]] == [
            (1, "completed", "failure"),
            (2, "completed", "success"),
        ]
        assert [(row[0], row[2], row[10]) for row in rows["gh_workflow_job"]] == [
            (40, 1, "failure"),
            (41, 2, "success"),
        ]


def test_a_fork_s_check_names_no_pull_request_and_is_joined_by_its_head(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(5, "completed", 3, conclusion="success", sha=FORK_HEAD, pulls=()))])
        assert one(writer, "SELECT pull_numbers FROM hub.gh_check_run WHERE id = 5") == ([],)
        assert one(writer, "SELECT ci FROM hub.gh_ci_head WHERE head_sha = %s", FORK_HEAD) == ("success",)


def test_both_hook_kinds_bring_their_own_actions_and_end_in_the_same_rows(writer: Connection) -> None:
    """Caps 9 and 10: an organization's webhook brings `check_suite` `completed` and `check_run` `created` and
    `completed` only; the App's also `requested`, `rerequested` and `requested_action`."""
    organization = [
        Sent("check_run", run(1, "queued", 1)),
        Sent("check_run", run(1, "completed", 3, conclusion="success")),
        Sent("check_suite", suite("completed", 3, conclusion="success")),
    ]
    app_only = [
        Sent("check_suite", {**suite("queued", 1, action="requested"), "installation": {"id": INSTALLATION}}, APP_HOOK),
        Sent("check_run", {**run(1, "completed", 3, conclusion="success", action="requested_action")}, APP_HOOK),
    ]
    expected = in_order(writer, organization)
    for order in itertools.permutations(organization + app_only):
        assert in_order(writer, list(order)) == expected


def test_an_unknown_status_is_a_missing_field_and_an_unknown_action_is_skipped(writer: Connection) -> None:
    strange = run(1, "completed", 3, conclusion="success")
    strange["check_run"] = {**strange["check_run"], "status": "parked"}
    with writer.transaction(force_rollback=True):
        steps = deliver(writer, [Sent("check_run", strange), Sent("check_run", run(2, "queued", 1, action="moved"))])
        assert [(step.outcome, step.name) for step in steps] == [
            ("failed", "check_run"),
            ("skipped", "check_run.moved"),
        ]
        assert one(writer, "SELECT kind, object_id, cause, detail FROM hub.gh_sync_reason") == (
            "check_run",
            1,
            "field_missing",
            "check_run.status",
        )


def test_with_the_switch_off_the_events_are_skipped_as_before(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        for item in life():
            stored(writer, item, NOW)
        steps = []
        while (step := projector.project_one(writer, NOW)) is not None:
            steps.append(step)
        assert {step.outcome for step in steps} == {"skipped"}
        for table in ("gh_check_run", "gh_status", "gh_ci_head"):
            assert one(writer, f"SELECT count(*) FROM hub.{table}") == (0,), table


def test_no_text_is_a_column(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, life())
        for table in ("gh_check_suite", "gh_check_run", "gh_status", "gh_workflow_run", "gh_workflow_job"):
            for row in writer.execute(f"SELECT t::text FROM hub.{table} t").fetchall():
                assert MARKER not in row[0], table


def test_a_rebuild_ends_in_the_rows_the_projector_wrote(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rebuild, "BATCH", 2)
    with writer.transaction():
        deliver(writer, doubled(life()))
    before = mirror(writer)
    with writer.transaction():
        cli.request_rebuild(writer, NOW)
    steps = project_all(writer)
    cleared = {step.name for step in steps if step.outcome == "rebuild"}
    assert {"gh_check_suite", "gh_check_run", "gh_status", "gh_workflow_run", "gh_workflow_job"} <= cleared
    assert mirror(writer) == before


def head_ci(writer: Connection, sha: str = HEAD, now: datetime = NOW, *, enabled: bool = True) -> ci.HeadCi:
    return ci.head_ci(writer, REPO_ID, sha, now, enabled=enabled)


def test_a_consumer_reads_the_ci_state_of_a_head_with_its_time(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, life())
        found = head_ci(writer)
        assert (found.state, found.counts, found.reasons) == ("success", {"success": 3}, ())
        assert found.as_of == datetime(2026, 12, 23, 10, 6, tzinfo=UTC)
        assert head_ci(writer, HEAD.upper()).state == "success"


def test_a_failing_or_pending_head_is_never_green(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(1, "completed", 3, conclusion="failure"))])
        assert head_ci(writer).state == "failure"
        deliver(writer, [Sent("status", status(70, "pending", 4))])
        assert head_ci(writer).state == "failure"
        deliver(writer, [Sent("check_run", run(2, "completed", 5, conclusion="success"))])  # a re-run of lint
        assert (head_ci(writer).state, head_ci(writer).counts) == ("pending", {"success": 1, "pending": 1})


@pytest.mark.parametrize(
    ("case", "reasons"),
    [
        ("not_held", ("not_held",)),
        ("switch_off", ("switch_off",)),
        ("unsettled", ("unsettled",)),
        ("projector_behind", ("projector_behind",)),
        ("rebuilding", ("rebuilding",)),
    ],
)
def test_missing_or_outdated_data_is_unknown(writer: Connection, case: str, reasons: tuple[str, ...]) -> None:
    """E-93: a fact that is missing or not current is `unknown` with its reason, never green."""
    with writer.transaction(force_rollback=True):
        if case != "not_held":
            deliver(writer, [Sent("status", status(70, "success", 5))])
        now, enabled = NOW, case != "switch_off"
        if case == "unsettled":  # a second fact of the same status ID at the same time: a tie
            deliver(writer, [Sent("status", status(70, "failure", 5))])
        if case == "projector_behind":
            stored(writer, Sent("status", status(71, "failure", 6)), NOW)
            now = NOW + timedelta(seconds=ci.LAG_SECONDS + 1)
        if case == "rebuilding":
            cli.request_rebuild(writer, NOW)
        found = head_ci(writer, now=now, enabled=enabled)
        assert (found.state, found.reasons) == ("unknown", reasons)


def test_a_delivery_that_waits_less_than_the_lag_leaves_the_state_current(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("status", status(70, "success", 5))])
        stored(writer, Sent("status", status(71, "failure", 6)), NOW)
        assert head_ci(writer, now=NOW + timedelta(seconds=ci.LAG_SECONDS)).state == "success"


def test_the_consumer_s_switches_are_both_needed() -> None:
    class Features:
        def __init__(self, *on: str) -> None:
            self.on = set(on)

        def enabled(self, name: str) -> bool:
            return name in self.on

    assert ci.enabled(Features("github_mirror", "github_mirror_checks_model"))
    assert not ci.enabled(Features("github_mirror_checks_model"))
    assert not ci.enabled(Features("github_mirror"))
