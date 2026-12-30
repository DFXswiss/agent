"""A head's check runs, commit statuses and workflow runs in the mirror on a real PostgreSQL (ADR-2032 S4,
`agent_hub.ghmirror.checks`, `.checkstore` and `.ci`; plan section 8 "S4").

The payloads are written in GitHub's documented shape (webhook-facts.md tables E and F), with an invented repository.
Every sequence is applied in every order of its deliveries and over both kinds of hook and must end in the same rows
(plan section 5.2); the order rules of section 4.1, a re-run with a new attempt, a fork's check without a pull request,
the different actions of the two hook kinds (cap 10), the rebuild, what a consumer reads of a head (`unknown` while
missing or not current, never green) and the binding of every row and reason to its owner (ADR-2032 S3b: another
owner's hook changes nothing of an owner's checks) are each checked."""

from __future__ import annotations

import itertools
import random
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.automerge.rules import checks as rules
from agent_hub.db.migrate import load_migrations
from agent_hub.ghmirror import checks, checkstore, ci, cli, facts, projector, rebuild, store, totals
from agent_hub.pulls import derive
from agent_runner.github import merge
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.ghmirror.support import APP_HOOK, INSTALLATION, MARKER, Connection, Sent, one, stored

NOW = FIXED_NOW
REPO_ID = 7
HEAD = "a" * 40
FORK_HEAD = "f" * 40
ACTIONS = (15368, "github-actions")
"""GitHub Actions, whose runs belong to a workflow run."""
INVENTED = (777, "invented-ci")
"""An invented App outside GitHub Actions, whose runs belong to no workflow."""
OTHER_HEAD = "b" * 40
REPOSITORY = {
    "repository": {
        "id": REPO_ID,
        "name": "Mirror",
        "full_name": "Invented-Org/Mirror",
        "owner": {"login": "Invented-Org", "id": 70, "type": "Organization"},
        "updated_at": "2026-11-01T00:00:00Z",
    },
    "organization": {"login": "Invented-Org", "id": 70},
    "sender": {"login": "dev-one", "id": 5, "type": "User"},
}
BASE = NOW.replace(microsecond=0) - timedelta(hours=1)
"""The time of minute 0 of the payloads, an hour before their arrival (`NOW`), so no fact lies in the future."""


def when(minute: int) -> datetime:
    return BASE + timedelta(minutes=minute)


def at(minute: int) -> str:
    return when(minute).isoformat().replace("+00:00", "Z")


def run(
    run_id: int,
    status: str,
    minute: int,
    *,
    conclusion: str | None = None,
    name: str = "lint",
    sha: str = HEAD,
    action: str | None = None,
    pulls: tuple[int, ...] = (12,),
    suite: int = 500,
    app: tuple[int, str] = INVENTED,
) -> dict[str, Any]:
    """A `check_run` payload, by default of an invented App outside GitHub Actions; its output holds a text the mirror
    must not keep."""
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
            "app": {"id": app[0], "slug": app[1]},
            "check_suite": {"id": suite, "updated_at": at(minute)},
            "output": {"title": MARKER, "summary": MARKER, "text": MARKER, "annotations_count": 2},
            "pull_requests": [{"number": number, "id": 1200 + number} for number in pulls],
        },
        **REPOSITORY,
    }


def status(
    status_id: int, state: str, minute: int, *, context: str = "other/ci", sender: str | None = None
) -> dict[str, Any]:
    """A `status` payload, one of the hub's own contexts by default from the hub's App; its description and URL hold a
    text the mirror must not keep."""
    sender = sender or ("hub[bot]" if derive.counts_as_check("status", context) else "dfx-agent[bot]")
    return {
        "id": status_id,
        "sha": HEAD,
        "context": context,
        "state": state,
        "description": MARKER,
        "target_url": f"https://example.invalid/{MARKER}",
        "created_at": at(minute),
        "updated_at": at(minute),
        **REPOSITORY,
        "sender": {"login": sender, "id": 9, "type": "Bot"},
    }


def workflow_run(
    attempt: int,
    action: str,
    minute: int,
    *,
    conclusion: str | None = None,
    fork: bool = False,
    run_id: int = 900,
    path: str = ".github/workflows/ci.yml",
    suite: int | None = None,
    branch: str | None = None,
    pulls: tuple[int, ...] = (12,),
) -> dict[str, Any]:
    return {
        "action": action,
        "workflow_run": {
            "id": run_id,
            "head_branch": branch,
            "run_attempt": attempt,
            "path": path,
            "event": "pull_request",
            "head_sha": FORK_HEAD if fork else HEAD,
            "head_repository": {"id": 8 if fork else REPO_ID},
            "check_suite_id": 500 + attempt if suite is None else suite,
            "status": {"requested": "queued", "in_progress": "in_progress", "completed": "completed"}[action],
            "conclusion": conclusion,
            "created_at": at(0),
            "updated_at": at(minute),
            "actor": {"login": "dev-one", "id": 5},
            "pull_requests": [] if fork else [{"number": number, "id": 1200 + number} for number in pulls],
        },
        **REPOSITORY,
    }


def doubled(sent: list[Sent]) -> list[Sent]:
    """Each delivery once through the organization's webhook and once through the App's."""
    found: list[Sent] = []
    for item in sent:
        found.append(item)
        found.append(Sent(item.event, {**item.payload, "installation": {"id": INSTALLATION}}, APP_HOOK))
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
    "gh_check_run": "SELECT id, repository_id, head_sha, name, suite_id, app_id, app_slug, status, conclusion,"
    " fact_digest, as_of, source FROM hub.gh_check_run ORDER BY id",
    "gh_status": "SELECT id, repository_id, sha, context, state, creator_login, as_of, source FROM hub.gh_status"
    " ORDER BY id",
    "gh_workflow_run": "SELECT id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status, conclusion,"
    " linked_numbers, created_at, event, head_branch, head_repository_id, linked_head_sha, linked_base_sha,"
    " fact_digest, as_of, source FROM hub.gh_workflow_run ORDER BY id, attempt",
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
    """One head's checks: a run created, started and completed, a second run of the same name that fails and its re-run
    (a new run) that passes, a status pending then passing, and a workflow run's three actions."""
    return [
        Sent("check_run", run(1, "queued", 1)),
        Sent("check_run", run(1, "in_progress", 2)),
        Sent("check_run", run(1, "completed", 3, conclusion="success")),
        Sent("check_run", run(2, "completed", 4, conclusion="failure", name="test")),
        Sent("check_run", run(3, "completed", 6, conclusion="success", name="test", action="rerequested")),
        Sent("status", status(70, "pending", 1)),
        Sent("status", status(71, "success", 5)),
        Sent("workflow_run", workflow_run(1, "requested", 1)),
        Sent("workflow_run", workflow_run(1, "in_progress", 2)),
        Sent("workflow_run", workflow_run(1, "completed", 6, conclusion="success")),
    ]


OWNER = "invented-org"
"""The owner whose hook speaks for `REPOSITORY` (`deliveries.owner_of`), the owner of every row of the tests above."""
FORGER = "forger"
FORGED = {
    "repository": {
        **REPOSITORY["repository"],
        "full_name": "Forger/Mirror",
        "owner": {"login": "Forger", "id": 71, "type": "Organization"},
    },
    "organization": {"login": "Forger", "id": 71},
}
"""The repository of `REPOSITORY` (the same ID) as a hook of another owner names it: the webhook route stores such a
delivery under that hook's own owner, `forger` (ADR-2032 S3b, "The binding" of `agent_hub.ghmirror.store`)."""


def forged(payload: dict[str, Any]) -> dict[str, Any]:
    """`payload` as the hook of another owner sends it: the same objects, IDs and commits under `FORGED`."""
    return {**payload, **FORGED}


def head(
    writer: Connection, sha: str = HEAD, now: datetime = NOW, *, enabled: bool = True, owner: str = OWNER
) -> ci.HeadChecks:
    return ci.head_checks(writer, REPO_ID, owner, sha, now, enabled=enabled)


OWNED = {
    table: f"SELECT t::text FROM hub.{table} t WHERE t.owner = %s ORDER BY {order}"
    for table, order in (("gh_check_run", "id"), ("gh_status", "id"), ("gh_workflow_run", "id, attempt"))
}
"""Every column of an owner's rows of S4's tables, `seq` and `written_at` among them."""


def owned(writer: Connection, owner: str = OWNER) -> dict[str, list[str]]:
    return {table: [row[0] for row in writer.execute(query, (owner,)).fetchall()] for table, query in OWNED.items()}


def test_a_workflow_run_keeps_the_event_that_started_it_outside_its_digest(writer: Connection) -> None:
    """ADR-2915: the event decides no tie, so a row mirrored before it was kept is no other fact."""
    flow = workflow_run(1, "completed", 2, conclusion="success")
    rows = []
    for event in ("workflow_dispatch", "pull_request", 7):
        with writer.transaction(force_rollback=True):
            deliver(writer, [Sent("workflow_run", {**flow, "workflow_run": {**flow["workflow_run"], "event": event}})])
            rows.append(writer.execute("SELECT event, fact_digest FROM hub.gh_workflow_run").fetchone())
    assert [row[0] for row in rows if row is not None] == ["workflow_dispatch", "pull_request", None]
    assert len({bytes(row[1]) for row in rows if row is not None}) == 1


def test_another_owner_s_hook_changes_no_check_of_the_owner(writer: Connection) -> None:
    """ADR-2032 S3b: the hook of another owner sends newer facts of the owner's check run, status and workflow run IDs,
    a new run and a new status on the owner's commit, a tie and a failed delivery naming that commit: each lands in a
    row or reason of its own owner, so the owner's rows and its commit's checks stay exactly as they were, and the
    other owner reads its own rows with its own reasons."""
    parked = forged(run(6, "completed", 3, conclusion="success"))
    parked["check_run"] = {**parked["check_run"], "status": "parked"}  # a failed delivery that names the commit
    with writer.transaction(force_rollback=True):
        deliver(writer, life())
        rows, found = owned(writer), head(writer)
        assert (found.state, found.reasons) == ("success", ())
        steps = deliver(
            writer,
            [
                Sent("check_run", forged(run(1, "completed", 9, conclusion="failure"))),  # a newer fact of run 1
                Sent("check_run", forged(run(4, "completed", 8, conclusion="failure", name="build"))),  # a new run
                Sent("check_run", forged(run(5, "completed", 3, conclusion="success", name="tie"))),
                Sent("check_run", forged(run(5, "completed", 3, conclusion="failure", name="tie"))),  # its tie
                Sent("check_run", parked),
                Sent("status", forged(status(71, "failure", 9))),  # the owner's status ID
                Sent("status", forged(status(72, "failure", 9))),  # a new status
                Sent("workflow_run", forged(workflow_run(1, "completed", 9, conclusion="failure"))),
            ],
        )
        assert [step.outcome for step in steps] == ["projected"] * 4 + ["failed"] + ["projected"] * 3
        assert owned(writer) == rows
        assert head(writer) == found
        assert [len(owned(writer, FORGER)[table]) for table in OWNED] == [3, 2, 1]
        reasons = "SELECT DISTINCT owner FROM hub.gh_sync_reason WHERE closed_at IS NULL"
        assert writer.execute(reasons).fetchall() == [(FORGER,)]
        other = head(writer, owner=FORGER)
        assert (other.state, other.reasons) == ("unknown", ("unsettled",))


def test_another_owner_s_workflow_run_never_settles_the_owner_s_actions_run(writer: Connection) -> None:
    """The workflow of a GitHub Actions run is read from a workflow run of the same owner: another owner's workflow run
    of the same suite leaves the owner's run without a workflow, so its commit stays `unknown` until its own owner's
    hook brings the workflow run."""
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(10, "completed", 2, conclusion="success", suite=777, app=ACTIONS))])
        flow = workflow_run(1, "completed", 2, conclusion="success", suite=777)
        deliver(writer, [Sent("workflow_run", forged(flow))])
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        deliver(writer, [Sent("workflow_run", flow)])
        assert head(writer).state == "success"


def test_a_delivery_that_names_no_owner_keeps_the_commit_unknown_for_every_owner(writer: Connection) -> None:
    """A delivery of S4 that speaks for nobody (its repository's name and owner differ, `deliveries.owner_of`) writes
    no row; its record (kind `delivery`, no owner) names the commit, which it keeps `unknown` for every owner."""
    nobody = run(2, "completed", 3, conclusion="failure")
    nobody["repository"] = {**nobody["repository"], "owner": {"login": "Someone-Else", "id": 72}}
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(1, "completed", 2, conclusion="success"))])
        assert head(writer).state == "success"
        deliver(writer, [Sent("check_run", nobody)])
        assert one(writer, "SELECT kind, owner, head_sha FROM hub.gh_sync_reason") == ("delivery", None, HEAD)
        assert one(writer, "SELECT count(*) FROM hub.gh_check_run") == (1,)
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        other = head(writer, owner=FORGER)  # an owner without a row of the commit: not held, and unsettled as well
        assert (other.state, other.reasons) == ("unknown", ("not_held", "unsettled"))


