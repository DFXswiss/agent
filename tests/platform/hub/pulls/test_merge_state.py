"""The batched merge state read of the pull reader (ADR-2032 package S6a, switch `pull_merge_state_batched`;
`agent_hub.pulls.merge_state`, `store.write_merge_state`), on a real PostgreSQL with GitHub as a double
(`github_double`) and as plain answers for the parsing.

The reader runs as the job does, as in `test_pull_reader`. No repository or person here is real.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.automerge import hubfacts
from agent_hub.features import PULL_MERGE_STATE_BATCHED, RECORDS_DECIDE, Switches
from agent_hub.pulls import core_repos, device_pull, github_app, merge_state, reader, store
from agent_hub.pulls.github_app import GraphQLAnswer, GraphQLIssue
from agent_hub.pulls.queue import Item, Key
from agent_hub.pulls.records import write_reviews
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision import facts as supervision_facts
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.pulls.github_double import FakeBranch, FakePull, check_run, comment
from tests.platform.hub.pulls.test_pull_reader import (  # noqa: F401 - the reader tests' fixtures
    HEAD,
    NAME,
    ORG,
    Scene,
    entries,
    frames,
    key,
    pool,
    world,
)

DOCS = "dfxswiss/invented-docs"
TIP, BASE = "d" * 40, "b" * 40
OTHER_COLUMNS = (
    "node_id, title, author, draft, labels, state, base, head, head_sha, merged_by, created_at, updated_at, merged_at,"
    " closed_at, review_decision, ci, ci_counts, review1_count, review1_result, review1_head_sha, review1_on_head,"
    " review2_count, review2_result, review2_head_sha, review2_on_head, comments, comment_id, comment_author,"
    " comment_at, counted, release, delivery_seq, review2_model"
)
"""Every column of `hub.core_pull` the merge-only write never writes."""
RECORDS = (
    "WITH p AS (SELECT org_id, repo_id, number, head_sha FROM hub.core_pull WHERE repo_id = %s AND number = %s),"
    " r AS (INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
    " run, passes, models, blockers, todos, hints) SELECT gen_random_uuid(), p.org_id, gen_random_uuid(), p.repo_id,"
    " p.number, 'review', p.head_sha, gen_random_uuid(), gen_random_uuid(), now(), k.run, 1, ARRAY['model-one'], 0,"
    " 0, 0 FROM p CROSS JOIN (VALUES (1::smallint), (2::smallint)) k(run)"
    " RETURNING id, org_id, repo_id, number, head_sha, run)"
    " INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, model,"
    " model_read, author, at, read_at, blocks_merge) SELECT gen_random_uuid(), r.org_id, r.repo_id, r.number, r.id,"
    " r.run, r.head_sha, 'no_defect', 0, CASE WHEN r.run = 2 THEN 'model-one' END, true, 'dev-one', now(), now(),"
    " CASE WHEN r.run = 2 THEN false END FROM r"
)
"""The review records of a clean Review 1 and Review 2 of one pull request's head with their review rows, as
`records.store.decide_review` writes them (the statement of `test_hubfacts_lifecycle`, for one pull request)."""


@pytest.fixture
def scene(
    writer: psycopg.Connection[Any],
    pool: Any,  # noqa: F811
    key: rsa.RSAPrivateKey,  # noqa: F811
    frames: MemoryPublisher,  # noqa: F811
) -> Scene:
    return Scene(writer, pool, key, world())


def switch_on(scene: Scene) -> None:
    """The batch with the review records deciding, as it acts only then, and the first pass; then #11's clean Review 1
    and Review 2 as records of its head, whose review columns `records.write_reviews` writes as a record does: with
    `records_decide` a review comment counts for nothing."""
    scene.context.config.features = Switches("dev", frozenset({PULL_MERGE_STATE_BATCHED, RECORDS_DECIDE}))
    scene.run()
    repo = scene.repo().id
    with scene.writer.transaction():
        scene.writer.execute(RECORDS, (repo, 11))
        write_reviews(scene.writer, repo, 11, scene.clock())


def base_moved(scene: Scene, *numbers: int, repo: str = NAME) -> None:
    """A push moved the base of `numbers`: the hand-off clears their merge state and queues `base_moved`."""
    found = scene.repo(repo).id
    with scene.writer.transaction():
        scene.writer.execute(
            "UPDATE hub.core_pull SET mergeable_current = false WHERE repo_id = %s AND number = ANY(%s)",
            (found, list(numbers)),
        )
    for number in numbers:
        scene.reader.queue.enqueue(Key.pull(found, number), "base_moved")


def rows(scene: Scene) -> list[Any]:
    return scene.writer.execute("SELECT * FROM hub.core_pull ORDER BY repo_id, number").fetchall()


def untouched(scene: Scene) -> tuple[list[Any], ...]:
    """Every row a merge-only write must leave alone: the other columns of the pull requests, the review comments
    (`hub.core_review`), the review records (`hub.gh_a38_review`) and the checks (`hub.core_check`)."""
    pulls = scene.writer.execute(f"SELECT number, {OTHER_COLUMNS} FROM hub.core_pull ORDER BY number").fetchall()
    reviews = scene.writer.execute("SELECT * FROM hub.core_review ORDER BY 1").fetchall()
    records = scene.writer.execute("SELECT * FROM hub.gh_a38_review ORDER BY 1").fetchall()
    checks = scene.writer.execute("SELECT * FROM hub.core_check ORDER BY 1").fetchall()
    return pulls, reviews, records, checks


def merges(scene: Scene, count: int) -> list[tuple[str, list[int]]]:
    """The batched queries after the first `count` requests: the repository each names and its numbers."""
    found = []
    for operation, variables in scene.github.queries[count:]:
        if operation == "merges":
            numbers = [variables[f"n{index}"] for index in range(len(variables) - 2)]
            found.append((f"{variables['owner']}/{variables['name']}".lower(), numbers))
    return found


def full_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The numbers the reader reads in full from now on; such a read writes nothing here."""
    read: list[int] = []

    async def recorded(self: reader.Reader, context: Any, repo: store.Repo, number: int, by_reconcile: bool) -> bool:
        read.append(number)
        return False

    monkeypatch.setattr(reader.Reader, "read_pull", recorded)
    return read


