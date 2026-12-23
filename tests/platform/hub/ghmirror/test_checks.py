"""The mirror's checks, statuses, workflow runs and jobs on a real PostgreSQL (ADR-2032 S4, `agent_hub.ghmirror.checks`,
`.checkstore` and `.checkcompare`; plan section 8 "S4").

The payloads are written in GitHub's documented shape (webhook-facts.md tables E and F), with the invented repository of
`support.double`. Every sequence is applied in every order of its deliveries and over both kinds of hook and must end in
the same rows (plan section 5.2); the order rules of section 4.1, a re-run with a new attempt, a fork's check without a
pull request, the different actions of the two hook kinds (caps 9 and 10), the derived CI state of a head, the
rebuild, the comparison with the pull reader's rows and the answers to V1, V4 and V5 are each checked."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.ghmirror import checkcompare, checks, cli, compare, projector, rebuild
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.ghmirror.support import (
    APP_HOOK,
    INSTALLATION,
    MARKER,
    ORG_HOOK,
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
OWN_APP = 777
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
    "gh_status": "SELECT repository_id, sha, context, id, state, sender_id, sender_login, created_at, fact_digest,"
    " as_of, source FROM hub.gh_status ORDER BY repository_id, sha, context",
    "gh_workflow_run": "SELECT id, attempt, repository_id, head_sha, head_ref, head_repository_id, workflow_id, name,"
    " workflow_file, trigger_event, run_number, check_suite_id, status, conclusion, pull_numbers, actor_login,"
    " triggering_login, created_at, run_started_at, fact_digest, as_of, source FROM hub.gh_workflow_run"
    " ORDER BY id, attempt",
    "gh_workflow_job": "SELECT id, run_id, attempt, repository_id, head_sha, head_ref, name, workflow_name,"
    " check_run_id, status, conclusion, created_at, started_at, completed_at, fact_digest, as_of, source"
    " FROM hub.gh_workflow_job ORDER BY id",
    "gh_ci_head": "SELECT repository_id, head_sha, ci, ci_counts, ci_all, runs, statuses, unsettled, as_of"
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
    assert [row[2:8] for row in rows["gh_ci_head"]] == [("success", {"success": 3}, "failure", 2, 1, 0)]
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


def _hooks(writer: Connection) -> None:
    writer.execute(
        "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, kind, app_id) VALUES"
        " (%s, 'invented-org', %s, %s, %s, 'owner', NULL), (%s, 'invented-org', %s, %s, %s, 'app', %s)",
        (ORG_HOOK, b"\x01" * 32, NOW, UUID(int=1), APP_HOOK, b"\x02" * 32, NOW, UUID(int=1), OWN_APP),
    )


def test_the_answers_to_v1_v4_and_v5_are_counted_from_the_deliveries(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        _hooks(writer)
        deliver(
            writer,
            [
                Sent("check_run", run(1, "completed", 3, conclusion="success")),
                Sent("check_run", run(2, "completed", 3, conclusion="success", app=OWN_APP), APP_HOOK),
                Sent("check_run", run(3, "completed", 3, conclusion="success", app=99), APP_HOOK),
                Sent("workflow_run", workflow_run(2, "completed", 6, conclusion="success")),
                Sent("workflow_run", workflow_run(1, "completed", 6, conclusion="success", fork=True)),
                Sent("workflow_job", job(40, 1, "completed", 5, conclusion="success")),
            ],
        )
        found = {
            str(name): int(count)
            for name, count in writer.execute(
                "SELECT name, count FROM hub.gh_count WHERE outcome = 'answer'"
            ).fetchall()
        }
    assert found == {
        "v1.owner.completed.actions": 1,
        "v1.app.completed.own": 1,
        "v1.app.completed.other": 1,
        "v4.workflow_run.completed.later": 1,
        "v4.workflow_run.completed.first": 1,
        "v5.same.pull_request.with_pulls": 1,
        "v5.fork.pull_request.without_pulls": 1,
        "v4.workflow_job.completed.first": 1,
    }


ORG = UUID("01a2a000-0000-7000-8000-0000000000d0")
CORE_REPO = UUID("01a2a000-0000-7000-8000-000000000001")


def _reader(
    writer: Connection, ci: str, counts: dict[str, int], checks_of: list[tuple[str, str, str, str | None, int]]
) -> None:
    """The pull reader's rows of the head: the repository, the pull request with its CI and its checks."""
    writer.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, 'invented-org/mirror', %s)",
        (CORE_REPO, ORG, NOW),
    )
    writer.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, ci, ci_counts, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (%s, %s, %s, 12, 'Invented', 'dev-one', false, '{}', 'open', 'develop', 'feature', %s, %s, %s, %s,"
        " %s, 'waiting', true, false, false, %s, 'reconcile')",
        (UUID(int=12), ORG, CORE_REPO, HEAD, NOW, NOW, ci, Jsonb(counts), NOW),
    )
    for index, (kind, name, state, conclusion, github_id) in enumerate(checks_of):
        writer.execute(
            "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id,"
            " updated_at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (UUID(int=100 + index), ORG, CORE_REPO, HEAD, kind, name, state, conclusion, github_id, NOW, NOW),
        )