def test_a_delivery_that_names_no_owner_taken_with_the_switch_off_keeps_the_commit_unknown_after_a_rebuild(
    writer: Connection,
) -> None:
    """A failing check run that speaks for nobody, taken with the switch off: its first record names no commit. The
    replay of a rebuild with the switch on records it with its commit, once over two rebuilds, so the commit the owner's
    passing run is on stays `unknown` for the owner and for every other owner."""
    nobody = run(3, "completed", 3, conclusion="failure")
    nobody["repository"] = {**nobody["repository"], "owner": {"login": "Someone-Else", "id": 72}}
    records = "SELECT count(*) FROM hub.gh_sync_reason WHERE kind = 'delivery' AND owner IS NULL AND head_sha = %s"
    with writer.transaction(force_rollback=True):
        for item in (Sent("check_run", run(1, "completed", 2, conclusion="success")), Sent("check_run", nobody)):
            stored(writer, item, NOW)
        while projector.project_one(writer, NOW) is not None:  # the switch off
            pass
        assert one(writer, records, HEAD) == (0,)
        assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason WHERE owner IS NULL AND head_sha IS NULL") == (1,)
        for _ in range(2):
            cli.request_rebuild(writer, NOW)
            project_all(writer)
            assert one(writer, records, HEAD) == (1,)
            assert one(writer, "SELECT count(*) FROM hub.gh_check_run") == (1,)
            found = head(writer)
            assert (found.state, found.reasons) == ("unknown", ("unsettled",))
            other = head(writer, owner=FORGER)
            assert (other.state, other.reasons) == ("unknown", ("not_held", "unsettled"))


BACKFILL = "UPDATE hub.gh_sync_reason s SET owner"
"""The start of the statement of the hub migration `20261223224127_github_mirror_owner` that gives the reasons of
before it the owner of their delivery."""


def _backfill() -> str:
    """That statement as the migration holds it, up to its semicolon."""
    text = {item.stem: item for item in load_migrations()}["20261223224127_github_mirror_owner"].text
    start = text.index(BACKFILL)
    return text[start : text.index(";", start)]


def test_the_migration_binds_a_closed_record_that_names_a_commit_to_its_delivery_s_owner(writer: Connection) -> None:
    """Before the migration a reason had no owner. A closed record of kind `delivery` of another owner's delivery that
    names the owner's commit is read by `ci.UNHELD` for good: the migration's backfill gives it its delivery's owner, so
    it keeps the commit `unknown` for that owner alone and no longer for the owner whose passing run is on it."""
    nameless = forged(run(2, "completed", 3, conclusion="failure"))
    nameless["check_run"] = {key: value for key, value in nameless["check_run"].items() if key != "id"}
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(1, "completed", 2, conclusion="success")), Sent("check_run", nameless)])
        record = "SELECT kind, owner, head_sha, closed_at IS NOT NULL FROM hub.gh_sync_reason WHERE kind = 'delivery'"
        assert one(writer, record) == ("delivery", FORGER, HEAD, True)
        writer.execute("UPDATE hub.gh_sync_reason SET owner = NULL WHERE kind = 'delivery'")  # as before the migration
        assert head(writer).state == "unknown"  # without an owner it holds for every owner
        writer.execute(_backfill())
        assert one(writer, record) == ("delivery", FORGER, HEAD, True)
        assert head(writer).state == "success"
        other = head(writer, owner=FORGER)
        assert (other.state, other.reasons) == ("unknown", ("not_held", "unsettled"))


def test_a_head_s_life_ends_in_its_rows(writer: Connection) -> None:
    rows = in_order(writer, life())
    assert [(row[0], row[3], row[4], row[5], row[6], row[7], row[8]) for row in rows["gh_check_run"]] == [
        (1, "lint", 500, *INVENTED, "completed", "success"),
        (2, "test", 500, *INVENTED, "completed", "failure"),
        (3, "test", 500, *INVENTED, "completed", "success"),
    ]
    assert [(row[0], row[3], row[4], row[5]) for row in rows["gh_status"]] == [
        (70, "other/ci", "pending", "hub[bot]"),
        (71, "other/ci", "success", "hub[bot]"),
    ]
    assert [row[3:10] for row in rows["gh_workflow_run"]] == [
        (1, ".github/workflows/ci.yml", 501, "completed", "success", [12], when(0))
    ]
    assert rows["open_reasons"] == []


def test_every_order_of_a_head_s_life_over_both_hooks_ends_in_the_same_rows(writer: Connection) -> None:
    sent = life()
    expected = in_order(writer, sent)
    assert in_order(writer, doubled(sent)) == expected
    assert in_order(writer, list(reversed(doubled(sent)))) == expected
    for family in ("check_run", "status", "workflow_run"):
        own = [item for item in sent if item.event == family]
        for order in itertools.permutations(own):
            assert in_order(writer, list(order)) == in_order(writer, own), family


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        # a higher rank wins over a later time
        (run(1, "completed", 3, conclusion="success"), run(1, "in_progress", 9)),
        (run(1, "in_progress", 2), run(1, "queued", 2)),
    ],
)
def test_a_run_s_rank_never_goes_back(writer: Connection, older: dict[str, Any], newer: dict[str, Any]) -> None:
    for order in ([older, newer], [newer, older]):
        with writer.transaction(force_rollback=True):
            deliver(writer, [Sent("check_run", payload) for payload in order])
            assert one(writer, "SELECT status FROM hub.gh_check_run WHERE id = 1") == (older["check_run"]["status"],)


@pytest.mark.parametrize("kept", [True, False], ids=["suite_kept", "suite_per_attempt"])
def test_a_re_run_keeps_each_attempt_and_its_actions_runs_count(writer: Connection, kept: bool) -> None:
    """A re-run is a new attempt of the same workflow run: the mirror keeps a row per attempt, so the Actions check run
    of attempt 1 and that of attempt 2 both find their workflow file, whether GitHub keeps the check suite across the
    attempts or gives each attempt a new one; the consumer reads the run at its newest attempt, and the head is the
    failure of attempt 1 and then the success of attempt 2, never `unknown`."""
    suites = (500, 500) if kept else (501, 502)
    first = [
        Sent("workflow_run", workflow_run(1, "completed", 3, conclusion="failure", suite=suites[0])),
        Sent("check_run", run(10, "completed", 3, conclusion="failure", name="build", suite=suites[0], app=ACTIONS)),
    ]
    second = [
        Sent("workflow_run", workflow_run(2, "requested", 4, suite=suites[1])),
        Sent("workflow_run", workflow_run(2, "completed", 6, conclusion="success", suite=suites[1])),
        Sent("check_run", run(11, "completed", 6, conclusion="success", name="build", suite=suites[1], app=ACTIONS)),
    ]
    expected = in_order(writer, first + second)
    assert [(row[3], row[5], row[6], row[7]) for row in expected["gh_workflow_run"]] == [
        (1, suites[0], "completed", "failure"),
        (2, suites[1], "completed", "success"),
    ]
    for order in itertools.permutations(first + second):
        assert in_order(writer, list(order)) == expected
    with writer.transaction(force_rollback=True):
        deliver(writer, first)
        found = head(writer)
        assert (found.state, found.counts) == ("failure", {"failure": 1})
        deliver(writer, second)
        found = head(writer)
        assert (found.state, found.counts) == ("success", {"success": 1})
        assert [(item.attempt, item.conclusion) for item in found.workflow_runs] == [(2, "success")]


def test_a_run_keeps_its_branch_with_the_repository_the_branch_lies_in(writer: Connection) -> None:
    """A fork's `develop` is told from the repository's own by its repository, None when GitHub names none any more, and
    the branch is no part of the digest: a row written before the hub kept it stays the same fact."""
    gone = workflow_run(1, "requested", 1, run_id=902, branch="develop")
    gone["workflow_run"]["head_repository"] = None
    deliver(
        writer,
        [
            Sent("workflow_run", workflow_run(1, "requested", 1, run_id=900, branch="develop")),
            Sent("workflow_run", workflow_run(1, "requested", 1, run_id=901, branch="develop", fork=True)),
            Sent("workflow_run", gone),
            Sent("workflow_run", workflow_run(1, "requested", 1, run_id=903, branch="b" * 256)),
            Sent("workflow_run", workflow_run(1, "requested", 1, run_id=904)),
        ],
    )
    rows = writer.execute("SELECT id, head_branch, head_repository_id FROM hub.gh_workflow_run ORDER BY id").fetchall()
    assert rows == [
        (900, "develop", REPO_ID),
        (901, "develop", 8),
        (902, "develop", None),
        (903, None, REPO_ID),
        (904, None, REPO_ID),
    ]
    named, unnamed = (
        checks._workflow_run(workflow_run(1, "requested", 1, branch=branch), REPO_ID) for branch in ("a", None)
    )
    assert named != unnamed
    assert checkstore.fact_digest(named) == checkstore.fact_digest(unnamed)


def test_a_fork_s_check_names_no_pull_request_and_is_read_by_its_head(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(5, "completed", 3, conclusion="success", sha=FORK_HEAD, pulls=()))])
        deliver(writer, [Sent("workflow_run", workflow_run(1, "completed", 3, conclusion="success", fork=True))])
        found = head(writer, FORK_HEAD)
        assert (found.state, [item.name for item in found.runs]) == ("success", ["lint"])
        assert [item.linked_numbers for item in found.workflow_runs] == [()]


def test_both_hook_kinds_bring_their_own_actions_and_end_in_the_same_rows(writer: Connection) -> None:
    """Cap 10: an organization's webhook brings `check_run` only as `created` and `completed`; the App's also
    `rerequested` and `requested_action`, whose payload carries the same run."""
    organization = [
        Sent("check_run", run(1, "queued", 1)),
        Sent("check_run", run(1, "completed", 3, conclusion="success")),
    ]
    app_only = [Sent("check_run", run(1, "completed", 3, conclusion="success", action="requested_action"), APP_HOOK)]
    expected = in_order(writer, organization)
    for order in itertools.permutations(organization + app_only):
        assert in_order(writer, list(order)) == expected


def test_suites_jobs_unknown_actions_and_unknown_states(writer: Connection) -> None:
    strange = run(1, "completed", 3, conclusion="success")
    strange["check_run"] = {**strange["check_run"], "status": "parked"}
    with writer.transaction(force_rollback=True):
        steps = deliver(
            writer,
            [
                Sent("check_run", strange),
                Sent("check_run", run(2, "queued", 1, action="moved")),
                Sent("check_suite", {"action": "completed", "check_suite": {"id": 500}, **REPOSITORY}),
                Sent("workflow_job", {"action": "completed", "workflow_job": {"id": 40}, **REPOSITORY}),
            ],
        )
        assert [(step.outcome, step.name) for step in steps] == [
            ("failed", "check_run"),
            ("skipped", "check_run.moved"),
            ("skipped", "check_suite"),
            ("skipped", "workflow_job"),
        ]
        assert one(writer, "SELECT kind, object_id, cause, detail FROM hub.gh_sync_reason") == (
            "check_run",
            1,
            "field_missing",
            "check_run.status",
        )


def test_with_the_switch_off_the_events_are_skipped_as_before(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    with writer.transaction(force_rollback=True):
        for item in life():
            stored(writer, item, NOW)
        steps = []
        while (step := projector.project_one(writer, NOW)) is not None:
            steps.append(step)
        assert {step.outcome for step in steps} == {"skipped"}
        for table in ("gh_check_run", "gh_status", "gh_workflow_run"):
            assert one(writer, f"SELECT count(*) FROM hub.{table}") == (0,), table

    def failing(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("the S3a write of this delivery fails")

    # an S3a write that fails for such a delivery: the same closed reason of kind `delivery` as on develop, no commit
    monkeypatch.setattr(store, "apply", failing)
    with writer.transaction(force_rollback=True):
        stored(writer, Sent("check_run", run(1, "completed", 3, conclusion="failure")), NOW)
        taken = projector.project_one(writer, NOW)  # the switch off
        assert taken is not None
        assert (taken.outcome, taken.name) == ("failed", "check_run")
        reasons = "SELECT kind, object_id, repository_id, closed_at IS NOT NULL, head_sha FROM hub.gh_sync_reason"
        assert one(writer, reasons) == ("delivery", None, REPO_ID, True, None)


def test_no_text_is_a_column(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, life())
        for table in ("gh_check_run", "gh_status", "gh_workflow_run"):
            for row in writer.execute(f"SELECT t::text FROM hub.{table} t").fetchall():
                assert MARKER not in row[0], table


def test_a_rebuild_ends_in_the_rows_the_projector_wrote(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rebuild, "BATCH", 2)
    with writer.transaction():
        deliver(writer, doubled(life()))
    before = mirror(writer)
    with writer.transaction():
        cli.request_rebuild(writer, NOW)
    cleared = {step.name for step in project_all(writer) if step.outcome == "rebuild"}
    assert {"gh_check_run", "gh_status", "gh_workflow_run"} <= cleared
    assert mirror(writer) == before


def test_a_consumer_reads_the_checks_of_a_head(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, life())
        found = head(writer)
        # the newest run of each App and name and the newest status of each context: lint, the re-run of test, other/ci
        assert (found.state, found.counts, found.reasons) == ("success", {"success": 3}, ())
        assert found.as_of == when(6)
        assert [item.id for item in found.runs] == [3, 2, 1]
        assert [(item.id, item.state, item.creator_login) for item in found.statuses] == [
            (71, "success", "hub[bot]"),
            (70, "pending", "hub[bot]"),
        ]
        assert [(item.workflow_file, item.conclusion) for item in found.workflow_runs] == [
            (".github/workflows/ci.yml", "success")
        ]
        # every field of the workflow run holds its own column's value (`ci._workflow_run`)
        assert found.workflow_runs[0] == ci.WorkflowRun(
            id=900,
            attempt=1,
            workflow_file=".github/workflows/ci.yml",
            check_suite_id=501,
            status="completed",
            conclusion="success",
            linked_numbers=(12,),
            created_at=when(0),
        )
        assert head(writer, HEAD.upper()).state == "success"


def test_a_failing_or_pending_head_is_never_green(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(1, "completed", 3, conclusion="failure"))])
        assert head(writer).state == "failure"
        deliver(writer, [Sent("status", status(70, "pending", 4))])
        assert head(writer).state == "failure"
        deliver(writer, [Sent("check_run", run(2, "completed", 5, conclusion="success"))])  # a re-run of lint
        found = head(writer)
        assert (found.state, found.counts) == ("pending", {"success": 1, "pending": 1})


