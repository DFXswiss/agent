"""U-HUB-automerge (docs/platform/pull-request-records.md, "The visual review as a record"; ADR-1525): the visual
baseline carry by the hub's visual review records while the switch `records_decide` is on - the kept fact
`visual_carried` (`agent_hub.automerge.visual_carry`), the review columns that count it
(`agent_hub.automerge.review_columns`, `_CARRIED`) on PostgreSQL, the storage of the kind (`agent_hub.records.store`
`insert_visual`, `visual_of_heads`) and the plans of their statements (ADR-1191: by key or one index range)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.automerge import heldchecks, review_columns, visual_carry
from agent_hub.automerge.hubfacts import Built, Checked
from agent_hub.automerge.rules import guard, guard_reviews
from agent_hub.automerge.rules.read import Params
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.records import lists, store
from agent_hub.records.store import NewRecord, Visual
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.records.test_store import HEAD, NOW, NUMBER, Explaining, Scene, make_scene, review

REVIEWED = "b" * 40
"""The earlier head whose two clean code reviews the visual review carries to `HEAD`."""
DIGEST = "e" * 64
APPROVED = Visual(REVIEWED, "approved", 0, 2, DIGEST)
REJECTED = Visual(REVIEWED, "rejected", 1, 2, DIGEST)
COLUMNS = "SELECT " + review_columns.COLUMNS + " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s"


@pytest.fixture
def scene(writer: psycopg.Connection[Any]) -> Scene:
    return make_scene(writer)


def visual_record(scene: Scene, visual: Visual = APPROVED, *, minutes: int = 1) -> NewRecord:
    return NewRecord(
        org=scene.org,
        wg=scene.wg,
        repo=scene.repo,
        number=NUMBER,
        kind="visual_review",
        head=HEAD,
        session=scene.session,
        task=scene.task,
        at=NOW + timedelta(minutes=minutes),
    )


def reviewed(
    writer: psycopg.Connection[Any],
    scene: Scene,
    *,
    second: str = "no_defect",
    classes: tuple[str | None, str | None] = (None, None),
) -> None:
    """The review records of both runs at `REVIEWED`, each with its review row (as `store.decide_review` writes it);
    `classes` the auto-merge class each record confirms."""
    for run, result in ((1, "no_defect"), (2, second)):
        given = review(scene, run=run, head=REVIEWED, at=NOW - timedelta(hours=1))
        stored = store.insert_record(writer, replace(given, automerge_class=classes[run - 1]))
        defects = int(result == "defects")
        writer.execute(
            "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects,"
            " author, at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'dev-one', %s, %s)",
            (uuid7(), scene.org, scene.repo, NUMBER, stored.record.id, run, REVIEWED, result, defects, NOW, NOW),
        )


def kept(writer: psycopg.Connection[Any], scene: Scene, carried: list[dict[str, str]], head: str = HEAD) -> None:
    """The kept facts of the pull request built for `head` with the fact `visual_carried`."""
    writer.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, %s) ON CONFLICT (repo_id, number)"
        " DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts",
        (scene.repo, NUMBER, scene.org, head, json.dumps({visual_carry.KEY: carried}), NOW, NOW),
    )


def words(writer: psycopg.Connection[Any], scene: Scene) -> tuple[str, str]:
    row = writer.execute(COLUMNS, (scene.repo, NUMBER)).fetchone()
    assert row is not None
    return review_columns.words(row)


def test_a_draft_with_carried_reviews_takes_no_checks_from_the_mirror(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """`heldchecks.ROW`: the hub may take a draft with a clean Review 1 out of draft, so its checks are read at
    GitHub."""
    writer.execute("UPDATE hub.core_pull SET draft = true WHERE repo_id = %s", (scene.repo,))
    writer.execute(
        "UPDATE hub.core_repo SET github_id = 7, reader = 'ok', read_error = NULL, reconcile_seconds = 60,"
        " reconciled_at = %s WHERE id = %s",
        (NOW, scene.repo),
    )

    def found() -> bool:
        values = {"repo": scene.repo, "number": NUMBER, "since": NOW}
        return writer.execute(heldchecks.ROW, values).fetchone() is not None

    reviewed(writer, scene)
    approval = store.insert_visual(writer, visual_record(scene), APPROVED)
    assert found()
    kept(writer, scene, [{"base": REVIEWED, "record": str(approval.id)}])
    assert not found()


def test_a_carried_head_counts_both_clean_reviews_and_a_later_rejection_withdraws_them(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    reviewed(writer, scene)
    approval = store.insert_visual(writer, visual_record(scene), APPROVED)
    assert words(writer, scene) == ("missing", "missing")  # no kept facts name the carry yet
    kept(writer, scene, [{"base": REVIEWED, "record": str(approval.id)}])
    assert words(writer, scene) == ("clean", "clean")
    store.insert_visual(writer, visual_record(scene, REJECTED, minutes=2), REJECTED)
    assert words(writer, scene) == ("missing", "missing")  # the newest record decides at once, before a new build


@pytest.mark.parametrize("case", ["another-head", "another-record", "review-2-defects", "failed-build", "not-a-list"])
def test_no_carry_without_every_condition(writer: psycopg.Connection[Any], scene: Scene, case: str) -> None:
    reviewed(writer, scene, second="defects" if case == "review-2-defects" else "no_defect")
    approval = store.insert_visual(writer, visual_record(scene), APPROVED)
    entry = {"base": REVIEWED, "record": str(uuid7() if case == "another-record" else approval.id)}
    kept(writer, scene, [entry], head="c" * 40 if case == "another-head" else HEAD)
    if case == "failed-build":
        writer.execute("UPDATE hub.core_pull_facts SET failure = 'moved' WHERE repo_id = %s", (scene.repo,))
    if case == "not-a-list":
        writer.execute(
            "UPDATE hub.core_pull_facts SET facts = %s WHERE repo_id = %s",
            (json.dumps({visual_carry.KEY: entry}), scene.repo),
        )
    expected = ("clean", "missing") if case == "review-2-defects" else ("missing", "missing")
    assert words(writer, scene) == expected


def test_a_review_of_exactly_the_head_still_decides(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """A run of the head itself wins over the carry: its Review 1 with defects stays `defects`."""
    reviewed(writer, scene)
    approval = store.insert_visual(writer, visual_record(scene), APPROVED)
    kept(writer, scene, [{"base": REVIEWED, "record": str(approval.id)}])
    own = store.insert_record(writer, review(scene, run=1, head=HEAD)).record
    writer.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, %s, %s, 1, %s, 'defects', 1, 'dev-one', %s, %s)",
        (uuid7(), scene.org, scene.repo, NUMBER, own.id, HEAD, NOW, NOW),
    )
    writer.execute(
        "UPDATE hub.core_pull SET review1_result = 'defects', review1_on_head = true, review1_head_sha = %s"
        " WHERE repo_id = %s",
        (HEAD, scene.repo),
    )
    assert words(writer, scene) == ("defects", "clean")


ON_HEAD = {
    1: "UPDATE hub.core_pull SET review1_result = %s, review1_on_head = true WHERE repo_id = %s",
    2: "UPDATE hub.core_pull SET review2_result = %s, review2_on_head = true WHERE repo_id = %s",
}
"""The review columns of a run as the record of the head writes them (`store.decide_review`)."""


def own_record(
    writer: psycopg.Connection[Any],
    scene: Scene,
    run: int,
    cls: str | None,
    *,
    head: str = HEAD,
    result: str = "no_defect",
) -> None:
    """A review record of `run` at `head` that confirms `cls`, its review row, and the run's columns on the head."""
    stored = store.insert_record(writer, replace(review(scene, run=run, head=head), automerge_class=cls))
    writer.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'dev-one', %s, %s)",
        (
            uuid7(),
            scene.org,
            scene.repo,
            NUMBER,
            stored.record.id,
            run,
            head,
            result,
            int(result == "defects"),
            NOW,
            NOW,
        ),
    )
    writer.execute(ON_HEAD[run], (result, scene.repo))


