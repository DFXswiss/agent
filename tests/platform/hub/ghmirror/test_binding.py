"""The binding of the mirror's rows to the owner whose hook spoke for them (ADR-2032 S3b, `agent_hub.ghmirror.store`,
"The binding") on a real PostgreSQL: a fact one owner's hook sends about another owner's object lands in a row of its
own owner and leaves the other's untouched, a repository named by another owner's hook with a newer fact marks the older
row `moved` until its own owner's newer fact closes it, a delivery without an owner writes nothing, the rebuild binds
every row again, and the comparison reads only the rows of the owner its repository's name names.

The forged deliveries are stored as the webhook route stores a delivery of an `owner` hook it checked: under the owner
the payload names (`deliveries.owner_of`), which the route compared with the hook's own owner."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.ghmirror import cli, compare
from agent_hub.webhooks import store as webhooks
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.ghmirror.support import (
    ORG_HOOK,
    Connection,
    Sent,
    deliver,
    double,
    one,
    project_all,
    pull,
)

NOW = FIXED_NOW
OWNER = "invented-org"
FORGER = "forger"


def forged(changed: int = 0) -> Repo:
    """The repository of the invented owner (ID 7, owner ID 70) as a hook of another owner names it: the payload's
    owner login is that hook's own, so the webhook route stores it under `forger`; `changed` is the repository's time
    (`updated_at`, the order key of `gh_repo`)."""
    return Repo("Forger", "Mirror", 7, 70, "Organization", False, "main", None, changed)


def owned(changed: int) -> Repo:
    """The invented owner's repository (`support.double`) with the time `changed`."""
    return Repo("Invented-Org", "Mirror", 7, 70, "Organization", False, "main", None, changed)


ROWS = "SELECT owner, {columns} FROM hub.{table} ORDER BY owner"
OPEN = (
    "SELECT kind, object_id, owner, cause FROM hub.gh_sync_reason WHERE closed_at IS NULL ORDER BY kind, owner, cause"
)


def rows(writer: Connection, table: str, columns: str) -> list[tuple[object, ...]]:
    return [tuple(row) for row in writer.execute(ROWS.format(table=table, columns=columns)).fetchall()]


def test_another_owner_s_hook_writes_rows_of_its_own_and_never_the_owner_s(writer: Connection) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(12), "opened", 2000))], NOW)
    before = rows(writer, "gh_pull", "id, state, draft, head_ref")
    # a newer fact of the same IDs, closed and draft, through the hook of another owner
    deliver(writer, [Sent("pull_request", gh.pull_request(forged(4000), pull(12, draft=True), "closed", 4000))], NOW)
    assert [row for row in rows(writer, "gh_pull", "id, state, draft, head_ref") if row[0] == OWNER] == before
    assert [row[:2] for row in rows(writer, "gh_pull", "id")] == [(FORGER, 1212), (OWNER, 1212)]
    assert [row[:2] for row in rows(writer, "gh_repo", "id")] == [(FORGER, 7), (OWNER, 7)]
    events = writer.execute("SELECT owner, action FROM hub.gh_pull_event ORDER BY owner, action").fetchall()
    assert [tuple(row) for row in events] == [(FORGER, "closed"), (OWNER, "opened")]
    # the owner's repository row lost to a newer row of another owner: no longer current
    assert writer.execute(OPEN).fetchall() == [("repository", 7, OWNER, "moved")]


def test_an_older_fact_of_another_owner_marks_its_own_row(writer: Connection) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(owned(4000), pull(12), "opened", 4000))], NOW)
    deliver(writer, [Sent("pull_request", gh.pull_request(forged(2000), pull(12), "opened", 2000))], NOW)
    assert writer.execute(OPEN).fetchall() == [("repository", 7, FORGER, "moved")]


def test_an_equally_old_fact_of_another_owner_marks_its_own_row(writer: Connection) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(owned(4000), pull(12), "opened", 4000))], NOW)
    deliver(writer, [Sent("pull_request", gh.pull_request(forged(4000), pull(12), "opened", 4000))], NOW)
    assert writer.execute(OPEN).fetchall() == [("repository", 7, FORGER, "moved")]  # the owner's stays current