@pytest.mark.parametrize("context", ["agent/hub", "agent/light-checks"])
def test_the_hub_s_own_statuses_never_count(writer: Connection, context: str) -> None:
    """ADR-2915, ADR-1661: a head with only such a status has no check, and beside a run the run alone decides."""
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("status", status(70, "failure", 9, context=context))])
        found = head(writer)
        assert (found.state, found.reasons, found.as_of) == ("unknown", ("not_held",), None)
        deliver(writer, [Sent("check_run", run(1, "completed", 3, conclusion="success"))])
        found = head(writer)
        assert (found.state, found.counts) == ("success", {"success": 1})
        assert [item.context for item in found.statuses] == [context]


def test_a_check_run_that_only_shows_a_run_never_counts(writer: Connection) -> None:
    """ADR-3794: a head with nothing else has no check, and beside a run the run alone decides; the list names each
    shown name once, at its newest."""
    app = (6080269, "dfx-agent")
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(40, "completed", 2, conclusion="failure", name="test", app=app))])
        deliver(writer, [Sent("check_run", run(41, "in_progress", 9, name="test", app=app))])
        found = head(writer)
        assert (found.state, found.reasons, found.as_of) == ("unknown", ("not_held",), None)
        deliver(writer, [Sent("check_run", run(1, "completed", 3, conclusion="success", name="test"))])
        found = head(writer)
        assert (found.state, found.counts) == ("success", {"success": 1})
        assert sorted(item.id for item in found.runs) == [1, 41]


ADD_RUNS = (
    "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, status, conclusion,"
    " fact_digest, seq, as_of, written_at, source, owner) SELECT %(first)s + n * 10, %(repo)s, %(sha)s,"
    " CASE WHEN %(one)s THEN %(name)s::text ELSE %(name)s::text || '-' || n END, %(app)s::bigint, %(slug)s,"
    " 'completed', %(result)s,"
    " sha256(n::text::bytea), 1, %(now)s, %(now)s, 'delivery', %(owner)s FROM generate_series(1, %(count)s) n"
)


def add_runs(
    writer: Connection, first: int, count: int, name: str, app: tuple[int | None, str | None], **values: Any
) -> None:
    """`count` completed runs `name-<n>` (all `name` with `one`) of `app`, their IDs `first` + 10, 20, ..."""
    params = {"first": first, "count": count, "name": name, "app": app[0], "slug": app[1], "one": False}
    params |= {"repo": REPO_ID, "sha": HEAD, "now": NOW, "owner": OWNER, "result": "success", **values}
    writer.execute(ADD_RUNS, params)


def add_flow(writer: Connection, flow_id: int, suite: int, workflow_file: str | None, sha: str = HEAD) -> None:
    """A stored workflow run of the check suite `suite`."""
    writer.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,"
        " conclusion, linked_numbers, fact_digest, seq, as_of, written_at, source, owner, created_at) VALUES (%s, %s,"
        " %s, 1, %s, %s, 'completed', 'success', '{}', sha256('flow'), 1, %s, %s, 'delivery', %s, %s)",
        (flow_id, REPO_ID, sha, workflow_file, suite, NOW, NOW, OWNER, NOW),
    )


OWN_APP = (6080269, "dfx-agent")


@pytest.mark.parametrize("app", [OWN_APP, (None, "dfx-agent"), (6080269, None)])
@pytest.mark.parametrize("first", [0, 1000, 5000], ids=["older", "between", "newer"])
def test_displays_count_to_the_bound_and_to_nothing_else(
    writer: Connection, first: int, app: tuple[int | None, str | None]
) -> None:
    """300 runs are read, the displays among them: they change no state. One run more, a check or a display, makes the
    commit unknown, and its reader takes GitHub's own lists."""
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("status", status(70, "success", 1))])
        add_runs(writer, 1001, ci.MAX_ROWS - 4, "check", INVENTED)
        add_runs(writer, first + 2, 3, "due tests", app, one=True, result="failure")
        add_runs(writer, first + 3, 1, "agent/light-checks", app, one=True, result="failure")
        found = head(writer)
        assert (found.state, found.reasons, found.counts) == ("success", (), {"success": ci.MAX_ROWS - 3})
        assert len(found.runs) == ci.MAX_ROWS - 2  # each name of the displays once, at its newest
        assert [item.id for item in found.runs if item.name == "due tests"] == [first + 32]
        for more in (INVENTED, app):
            with writer.transaction(force_rollback=True):
                add_runs(writer, 9000, 1, "one more", more)
                assert (head(writer).state, head(writer).reasons) == ("unknown", ("too_many",))


RESERVED = sorted(derive.HUB_STATUSES)
FOREIGN = ["github-actions[bot]", "dfx-agent", "Dfx-Agent[bot]", None]
"""Accounts that are not the hub's App, None for a status whose account is not known."""


def add_status(writer: Connection, status_id: int, state: str, context: str, login: str | None) -> None:
    """A stored status; a delivery always names its account, a row need not."""
    writer.execute(
        "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, owner, seq, as_of,"
        " written_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, 'delivery')",
        (status_id, REPO_ID, HEAD, context, state, login, OWNER, NOW, NOW),
    )


@pytest.mark.parametrize("shown", [0, 1], ids=["alone", "beside a display"])
@pytest.mark.parametrize(
    ("older", "newer"),
    [
        (INVENTED, (778, "other-ci")),
        ((None, "invented-ci"), (None, "other-ci")),
        (INVENTED, (None, "invented-ci")),
        ((None, "invented-ci"), (None, "invented-ci")),
        (INVENTED, (777, None)),
        ((777, "other-ci"), INVENTED),
        (INVENTED, (778, "invented-ci")),
        (INVENTED, (6080269, "invented-ci")),
        (INVENTED, (777, "dfx-agent")),
        ((6080269, "other-ci"), (6080269, "other-ci")),
        ((777, "dfx-agent"), (777, "dfx-agent")),
        ((6080269, "github-actions"), (6080269, "github-actions")),
    ],
    ids=[
        "two IDs",
        "two slugs",
        "an ID and a slug",
        "one slug alone",
        "the slug missing",
        "one ID with two slugs",
        "one slug with two IDs",
        "the hub's ID with another slug",
        "the hub's slug with another ID",
        "twice the hub's ID with another slug",
        "twice the hub's slug with another ID",
        "twice the hub's ID with the slug of GitHub Actions",
    ],
)
def test_a_newer_run_of_another_app_replaces_no_failure(
    writer: Connection, older: tuple[Any, Any], newer: tuple[Any, Any], shown: int
) -> None:
    """Up to the bound of 300 runs, with a display among them or not: two Apps may use one name, each in a suite of
    its own, and a run whose App is not known for certain says nothing about another, not even one named alike."""
    with writer.transaction(force_rollback=True):
        add_runs(writer, 1001, ci.MAX_ROWS - 2 - shown, "check", INVENTED)
        add_runs(writer, 1, 1, "build", older, one=True, result="failure")
        add_runs(writer, 9001, 1, "build", newer, one=True)
        add_runs(writer, 9102, shown, "due tests", OWN_APP)
        writer.execute("UPDATE hub.gh_check_run SET suite_id = id WHERE name = 'build'")
        found = head(writer)
        if "github-actions" in newer:  # it may be a run of GitHub Actions, whose workflow is not held
            assert (found.state, found.reasons) == ("unknown", ("unsettled",))
            return
        assert (found.state, found.reasons) == ("failure", ())
        assert found.counts == {"success": ci.MAX_ROWS - 1 - shown, "failure": 1}
        assert len(found.runs) == ci.MAX_ROWS


def test_a_newer_run_of_the_same_app_replaces_the_failure(writer: Connection) -> None:
    """A repeated run holds no head."""
    with writer.transaction(force_rollback=True):
        add_runs(writer, 1, 1, "build", INVENTED, one=True, result="failure")
        add_runs(writer, 2001, 1, "build", INVENTED, one=True)
        writer.execute("UPDATE hub.gh_check_run SET suite_id = id")
        found = head(writer)
        assert (found.state, found.counts) == ("success", {"success": 1})


@pytest.mark.parametrize(
    "app",
    [ACTIONS, (15368, None), (None, "github-actions"), (15368, "other-ci"), (777, "github-actions"), (None, None)],
)
@pytest.mark.parametrize("shown", [0, 1], ids=["alone", "beside a display"])
def test_a_run_that_may_be_of_github_actions_waits_for_its_workflow(
    writer: Connection, app: tuple[Any, Any], shown: int
) -> None:
    """At the bound of 300 runs: a newer pass of an unknown workflow hides no failure, however its App is named. With
    the workflow known the failure of the other one counts; with it repeated in its own workflow the head is green."""
    with writer.transaction(force_rollback=True):
        add_runs(writer, 1001, ci.MAX_ROWS - 2 - shown, "check", INVENTED)
        add_runs(writer, 1, 1, "build", ACTIONS, one=True, result="failure")
        add_runs(writer, 9001, 1, "build", app, one=True)
        add_runs(writer, 9102, shown, "due tests", OWN_APP)
        writer.execute(
            "UPDATE hub.gh_check_run SET suite_id = CASE id WHEN 11 THEN 501 ELSE 777 END WHERE name = 'build'"
        )
        add_flow(writer, 901, 501, "ci.yml")
        assert (head(writer).state, head(writer).reasons) == ("unknown", ("unsettled",))
        add_flow(writer, 902, 777, None)
        assert (head(writer).state, head(writer).reasons) == ("unknown", ("unsettled",))
        add_flow(writer, 903, 777, "rel.yml")
        assert (head(writer).state, head(writer).counts) == (
            "failure",
            {"success": ci.MAX_ROWS - 1 - shown, "failure": 1},
        )
        add_flow(writer, 904, 777, "ci.yml")  # one suite of two workflows
        assert (head(writer).state, head(writer).reasons) == ("unknown", ("unsettled",))
        writer.execute("DELETE FROM hub.gh_workflow_run WHERE id = 903")
        assert head(writer).state == ("success" if app == ACTIONS else "failure")


@pytest.mark.parametrize("own", [False, True], ids=["foreign only", "mixed"])
def test_a_suite_named_by_a_workflow_run_of_another_commit_leaves_the_head_unknown(
    writer: Connection, own: bool
) -> None:
    """A suite belongs to one commit: a workflow run of another one is no evidence of this run's workflow."""
    with writer.transaction(force_rollback=True):
        add_runs(writer, 1, 1, "build", ACTIONS, one=True, result="failure")
        add_runs(writer, 9001, 1, "build", ACTIONS, one=True)
        writer.execute("UPDATE hub.gh_check_run SET suite_id = CASE id WHEN 11 THEN 501 ELSE 777 END")
        add_flow(writer, 901, 501, "ci.yml")
        add_flow(writer, 902, 777, "ci.yml", OTHER_HEAD)
        if own:
            add_flow(writer, 903, 777, "ci.yml")
        assert (head(writer).state, head(writer).reasons) == ("unknown", ("unsettled",))
        writer.execute("DELETE FROM hub.gh_workflow_run WHERE id = 902")
        assert head(writer).state == ("success" if own else "unknown")


@pytest.mark.parametrize("app", [(6080269, "other-ci"), (777, "dfx-agent")])
def test_a_run_that_may_be_the_hub_s_proves_no_check(writer: Connection, app: tuple[int, str]) -> None:
    with writer.transaction(force_rollback=True):
        add_runs(writer, 1, 1, "build", app)
        assert (head(writer).state, head(writer).reasons) == ("unknown", ("not_held",))
        add_runs(writer, 100, 1, "lint", INVENTED)
        assert (head(writer).state, head(writer).counts) == ("success", {"success": 2})


@pytest.mark.parametrize("app", [(15368, "other-ci"), (777, "github-actions"), (777, "a")])
def test_a_run_whose_app_and_workflow_contradict_each_other_replaces_no_failure(
    writer: Connection, app: tuple[int, str]
) -> None:
    """Three pairs of runs that look alike in every part the rows show, their workflow file held: an ID and a slug of
    two Apps, and an App that has no workflow. Beside them the same pair of GitHub Actions itself is a repeated run."""
    for of, state in ((app, "failure"), (ACTIONS, "success")):
        with writer.transaction(force_rollback=True):
            add_runs(writer, 1, 1, "build", of, one=True, result="failure")
            add_runs(writer, 9001, 1, "build", of, one=True)
            writer.execute("UPDATE hub.gh_check_run SET suite_id = 501")
            add_flow(writer, 901, 501, "ci.yml")
            assert (head(writer).state, head(writer).reasons) == (state, ())