def test_a_base_push_is_answered_by_one_query_and_writes_only_the_merge_columns(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_on(scene)
    assert scene.pull(11, "mergeable, class, merge_ready") == ("clean", "merge_ready", True)
    before = untouched(scene)
    scene.github.repos[NAME].pulls[11].mergeable = "CONFLICTING"
    base_moved(scene, 11, 12, 13)
    read = scene.pull(11, "read_at, written_by")
    assert scene.pull(11, "changed_at")[0] < FIXED_NOW + timedelta(seconds=3)

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the merge-only write never runs through write_pull")

    monkeypatch.setattr(store, "write_pull", refused)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges"]
    assert merges(scene, count) == [(NAME, [11, 12, 13])]
    at = FIXED_NOW + timedelta(seconds=3)
    assert scene.pull(11, "mergeable, mergeable_current, mergeable_head_sha, mergeable_base_sha") == (
        "conflict",
        True,
        HEAD,
        BASE,
    )
    assert scene.pull(11, "class, merge_ready, changed_at") == ("conflict", False, at)
    # the batched read read no title, draft, label, CI or comment: the row's read time and writer stay as they were
    assert scene.pull(11, "read_at, written_by") == read
    assert read[0] < at
    assert scene.pull(12, "mergeable, mergeable_current, class") == ("conflict", True, "draft")
    assert scene.pull(13, "mergeable, mergeable_current") == ("clean", True)
    assert ("mergeable", "clean", "conflict", "read") in scene.changes(11)
    assert ("class", "merge_ready", "conflict", "read") in scene.changes(11)
    assert untouched(scene) == before
    assert scene.reader.queue.stats() == {"waiting": 0, "reading": 0, "dropped": 0}


def test_no_statement_of_the_merge_only_write_names_a_review_or_check_table() -> None:
    for statement in store.MERGE_STATEMENTS:
        for table in ("core_review", "gh_a38_review", "core_check", "core_pull_check"):
            assert table not in statement
    assert store.MERGE_WRITE.startswith("UPDATE hub.core_pull SET mergeable = %s")
    for column in ("read_at", "written_by", "delivery_seq", "changed_at"):
        assert column not in store.MERGE_WRITE
    assert store.MERGE_CHANGED.startswith("UPDATE hub.core_pull SET changed_at = %s WHERE")


def merge_only_write(scene: Scene) -> None:
    """A base push of #11 at GitHub that the batched read answers `CONFLICTING`, three seconds after the first pass."""
    switch_on(scene)
    scene.github.repos[NAME].pulls[11].mergeable = "CONFLICTING"
    base_moved(scene, 11)


def test_a_merge_only_write_makes_no_device_answer_fresher(scene: Scene) -> None:
    """The device's freshness (`device_pull`, `as_of` = the newer of `read_at` and the last complete reconciliation)
    does not move with a merge-only write: the merge state is answered, but the rest of the row is as old as before."""
    merge_only_write(scene)
    before = scene.writer.execute(device_pull._PULL, (11, ORG, NAME)).fetchone()
    assert before is not None
    scene.run(3)
    after = scene.writer.execute(device_pull._PULL, (11, ORG, NAME)).fetchone()
    assert after is not None
    assert (after[9], after[12]) == ("conflict", True)
    as_of = before[14]
    assert after[14] == as_of < FIXED_NOW + timedelta(seconds=3)
    # `_written` looks for a write after this same `as_of`; past `FRESH_S` from it the device reads GitHub
    assert device_pull._why(after, as_of + timedelta(seconds=device_pull.FRESH_S + 1)) == "stale"
    assert device_pull._why(after, as_of + timedelta(seconds=device_pull.FRESH_S)) is None


def test_a_merge_only_write_marks_no_pull_request_read_for_the_supervision(scene: Scene) -> None:
    """The supervision counts a pull request read after a turn end by `GREATEST(p.read_at, r.reconciled_at)`
    (`supervision.facts._PULLS`); a merge-only write moves neither."""
    assert "GREATEST(p.read_at, CASE WHEN r.read_error IS NULL" in supervision_facts._PULLS
    merge_only_write(scene)
    marks = "SELECT p.read_at, r.reconciled_at FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    before = scene.one(marks + " WHERE p.number = %s", 11)
    scene.run(3)
    assert scene.pull(11, "mergeable") == ("conflict",)
    assert scene.one(marks + " WHERE p.number = %s", 11) == before


def test_the_facts_of_a_pull_request_are_built_again_after_a_merge_only_write(scene: Scene) -> None:
    """`changed_at` moves past the kept facts' `source_read_at`, so the facts build takes the pull request again
    (`automerge.hubfacts._CHANGED`)."""
    merge_only_write(scene)
    repo = scene.repo().id
    with scene.writer.transaction():
        scene.writer.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " built_at, source_read_at) SELECT repo_id, number, org_id, head_sha, base, '{}'::jsonb, true, %s,"
            " GREATEST(read_at, changed_at) FROM hub.core_pull WHERE repo_id = %s AND number = 11",
            (FIXED_NOW + timedelta(seconds=1), repo),
        )
    changed = (
        f"SELECT {hubfacts._CHANGED} FROM hub.core_pull p LEFT JOIN hub.core_pull_facts f"
        " ON f.repo_id = p.repo_id AND f.number = p.number WHERE p.repo_id = %s AND p.number = 11"
    )
    assert scene.one(changed, repo) == (False,)
    scene.run(3)
    assert scene.one(changed, repo) == (True,)