def test_only_the_newest_row_of_a_repository_id_is_current(writer: Connection) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(owned(2000), pull(12), "opened", 2000))], NOW)
    deliver(writer, [Sent("pull_request", gh.pull_request(forged(3000), pull(12), "edited", 3000))], NOW)
    assert writer.execute(OPEN).fetchall() == [("repository", 7, OWNER, "moved")]
    # the owner's hook names it again with a newer fact: its reason closes, the other owner's older row is marked
    deliver(writer, [Sent("pull_request", gh.pull_request(owned(5000), pull(12), "edited", 5000))], NOW)
    assert writer.execute(OPEN).fetchall() == [("repository", 7, FORGER, "moved")]
    deliver(writer, [Sent("pull_request", gh.pull_request(forged(6000), pull(12), "edited", 6000))], NOW)
    assert writer.execute(OPEN).fetchall() == [("repository", 7, OWNER, "moved")]
    # a fact that changes no repository reads no other row and marks nothing
    deliver(writer, [Sent("pull_request", gh.pull_request(owned(5000), pull(12), "edited", 7000))], NOW)
    assert writer.execute(OPEN).fetchall() == [("repository", 7, OWNER, "moved")]


def test_a_reason_is_the_row_s_own_and_closes_only_by_its_owner(writer: Connection) -> None:
    ahead = int((NOW + timedelta(hours=2)).timestamp())
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(12), "opened", ahead))], NOW)
    assert writer.execute(OPEN).fetchall() == [("pull", 1212, OWNER, "future")]
    deliver(writer, [Sent("pull_request", gh.pull_request(forged(), pull(12), "edited", 3000))], NOW)
    # the other owner's fact is a row of its own: the owner's refused fact keeps its reason
    assert ("pull", 1212, OWNER, "future") in writer.execute(OPEN).fetchall()
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(12), "edited", 3000))], NOW)
    assert ("pull", 1212, OWNER, "future") not in writer.execute(OPEN).fetchall()


def test_a_delivery_without_an_owner_writes_nothing_and_records_its_reason(writer: Connection) -> None:
    payload = gh.pull_request(double(), pull(12), "opened", 2000)
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    digest = webhooks.body_digest(body)
    raw = webhooks.Raw(str(uuid.uuid4()), ORG_HOOK, "pull_request", "opened", None, None, {}, body, digest)
    assert webhooks.store_raw(writer, raw, NOW) is not None
    steps = project_all(writer, NOW)
    assert [(step.outcome, step.name) for step in steps] == [("failed", "pull_request")]
    for table in ("gh_repo", "gh_pull", "gh_pull_event", "gh_label"):
        assert one(writer, f"SELECT count(*) FROM hub.{table}") == (0,), table
    assert one(writer, "SELECT kind, owner, cause, closed_at IS NOT NULL FROM hub.gh_sync_reason") == (
        "delivery",
        None,
        "owner",
        True,
    )


def test_the_rebuild_binds_every_row_again_to_its_delivery_s_owner(writer: Connection) -> None:
    deliver(
        writer,
        [
            Sent("pull_request", gh.pull_request(double(), pull(12), "opened", 2000)),
            Sent("pull_request", gh.pull_request(forged(), pull(12, draft=True), "edited", 3000)),
            Sent("issue_comment", gh.issue_comment(double(), 12, "created", 3500, comment=41, body="x")),
            Sent("issue_comment", gh.issue_comment(forged(), 12, "edited", 3600, comment=41, body="y")),
        ],
        NOW,
    )
    tables = {"gh_repo": "id, as_of", "gh_pull": "id, draft, as_of", "gh_comment": "id, text_digest, as_of"}
    before = {table: rows(writer, table, columns) for table, columns in tables.items()}
    reasons = writer.execute(OPEN).fetchall()
    with writer.transaction():
        cli.request_rebuild(writer, NOW + timedelta(minutes=1))
    project_all(writer, NOW + timedelta(minutes=1))
    assert {table: rows(writer, table, columns) for table, columns in tables.items()} == before
    assert writer.execute(OPEN).fetchall() == reasons  # the moved reason neither doubled nor lost


def test_the_comparison_reads_only_the_rows_of_the_owner_its_repository_names(
    writer: Connection, owner: Connection
) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(forged(), pull(12), "opened", 2000))], NOW)
    org = "01a2a000-0000-7000-8000-0000000000c0"
    repo = one(
        owner,
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (gen_random_uuid(), %s,"
        " 'invented-org/mirror', now()) RETURNING id",
        org,
    )[0]
    pull_id = one(
        owner,
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (gen_random_uuid(), %s, %s, 12, 'Invented', 'dev-one', false, '{ci}', 'open', 'develop', 'feature',"
        " %s, now(), now(), 'waiting', true, false, false, now(), 'reconcile') RETURNING id",
        org,
        repo,
        "a" * 40,
    )[0]
    with writer.transaction():
        compare.compare_page(writer, "pull", NOW)
    # only the other owner's hook named it: the invented owner's mirror holds no such repository
    assert one(writer, "SELECT cause FROM hub.gh_compare WHERE id = %s", pull_id) == ("repository_unknown",)