HUB_SUITE = {"id": 6080269, "slug": "dfx-agent"}
ACTIONS_SUITE = {"id": 15368, "slug": "github-actions"}


def naming(own: Any, suite: Any, minute: int = 2, conclusion: str = "failure", name: str = "lint") -> Sent:
    """A delivery of the completed check run 10 of the suite 500, whose App is `own` on the run and `suite` on it."""
    payload = run(10, "completed", minute, conclusion=conclusion, name=name)
    payload["check_run"]["app"] = own
    payload["check_run"]["check_suite"]["app"] = suite
    return Sent("check_run", payload)


OPEN = "SELECT kind, object_id, cause, head_sha FROM hub.gh_sync_reason WHERE closed_at IS NULL"
PASSING = Sent("check_run", run(11, "completed", 3, conclusion="success", name="test"))


@pytest.mark.parametrize(
    ("own", "suite"),
    [
        ({"slug": "other-ci"}, HUB_SUITE),
        ({"slug": "other-ci"}, {"id": 6080269}),
        ({"id": 6080269}, {"id": 6080269, "slug": "other-ci"}),
        ({"id": 6080269}, {"slug": "other-ci"}),
        ({"id": 777}, {"slug": "dfx-agent"}),
        ({"id": 777, "slug": "invented-ci"}, HUB_SUITE),
        (HUB_SUITE, {"id": 777, "slug": "invented-ci"}),
        (HUB_SUITE, ACTIONS_SUITE),
        ({"id": 6080269, "slug": "github-actions"}, {}),
        ({}, {"id": 6080269, "slug": "other-ci"}),
        ({"id": 777, "slug": "a"}, {"id": 777, "slug": "b"}),
        *(({"id": broken, "slug": "dfx-agent"}, None) for broken in (0, -1, True, "6080269", 6080269.0, 2**63)),
        *((HUB_SUITE, {"id": broken}) for broken in (0, "6080269")),
        *(({"id": 6080269, "slug": broken}, None) for broken in ("", 5, "x" * 101)),
        ("dfx-agent", HUB_SUITE),
        (HUB_SUITE, 6080269),
    ],
)
def test_a_delivery_that_contradicts_itself_about_the_app_keeps_the_commit_unknown(
    writer: Connection, own: Any, suite: Any
) -> None:
    """From the delivery to the state: the failed run beside a passing check is no display, whichever came first, and
    only a newer delivery of the run settles it: neither an older one nor one of the same time."""
    contested, clean = naming(own, suite), {"id": INVENTED[0], "slug": INVENTED[1]}
    for sent in ([PASSING, contested], [contested, PASSING]):
        with writer.transaction(force_rollback=True):
            deliver(writer, sent)
            assert writer.execute(OPEN).fetchall() == [("check_run", 10, "tie", HEAD)]
            assert (head(writer).state, head(writer).reasons) == ("unknown", ("unsettled",))
    passed = [naming(clean, clean, minute, "success") for minute in (1, 2, 3)]
    for sent, state in (
        ([PASSING, contested, passed[0]], "unknown"),
        ([PASSING, passed[0], contested], "unknown"),
        ([PASSING, contested, passed[1]], "unknown"),
        ([PASSING, passed[1], contested], "unknown"),
        ([PASSING, contested, passed[2]], "success"),
        ([PASSING, passed[2], contested], "success"),
    ):
        with writer.transaction(force_rollback=True):
            deliver(writer, sent)
            assert head(writer).state == state
            kept = mirror(writer)
            assert _rebuild_on(writer) == kept
            assert head(writer).state == state


@pytest.mark.parametrize(
    ("own", "suite", "kept", "state"),
    [
        (HUB_SUITE, HUB_SUITE, (6080269, "dfx-agent"), "success"),
        (HUB_SUITE, {}, (6080269, "dfx-agent"), "success"),
        (HUB_SUITE, None, (6080269, "dfx-agent"), "success"),
        ({}, HUB_SUITE, (6080269, "dfx-agent"), "success"),
        ({"slug": "dfx-agent"}, HUB_SUITE, (6080269, "dfx-agent"), "success"),
        ({"id": 6080269, "slug": None}, {"slug": "dfx-agent"}, (6080269, None), "success"),
        ({"id": 777, "slug": "a"}, {"id": 777}, (777, "a"), "failure"),
        ({"slug": "dfx-agent"}, None, (None, None), "unknown"),
        (None, None, (None, None), "unknown"),
    ],
)
def test_a_missing_part_of_the_app_contradicts_nothing(
    writer: Connection, own: Any, suite: Any, kept: tuple[int | None, str | None], state: str
) -> None:
    """Only what is there can contradict. A slug the run names without any ID is not kept, so the run is a check of an
    unknown App and never a display."""
    with writer.transaction(force_rollback=True):
        deliver(writer, [PASSING, naming(own, suite)])
        assert one(writer, "SELECT app_id, app_slug FROM hub.gh_check_run WHERE id = 10") == kept
        assert writer.execute(OPEN).fetchall() == []
        assert head(writer).state == state


@pytest.mark.parametrize("copies", [1, 2])
@pytest.mark.parametrize("first", [0, 1])
def test_two_apps_of_one_passed_run_in_a_suite_of_github_actions_are_not_settled(
    writer: Connection, first: int, copies: int
) -> None:
    """Two deliveries of one successful run at one time that differ in the App alone, each beside the App of its suite,
    whose workflow is held: no head with a passing status beside it is green, in either order, until a newer one."""
    sent = [naming({"id": n, "slug": s}, ACTIONS_SUITE, 2, "success") for n, s in ((777, "a"), (778, "b"))]
    beside = [Sent("workflow_run", workflow_run(1, "completed", 2, conclusion="success", suite=500))]
    beside.append(Sent("status", status(70, "success", 1)))
    with writer.transaction(force_rollback=True):
        deliver(writer, [*beside, *(sent if first == 0 else sent[::-1])[:copies]])
        assert (head(writer).state, head(writer).reasons) == ("unknown", ("unsettled",))
        deliver(writer, [naming(ACTIONS_SUITE, ACTIONS_SUITE, 3, "success")])
        assert (head(writer).state, writer.execute(OPEN).fetchall()) == ("success", [])


def test_only_a_contested_run_has_another_digest_than_before() -> None:
    """A second hook's copy of a run stored before `contested` stays the same fact, and a contested run is never the
    same as one that is not."""

    def fact(own: Any, suite: Any) -> checks.CheckRunFact:
        found = checks.read_all("check_run", naming(own, suite).payload, enabled=True).checks
        assert found is not None
        assert isinstance(found.fact, checks.CheckRunFact)
        return found.fact

    clean, contested = fact(HUB_SUITE, HUB_SUITE), fact(HUB_SUITE, ACTIONS_SUITE)
    columns = (10, REPO_ID, HEAD, "lint", 500, 6080269, "dfx-agent", "completed", "failure")
    assert (clean.contested, checkstore.fact_digest(clean)) == (False, facts.digest(*columns))
    assert replace(contested, contested=False) == clean
    assert (contested.contested, checkstore.fact_digest(contested)) == (True, facts.digest(*columns, True))


OTHER_APP = (778, "other-ci")
RESULTS = ["success", "neutral", "skipped", "failure", "timed_out", "cancelled", "action_required", "stale", None]


@dataclass(frozen=True)
class Drawn:
    """A check run as it is (`app`, `workflow`) and as the mirror's rows show it (`seen`, `suite`, `files`)."""

    id: int
    name: str
    app: tuple[int, str]
    workflow: str | None
    status: str
    conclusion: str | None
    seen: tuple[int | None, str | None]
    suite: int | None
    files: tuple[str | None, ...]
    """The files the held workflow runs of its suite name, the newest last."""
    foreign: bool = False
    """Whether the oldest of them is a workflow run of another commit."""

    @property
    def passed(self) -> bool:
        return self.status == "completed" and self.conclusion in ("success", "neutral", "skipped")


def drawn(draw: random.Random, github_id: int, contradicts: str) -> Drawn:
    """A run of one of three Apps; its rows are whole or miss or contradict any part. In one draw of a head only the ID
    or only the slug is wrong: two rows wrong in different parts could look alike in both, which nothing tells apart."""
    app = draw.choice([ci.ACTIONS, ci.ACTIONS, INVENTED, OTHER_APP])
    workflow = draw.choice(["ci.yml", "rel.yml"]) if app == ci.ACTIONS else None
    status = draw.choice(["completed"] * 5 + ["in_progress", "queued"])
    conclusion = draw.choice(["success"] * 8 + RESULTS)
    fault = draw.choice(["id", "slug", "both", "wrong"] + ["none"] * draw.choice([1, 8, 60]))
    other = draw.choice([one for one in (ci.ACTIONS, INVENTED, OTHER_APP, OWN_APP) if one != app])
    seen: tuple[int | None, str | None] = {
        "none": app,
        "id": (None, app[1]),
        "slug": (app[0], None),
        "both": (None, None),
        "wrong": (other[0], app[1]) if contradicts == "id" else (app[0], other[1]),
    }[fault]
    files: tuple[str | None, ...] = ()
    suite: int | None = 100_000 + github_id
    if workflow is not None:
        whole = [(workflow,)] * draw.choice([1, 8, 60])
        files = draw.choice([(), (None,), ("ci.yml", "rel.yml"), (workflow, None), (workflow, workflow), *whole])
        if draw.random() < 0.02:
            suite, files = None, ()
    name, foreign = draw.choice(["build", "test"]), bool(files) and draw.random() < 0.03
    return Drawn(github_id, name, app, workflow, status, conclusion, seen, suite, files, foreign)


FAILED = {"failure", "error", "timed_out", "cancelled", "action_required"}
Posted = tuple[int, str, str, str | None]
"""A commit status: its ID, context, state and account."""


def before(rows: list[Drawn], statuses: list[Posted]) -> bool:
    """Whether the rule this one replaced called the head green (develop before #4451), small and against every pair: a
    run is a display by the hub's ID, or by its slug without one; a newer run of a name replaces an older one, whatever
    their Apps, in the same workflow or where either's is not known; the hub's status names never count."""
    runs = [row for row in rows if row.seen[0] != OWN_APP[0] and row.seen != (None, OWN_APP[1])]
    file = {row.id: (row.files[-1] or "") if row.files else "" for row in rows}

    def replaced(row: Drawn, by: Drawn) -> bool:
        alike = file[row.id] == file[by.id] or "" in (file[row.id], file[by.id])
        return by.id > row.id and by.name == row.name and alike

    newest = {context: state for _id, context, state, _login in sorted(statuses) if context not in RESERVED}
    if len(rows) > ci.MAX_ROWS or not (runs or newest):
        return False
    if any(row.seen[1] == "github-actions" and not file[row.id] for row in runs):
        return False
    counted = [row for row in runs if not any(replaced(row, by) for by in runs)]
    return all(row.passed for row in counted) and set(newest.values()) <= {"success"}


def expected(rows: list[Drawn], statuses: list[Posted]) -> str:
    """The state by the rules as they are written, every run against every other, from what the rows show alone."""
    parts = {*ci.ACTIONS, *OWN_APP}

    def workflow(row: Drawn) -> str | None:
        """The one file its suite names, "" for a run surely of no workflow, None where it is not known."""
        if row.files:
            one_file = len({one for one in row.files if one is not None}) == 1
            return row.files[-1] if one_file and not row.foreign else None
        surely_other = set(ci.ACTIONS).isdisjoint(row.seen) and row.seen != (None, None)
        return "" if surely_other else None

    def replaced(row: Drawn, by: Drawn) -> bool:
        whole = None not in row.seen and (row.seen in (ci.ACTIONS, OWN_APP) or parts.isdisjoint(row.seen))
        known = whole and (row.seen == ci.ACTIONS) == bool(row.files)
        same = (row.name, row.seen, workflow(row)) == (by.name, by.seen, workflow(by))
        return known and same and by.id > row.id and bool(row.files) == bool(by.files)

    runs = [row for row in rows if row.seen not in (OWN_APP, (None, OWN_APP[1]), (OWN_APP[0], None))]
    newest = {
        context: state
        for _id, context, state, login in sorted(statuses)
        if context not in RESERVED or login != "dfx-agent[bot]"
    }
    proven = any(set(OWN_APP).isdisjoint(row.seen) and row.seen != (None, None) for row in runs)
    if len(rows) > ci.MAX_ROWS or not (proven or set(newest) - set(RESERVED)):
        return "unknown"
    if any(workflow(row) is None for row in runs):
        return "unknown"
    found = [row for row in runs if not any(replaced(row, by) for by in runs)]
    ended = {row.conclusion if row.status == "completed" else None for row in found} | set(newest.values())
    if ended & FAILED:
        return "failure"
    return "success" if all(row.passed for row in found) and "pending" not in newest.values() else "pending"


def put(writer: Connection, rows: list[Drawn]) -> None:
    for row in rows:
        app = (row.seen[0], row.seen[1])
        add_runs(writer, row.id - 10, 1, row.name, app, one=True, result=row.conclusion)
        writer.execute(
            "UPDATE hub.gh_check_run SET suite_id = %s, status = %s WHERE id = %s", (row.suite, row.status, row.id)
        )
        for n, name in enumerate(row.files):
            assert row.suite is not None
            sha = OTHER_HEAD if row.foreign and n == 0 else HEAD
            add_flow(writer, 10 * row.id + n + 1, row.suite, name, sha)