def confirmed(writer: psycopg.Connection[Any], scene: Scene) -> tuple[str | None, str | None]:
    """The classes the counted records of the head confirm, as the review columns read them."""
    row = writer.execute(COLUMNS, (scene.repo, NUMBER)).fetchone()
    assert row is not None
    assert len(row) == review_columns.COUNT
    return review_columns.confirmations(row)


@pytest.mark.parametrize(
    "classes", [("bugfix", "bugfix"), ("feature_off", "bugfix"), ("bugfix", None), (None, "tests"), (None, None)]
)
def test_each_run_confirms_the_class_of_its_record_of_exactly_the_head(
    writer: psycopg.Connection[Any], scene: Scene, classes: tuple[str | None, str | None]
) -> None:
    """Both runs, a differing class and a missing class: each column names the class of the record that counts the
    run, never another's; the class holds only when both name it (`confirmed_class`)."""
    assert confirmed(writer, scene) == (None, None)  # no record yet
    own_record(writer, scene, 1, classes[0])
    assert confirmed(writer, scene) == (classes[0], None)
    own_record(writer, scene, 2, classes[1])
    assert confirmed(writer, scene) == classes
    row = writer.execute(COLUMNS, (scene.repo, NUMBER)).fetchone()
    holds = classes[0] is not None and classes[0] == classes[1]
    assert review_columns.confirmed_class(classes[0], row) == (classes[0] if holds else None)