def _results(writer: Connection) -> dict[str, list[tuple[str, list[str]]]]:
    for subject in ("check", "ci"):
        compare.compare_page(writer, subject, NOW)
    rows = writer.execute("SELECT subject, cause, fields FROM hub.gh_compare ORDER BY subject, id").fetchall()
    found: dict[str, list[tuple[str, list[str]]]] = {}
    for subject, cause, fields in rows:
        found.setdefault(str(subject), []).append((str(cause), list(fields)))
    return found


def test_the_comparison_counts_each_difference_by_its_cause(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, life())
        _reader(
            writer,
            "success",
            {"success": 3},
            [
                ("check_run", "lint", "completed", "success", 1),  # equal
                ("check_run", "test", "in_progress", None, 2),  # the mirror holds its completion: core_behind
                ("status", "agent/hub", "completed", "failure", 72),  # a newer status the mirror lacks: mirror_behind
                ("check_suite", "GitHub Actions", "completed", "success", 500),  # equal
                ("check_run", "deploy", "completed", "success", 99),  # no delivery of it: not_projected
            ],
        )
        found = _results(writer)
        assert found["check"] == [
            ("equal", []),
            ("core_behind", ["status", "conclusion"]),
            ("mirror_behind", ["conclusion"]),
            ("equal", []),
            ("not_projected", []),
        ]
        assert found["ci"] == [("equal", [])]
        rows = writer.execute("SELECT name, count FROM hub.gh_count WHERE outcome = 'check'").fetchall()
        counted = {str(name): int(count) for name, count in rows}
        assert counted == {"core_behind": 1, "mirror_behind": 1, "not_projected": 1}


def test_the_ci_comparison_tells_the_rule_of_every_run_apart(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, life())
        _reader(writer, "failure", {"success": 3, "failure": 1}, [])
        assert _results(writer)["ci"] == [("rule_all", ["ci", "ci_counts"])]


def test_a_head_without_a_delivered_check_is_not_projected_unless_the_reader_has_none(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        _reader(writer, "pending", {"pending": 1}, [])
        writer.execute(
            "INSERT INTO hub.gh_repo (id, owner_id, owner_login, full_name, private, fork, archived, fact_digest, seq,"
            " as_of, written_at, source) VALUES (7, 70, 'invented-org', 'invented-org/mirror', false, false, false,"
            " %s, 1, %s, %s, 'delivery')",
            (b"\x00" * 32, NOW, NOW),
        )
        assert _results(writer)["ci"] == [("not_projected", [])]
        writer.execute("UPDATE hub.core_pull SET ci = 'none', ci_counts = '{}'")
        writer.execute("UPDATE hub.gh_position SET after_id = NULL WHERE name = 'compare_ci'")
        assert _results(writer)["ci"] == [("equal", [])]


def test_the_ci_key_differs_from_the_pull_request_s_own_result() -> None:
    assert checkcompare.ci_key(UUID(int=12)) != UUID(int=12)
    assert checkcompare.ci_key(UUID(int=12)) == checkcompare.ci_key(UUID(int=12))


@pytest.mark.parametrize(
    ("sender", "creator", "cause"),
    [
        ("dev-one", "Dev-One", "equal"),
        (None, "x", "sender_unknown"),
        ("x", None, "creator_unknown"),
        ("a", "b", "differs"),
    ],
)
def test_the_rule_for_a_status_s_sender_against_its_creator(
    sender: str | None, creator: str | None, cause: str
) -> None:
    assert checkcompare.sender_cause(sender, creator) == cause


def test_the_answers_name_only_what_the_counter_takes() -> None:
    names = checks.answers("check_run", {"action": "Weird-Action!", "check_run": {}}, "strange", None)
    assert names == ("v1.unknown.unknown.other",)