@pytest.mark.parametrize("held", [0, 299, 300, 301], ids=["few", "below the bound", "at it", "beyond it"])
def test_no_head_is_green_that_was_not_or_whose_newest_run_of_any_producer_did_not_pass(
    writer: Connection, held: int
) -> None:
    """Heads drawn at random, each part of each row missing or contradicting, with displays and with statuses of the
    hub's names from any account. The state is the one the written rules give; `success` only where the rule before was
    `success` too (`before`), and only if, by what the runs truly are, the newest run of every App, workflow and name
    passed."""
    states: Counter[str] = Counter()
    stricter = 0
    for seed in range(300 if held == 0 else 80):
        draw = random.Random(f"{held}-{seed}")
        contradicts = draw.choice(["id", "slug"])
        rows = [drawn(draw, one_id, contradicts) for one_id in draw.sample(range(40, 3_000), draw.randint(0, 9))]
        shown = Drawn(0, "", OWN_APP, None, "completed", "failure", OWN_APP, None, ())
        first = draw.choice([1, 20_001])
        rows += [replace(shown, id=first + 10 * n, name=f"due-{n}") for n in range(1, draw.randint(1, 4))]
        statuses = [
            (
                n,
                draw.choice([*RESERVED, "other/ci"]),
                draw.choice(["success"] * 6 + ["failure", "pending", "error"]),
                draw.choice(["dfx-agent[bot]"] * 4 + ["github-actions[bot]", None]),
            )
            for n in range(1, draw.choice([0, 0, 2, 4]) + 1)
        ]
        fill = max(held - len(rows), 0)
        passed = Drawn(0, "", INVENTED, None, "completed", "success", INVENTED, None, ())
        beside = [replace(passed, id=5_001 + 10 * n, name=f"check-{n}") for n in range(1, fill + 1)]
        with writer.transaction(force_rollback=True):
            put(writer, rows)
            add_runs(writer, 5_001, fill, "check", INVENTED)
            for status_id, context, state, login in statuses:
                add_status(writer, status_id, state, context, login)
            found = head(writer).state
        every = [*rows, *beside]
        assert found == expected(every, statuses), (seed, rows, statuses)
        newest = {(row.app, row.workflow, row.name): row for row in sorted(rows, key=lambda one: one.id)}
        if found == "success":
            assert before(every, statuses), (seed, rows, statuses)
            assert all(row.passed for row in newest.values() if row.app != OWN_APP), (seed, rows)
        stricter += found != "success" and before(every, statuses)
        states[found] += 1
    if held > ci.MAX_ROWS:
        assert (set(states), stricter) == ({"unknown"}, 0)
    else:
        assert min(states[one] for one in ("success", "failure", "pending", "unknown")) >= 2, states
        assert stricter >= 2  # the rule before was green on heads that are not


@pytest.mark.parametrize("held", [0, 299, 300])
@pytest.mark.parametrize("seed", range(12))
def test_an_ordinary_head_is_judged_by_its_newest_runs_and_not_held(writer: Connection, seed: int, held: int) -> None:
    """As GitHub sends them: several workflows with the same job names, beside another App, each job repeated in its own
    suite or a new one after a failure, a cancel or a run that never ended. Whatever came before, the head is green when
    the newest of each passed or was skipped, and red when one of them failed."""
    draw = random.Random(seed)
    producers: list[tuple[tuple[int, str], str | None, str]] = [
        (ci.ACTIONS, workflow, name) for workflow in ("ci.yml", "rel.yml") for name in ("build", "test")
    ]
    producers += [(INVENTED, None, "build"), (OTHER_APP, None, "build")]
    ids = iter(sorted(draw.sample(range(20, 3_000), 40)))
    rows = []
    for attempt in range(3):
        for number, (app, workflow, name) in enumerate(producers):
            if attempt < 2 and draw.random() < 0.4:
                continue
            ended = draw.choice(["success", "failure", "cancelled", None]) if attempt < 2 else "success"
            suite = 700 + number + (100 * attempt if draw.random() < 0.5 else 0)
            files = () if workflow is None else (workflow,)
            status = "in_progress" if ended is None else "completed"
            if attempt == 2 and draw.random() < 0.3:
                ended = "skipped"
            rows.append(Drawn(next(ids), name, app, workflow, status, ended, app, suite, files))
    with writer.transaction(force_rollback=True):
        put(writer, rows)
        add_runs(writer, 5_001, max(held - len(rows) - 3, 0), "check", INVENTED)
        add_runs(writer, 20_001, 3, "due tests", OWN_APP, result="failure")
        assert (head(writer).state, head(writer).reasons) == ("success", ())
        writer.execute("UPDATE hub.gh_check_run SET conclusion = 'failure' WHERE id = %s", (rows[-1].id,))
        assert head(writer).state == "failure"


BROKEN: list[Any] = [0, -1, True, 7.0, [], 2**63, ""]
"""Values that are no ID and no slug."""


def said(draw: random.Random, app: tuple[int, str]) -> Any:
    """What a payload says of the App of a run or a suite: the whole of it, or each part right, missing, another App's
    or unreadable."""
    if draw.random() < 0.75:
        return {"id": app[0], "slug": app[1]}
    other = draw.choice([one for one in (ci.ACTIONS, INVENTED, OTHER_APP, OWN_APP) if one != app])
    parts = {}
    for n, key in enumerate(("id", "slug")):
        how = draw.choice(["right"] * 3 + ["missing"] * 2 + ["null", "other", "broken"])
        if how != "missing":
            parts[key] = {"right": app[n], "null": None, "other": other[n], "broken": draw.choice(BROKEN)}[how]
    return draw.choice([parts] * 6 + [None, "no object"])


@dataclass(frozen=True)
class Raw:
    """A delivery of a check run in the suite 100 000 + its ID, as GitHub's payload has it."""

    id: int
    name: str
    status: str
    conclusion: str | None
    minute: int
    own: Any
    of: Any

    @property
    def order(self) -> tuple[int, int]:
        return (["queued", "in_progress", "completed"].index(self.status), self.minute)

    @property
    def sent(self) -> Sent:
        payload = run(self.id, self.status, self.minute, conclusion=self.conclusion, name=self.name)
        payload["check_run"]["app"] = self.own
        payload["check_run"]["check_suite"] |= {"id": 100_000 + self.id, "app": self.of}
        return Sent("check_run", payload)

    @property
    def kept(self) -> tuple[int | None, str | None]:
        """The App the projection before #4451 kept: the run's where it reads an ID there, else its suite's."""

        def app_id(app: Any) -> int | None:
            found = app.get("id") if isinstance(app, dict) else None
            return found if type(found) is int and 0 < found < 2**63 else None

        app = self.of if app_id(self.own) is None else self.own
        slug = app.get("slug") if isinstance(app, dict) else None
        return app_id(app), slug if isinstance(slug, str) and slug else None

    @property
    def torn(self) -> bool:
        """Whether what it says of its App cannot be true, part by part."""
        objects = [app for app in (self.own, self.of) if app is not None]
        if not all(isinstance(app, dict) for app in objects):
            return True
        ids = [app["id"] for app in objects if app.get("id") is not None]
        slugs = [app["slug"] for app in objects if app.get("slug") is not None]
        if not all(type(one) is int and 0 < one < 2**63 for one in ids) or not all(
            isinstance(one, str) and one for one in slugs
        ):
            return True
        by_id, by_slug = dict([ci.ACTIONS, OWN_APP]), {slug: one for one, slug in (ci.ACTIONS, OWN_APP)}
        pairs = [(one, slug) for one in ids for slug in slugs]
        mixed = any(by_id.get(one, slug) != slug or by_slug.get(slug, one) != one for one, slug in pairs)
        return mixed or len(set(ids)) > 1 or len(set(slugs)) > 1


def newest_of(raws: list[Raw]) -> dict[int, list[Raw]]:
    """The deliveries of each run at its newest order, by which nothing says which came last."""
    last = {raw.id: max(other.order for other in raws if other.id == raw.id) for raw in raws}
    return {one: [raw for raw in raws if raw.id == one and raw.order == order] for one, order in last.items()}


def raw_head(draw: random.Random) -> tuple[list[Raw], list[Sent], dict[int, tuple[str | None, ...]], list[Posted]]:
    """The deliveries of a head: up to 6 runs, some delivered twice, the workflow runs of their suites, the statuses."""
    raws: list[Raw] = []
    flows: list[Sent] = []
    files: dict[int, tuple[str | None, ...]] = {}
    for one_id in draw.sample(range(40, 3_000), draw.randint(1, 6)):
        app = draw.choice([ci.ACTIONS, ci.ACTIONS, INVENTED, OTHER_APP, OWN_APP])
        name, done = draw.choice(["build", "test"]), draw.random() < 0.95
        result = draw.choice(["success"] * 12 + RESULTS) if done else None
        first = Raw(one_id, name, "completed" if done else "queued", result, 5, said(draw, app), said(draw, app))
        raws.append(first)
        if draw.random() < 0.4:
            again = replace(first, minute=draw.choice([4, 5, 5, 5, 6]), own=said(draw, app), of=said(draw, app))
            raws.append(replace(again, conclusion=draw.choice([result, result, result, "success"])) if done else again)
        files[one_id] = ()
        if draw.random() < (0.97 if app == ci.ACTIONS else 0.1):
            files[one_id] = (draw.choice(["ci.yml"] * 4 + ["rel.yml", None]),)
            flow = workflow_run(1, "completed", 5, conclusion="success", run_id=one_id, suite=100_000 + one_id)
            flow["workflow_run"]["path"] = files[one_id][0]
            flows.append(Sent("workflow_run", flow))
    statuses: list[Posted] = [
        (
            n,
            draw.choice([*RESERVED, "other/ci"]),
            draw.choice(["success"] * 8 + ["failure", "pending"]),
            draw.choice(["dfx-agent[bot]"] * 4 + ["github-actions[bot]"]),
        )
        for n in range(1, draw.choice([0, 1, 2]) + 1)
    ]
    return raws, flows, files, statuses


def raw_green_before(raws: list[Raw], files: dict[int, tuple[str | None, ...]], statuses: list[Posted]) -> bool:
    """Whether the projection, the order and the rule before #4451 called the head green: at the newest order of each
    run one fact, else a tie, and `before` of what they kept."""
    rows = []
    for one_id, last in newest_of(raws).items():
        if len({(raw.kept, raw.conclusion) for raw in last}) > 1:
            return False
        raw = last[0]
        rows.append(
            Drawn(one_id, raw.name, INVENTED, None, raw.status, raw.conclusion, raw.kept, 100_000, files[one_id])
        )
    return before(rows, statuses)


def counts_at_github(raw: Raw) -> bool:
    """Whether the readers of GitHub's own lists took the run for a check before #4451 too: every one but a run with the
    hub's ID, whatever slug stands beside it, or with the hub's slug where no ID does."""
    app = raw.own if isinstance(raw.own, dict) else {}
    return app.get("id") != OWN_APP[0] and not (app.get("id") is None and app.get("slug") == OWN_APP[1])


def as_listed(raws: list[Raw]) -> None:
    """The callers of a commit the mirror leaves unknown read GitHub's lists: the hub and the device judge each run of
    them as before."""
    for raw in raws:
        item = raw.sent.payload["check_run"]
        assert (not rules.marked(item), not merge.is_display(item)) == (counts_at_github(raw),) * 2, item


@pytest.mark.parametrize("slug", ["other-ci", "", 5])
def test_a_passed_run_with_the_hub_s_id_beside_another_slug_proves_nothing_anywhere(
    writer: Connection, slug: Any
) -> None:
    """Review 1 of #4451 at `49305f16`: the mirror leaves its commit unknown, and on GitHub's lists it is no check of
    the head, neither alone nor as the check a repository requires."""
    raw = Raw(11, "lint", "completed", "success", 5, {"id": OWN_APP[0], "slug": slug}, None)
    deliver(writer, [raw.sent])
    found = head(writer)
    assert (found.state, found.runs, found.statuses, found.workflow_runs) == ("unknown", (), (), ())
    item = raw.sent.payload["check_run"]
    listed = rules.judged([{**item, **rules.marked(item)}])
    assert (rules.checks_state(listed, []), rules.required_state(("lint",), listed, [])) == ("none", "pending")
    assert merge.checks_state([one for one in [item] if not merge.is_display(one)], []) == "none"


@pytest.mark.parametrize("part", range(4))
def test_no_head_is_green_that_was_not_from_its_raw_deliveries_on(writer: Connection, part: int) -> None:
    """Heads drawn at random as deliveries: the App of each run and of its suite whole, or in parts that are missing,
    null, unreadable or another App's, and a run also delivered twice, at one time or not. Through the projection, the
    digest, the ties, the rows and the state the answer is the same in every order of the deliveries; it is `success`
    only where it was before, and never where the newest delivery of a run contradicts itself. A commit it leaves
    unknown is answered without a row, and its callers judge GitHub's own rows as before."""
    states: Counter[str] = Counter()
    torn = stricter = 0
    for seed in range(100):
        draw = random.Random(f"raw-{part}-{seed}")
        raws, flows, files, statuses = raw_head(draw)
        sent = [raw.sent for raw in raws] + flows
        sent += [
            Sent("status", status(n, state, 5, context=context, sender=login)) for n, context, state, login in statuses
        ]
        found = set()
        for order in (sent, sent[::-1], draw.sample(sent, len(sent))):
            with writer.transaction(force_rollback=True):
                deliver(writer, order)
                answer = head(writer)
                found.add(answer.state)
                rows = (*answer.runs, *answer.statuses, *answer.workflow_runs)
                assert answer.state != "unknown" or not (rows or answer.counts)
        as_listed(raws)
        assert len(found) == 1, (seed, raws, found)
        [state] = found
        green = raw_green_before(raws, files, statuses)
        contested = any(raw.torn for last in newest_of(raws).values() for raw in last)
        assert state != "success" or green, (seed, raws, files, statuses)
        assert state == "unknown" or not contested, (seed, raws)
        torn += contested and green
        stricter += state != "success" and green
        states[state] += 1
    assert min(states["success"], states["unknown"], torn) >= 5, (states, torn)
    assert stricter >= torn


