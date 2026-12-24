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
from datetime import UTC, datetime, timedelta

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.ghmirror import cli, compare, store
from agent_hub.webhooks import deliveries
from agent_hub.webhooks import store as webhooks
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.ghmirror.support import (
    ORG_HOOK,
    Connection,
    Sent,
    counts,
    deliver,
    double,
    one,
    project_all,
    pull,
    retotal,
    review_text,
)
from tests.platform.hub.ghmirror.test_compare import causes, core_pull, core_repo, core_review, walk

NOW = FIXED_NOW
OWNER = "invented-org"
FORGER = "forger"
SECOND = review_text("second-no-defect.txt")
FIRST = review_text("first-no-defect.txt")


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


EVERY_REASON = (
    "SELECT kind, object_id, repository_id, owner, cause, seq, closed_seq FROM hub.gh_sync_reason ORDER BY seq, kind"
)


def rows(writer: Connection, table: str, columns: str) -> list[tuple[object, ...]]:
    return [tuple(row) for row in writer.execute(ROWS.format(table=table, columns=columns)).fetchall()]


def reviewed(repo: Repo, action: str, at: int, text: str) -> Sent:
    """Comment 41 on pull request 12 by the reviewer holding the A38 review `text`."""
    return Sent("issue_comment", gh.issue_comment(repo, 12, action, at, comment=41, body=text, user="reviewer"))


def stored_as(writer: Connection, sent: Sent, owner: str | None) -> int:
    """Store `sent` under `owner` whatever owner its payload names (`support.stored` takes the payload's); its `seq`."""
    body = json.dumps(sent.payload, separators=(",", ":")).encode("utf-8")
    repository = None if owner is None else deliveries.repo_of(sent.payload)
    action, digest = deliveries.action_of(sent.payload), webhooks.body_digest(body)
    raw = webhooks.Raw(str(uuid.uuid4()), sent.hook, sent.event, action, owner, repository, {}, body, digest)
    seq = webhooks.store_raw(writer, raw, NOW)
    assert seq is not None
    return seq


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


def test_more_owners_of_a_repository_id_than_one_step_reads_leave_no_row_current(writer: Connection) -> None:
    """Nine other owners hold the repository ID, one more than one step marks (`store.MOVED_MAX`): the newest of them,
    `other-9`, sorts last by login and the older eight first, so a read by login would miss it. The owner's fact,
    newer than the eight but older than `other-9`, still marks the owner's own row (`OTHERS` reads newest first), and
    the ID gets the reason `moved` without an owner, which holds for every row of it; the owner's newest fact then
    closes only its own reason and marks `other-9`, and the reason without an owner stays open until a read."""
    assert store.MOVED_MAX == 8
    for number in range(1, 9):
        sent = Sent("pull_request", gh.pull_request(owned(1000 + number), pull(12), "opened", 1000 + number))
        stored_as(writer, sent, f"other-{number}")
    stored_as(writer, Sent("pull_request", gh.pull_request(owned(9000), pull(12), "opened", 9000)), "other-9")
    project_all(writer, NOW)
    assert ("repository", 7, None, "moved") not in writer.execute(OPEN).fetchall()  # eight others: one step reads all
    deliver(writer, [Sent("pull_request", gh.pull_request(owned(5000), pull(12), "edited", 5000))], NOW)
    held = writer.execute(OPEN).fetchall()
    assert ("repository", 7, OWNER, "moved") in held  # `other-9` is newer: the owner's row is not current
    assert ("repository", 7, None, "moved") in held
    assert ("repository", 7, "other-9", "moved") not in held
    marked = {row[2] for row in held if row[:2] == ("repository", 7)}
    assert marked == {OWNER, None, *(f"other-{number}" for number in range(1, 9))}
    deliver(writer, [Sent("pull_request", gh.pull_request(owned(9500), pull(12), "edited", 9500))], NOW)
    held = writer.execute(OPEN).fetchall()
    assert ("repository", 7, OWNER, "moved") not in held  # its own newer fact closed it
    assert ("repository", 7, "other-9", "moved") in held
    assert [row for row in held if row[2] is None] == [("repository", 7, None, "moved")]  # opened once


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