def test_a_record_of_another_head_or_another_result_confirms_nothing(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """The records of an earlier head confirm nothing for the head, also while the columns name its runs; a record of
    the head whose review row has another result than the columns does not count either."""
    own_record(writer, scene, 1, "bugfix", head="c" * 40)
    own_record(writer, scene, 2, "bugfix", head="c" * 40)
    assert (confirmed(writer, scene), words(writer, scene)) == ((None, None), ("missing", "missing"))
    own_record(writer, scene, 1, "bugfix", result="defects")
    writer.execute("UPDATE hub.core_pull SET review1_result = 'no_defect' WHERE repo_id = %s", (scene.repo,))
    assert confirmed(writer, scene) == (None, None)


def test_a_carried_head_confirms_the_class_of_the_carried_reviews(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """ADR-1525: while the visual records carry both clean reviews of the reviewed head, the classes follow those same
    records; a later rejection withdraws them with the reviews, and a record of exactly the head wins over the carry."""
    reviewed(writer, scene, classes=("bugfix", "bugfix"))
    approval = store.insert_visual(writer, visual_record(scene), APPROVED)
    assert confirmed(writer, scene) == (None, None)  # no kept facts name the carry yet
    kept(writer, scene, [{"base": REVIEWED, "record": str(approval.id)}])
    assert confirmed(writer, scene) == ("bugfix", "bugfix")
    own_record(writer, scene, 1, None)  # Review 1 of exactly the head confirms none
    assert confirmed(writer, scene) == (None, "bugfix")
    store.insert_visual(writer, visual_record(scene, REJECTED, minutes=2), REJECTED)
    assert confirmed(writer, scene) == (None, None)


def test_a_carried_head_whose_reviews_differ_confirms_no_class(writer: psycopg.Connection[Any], scene: Scene) -> None:
    reviewed(writer, scene, classes=("bugfix", None))
    approval = store.insert_visual(writer, visual_record(scene), APPROVED)
    kept(writer, scene, [{"base": REVIEWED, "record": str(approval.id)}])
    assert confirmed(writer, scene) == ("bugfix", None)
    row = writer.execute(COLUMNS, (scene.repo, NUMBER)).fetchone()
    assert review_columns.confirmed_class("bugfix", row) is None


def record1_at(writer: psycopg.Connection[Any], scene: Scene) -> tuple[Any, ...]:
    """The review columns of the pull request, whose seventh value is the time of the Review 1 record of the head."""
    row = writer.execute(COLUMNS, (scene.repo, NUMBER)).fetchone()
    assert row is not None
    return tuple(row)


def test_only_the_review1_record_of_exactly_the_head_ends_a_draft_hold(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """ADR-1316 P5 with `records_decide`: a person's draft hold ends by the Review 1 record of exactly the head newer
    than the hold (`review_columns.released`) - never by a carried Review 1, a record of another head or no record."""
    older, newer = (NOW - timedelta(minutes=1)).isoformat(), (NOW + timedelta(minutes=1)).isoformat()
    assert record1_at(writer, scene)[6] is None  # no record
    reviewed(writer, scene)
    approval = store.insert_visual(writer, visual_record(scene), APPROVED)
    kept(writer, scene, [{"base": REVIEWED, "record": str(approval.id)}])
    carried = record1_at(writer, scene)
    assert (review_columns.words(carried), carried[6]) == (("clean", "clean"), None)  # a carried Review 1 ends none
    own_record(writer, scene, 1, None, head="c" * 40)
    assert record1_at(writer, scene)[6] is None  # a record of another head
    own_record(writer, scene, 2, None)
    assert record1_at(writer, scene)[6] is None  # Review 2 of the head ends none
    own_record(writer, scene, 1, None)
    row = record1_at(writer, scene)
    assert row[6] == NOW  # the time of the Review 1 record of the head (`review` gives it `NOW`)
    assert (review_columns.released(older, row), review_columns.released(newer, row)) == (True, False)


def test_the_storage_of_the_kind(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """`insert_visual` keeps the clear facts and moves `changed_at`; the reads name them (`Record.visual`); a visual
    review of the head itself, an approval with a defect or a review record of the kind are refused."""
    record = store.insert_visual(writer, visual_record(scene, minutes=5), APPROVED)
    assert record.visual == APPROVED
    assert record.api()["visual"] == {
        "base_sha": REVIEWED,
        "result": "approved",
        "defects": 0,
        "files": 2,
        "digest": DIGEST,
    }
    changed = writer.execute("SELECT changed_at FROM hub.core_pull WHERE repo_id = %s", (scene.repo,)).fetchone()
    assert changed is not None
    assert changed[0] == NOW + timedelta(minutes=5)  # from the scene's read at `NOW`
    [found] = store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)
    assert found.visual == APPROVED
    read = store.record(writer, scene.org, record.id)
    assert read is not None
    assert read.visual == APPROVED
    for wrong in (
        Visual(HEAD, "approved", 0, 2, DIGEST),
        Visual(REVIEWED, "approved", 1, 2, DIGEST),
        Visual(REVIEWED, "rejected", 0, 2, DIGEST),
        Visual(REVIEWED, "rejected", lists.MAX_VISUAL_DEFECTS + 1, 2, DIGEST),
        Visual(REVIEWED, "approved", 0, 0, DIGEST),
        Visual(REVIEWED, "approved", 0, lists.MAX_VISUAL_FILES + 1, DIGEST),
        Visual(REVIEWED, "approved", 0, 2, "E" * 64),
    ):
        with pytest.raises(HubError) as refused:
            store.insert_visual(writer, visual_record(scene), wrong)
        assert (refused.value.detail or {}).get("reason") == "visual_facts"
    with pytest.raises(HubError):
        store.insert_record(writer, visual_record(scene))
    given = visual_record(scene)
    for other, reason in (
        (replace(given, kind="local_ci"), "kind"),  # a session's record of another kind
        (replace(given, kind="notice", session=None, task=None), "kind"),  # the hub's own record
        (replace(given, session=None, task=None), "giver"),  # a visual review without its session
    ):
        with pytest.raises(HubError) as refused:
            store.insert_visual(writer, other, APPROVED)
        assert (refused.value.detail or {}).get("reason") == reason
    with pytest.raises(psycopg.errors.CheckViolation):
        writer.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, at, visual_result)"
            " VALUES (%s, %s, %s, %s, %s, 'notice', %s, %s, 'approved')",
            (uuid7(), scene.org, scene.wg, scene.repo, NUMBER, HEAD, NOW),
        )


def test_the_records_of_the_due_heads(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """`visual_of_heads`: the newest records of the current head of each pull request named, at most
    `lists.MAX_VISUAL_PER_HEAD`, newest first; a record of an earlier head and a pull request without one are absent."""
    for minutes in range(lists.MAX_VISUAL_PER_HEAD + 3):
        store.insert_visual(writer, visual_record(scene, minutes=minutes), APPROVED)
    other = make_scene(writer)
    found = store.visual_of_heads(writer, [(scene.repo, NUMBER), (other.repo, NUMBER), (scene.repo, NUMBER)])
    assert list(found) == [(scene.repo, NUMBER)]
    rows = found[(scene.repo, NUMBER)]
    assert len(rows) == lists.MAX_VISUAL_PER_HEAD
    assert [row.at for row in rows] == sorted((row.at for row in rows), reverse=True)
    assert rows[0].at == NOW + timedelta(minutes=lists.MAX_VISUAL_PER_HEAD + 2)
    assert store.visual_of_heads(writer, []) == {}


def test_the_fact_names_the_newest_record_of_each_carried_head(scene: Scene) -> None:
    """`visual_carry.entries` and `recorded`: the deciding record of each carried head, by time and ID as the review
    columns order them; a build without records is returned as it was, without a read."""
    first, second = uuid7(), uuid7()
    records = [
        store.HeadVisual(scene.repo, NUMBER, HEAD, APPROVED, NOW, UUID(str(first))),
        store.HeadVisual(scene.repo, NUMBER, HEAD, APPROVED, NOW + timedelta(seconds=1), UUID(str(second))),
        store.HeadVisual(scene.repo, NUMBER, "c" * 40, APPROVED, NOW + timedelta(hours=1), UUID(str(uuid7()))),
    ]
    assert visual_carry.entries(records, HEAD, [REVIEWED]) == [{"base": REVIEWED, "record": str(second)}]
    assert visual_carry.entries(records, HEAD, ["d" * 40]) == []
    assert [found.ident for found in visual_carry.recorded(records, HEAD)] == [str(first), str(second)]
    built = Built(HEAD, "develop", {"review1": "missing"}, Checked(True))
    assert asyncio.run(visual_carry.with_carry(object(), "dfxswiss/agent", NUMBER, built, [])) is built


class PullRead:
    """The build's read of the pull request: answers `pull` and names each path it was asked."""

    def __init__(self, pull: object) -> None:
        self.pull = pull
        self.paths: list[str] = []

    async def get(self, path: str) -> object:
        self.paths.append(path)
        return self.pull


@pytest.mark.parametrize("pull", [{"number": NUMBER}, ["not", "an", "object"]])
def test_a_build_with_a_visual_record_of_its_head_adds_the_carried_heads(
    monkeypatch: pytest.MonkeyPatch, pull: object
) -> None:
    """`visual_carry.with_carry`: a build whose head has a visual record reads the pull request once, asks the guard's
    rules for the carried heads with the records of exactly the head (`rules.guard.carried`) and adds the fact with the
    deciding record of each; a pull request that is no object is given as an empty one."""
    ident, repo = uuid7(), UUID(str(uuid7()))
    records = [
        store.HeadVisual(repo, NUMBER, HEAD, APPROVED, NOW, UUID(str(ident))),
        store.HeadVisual(repo, NUMBER, "c" * 40, APPROVED, NOW, UUID(str(uuid7()))),
    ]
    asked: list[tuple[object, str, list[str]]] = []

    async def carried(_read: Any, _repo: str, given: Any, head: str, found: Any) -> tuple[str, ...]:
        asked.append((given, head, [record.ident for record in found]))
        return (REVIEWED,)

    monkeypatch.setattr(guard, "carried", carried)
    read = PullRead(pull)
    built = Built(HEAD, "develop", {"review1": "missing"}, Checked(True))
    found = asyncio.run(visual_carry.with_carry(read, "dfxswiss/agent", NUMBER, built, records))
    assert read.paths == [f"/repos/dfxswiss/agent/pulls/{NUMBER}"]
    assert asked == [(pull if isinstance(pull, dict) else {}, HEAD, [str(ident)])]
    assert found.facts == {"review1": "missing", visual_carry.KEY: [{"base": REVIEWED, "record": str(ident)}]}
    assert built.facts == {"review1": "missing"}  # the build itself is unchanged


class NoRead:
    """A `GitHubRead` the case never reads: `guard.carried` decides on the pull request it is given and the rules the
    test replaces; any read fails the test."""

    async def get(self, path: str, params: Params | None = None) -> Any:
        raise AssertionError(path)

    async def items(
        self, path: str, *, key: str | None = None, params: Params | None = None, max_pages: int = 10
    ) -> list[Any]:
        raise AssertionError(path)

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        raise AssertionError(path)


def test_the_guards_rules_carry_by_the_records(monkeypatch: pytest.MonkeyPatch) -> None:
    """`rules.guard.carried`: the reviewed heads of `guard_reviews.visual_carried` against the pull request's base;
    none for a pull request out of the guard's form (`snapshot_of` raises `ValueError`); a held read
    (`guard_reviews.RateLimited`) is raised as the App's error behind it."""
    visual = store.HeadVisual(UUID(str(uuid7())), NUMBER, HEAD, APPROVED, NOW, UUID(str(uuid7())))
    recorded = visual_carry.recorded([visual], HEAD)
    assert asyncio.run(guard.carried(NoRead(), "dfxswiss/agent", {"state": "open"}, HEAD, recorded)) == ()
    monkeypatch.setattr(guard, "snapshot_of", lambda _repo, _pull: SimpleNamespace(base_sha="f" * 40))
    given: list[tuple[str, str, Any, str]] = []

    async def visual_carried(_get: Any, repo: str, head: str, records: Any, *, base_sha: str) -> tuple[str, ...]:
        given.append((repo, head, records, base_sha))
        return (REVIEWED,)

    monkeypatch.setattr(guard_reviews, "visual_carried", visual_carried)
    assert asyncio.run(guard.carried(NoRead(), "dfxswiss/agent", {}, HEAD, recorded)) == (REVIEWED,)
    assert given == [("dfxswiss/agent", HEAD, recorded, "f" * 40)]
    held = GitHubAppError("rate_limited", 403)

    async def limited(*_args: Any, **_kwargs: Any) -> tuple[str, ...]:
        raise guard_reviews.RateLimited from held

    monkeypatch.setattr(guard_reviews, "visual_carried", limited)
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(guard.carried(NoRead(), "dfxswiss/agent", {}, HEAD, recorded))
    assert raised.value is held


@pytest.mark.parametrize(
    ("decide", "kind", "expected"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_the_build_reads_the_visual_records_only_while_both_switches_are_on(
    monkeypatch: pytest.MonkeyPatch, decide: bool, kind: bool, expected: bool
) -> None:
    """`visual_carry.on`: `records_decide` of the process and `pull_records_visual_review` of the hub's switches; with
    either off, or without switches (a test's context), the facts build reads no visual record and adds no carry."""
    monkeypatch.setattr(review_columns, "records", lambda: decide)
    on = frozenset({features.PULL_RECORDS_VISUAL_REVIEW}) if kind else frozenset()
    assert visual_carry.on(Switches("dev", on)) is expected
    assert visual_carry.on(None) is False


def test_every_statement_reads_by_key_or_one_index_range(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    """ADR-1191: the writes of `insert_visual`, the read of the due heads and the review columns with the carry are
    served by an index in the order they need - no scan of a table, no sort - with many records of earlier heads."""
    writer.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, at) SELECT gen_random_uuid(),"
        " %s, %s, %s, %s, 'notice', lpad(to_hex(n), 40, '0'), %s FROM generate_series(1, 400) AS n",
        (scene.org, scene.wg, scene.repo, NUMBER, NOW - timedelta(days=1)),
    )
    reviewed(writer, scene)
    owner.execute("ANALYZE hub.pull_record, hub.core_review, hub.core_pull")
    with writer.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            writer.execute(f"SET LOCAL {setting} = off")
        explaining: Any = Explaining(writer)
        approval = store.insert_visual(explaining, visual_record(scene), APPROVED)
        kept(writer, scene, [{"base": REVIEWED, "record": str(approval.id)}])
        store.visual_of_heads(explaining, [(scene.repo, NUMBER)])
        assert explaining.execute(COLUMNS, (scene.repo, NUMBER)).fetchone() is not None
    plans = dict(explaining.plans)
    assert set(plans) == {store.TASK_ORG, store.LOCK_PULL, store.VISUAL_CHANGED, store.VISUAL_OF_HEADS, COLUMNS}
    for query, plan in plans.items():
        assert "Seq Scan" not in plan, (query, plan)
        assert "Sort" not in plan, (query, plan)
    assert "pull_record_head" in plans[store.VISUAL_OF_HEADS]
    assert "core_pull_repo_id_number_key" in plans[store.VISUAL_CHANGED]
    for index in ("core_pull_repo_id_number_key", "core_pull_facts_pkey", "core_review_record"):
        assert index in plans[COLUMNS], plans[COLUMNS]