@pytest.mark.parametrize("seed", range(12))
def test_an_ordinary_head_is_not_held_from_its_raw_deliveries_on(writer: Connection, seed: int) -> None:
    """As GitHub sends them: the run and its suite name one App whole, each run is created, then completed, through both
    hooks and in any order, beside displays of the hub."""
    draw = random.Random(seed)
    producers = [(ACTIONS, "ci.yml", "build"), (ACTIONS, "rel.yml", "build"), (INVENTED, None, "build")]
    producers += [(OTHER_APP, None, "test"), (OWN_APP, None, "due tests")]
    sent = []
    for n, (app, workflow, name) in enumerate(producers):
        named = {"id": app[0], "slug": app[1]}
        for attempt in (1, 2):
            one_id = 100 * attempt + n
            passed = "success" if attempt == 2 and app != OWN_APP else "failure"
            raw = Raw(one_id, name, "completed", passed, 10 * attempt + 5, named, named)
            sent += [replace(raw, status="queued", conclusion=None, minute=10 * attempt).sent, raw.sent]
            if workflow is not None:
                flow = workflow_run(1, "completed", 30, conclusion="success", run_id=one_id, suite=100_000 + one_id)
                flow["workflow_run"]["path"] = workflow
                sent.append(Sent("workflow_run", flow))
    sent = doubled(sent)
    draw.shuffle(sent)
    with writer.transaction(force_rollback=True):
        deliver(writer, sent)
        found = head(writer)
        assert (found.state, found.reasons, found.counts) == ("success", (), {"success": 4})
        assert writer.execute(OPEN).fetchall() == []


@pytest.mark.parametrize("login", FOREIGN)
@pytest.mark.parametrize("context", RESERVED)
def test_a_status_another_account_posted_in_the_hub_s_name_counts(
    writer: Connection, context: str, login: str | None
) -> None:
    """At the bound of 300 runs, a display among them: a failure stays one, also below the hub's own newer word."""
    with writer.transaction(force_rollback=True):
        add_runs(writer, 1001, ci.MAX_ROWS - 1, "check", INVENTED)
        add_runs(writer, 9002, 1, "due tests", OWN_APP)
        add_status(writer, 70, "failure", context, login)
        found = head(writer)
        assert (found.state, found.counts) == ("failure", {"success": ci.MAX_ROWS - 1, "failure": 1})
        add_status(writer, 71, "success", context, "dfx-agent[bot]")
        assert head(writer).state == "failure"
        add_status(writer, 72, "success", context, login)
        assert (head(writer).state, head(writer).counts) == ("success", {"success": ci.MAX_ROWS})


@pytest.mark.parametrize("state", ["failure", "pending", "success"])
@pytest.mark.parametrize("context", RESERVED)
def test_the_hub_s_own_status_holds_no_head_at_the_bound(writer: Connection, context: str, state: str) -> None:
    with writer.transaction(force_rollback=True):
        add_runs(writer, 1001, ci.MAX_ROWS - 1, "check", INVENTED)
        add_runs(writer, 9002, 1, "due tests", OWN_APP)
        add_status(writer, 70, state, context, "dfx-agent[bot]")
        assert (head(writer).state, head(writer).counts) == ("success", {"success": ci.MAX_ROWS - 1})


@pytest.mark.parametrize("login", ["dfx-agent[bot]", *FOREIGN])
@pytest.mark.parametrize("context", RESERVED)
def test_a_status_in_the_hub_s_name_proves_no_check(writer: Connection, context: str, login: str | None) -> None:
    """Whoever posted it: a head with nothing else, or with a display alone, has no check."""
    with writer.transaction(force_rollback=True):
        add_status(writer, 70, "success", context, login)
        assert (head(writer).state, head(writer).reasons) == ("unknown", ("not_held",))
        add_runs(writer, 9002, 1, "due tests", OWN_APP)
        assert (head(writer).state, head(writer).reasons) == ("unknown", ("not_held",))


@pytest.mark.parametrize("case", ["not_held", "switch_off", "unsettled", "projector_behind", "rebuilding"])
def test_missing_or_outdated_data_is_unknown(writer: Connection, case: str) -> None:
    """E-93: checks that are missing or not current are `unknown` with their reason and no rows, never green."""
    with writer.transaction(force_rollback=True):
        if case != "not_held":
            deliver(writer, [Sent("check_run", run(1, "completed", 3, conclusion="success"))])
        now = NOW
        if case == "unsettled":  # a second fact of the same run at the same rank and time: a tie
            deliver(writer, [Sent("check_run", run(1, "completed", 3, conclusion="failure"))])
        if case == "projector_behind":
            stored(writer, Sent("status", status(71, "failure", 6)), NOW)
            now = NOW + timedelta(seconds=ci.LAG_SECONDS + 1)
        if case == "rebuilding":
            cli.request_rebuild(writer, NOW)
        found = head(writer, now=now, enabled=case != "switch_off")
        assert (found.state, found.reasons, found.runs) == ("unknown", (case,), ())


def test_a_delivery_that_waits_less_than_the_lag_leaves_the_checks_current(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("status", status(70, "success", 5))])
        stored(writer, Sent("status", status(71, "failure", 6)), NOW)
        assert head(writer, now=NOW + timedelta(seconds=ci.LAG_SECONDS)).state == "success"


def test_the_consumer_s_switches_are_both_needed() -> None:
    class Features:
        def __init__(self, *on: str) -> None:
            self.on = set(on)

        def enabled(self, name: str) -> bool:
            return name in self.on

    assert ci.enabled_in(Features("github_mirror", "github_mirror_checks_model"))
    assert not ci.enabled_in(Features("github_mirror_checks_model"))
    assert not ci.enabled_in(Features("github_mirror"))


def test_runs_of_one_name_in_two_workflows_both_count(writer: Connection) -> None:
    """A newer run supersedes an older one of its App and name only in the same workflow, so a job name
    two workflows share counts in both, and the older one's failure is not hidden by the newer one's success."""
    with writer.transaction(force_rollback=True):
        deliver(
            writer,
            [
                Sent("workflow_run", workflow_run(1, "completed", 2, conclusion="failure", run_id=901, suite=501)),
                Sent("check_run", run(10, "completed", 2, conclusion="failure", name="build", suite=501, app=ACTIONS)),
                Sent(
                    "workflow_run",
                    workflow_run(
                        1, "completed", 3, conclusion="success", run_id=902, suite=502, path=".github/workflows/rel.yml"
                    ),
                ),
                Sent("check_run", run(11, "completed", 3, conclusion="success", name="build", suite=502, app=ACTIONS)),
            ],
        )
        found = head(writer)
        assert (found.state, found.counts) == ("failure", {"failure": 1, "success": 1})


def test_an_actions_run_whose_workflow_run_is_not_held_leaves_the_head_unknown(writer: Connection) -> None:
    """Which run a GitHub Actions run supersedes depends on its workflow, which only its workflow run names: the head
    stays `unknown` until that one is held, and then the failure of the other workflow counts."""
    older = run(10, "completed", 2, conclusion="failure", name="build", suite=501, app=ACTIONS)
    newer = run(11, "completed", 3, conclusion="success", name="build", suite=777, app=ACTIONS)
    with writer.transaction(force_rollback=True):
        deliver(
            writer,
            [
                Sent("workflow_run", workflow_run(1, "completed", 2, conclusion="failure", run_id=901, suite=501)),
                Sent("check_run", older),
                Sent("check_run", newer),
            ],
        )
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        held = workflow_run(1, "completed", 3, conclusion="success", run_id=903, suite=777, path="r.yml")
        deliver(writer, [Sent("workflow_run", held)])
        assert head(writer).state == "failure"


def test_an_actions_run_whose_held_workflow_run_names_no_file_leaves_the_head_unknown(writer: Connection) -> None:
    """Review 2 of #2256 after its merge: two GitHub Actions runs named `build` in two suites, the older failing in a
    known workflow, the newer passing in a workflow run that is held but whose `path` could not be read. Without its
    file nothing says whether the newer run supersedes the older one's failure, so the head stays `unknown` until a
    fact of that workflow run brings its file."""
    older = run(10, "completed", 2, conclusion="failure", name="build", suite=501, app=ACTIONS)
    newer = run(11, "completed", 3, conclusion="success", name="build", suite=777, app=ACTIONS)
    pathless = workflow_run(1, "completed", 3, conclusion="success", run_id=903, suite=777)
    pathless["workflow_run"] = {key: value for key, value in pathless["workflow_run"].items() if key != "path"}
    with writer.transaction(force_rollback=True):
        deliver(
            writer,
            [
                Sent("workflow_run", workflow_run(1, "completed", 2, conclusion="failure", run_id=901, suite=501)),
                Sent("check_run", older),
                Sent("check_run", newer),
                Sent("workflow_run", pathless),
            ],
        )
        assert one(writer, "SELECT workflow_file FROM hub.gh_workflow_run WHERE id = 903") == (None,)
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        named = workflow_run(1, "completed", 4, conclusion="success", run_id=903, suite=777, path="r.yml")
        deliver(writer, [Sent("workflow_run", named)])
        assert head(writer).state == "failure"


def test_a_range_taken_with_the_switch_off_is_not_projected_until_a_rebuild_with_it_on(writer: Connection) -> None:
    """A failing run delivered while the switch was off is not in the mirror, so the head is `unknown` - never the
    green of the later run - until a rebuild with the switch on replays it."""
    with writer.transaction(force_rollback=True):
        stored(writer, Sent("check_run", run(1, "completed", 2, conclusion="failure")), NOW)
        while projector.project_one(writer, NOW) is not None:  # the switch off
            pass
        deliver(writer, [Sent("check_run", run(2, "completed", 3, conclusion="success", name="test"))])
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("not_projected",))
        cli.request_rebuild(writer, NOW)
        project_all(writer)
        assert head(writer).state == "failure"


def test_a_failed_first_delivery_leaves_its_commit_unknown_and_no_other(writer: Connection) -> None:
    strange = run(1, "completed", 2, conclusion="failure")
    strange["check_run"] = {**strange["check_run"], "status": "parked"}
    with writer.transaction(force_rollback=True):
        deliver(
            writer,
            [
                Sent("check_run", strange),
                Sent("check_run", run(2, "completed", 3, conclusion="success")),
                Sent("check_run", run(3, "completed", 3, conclusion="success", sha=OTHER_HEAD)),
            ],
        )
        assert one(writer, "SELECT head_sha FROM hub.gh_sync_reason WHERE closed_at IS NULL") == (HEAD,)
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        assert head(writer, OTHER_HEAD).state == "success"


def test_a_delivery_without_a_readable_object_id_leaves_its_commit_unknown(writer: Connection) -> None:
    """A delivery of S4 whose object ID cannot be read is recorded closed (kind `delivery`), as S3a records it, and
    with the commit and repository its payload names it keeps that commit `unknown`; one that names no readable commit
    blocks no head (the gap the module docstring of `agent_hub.ghmirror.ci` names)."""
    nameless = run(1, "completed", 2, conclusion="failure")
    nameless["check_run"] = {key: value for key, value in nameless["check_run"].items() if key != "id"}
    headless = run(5, "completed", 2, conclusion="failure", sha=OTHER_HEAD)
    headless["check_run"] = {key: value for key, value in headless["check_run"].items() if key != "head_sha"}
    with writer.transaction(force_rollback=True):
        deliver(
            writer,
            [
                Sent("check_run", nameless),
                Sent("check_run", headless),
                Sent("check_run", run(2, "completed", 3, conclusion="success")),
                Sent("check_run", run(3, "completed", 3, conclusion="success", sha=OTHER_HEAD)),
            ],
        )
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        assert head(writer, OTHER_HEAD).state == "success"


def test_a_rebuild_whose_replay_runs_with_the_switch_off_leaves_the_range_not_projected(writer: Connection) -> None:
    """The rebuild clears S4's tables with the switch on, the switch goes off for the replay, which skips S4's events,
    and comes on again before a delivery is taken with it off: the range is not projected, so the head is `unknown`."""
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(1, "completed", 2, conclusion="failure"))])
        cli.request_rebuild(writer, NOW)
        while (step := projector.project_one(writer, NOW, checks_on=True)) is not None and step.name != "cleared":
            pass  # the start and the clearing, with the switch on
        while projector.project_one(writer, NOW) is not None:  # the replay, with the switch off
            pass
        deliver(writer, [Sent("check_run", run(2, "completed", 3, conclusion="success", name="test"))])
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("not_projected",))