CLOSE_MOVED = (
    "UPDATE hub.gh_sync_reason SET closed_at = %s, closed_seq = seq WHERE cause = 'moved' AND closed_at IS NULL"
)
"""The state the binding's migration leaves for the rebuild it requests: no `moved` reason held for the deliveries
stored before it (their totals set again by `retotal`)."""


def rebuilt_at(writer: Connection, minutes: int) -> list[tuple[object, ...]]:
    """A rebuild requested `minutes` after `NOW`, taken to its end; the open reasons it leaves."""
    with writer.transaction():
        cli.request_rebuild(writer, NOW + timedelta(minutes=minutes))
    project_all(writer, NOW + timedelta(minutes=minutes))
    return [tuple(row) for row in writer.execute(OPEN).fetchall()]


def test_a_rebuild_marks_the_rows_moved_as_the_first_projection_did(writer: Connection) -> None:
    """With no `moved` reason held, as after the binding's migration, the replay marks each row as the first
    projection did (`store._moved`), and a repository fact written as new or newer closes its own row's reason up to
    its delivery (`store.REPAIRED_MOVED`), so two rebuilds end in the open reasons the deliveries give."""
    deliver(writer, [Sent("pull_request", gh.pull_request(owned(2000), pull(12), "opened", 2000))], NOW)
    deliver(writer, [Sent("pull_request", gh.pull_request(forged(3000), pull(12), "edited", 3000))], NOW)
    held = [tuple(row) for row in writer.execute(OPEN).fetchall()]
    assert held == [("repository", 7, OWNER, "moved")]
    writer.execute(CLOSE_MOVED, (NOW,))
    retotal(writer)
    assert writer.execute(OPEN).fetchall() == []
    assert (rebuilt_at(writer, 1), rebuilt_at(writer, 2)) == (held, held)
    # the owner's newer fact closes its row's reason and marks the other owner's: the replay of the reason the second
    # delivery opens again is closed by the third, as at the first projection
    deliver(writer, [Sent("pull_request", gh.pull_request(owned(5000), pull(12), "edited", 5000))], NOW)
    held = [tuple(row) for row in writer.execute(OPEN).fetchall()]
    assert held == [("repository", 7, FORGER, "moved")]
    assert rebuilt_at(writer, 3) == held


def test_a_rebuild_marks_every_row_of_an_id_more_owners_hold_than_one_step_decides(writer: Connection) -> None:
    """Nine other owners and the owner hold the repository ID, more than one step decides (`store.MOVED_MAX`): with no
    `moved` reason held the replay opens each row's reason and the one without an owner as the first projection did."""
    for number in range(1, store.MOVED_MAX + 2):
        sent = Sent("pull_request", gh.pull_request(owned(1000 + number), pull(12), "opened", 1000 + number))
        stored_as(writer, sent, f"other-{number}")
    project_all(writer, NOW)
    deliver(writer, [Sent("pull_request", gh.pull_request(owned(5000), pull(12), "edited", 5000))], NOW)
    held = [tuple(row) for row in writer.execute(OPEN).fetchall()]
    assert ("repository", 7, None, "moved") in held
    assert len(held) == store.MOVED_MAX + 2  # the nine other owners' rows and the ID itself
    writer.execute(CLOSE_MOVED, (NOW,))
    retotal(writer)
    assert rebuilt_at(writer, 1) == held


def test_a_rebuild_replays_a_delivery_without_an_owner_as_nothing(writer: Connection) -> None:
    """The replay's arm of a readable delivery without an owner (`projector._project`): it writes no row, records no
    second reason and counts nothing, and no row of any owner changes."""
    first = deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(12), "opened", 2000))], NOW)[0].seq
    edited = Sent("pull_request", gh.pull_request(double(), pull(12, draft=True), "edited", 3000))
    ownerless = stored_as(writer, edited, None)
    assert [(step.outcome, step.name) for step in project_all(writer, NOW)] == [("failed", "pull_request")]
    tables = {"gh_repo": "id, as_of", "gh_pull": "id, draft, as_of", "gh_pull_event": "pull_id, action"}
    before = {table: rows(writer, table, columns) for table, columns in tables.items()}
    assert before["gh_pull"] == [(OWNER, 1212, False, datetime.fromtimestamp(2000, UTC))]
    reasons = writer.execute(EVERY_REASON).fetchall()
    assert reasons == [("delivery", None, 7, None, "owner", ownerless, ownerless)]  # recorded closed, at its delivery
    counted = counts(writer)
    later = NOW + timedelta(minutes=1)
    with writer.transaction():
        cli.request_rebuild(writer, later)
    steps = [(step.seq, step.outcome) for step in project_all(writer, later) if step.outcome != "rebuild"]
    assert steps == [(first, "replayed"), (ownerless, "replayed")]
    assert {table: rows(writer, table, columns) for table, columns in tables.items()} == before
    assert writer.execute(EVERY_REASON).fetchall() == reasons
    assert counts(writer) == counted