def test_with_the_switch_off_every_base_push_is_read_in_full(scene: Scene) -> None:
    scene.run()
    base_moved(scene, 11, 12, 13)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["pull", "pull", "pull"]


def test_where_the_comments_decide_a_review_corrected_in_place_is_read_in_full(scene: Scene) -> None:
    """Without `records_decide` the comments decide the reviews, and no reconciliation compares their content
    (`reader._differs`): the batch takes no key, and the full read of a base push reads #11's Review 2 comment that
    was edited in place at GitHub without a delivery, with the count of comments unchanged."""
    scene.context.config.features = Switches("dev", frozenset({PULL_MERGE_STATE_BATCHED}))
    scene.run()
    assert scene.pull(11, "class, merge_ready") == ("merge_ready", True)
    pull = scene.github.repos[NAME].pulls[11]
    pull.comments[2] = comment(103, "Withdrawn.", at="2026-11-21T11:20:00Z")
    base_moved(scene, 11)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["pull"]
    assert scene.pull(11, "comments, merge_ready") == (3, False)


def test_a_repository_without_an_entry_of_the_core_repositories_is_read_in_full(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository the hub reads only for the overview keeps its comments also while `records_decide` is on
    (`reader.Reader.read_pull`), so the batch takes none of its keys."""
    switch_on(scene)
    monkeypatch.setattr(core_repos, "load", lambda path=core_repos.PATH: ())
    scene.github.repos[NAME].pulls[11].mergeable = "CONFLICTING"
    base_moved(scene, 11, 12)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["pull", "pull"]
    assert scene.pull(11, "mergeable, written_by") == ("conflict", "read")


def test_a_key_with_another_reason_is_read_in_full(scene: Scene) -> None:
    switch_on(scene)
    base_moved(scene, 11, 12)
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "comment")
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges", "pull"]
    assert merges(scene, count) == [(NAME, [12])]
    assert scene.github.queries[-1][1]["number"] == 11


def test_an_unknown_merge_state_is_read_again_after_the_existing_delays(scene: Scene) -> None:
    switch_on(scene)
    pull = scene.github.repos[NAME].pulls[11]
    pull.mergeable = "UNKNOWN"
    base_moved(scene, 11)
    count = len(scene.github.queries)
    scene.run(3)
    first = FIXED_NOW + timedelta(seconds=3)
    assert scene.pull(11, "mergeable, mergeable_current, mergeable_pending_since, merge_ready") == (
        "clean",
        False,
        first,
        False,
    )
    retried = Key.pull(scene.repo().id, 11)
    assert scene.reader.retries == {retried: 1}
    # 2 seconds asked (`MERGEABLE_DELAYS`), but one read per 3 seconds, then 4 seconds after that read
    scene.run(2)
    assert len(scene.github.queries) == count + 1
    scene.run(1)
    assert len(scene.github.queries) == count + 2
    assert scene.reader.retries == {retried: 2}
    scene.run(3)
    assert len(scene.github.queries) == count + 2
    pull.mergeable, pull.changed_files = "MERGEABLE", 4
    scene.run(1)
    # the answer would make #11 ready, which only the full read may say: it reads the CI and the reviews
    assert scene.operations()[count:] == ["merges", "merges", "merges", "pull"]
    assert scene.pull(11, "mergeable, mergeable_current, mergeable_pending_since, merge_ready") == (
        "clean",
        True,
        None,
        True,
    )
    assert scene.pull(11, "changed_files, changed_files_head") == (4, HEAD)
    assert scene.reader.retries == {}


def _unplaced_error(scene: Scene) -> None:
    rate = {"remaining": 4990, "resetAt": "2026-11-21T13:00:00Z"}
    answer = {"data": {"rateLimit": rate, "repository": {}}, "errors": [{"type": "INTERNAL", "message": "cut"}]}
    scene.github.answers.append(httpx.Response(200, json=answer))


FALLBACKS: dict[str, Callable[[Scene], object]] = {
    "missing-node": lambda scene: scene.github.dropped.add(11),
    "node-error": lambda scene: scene.github.node_errors.add(11),
    "other-head": lambda scene: setattr(scene.github.repos[NAME].pulls[11], "head_sha", "1" * 40),
    "other-base": lambda scene: setattr(scene.github.repos[NAME].pulls[11], "base", "staging"),
    "other-tip": lambda scene: setattr(scene.github.repos[NAME].branches["develop"], "head_sha", "2" * 40),
    "other-parents": lambda scene: setattr(scene.github.repos[NAME].pulls[11], "merge_parents", (HEAD, BASE)),
    "closed": lambda scene: setattr(scene.github.repos[NAME].pulls[11], "state", "CLOSED"),
    "cut-answer": lambda scene: scene.github.answers.append(httpx.Response(200, content=b'{"data": {"rateLim')),
    "unplaced-error": _unplaced_error,
}


@pytest.mark.parametrize("change", list(FALLBACKS.values()), ids=list(FALLBACKS))
def test_an_answer_that_cannot_be_trusted_falls_back_to_the_full_read_and_stores_nothing(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, change: Any
) -> None:
    switch_on(scene)
    base_moved(scene, 11)
    stored = rows(scene)
    change(scene)
    read = full_reads(monkeypatch)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges"]
    assert read == [11]
    assert rows(scene) == stored
    assert scene.reader.retries == {}


def test_a_secondary_limit_ends_the_pass_and_keeps_the_key(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    switch_on(scene)
    base_moved(scene, 11)
    stored = rows(scene)
    scene.github.answers.append(httpx.Response(429, headers={"retry-after": "30"}))
    read = full_reads(monkeypatch)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges"]
    assert read == []
    assert rows(scene) == stored
    assert scene.reader.queue.stats() == {"waiting": 1, "reading": 0, "dropped": 0}


CURRENT: dict[str, tuple[int, dict[str, Any]]] = {
    "to-draft": (11, {"draft": True}),
    "out-of-draft": (12, {"draft": False}),
    "labels": (11, {"labels": ("superseded",)}),
    "title": (11, {"title": "01a273cf - Hub pulls: a renamed change"}),
}


@pytest.mark.parametrize(("number", "change"), list(CURRENT.values()), ids=list(CURRENT))
def test_a_draft_state_title_or_label_changed_without_a_delivery_is_left_to_the_full_read(
    scene: Scene, number: int, change: dict[str, Any]
) -> None:
    """The class and readiness derived with the merge state rest on them: the batch writes nothing for a pull request
    whose answer names another draft state, title or labels than the row, and the full read of the same pass does."""
    switch_on(scene)
    pull = scene.github.repos[NAME].pulls[number]
    pull.mergeable = "CONFLICTING"
    for name, value in change.items():
        setattr(pull, name, value)
    base_moved(scene, number)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges", "pull"]
    found = scene.pull(number, "draft, title, array_to_string(labels, ','), mergeable, written_by")
    assert found == (pull.draft, pull.title, ",".join(pull.labels), "conflict", "read")


def test_a_merge_state_that_makes_a_pull_request_ready_is_written_only_by_the_full_read(scene: Scene) -> None:
    """Readiness also rests on the CI and the reviews, which the batch does not read."""
    switch_on(scene)
    base_moved(scene, 11)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges", "pull"]
    at = FIXED_NOW + timedelta(seconds=3)
    assert scene.pull(11, "mergeable_current, merge_ready, class, written_by, read_at") == (
        True,
        True,
        "merge_ready",
        "read",
        at,
    )


def test_an_outdated_ci_state_a_batch_wrote_is_brought_up_to_date_by_the_next_reconciliation(scene: Scene) -> None:
    """The batch reads no CI: #11's checks finished at GitHub without a delivery, so the batch derives `waiting` from
    the stored `pending`. The next reconciliation of the repository, `RECONCILE_SECONDS` after the last one, finds
    GitHub's rollup differing from the stored CI and reads #11 in full, which makes it ready (`reader._differs`)."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.contexts = [check_run("test", 2, status="IN_PROGRESS", conclusion=None, workflow="platform-pr-check")]
    pull.rollup = "PENDING"
    switch_on(scene)
    assert scene.pull(11, "ci, class, merge_ready") == ("pending", "waiting", False)
    pull.contexts = [check_run("test", 2, workflow="platform-pr-check")]
    pull.rollup = "SUCCESS"
    base_moved(scene, 11)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges"]
    assert scene.pull(11, "ci, class, merge_ready, mergeable_current") == ("pending", "waiting", False, True)
    count = len(scene.github.queries)
    scene.run(github_app.RECONCILE_SECONDS - 3)
    reads = [variables.get("number") for operation, variables in scene.github.queries[count:] if operation == "pull"]
    assert 11 in reads
    assert scene.pull(11, "ci, class, merge_ready") == ("success", "merge_ready", True)


def test_a_key_a_reconciliation_waits_for_is_read_in_full(scene: Scene) -> None:
    """A reconciliation still waits for #11, whose `reconcile` mark the full queue refused, and only `base_moved`
    arrives for it: the batch leaves #11 to the full read, which reads its new comment and alone completes the
    reconciliation."""
    switch_on(scene)
    repo = scene.repo()
    pull = scene.github.repos[NAME].pulls[11]
    pull.mergeable = "CONFLICTING"
    pull.comments.append(comment(104, "One more thought.", author="dev-three", at="2026-11-21T11:30:00Z"))
    started = scene.clock() + timedelta(seconds=2)
    scene.reader.reconciling[repo.id] = reader.Reconciling(started, {Key.pull(repo.id, 11)})
    base_moved(scene, 11, 12)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges", "pull"]
    assert merges(scene, count) == [(NAME, [12])]
    assert scene.pull(11, "comments, mergeable, written_by") == (4, "conflict", "read")
    assert scene.reader.reconciling == {}
    assert scene.one("SELECT reconciled_at FROM hub.core_repo WHERE id = %s", repo.id) == (started,)


def test_a_merge_only_write_completes_no_reconciliation(scene: Scene) -> None:
    """A reconciliation waits for #11 alone; the batch writes #12 and leaves the reconciliation waiting and the
    repository's mark of its last complete reconciliation where it was."""
    switch_on(scene)
    repo = scene.repo()
    reconciled = scene.one("SELECT reconciled_at FROM hub.core_repo WHERE id = %s", repo.id)
    waiting = reader.Reconciling(scene.clock() + timedelta(seconds=2), {Key.pull(repo.id, 11)})
    scene.reader.reconciling[repo.id] = waiting
    base_moved(scene, 12)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges"]
    assert scene.pull(12, "mergeable_current") == (True,)
    assert scene.reader.reconciling == {repo.id: waiting}
    assert scene.one("SELECT reconciled_at FROM hub.core_repo WHERE id = %s", repo.id) == reconciled


def test_a_failed_node_is_read_in_full_with_its_pages_and_the_others_are_written(scene: Scene) -> None:
    """One batch with a node error and two written nodes, on the real full read: only #11 is read in full, over two
    pages of its comments, and #12 and #13 keep the read marks of their last full read."""
    switch_on(scene)
    marks = [scene.pull(number, "read_at, written_by") for number in (12, 13)]
    scene.github.repos[NAME].pulls[11].mergeable = "CONFLICTING"
    scene.github.node_errors.add(11)
    scene.github.page = 2
    base_moved(scene, 11, 12, 13)
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges", "pull", "pull"]
    assert scene.github.queries[-1][1]["comments"] == "2"
    assert scene.pull(11, "comments, mergeable, mergeable_current, written_by") == (3, "conflict", True, "read")
    assert [scene.pull(number, "read_at, written_by") for number in (12, 13)] == marks
    assert [scene.pull(number, "mergeable_current")[0] for number in (12, 13)] == [True, True]
    assert scene.reader.queue.stats() == {"waiting": 0, "reading": 0, "dropped": 0}


def test_a_batch_and_its_full_read_both_refused_store_only_the_read_error(scene: Scene) -> None:
    switch_on(scene)
    base_moved(scene, 11)
    stored = rows(scene)
    scene.github.errors[NAME] = "NOT_FOUND"
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == ["merges", "pull"]
    assert rows(scene) == stored
    assert scene.one("SELECT read_error FROM hub.core_repo WHERE id = %s", scene.repo().id) == ("not_installed",)


def test_a_key_of_a_repository_the_pass_does_not_read_is_neither_batched_nor_read(scene: Scene) -> None:
    switch_on(scene)
    scene.reader.queue.enqueue(Key.pull(uuid4(), 5), "base_moved")
    count = len(scene.github.queries)
    scene.run(3)
    assert scene.operations()[count:] == []
    assert scene.reader.queue.stats() == {"waiting": 0, "reading": 0, "dropped": 0}


def test_no_query_asks_two_repositories(scene: Scene) -> None:
    docs = scene.github.repos[DOCS]
    docs.branches = {"main": FakeBranch("a" * 40)}
    docs.pulls = {21: FakePull(21, "1" * 40, base="main")}
    switch_on(scene)
    scene.run(60)
    assert scene.one("SELECT count(*) FROM hub.core_pull WHERE number = 21") == (1,)
    base_moved(scene, 12, 13)
    base_moved(scene, 21, repo=DOCS)
    count = len(scene.github.queries)
    scene.run(3)
    assert sorted(merges(scene, count)) == [(DOCS, [21]), (NAME, [12, 13])]
    assert "pull" not in scene.operations()[count:]


def test_more_than_a_hundred_keys_of_one_repository_are_split() -> None:
    one, two = uuid4(), uuid4()
    items = [Item(Key.pull(one, number), frozenset({"base_moved"})) for number in range(1, 206)]
    items.insert(50, Item(Key.pull(two, 7), frozenset({"mergeable"})))
    items.append(Item(Key.pull(one, 300), frozenset({"base_moved", "push"})))
    items.append(Item(Key.repo(one), frozenset({"base_moved"})))
    found = merge_state.batches(items)
    assert [(repo, len(numbers)) for repo, numbers in found] == [(one, 100), (one, 100), (one, 5), (two, 1)]
    assert [number for repo, numbers in found if repo == one for number in numbers] == list(range(1, 206))
    assert merge_state.merge_query(100).count("pullRequest(number:") == 100
    for count in (0, 101):
        with pytest.raises(ValueError, match="1 to 100"):
            merge_state.merge_query(count)


def test_only_keys_of_the_two_merge_reasons_are_merge_only() -> None:
    repo = uuid4()
    assert merge_state.merge_only(Item(Key.pull(repo, 1), frozenset({"base_moved"})))
    assert merge_state.merge_only(Item(Key.pull(repo, 1), frozenset({"base_moved", "mergeable"})))
    assert not merge_state.merge_only(Item(Key.pull(repo, 1), frozenset({"mergeable", "check"})))
    assert not merge_state.merge_only(Item(Key.pull(repo, 1), frozenset()))
    assert not merge_state.merge_only(Item(Key.branch_of(repo, "develop"), frozenset({"base_moved"})))


def answer(**change: Any) -> merge_state.Answer:
    found = merge_state.Answer(
        number=11,
        state="open",
        mergeable="MERGEABLE",
        head_sha=HEAD,
        base="develop",
        base_sha=BASE,
        base_tip=TIP,
        merge_parents=(TIP, HEAD),
        changed_files=1,
        draft=False,
        title="An invented change",
        labels=(),
    )
    return dataclasses.replace(found, **change)


def test_a_mergeable_answer_counts_only_for_a_merge_of_the_head_and_the_base_tip() -> None:
    """The ADR-1417 rule: GitHub's recorded base (`baseRefOid`) does not follow the base branch's tip, so only a test
    merge commit of exactly the head and the tip of the same answer makes `MERGEABLE` count."""
    assert merge_state.parents_match(answer())
    assert merge_state.parents_match(answer(merge_parents=(HEAD, TIP)))
    assert not merge_state.parents_match(answer(merge_parents=(HEAD, BASE)))
    assert not merge_state.parents_match(answer(merge_parents=(HEAD, TIP, BASE)))
    assert not merge_state.parents_match(answer(merge_parents=None))
    assert not merge_state.parents_match(answer(base_tip=None))
    assert merge_state.usable(answer(), HEAD, "develop", TIP)
    assert merge_state.usable(answer(), HEAD, "develop", None)
    assert not merge_state.usable(answer(merge_parents=(HEAD, BASE)), HEAD, "develop", TIP)
    assert merge_state.usable(answer(mergeable="CONFLICTING", merge_parents=None), HEAD, "develop", TIP)
    assert merge_state.usable(answer(mergeable="UNKNOWN", merge_parents=None), HEAD, "develop", TIP)


@pytest.mark.parametrize(
    ("change", "head", "base", "tip"),
    [
        ({}, "1" * 40, "develop", TIP),
        ({}, HEAD, "staging", TIP),
        ({}, HEAD, "develop", "2" * 40),
        ({"base_tip": None}, HEAD, "develop", None),
        ({"state": "merged"}, HEAD, "develop", TIP),
    ],
    ids=["other-head", "other-base", "other-tip", "no-tip", "ended"],
)
def test_an_answer_of_another_head_base_or_tip_is_never_usable(
    change: dict[str, Any], head: str, base: str, tip: str | None
) -> None:
    assert not merge_state.usable(answer(**change), head, base, tip)


def test_an_answer_counts_only_with_the_stored_draft_state_title_and_labels() -> None:
    stored: dict[str, Any] = {"draft": False, "title": "An invented change", "labels": None}
    assert merge_state.same_facts(answer(), stored)
    assert merge_state.same_facts(answer(labels=("wip",)), {**stored, "labels": ["wip"]})
    assert not merge_state.same_facts(answer(draft=True), stored)
    assert not merge_state.same_facts(answer(title="Another change"), stored)
    assert not merge_state.same_facts(answer(labels=("wip",)), stored)


def test_a_key_a_reconciliation_waits_for_is_never_batched() -> None:
    repo = uuid4()
    items = [Item(Key.pull(repo, number), frozenset({"base_moved"})) for number in (1, 2)]
    assert merge_state.batches(items, frozenset({Key.pull(repo, 1)})) == [(repo, [2])]
    assert merge_state.batches(items, frozenset({Key.pull(repo, 1), Key.pull(repo, 2)})) == []


def node(number: int, mergeable: str = "MERGEABLE") -> dict[str, Any]:
    return {
        "number": number,
        "state": "OPEN",
        "isDraft": False,
        "title": "An invented change",
        "labels": {"nodes": []},
        "mergeable": mergeable,
        "headRefOid": HEAD,
        "baseRefName": "develop",
        "baseRefOid": BASE,
        "changedFiles": 2,
        "baseRef": {"target": {"oid": TIP}},
        "potentialMergeCommit": {"parents": {"nodes": [{"oid": HEAD}, {"oid": TIP}]}},
    }


def test_only_answered_nodes_of_the_asked_numbers_are_weighed() -> None:
    nodes = {"p0": node(11), "p1": None, "p2": node(99), "p3": node(14, "MAYBE"), "p4": node(15)}
    found = merge_state.answers(
        GraphQLAnswer({"repository": nodes}, (GraphQLIssue("NOT_FOUND", ("repository", "p4")),)), [11, 12, 13, 14, 15]
    )
    assert found == {11: answer(changed_files=2, merge_parents=(HEAD, TIP))}


@pytest.mark.parametrize(
    "issues",
    [
        (GraphQLIssue("NOT_FOUND", ("repository",)),),
        (GraphQLIssue("INTERNAL", ()),),
        (GraphQLIssue("INTERNAL", ("rateLimit",)),),
        (GraphQLIssue("NOT_FOUND", ("repository", "p7")),),
    ],
    ids=["repository", "no-path", "other-field", "unasked-alias"],
)
def test_an_error_outside_the_asked_nodes_leaves_every_node_out(issues: tuple[GraphQLIssue, ...]) -> None:
    assert merge_state.answers(GraphQLAnswer({"repository": {"p0": node(11)}}, issues), [11]) == {}


def test_a_repository_github_did_not_answer_leaves_every_node_out() -> None:
    assert merge_state.answers(GraphQLAnswer({"repository": None}), [11]) == {}
    assert merge_state.answers(GraphQLAnswer({}), [11]) == {}


def test_the_query_asks_one_repository_with_its_rate_limit() -> None:
    query = merge_state.merge_query(2)
    assert query.startswith("query Merges($owner: String!, $name: String!, $n0: Int!, $n1: Int!)")
    assert "rateLimit { remaining resetAt }" in query
    assert query.count("repository(owner: $owner, name: $name)") == 1
    assert merge_state.merge_variables("o", "r", [5, 9]) == {"owner": "o", "name": "r", "n0": 5, "n1": 9}
    assert "number state isDraft title mergeable" in query
    assert "labels(first: 100) { nodes { name } }" in query