def test_a_rebuild_with_the_switch_off_leaves_s4_s_tables_as_they_are(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rebuild, "BATCH", 2)
    with writer.transaction():
        deliver(writer, life())
    before = mirror(writer)
    with writer.transaction():
        cli.request_rebuild(writer, NOW)
    steps = []
    while (step := projector.project_one(writer, NOW)) is not None:  # the switch off
        steps.append(step)
    cleared = {step.name for step in steps if step.outcome == "rebuild"}
    assert not cleared & {"gh_check_run", "gh_status", "gh_workflow_run"}
    assert mirror(writer) == before
    # the rebuild's start ended the range and its replay ran with the switch off
    assert head(writer, enabled=False).reasons == ("switch_off", "not_projected")


def test_a_nameless_delivery_stored_with_the_switch_off_keeps_its_commit_unknown_after_a_rebuild_with_it_on(
    writer: Connection,
) -> None:
    """A delivery of S4 whose object ID cannot be read, taken with the switch off (skipped, no record), gets its record
    of kind `delivery` with its commit in the replay of a rebuild with the switch on, so the head is `unknown`; a second
    rebuild records it no second time."""
    nameless = run(1, "completed", 2, conclusion="failure")
    nameless["check_run"] = {key: value for key, value in nameless["check_run"].items() if key != "id"}
    records = "SELECT count(*) FROM hub.gh_sync_reason WHERE kind = 'delivery' AND head_sha = %s"
    # one without its commit either: its replay records nothing, as a replay records no delivery of S3a again
    blind_run = {key: value for key, value in nameless["check_run"].items() if key != "head_sha"}
    blind = {**nameless, "check_run": blind_run}
    with writer.transaction(force_rollback=True):
        for item in (
            Sent("check_run", nameless),
            Sent("check_run", blind),
            Sent("check_run", run(2, "completed", 3, conclusion="success")),
        ):
            stored(writer, item, NOW)
        while projector.project_one(writer, NOW) is not None:  # the switch off
            pass
        assert one(writer, records, HEAD) == (0,)
        for _ in range(2):
            cli.request_rebuild(writer, NOW)
            project_all(writer)
            assert one(writer, records, HEAD) == (1,)
            assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason WHERE head_sha IS NULL") == (0,)
            found = head(writer)
            assert (found.state, found.reasons) == ("unknown", ("unsettled",))


def _rebuild(writer: Connection, *, clearing: list[bool], replay: bool) -> None:
    """A rebuild whose start and clearing steps run with the switch as `clearing` names step by step (the last value
    for every further step) and whose replay runs with the switch `replay`."""
    cli.request_rebuild(writer, NOW)
    taken = 0
    while True:
        step = projector.project_one(writer, NOW, checks_on=clearing[min(taken, len(clearing) - 1)])
        taken += 1
        if step is None or step.name == "cleared":
            break
    while projector.project_one(writer, NOW, checks_on=replay) is not None:
        pass


@pytest.mark.parametrize(
    ("clearing", "reason"),
    [
        ([False], "not_projected"),  # cleared with the switch off, replayed with it on
        # the start, the repository and the run cleared with the switch on, then it goes off amid the statuses
        ([True, True, True, True, False], "not_projected"),
    ],
    ids=["cleared_off_replayed_on", "off_partway_through_the_clearing"],
)
def test_a_replay_after_a_clearing_that_did_not_empty_s4_s_tables_is_not_projected(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, clearing: list[bool], reason: str
) -> None:
    """A replay from position 0 starts the range at 0 only when the clearing emptied S4's tables (`checks_cleared`):
    else rows an earlier pass wrote stay beside the replayed ones, so the replay's range counts as not projected and
    the head is `unknown`, until a rebuild with the switch on throughout."""
    monkeypatch.setattr(rebuild, "BATCH", 1)
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(1, "completed", 2, conclusion="success"))])
        deliver(writer, [Sent("status", status(70, "success", 2)), Sent("status", status(71, "success", 3))])
        _rebuild(writer, clearing=clearing, replay=True)
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", (reason,))
        _rebuild(writer, clearing=[True], replay=True)  # a rebuild with the switch on throughout covers the range
        assert head(writer).state == "success"


def approval(review_id: int, minute: int) -> Sent:
    """A `pull_request_review` `submitted` of pull request 12, whose rows `rebuild` clears before S4's."""
    item = {
        "id": review_id,
        "state": "approved",
        "submitted_at": at(minute),
        "commit_id": HEAD,
        "user": {"login": "dev-one", "id": 5},
    }
    payload = {"action": "submitted", "review": item, "pull_request": {"number": 12}, **REPOSITORY}
    return Sent("pull_request_review", payload)


@pytest.mark.parametrize(
    ("clearing", "emptied"),
    [([False, False, False, True], True), ([True, True, True, False], False)],
    ids=["switched_on_amid_the_reviews", "switched_off_amid_the_reviews"],
)
def test_a_switch_that_changes_while_the_reviews_are_cleared_records_whether_s4_s_tables_were_emptied(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, clearing: list[bool], emptied: bool
) -> None:
    """Review 2 of #2258: the clearing takes the reviews' tables in batches of one row while the switch changes.
    `checks_cleared` is true only where S4's tables are empty at the end of the clearing, so a replay counts the range
    from 0 only then; a rebuild of the same deliveries twice ends in the same rows."""
    monkeypatch.setattr(rebuild, "BATCH", 1)
    held = (
        "SELECT checks_cleared, (SELECT count(*) FROM hub.gh_check_run) FROM hub.gh_position WHERE name = 'projector'"
    )
    reviews_held = "SELECT id, state, seq FROM hub.gh_review ORDER BY id"
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(1, "completed", 2, conclusion="failure")), approval(301, 2)])
        deliver(writer, [approval(302, 3)])
        before = (mirror(writer), writer.execute(reviews_held).fetchall())
        cli.request_rebuild(writer, NOW)
        taken = 0
        while True:
            step = projector.project_one(writer, NOW, checks_on=clearing[min(taken, len(clearing) - 1)])
            taken += 1
            if step is None or step.name == "cleared":
                break
        assert one(writer, held) == (emptied, 0 if emptied else 1)
        project_all(writer)
        found = head(writer)
        if emptied:
            assert found.state == "failure"
        else:
            assert (found.state, found.reasons) == ("unknown", ("not_projected",))
        for _ in range(2):
            _rebuild(writer, clearing=[True], replay=True)
            assert (mirror(writer), writer.execute(reviews_held).fetchall()) == before
            assert head(writer).state == "failure"


def test_s4_s_tables_are_the_last_the_clearing_takes() -> None:
    """A step with the switch off ends the clearing once it reaches S4's tables (`rebuild.CLEARED`), so no table may
    follow them that a later step with the switch on would clear without them."""
    assert set(rebuild.TABLES[-len(rebuild.CHECK_TABLES) :]) == rebuild.CHECK_TABLES


def test_two_copies_of_a_status_end_in_the_same_state_in_either_order(writer: Connection) -> None:
    """A status is written once: a copy that arrives more than five minutes before the status's own time is refused
    (`future`) only while the mirror does not hold the status; once held, a copy is nothing whenever it arrived."""
    late = NOW + timedelta(minutes=30)
    payload = status(70, "success", 5)
    early_now = BASE - timedelta(hours=1)  # the status's time (minute 5) lies an hour after this arrival
    open_reasons = "SELECT count(*) FROM hub.gh_sync_reason WHERE closed_at IS NULL"
    ends = []
    for order in ((early_now, late), (late, early_now)):
        with writer.transaction(force_rollback=True):
            for received in order:
                deliver(writer, [Sent("status", payload)], received)
            found = head(writer, now=max(order))
            ends.append((mirror(writer)["gh_status"], one(writer, open_reasons), found.state, found.reasons))
    assert ends[0] == ends[1]
    assert ends[0][1:] == ((0,), "success", ())


def test_a_newer_fact_of_one_attempt_leaves_the_reason_of_another_open(writer: Connection) -> None:
    """A reason of a workflow run names its run and attempt, as its row is keyed: a newer fact of attempt 1 closes
    attempt 1's reasons only, so the failed delivery of attempt 2 keeps the commit `unknown` until attempt 2's own
    newer fact arrives."""
    broken = workflow_run(2, "completed", 4, conclusion="failure")
    broken["workflow_run"] = {**broken["workflow_run"], "status": "parked"}
    open_reasons = "SELECT kind, object_id, cause FROM hub.gh_sync_reason WHERE closed_at IS NULL"
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("status", status(70, "success", 1))])
        deliver(writer, [Sent("workflow_run", workflow_run(1, "requested", 1))])
        deliver(writer, [Sent("workflow_run", broken)])
        deliver(writer, [Sent("workflow_run", workflow_run(1, "completed", 5, conclusion="success"))])
        second = checks.reason_object(900, 2)
        assert writer.execute(open_reasons).fetchall() == [("workflow_run", second, "field_missing")]
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        deliver(writer, [Sent("workflow_run", workflow_run(2, "completed", 6, conclusion="success"))])
        assert writer.execute(open_reasons).fetchall() == []
        found = head(writer)
        assert found.state == "success"
        assert [(item.attempt, item.conclusion) for item in found.workflow_runs] == [(2, "success")]


class _Between:
    """A connection that runs a step before the first execution of each named statement, as another process's
    transaction committing between two statements of `ci.head_checks` would."""

    def __init__(self, connection: Connection, before: dict[str, Any]) -> None:
        self.connection, self.before = connection, before

    def execute(self, statement: str, params: Any = None) -> Any:
        if statement in self.before:
            self.before.pop(statement)()
        return self.connection.execute(statement) if params is None else self.connection.execute(statement, params)


def test_a_rebuild_between_the_reads_of_a_head_is_unknown(writer: Connection) -> None:
    """A rebuild that starts after `ci.POSITION`, clears S4's tables before the runs are read and replays them before
    the statuses are read leaves the runs missing: the head is `unknown` (`rebuilding`, `ci.AGAIN`), never the green of
    the statuses alone."""

    def clear() -> None:
        cli.request_rebuild(writer, NOW)
        while (step := projector.project_one(writer, NOW, checks_on=True)) is not None and step.name != "cleared":
            pass

    def replay() -> None:
        project_all(writer)

    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(1, "completed", 2, conclusion="failure"))])
        deliver(writer, [Sent("status", status(70, "success", 3))])
        assert head(writer).state == "failure"
        between = _Between(writer, {ci.RUNS: clear, ci.STATUSES: replay})
        found = ci.head_checks(between, REPO_ID, OWNER, HEAD, NOW, enabled=True)
        assert (found.state, found.reasons, found.runs) == ("unknown", ("rebuilding",), ())
        assert head(writer).state == "failure"  # the rebuild ended: the next read is whole again


def test_deliveries_projected_between_the_reads_of_a_head_are_unknown(writer: Connection) -> None:
    """Review 2 of #2256: the projector takes status 70 `failure` (`failure`) and then run 1 `success` (`failure`);
    after the runs are read it takes run 2 `failure` (`failure`) and then status 71 of status 70's context `success`
    (`failure`, run 2 still failing). No projected state is green, but the runs of before and the statuses of after
    would give `success`: the position changed visibly between `ci.POSITION` and `ci.AGAIN`, so the head is `unknown`
    (`moved`)."""

    def project() -> None:
        deliver(
            writer,
            [
                Sent("check_run", run(2, "completed", 4, conclusion="failure", name="test")),
                Sent("status", status(71, "success", 4)),
            ],
        )

    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("status", status(70, "failure", 3))])
        assert head(writer).state == "failure"
        deliver(writer, [Sent("check_run", run(1, "completed", 2, conclusion="success"))])
        assert head(writer).state == "failure"
        between = _Between(writer, {ci.STATUSES: project})
        found = ci.head_checks(between, REPO_ID, OWNER, HEAD, NOW, enabled=True)
        assert (found.state, found.reasons, found.runs) == ("unknown", ("moved",), ())
        assert head(writer).state == "failure"  # read again, after the step: one state, `failure`


@pytest.mark.parametrize("table", ["gh_check_run", "gh_status", "gh_workflow_run"])
def test_a_commit_with_more_rows_than_read_is_unknown(writer: Connection, table: str) -> None:
    rows = {
        "gh_check_run": "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, status,"
        " conclusion, fact_digest, seq, as_of, written_at, source, owner) SELECT 1000 + n, %s, %s, 'check-' || n, 777,"
        " 'invented-ci', 'completed', 'success', sha256(n::text::bytea), 1, %s, %s, 'delivery', %s"
        " FROM generate_series(1, %s) n",
        "gh_status": "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, seq, as_of, written_at,"
        " source, owner) SELECT 1000 + n, %s, %s, 'context-' || n, 'success', 1, %s, %s, 'delivery', %s"
        " FROM generate_series(1, %s) n",
        "gh_workflow_run": "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, status, conclusion,"
        " linked_numbers, fact_digest, seq, as_of, written_at, source, owner) SELECT 1000 + n, %s, %s, 1, 'completed',"
        " 'success', '{}', sha256(n::text::bytea), 1, %s, %s, 'delivery', %s FROM generate_series(1, %s) n",
    }
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("status", status(70, "success", 5))])
        # another owner's rows of the same commit count for that owner alone
        writer.execute(rows[table], (REPO_ID, HEAD, NOW, NOW, FORGER, ci.MAX_ROWS + 1))
        assert head(writer).state == "success"
        writer.execute(rows[table], (REPO_ID, HEAD, NOW, NOW, OWNER, ci.MAX_ROWS + 1))
        found = head(writer)
        assert (found.state, found.reasons, found.workflow_runs) == ("unknown", ("too_many",), ())