def test_the_comparison_reads_only_the_rows_of_the_owner_its_repository_names(
    writer: Connection, owner: Connection
) -> None:
    """Two owners hold rows of the same IDs of repository, pull request and comment under the same repository name;
    each owner's reads and writes touch only its own rows, and the comparison reads the rows of the owner the name
    names. The other owner's rows are stored as a delivery under an owner its payload does not name, which the route
    never stores (`deliveries.owner_of`): the comparison must not rest on that."""
    deliver(
        writer,
        [
            Sent("pull_request", gh.pull_request(double(), pull(12), "opened", 5000)),
            reviewed(double(), "created", 3700, SECOND),
        ],
        NOW,
    )
    tables = {
        "gh_repo": "id, full_name, as_of",
        "gh_pull": "id, repository_id, draft, labels, as_of",
        "gh_comment": "id, repository_id, text_digest, as_of",
        "gh_a38_review": "id, run, as_of",
    }
    before = {table: rows(writer, table, columns) for table, columns in tables.items()}
    # older facts of the same IDs under the other owner: two of one time for the pull request and for the comment (ties)
    for sent in (
        Sent("pull_request", gh.pull_request(owned(9000), pull(12, draft=True, labels=["a"]), "labeled", 4000)),
        Sent("pull_request", gh.pull_request(owned(9000), pull(12, draft=True, labels=["b"]), "labeled", 4000)),
        reviewed(owned(9000), "edited", 3600, FIRST),
        reviewed(owned(9000), "edited", 3600, SECOND),
    ):
        stored_as(writer, sent, FORGER)
    assert [step.outcome for step in project_all(writer, NOW)] == ["projected"] * 4
    after = {table: rows(writer, table, columns) for table, columns in tables.items()}
    # the owner's rows stay as they were: every FIND and WRITE of the other owner's deliveries keyed by its own owner;
    # an unbound FIND would have found the owner's newer row and skipped the other owner's facts
    assert {table: [row for row in found if row[0] == OWNER] for table, found in after.items()} == before
    keys = {"gh_repo": 7, "gh_pull": 1212, "gh_comment": 41, "gh_a38_review": 41}
    assert {table: [row[:2] for row in found] for table, found in after.items()} == {
        table: [(FORGER, key), (OWNER, key)] for table, key in keys.items()
    }
    assert [row[2] for row in after["gh_repo"]] == ["invented-org/mirror", "invented-org/mirror"]
    held = writer.execute(OPEN).fetchall()
    assert ("pull", 1212, FORGER, "tie") in held
    assert ("comment", 41, FORGER, "tie") in held
    assert not [reason for reason in held if reason[2] == OWNER and reason[3] == "tie"]
    repo = core_repo(owner, "invented-org/mirror")
    behind = core_pull(owner, repo, 12, 6000, draft=True)
    review = core_review(owner, repo, 41, model="another-model")
    assert (walk(writer, "pull"), walk(writer, "review")) == (1, 1)
    # the owner's rows: its pull request is older than the reader's and differs in draft alone, and its record differs
    # in the model alone, with no tie of the owner's; the other owner's rows would read as ties of other fields, and
    # both of them beside the owner's would give a row twice, which `compare.WRITE` refuses
    assert causes(writer) == {behind: ("mirror_behind", ["draft"]), review: ("projection", ["model"])}


def test_a_repository_only_another_owner_s_hook_named_is_unknown_to_the_comparison(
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