def test_a_delivery_taken_with_the_switch_off_is_not_projected_before_any_further_step(writer: Connection) -> None:
    """The range counts only while the projector's last step ran with the switch on: a failing run taken with it off
    makes the head `unknown` at once, also when the switch is on again and the projector took no step since."""
    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("check_run", run(1, "completed", 2, conclusion="success"))])
        assert head(writer).state == "success"
        stored(writer, Sent("check_run", run(2, "completed", 3, conclusion="failure", name="test")), NOW)
        assert projector.project_one(writer, NOW) is not None  # the switch off: skipped
        found = head(writer, enabled=True)
        assert (found.state, found.reasons) == ("unknown", ("not_projected",))


def test_a_held_status_repairs_a_failed_copy_in_a_rebuild(writer: Connection) -> None:
    """Copy B of a status fails with an error of the projector and opens its reason `failed`; a rebuild replays copy A
    (written) and copy B (held), which repairs B's reason, so the head reads `success` again."""
    payload = status(70, "success", 2)

    def failing(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("the write of copy B fails")

    with writer.transaction(force_rollback=True):
        deliver(writer, [Sent("status", payload)])
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(store, "apply", failing)
            deliver(writer, [Sent("status", {**payload, "installation": {"id": INSTALLATION}}, APP_HOOK)])
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        assert one(writer, "SELECT kind, object_id, cause FROM hub.gh_sync_reason WHERE closed_at IS NULL") == (
            "status",
            70,
            "failed",
        )
        cli.request_rebuild(writer, NOW)
        project_all(writer)
        assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason WHERE closed_at IS NULL") == (0,)
        assert head(writer).state == "success"


def test_a_replayed_stale_fact_leaves_the_reason_of_another_delivery_open(writer: Connection) -> None:
    """Review 2 of #2256 after its merge: run 1 completes with `success`, a later completed fact of it lacks its name
    and opens `field_missing`, and a delayed copy of its queued state arrives last (a skip). Live the reason stays
    open and the head is `unknown`. A rebuild replays the three: the second fails again, and the skipped third repairs
    only its own delivery's reasons (`store.REPAIR_OWN`), so the reason stays open and the held `success` never reads
    green, over two rebuilds."""
    nameless = run(1, "completed", 4, conclusion="failure")
    nameless["check_run"] = {key: value for key, value in nameless["check_run"].items() if key != "name"}
    sent = [
        Sent("check_run", run(1, "completed", 3, conclusion="success")),
        Sent("check_run", nameless),
        Sent("check_run", run(1, "queued", 1)),
    ]
    open_reasons = "SELECT kind, object_id, cause FROM hub.gh_sync_reason WHERE closed_at IS NULL"
    expected = [("check_run", 1, "field_missing")]
    held = "SELECT status, conclusion FROM hub.gh_check_run WHERE id = 1"
    with writer.transaction(force_rollback=True):
        steps = deliver(writer, sent)
        assert [step.outcome for step in steps] == ["projected", "failed", "projected"]
        assert writer.execute(open_reasons).fetchall() == expected
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        for _ in range(2):
            cli.request_rebuild(writer, NOW)
            project_all(writer)
            assert writer.execute(open_reasons).fetchall() == expected
            assert one(writer, held) == ("completed", "success")
            found = head(writer)
            assert (found.state, found.reasons) == ("unknown", ("unsettled",))


def _failing_for(patch: pytest.MonkeyPatch, seqs: set[int]) -> None:
    """Let `store.apply` fail with an error of the projector for the deliveries `seqs`."""
    applied = store.apply

    def apply(connection: Connection, found: Any, delivery: store.Delivery, now: Any, **kwargs: Any) -> Any:
        if delivery.seq in seqs:
            raise RuntimeError("the write of this delivery fails")
        return applied(connection, found, delivery, now, **kwargs)

    patch.setattr(store, "apply", apply)


def test_a_replayed_failure_gets_its_reason_beside_a_later_delivery_s(writer: Connection) -> None:
    """Review 2 of #2432: run 1 completes with `success`, a later completed `failure` of it fails in the
    projector, and a delayed copy of its queued state fails too, so the open reason names that last delivery.
    After only the last one's error is fixed, a rebuild replays the failing `failure`, which gets a reason of
    its own (`store.SUPERSEDE`), and then the queued copy, which writes nothing and repairs only its own delivery:
    the head stays `unknown` over two rebuilds, never the held `success`. With the other error fixed as well
    the replay writes the `failure`."""
    sent = [
        Sent("check_run", run(1, "completed", 3, conclusion="success")),
        Sent("check_run", run(1, "completed", 4, conclusion="failure")),
        Sent("check_run", run(1, "queued", 1)),
    ]
    open_reasons = "SELECT kind, object_id, cause, seq FROM hub.gh_sync_reason WHERE closed_at IS NULL"
    with writer.transaction(force_rollback=True):
        first, failure, queued = (stored(writer, item, NOW) for item in sent)
        with pytest.MonkeyPatch.context() as patch:
            _failing_for(patch, {failure, queued})
            assert [step.outcome for step in project_all(writer)] == ["projected", "failed", "failed"]
        assert first < failure < queued
        assert writer.execute(open_reasons).fetchall() == [("check_run", 1, "failed", queued)]
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        with pytest.MonkeyPatch.context() as patch:
            _failing_for(patch, {failure})  # only the queued copy's error is fixed
            for _ in range(2):
                cli.request_rebuild(writer, NOW)
                project_all(writer)
                assert writer.execute(open_reasons).fetchall() == [("check_run", 1, "failed", failure)]
                found = head(writer)
                assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        cli.request_rebuild(writer, NOW)
        project_all(writer)
        assert writer.execute(open_reasons).fetchall() == []
        assert head(writer).state == "failure"


@pytest.mark.parametrize("first", ["success", "failure"])
def test_a_tie_ends_alike_in_both_orders(writer: Connection, first: str) -> None:
    """Two facts of one run at the same order key with different digests: whichever comes first, the larger digest is
    kept, and the run has its open reason `tie` (both decisions of `checkstore.decide`, written and kept)."""
    second = "failure" if first == "success" else "success"
    sent = [Sent("check_run", run(1, "completed", 3, conclusion=first))]
    sent.append(Sent("check_run", run(1, "completed", 3, conclusion=second)))
    rows = in_order(writer, sent)
    assert rows == in_order(writer, list(reversed(sent)))
    assert [(kind, object_id, cause) for kind, object_id, _, cause, _ in rows["open_reasons"]] == [
        ("check_run", 1, "tie")
    ]


def _rebuild_on(writer: Connection) -> dict[str, list[tuple[Any, ...]]]:
    """A rebuild of the mirror with the switch on throughout; S4's rows and open reasons after it."""
    cli.request_rebuild(writer, NOW)
    project_all(writer)
    return mirror(writer)


@pytest.mark.parametrize("case", ["tie", "future"])
def test_a_replay_is_the_first_projection_of_deliveries_taken_with_the_switch_off(
    writer: Connection, case: str
) -> None:
    """S4's deliveries stored while the switch was off are first projected by the replay of a rebuild with it on, which
    leaves the reasons a first projection leaves: a tie keeps its reason `tie`, a status timed far after its arrival
    its reason `future` (no row), so the head is `unknown`, never the green of the rest; a second rebuild changes
    nothing."""
    green = Sent("check_run", run(1, "completed", 2, conclusion="success"))
    if case == "tie":  # a second fact of the run at the same order key, another conclusion
        sent = [green, Sent("check_run", run(1, "completed", 2, conclusion="failure"))]
    else:  # a status 2 hours after its arrival
        sent = [green, Sent("status", status(70, "success", 180))]
    with writer.transaction(force_rollback=True):
        for item in sent:
            stored(writer, item, NOW)
        while projector.project_one(writer, NOW) is not None:  # the switch off: skipped
            pass
        first = _rebuild_on(writer)
        assert [(row[0], row[3]) for row in first["open_reasons"]] == (
            [("check_run", "tie")] if case == "tie" else [("status", "future")]
        )
        found = head(writer)
        assert (found.state, found.reasons) == ("unknown", ("unsettled",))
        assert _rebuild_on(writer) == first
        assert head(writer).reasons == ("unsettled",)
        assert totals.check(writer, page=1_000) == []  # in this transaction, which sees its own writes


def test_a_replayed_newer_fact_closes_only_the_reasons_up_to_its_delivery(writer: Connection) -> None:
    """In a replay a run's reason `future` is closed by a fact written after it, as at a first projection, and the
    reason of a delivery after the written one stays open, also through a second rebuild."""
    with writer.transaction(force_rollback=True):
        for item in (
            Sent("check_run", run(1, "completed", 180, conclusion="failure")),  # 2 hours after its arrival: future
            Sent("check_run", run(2, "completed", 3, conclusion="success", name="test")),  # written
            Sent("check_run", run(2, "completed", 180, conclusion="failure", name="test")),  # later, future
        ):
            stored(writer, item, NOW)
        stored(writer, Sent("check_run", run(1, "completed", 4, conclusion="success")), NOW + timedelta(hours=3))
        while projector.project_one(writer, NOW) is not None:  # the switch off
            pass
        rows = _rebuild_on(writer)
        # run 1: the fact written after its future one closed the reason; run 2: the future fact after the written one
        # keeps its reason open
        assert [(row[0], row[1], row[3]) for row in rows["open_reasons"]] == [("check_run", 2, "future")]
        assert _rebuild_on(writer) == rows


@pytest.mark.parametrize("workflows", [[""], ["ci.yml", "rel.yml"]], ids=["another App", "GitHub Actions"])
@pytest.mark.parametrize("seed", range(20))
def test_the_rule_of_the_runs_equals_the_pull_reader_s_within_an_app(seed: int, workflows: list[str]) -> None:
    """Over the runs of one known App `ci.counted_runs` answers what `derive.counted_results` answers, in the order of
    the runs, whatever that order is."""
    draw = random.Random(seed)
    rows = [
        derive.CheckRow(
            "check_run",
            draw.choice(workflows),
            draw.choice(["build", "test", "lint"]),
            github_id,
            draw.choice(["success", "failure", None]),
        )
        for github_id in draw.sample(range(1, 1_000), draw.randint(0, 30))
    ]
    app = INVENTED if workflows == [""] else ci.ACTIONS
    assert ci.counted_runs(rows, [app] * len(rows)) == derive.counted_results(rows)


def test_the_readers_of_a_payload_at_their_edges() -> None:
    """The branches of `agent_hub.ghmirror.checks` no delivery above reaches."""
    assert checks._word(5) is None
    assert checks._numbers("12") == ()
    assert checks._numbers([{"number": 3}, {"number": 3}, {"number": "x"}, 7]) == (3,)
    # an App that names itself only on the run's suite
    payload = run(1, "completed", 3, conclusion="success")
    item = {key: value for key, value in payload["check_run"].items() if key != "app"}
    item["check_suite"] = {**item["check_suite"], "app": {"id": INVENTED[0], "slug": INVENTED[1]}}
    found = checks.read_all("check_run", {**payload, "check_run": item}, enabled=True).checks
    assert found is not None
    assert isinstance(found.fact, checks.CheckRunFact)
    assert (found.fact.app_id, found.fact.app_slug) == INVENTED
    # a workflow run ID too large for the object of its reasons
    huge = workflow_run(1, "completed", 3, conclusion="success", run_id=checks.RUN_ID_MAX + 1)
    with pytest.raises(facts.Missing) as refused:
        checks.read_all("workflow_run", huge, enabled=True)
    assert (refused.value.field, refused.value.kind, refused.value.object_id) == ("workflow_run.id", "delivery", None)
    assert checks.named("workflow_run", huge) == ("delivery", None, REPO_ID)
    assert checks.named("workflow_run", workflow_run(3, "completed", 3)) == (
        "workflow_run",
        checks.reason_object(900, 3),
        REPO_ID,
    )
    # the commit of a status, and none of an event outside S4
    assert checks.head_of("status", status(70, "success", 1)) == HEAD
    assert checks.head_of("check_suite", {"check_suite": {"head_sha": HEAD}}) is None
    assert checks.known("status", None)
    assert not checks.known("check_run", "moved")


def test_an_error_of_a_delivery_with_the_switch_on_names_s4_s_object_or_s3a_s(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error that is no `Missing` (`projector._project`): with the switch on, a delivery of S4 names its object and
    commit (`checks.named`, `checks.head_of`), and a delivery of another event the object S3a names (`facts.named`)."""

    def failing(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("the write fails")

    suite = {"action": "completed", "check_suite": {"id": 500}, **REPOSITORY}
    monkeypatch.setattr(store, "apply", failing)
    with writer.transaction(force_rollback=True):
        failed_run = Sent("check_run", run(1, "completed", 3, conclusion="failure"))
        steps = deliver(writer, [failed_run, Sent("check_suite", suite)])
        assert [(step.outcome, step.name) for step in steps] == [("failed", "check_run"), ("failed", "check_suite")]
        reasons = "SELECT kind, object_id, repository_id, cause, head_sha FROM hub.gh_sync_reason ORDER BY seq"
        kind, object_id, repository_id = facts.named("check_suite", suite)
        assert writer.execute(reasons).fetchall() == [
            ("check_run", 1, REPO_ID, "failed", HEAD),
            (kind, object_id, repository_id, "failed", None),
        ]
