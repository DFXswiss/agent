"""U-HUB-evaluation on PostgreSQL (KONZEPT E-93 points 4 to 6, ADR-1869 part 1): the job `evaluation.decide` with a
real pool on the migrated schema - the stored rows of open pull requests with and without kept facts, the verdict CHECK
on real data, the hub-wide gate `merge_criteria`, a history version on a verdict change and none on a pass that changes
only the times, and the end batch on a pull request that is no longer open.
"""

from __future__ import annotations

import dataclasses
import re
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, LiteralString
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.automerge import hubfacts, review_columns
from agent_hub.automerge.rules.policy import SHIPPED, load
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.features import (
    E93_AGENT_DB_AUTHORITY,
    FINDING_CLASSES,
    MERGE_CRITERIA_HUB,
    MERGE_EXECUTOR,
    RECORDS_DECIDE,
    Switches,
)
from agent_hub.http import timing
from agent_hub.mergepolicy import engine, tree
from agent_hub.mergepolicy.inputs import KEY, config_subset
from agent_hub.pulls import handoff, signals
from agent_hub.pulls.queue import DirtyQueue
from tests.platform.hub.commit_waits import watched_pool
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.evaluation import test_decide_timing as volume
from tests.platform.hub.mergepolicy.corpus import HEAD, NOW, REPOS, feature_facts

APP = REPOS[1]
ORG = UUID("01930000-0000-7000-8000-000000000002")
OPEN_WITH_FACTS, OPEN_WITHOUT, CLOSED = 7, 8, 9
ALL_ON = (E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB)


@pytest.fixture(autouse=True)
def fresh_position() -> Iterator[None]:
    decide._after[0], decide._LOOKED[0] = decide.FIRST, decide.NO_LOOK
    decide._ASKED.clear()
    yield
    decide._after[0], decide._OUTDATED[0], decide._LOOKED[0] = decide.FIRST, False, decide.NO_LOOK
    decide._ASKED.clear()
    decide._LEFT.clear()
    decide._LEFT_EVERY[0], decide._LOOK_AGAIN[0], decide._LEFT_AT[0] = False, False, float("inf")


def _facts() -> dict[str, Any]:
    facts = feature_facts(APP, change_class="tests")
    data = dataclasses.asdict(facts)
    for name in ("head_key", "facts_key", "head_sha", "named_checks"):
        data.pop(name)
    data["head_at"] = format_time(facts.head_at)
    data["heavy_rows_v2"] = "success"
    data["merge_methods"] = list(facts.merge_methods or ())
    data[KEY] = {"config": config_subset(APP.config()), "release_gate": None}
    data[review_columns.BUILT] = True  # built as a hub of the switch `records_decide` builds them
    return data


def _by_an_admin(owner: psycopg.Connection[Any], repo: UUID, number: int) -> None:
    """The task of an admin of the organization created the pull request, so the hub merges it by itself
    (`agent_hub.automerge.admins`)."""
    admin, task = uuid7(), uuid7()
    owner.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', 'admin', 0)",
        (ORG, admin),
    )
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
        (task, ORG, uuid7(), admin, NOW, NOW, NOW),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'created', 'operation', %s)",
        (uuid7(), ORG, repo, number, task, uuid7(), NOW),
    )


def _seed(owner: psycopg.Connection[Any]) -> UUID:
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, %s, 'ok', 60, false)",
        (repo, ORG, APP.name.lower(), NOW - timedelta(days=1)),  # the reader keeps the name in lower case
    )
    _by_an_admin(owner, repo, OPEN_WITH_FACTS)
    for number, state in ((OPEN_WITH_FACTS, "open"), (OPEN_WITHOUT, "open"), (CLOSED, "closed")):
        owner.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
            " VALUES (%s, %s, %s, %s, 'Invented change', 'dev-one', false, %s, 'develop', 'feature/x', %s, %s, %s,"
            " %s, 'merge_ready', true, true, false, %s, 'reconcile')",
            (
                uuid7(),
                ORG,
                repo,
                number,
                state,
                HEAD,
                NOW - timedelta(hours=2),
                NOW - timedelta(hours=2),
                None if state == "open" else NOW - timedelta(hours=1),
                NOW - timedelta(minutes=5),
            ),
        )
    # the trigger `core_pull_changed` sets `changed_at` from `read_at`; the facts were built after it
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, %s)",
        (repo, OPEN_WITH_FACTS, ORG, HEAD, Jsonb(_facts()), NOW - timedelta(minutes=1), NOW - timedelta(minutes=1)),
    )
    # a decision of the pull request that closed since, still live
    owner.execute(
        "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, verdict, blockers, rule_version,"
        " assessed_at) VALUES (%s, %s, %s, %s, 'blocked', '{review2}', %s, %s)",
        (repo, CLOSED, ORG, HEAD, engine.VERSION, NOW - timedelta(hours=3)),
    )
    return repo


def _context(pool: Any, clock: FixedClock, *features: str) -> Any:
    switches = Switches("dev", frozenset(features))
    return SimpleNamespace(config=SimpleNamespace(features=switches), pool=pool, clock=clock)


def _rows(owner: psycopg.Connection[Any], repo: UUID) -> dict[int, tuple[Any, ...]]:
    found = owner.execute(
        "SELECT number, head_sha, assessed_sha, verdict, blockers, rule_version, assessed_at, facts_built_at"
        " FROM hub.core_pull_decision WHERE repo_id = %s",
        (repo,),
    ).fetchall()
    return {int(row[0]): tuple(row[1:]) for row in found}


def test_a_decision_of_the_pass_does_not_wait_for_the_disk(
    owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """KONZEPT E-105: an event of a whole repository decides all its pull requests one after the other within a second.
    Red before: each of their commits waited for a flush of its own."""
    repo, name = _seed(owner), "the decisions"
    decide._LOOKED[0] = (decide._monotonic(), NOW)  # the decision alone, without a look at the aged views before it
    with watched_pool(migrated_db) as (pool, commits), timing.attributed(name):
        decide._Pass(_context(pool, FixedClock(NOW), *ALL_ON, RECORDS_DECIDE)).decide((repo, OPEN_WITH_FACTS))
    assert commits.none_waited(name) == 1
    assert _rows(owner, repo)[OPEN_WITH_FACTS][5] == NOW, "it is stored"


def _versions(owner: psycopg.Connection[Any], number: int) -> int:
    row = owner.execute(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'core_pull_decision'"
        " AND (row_key ->> 'number')::integer = %s",
        (number,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _changed_at(owner: psycopg.Connection[Any], repo: UUID) -> Any:
    row = owner.execute(
        "SELECT changed_at FROM hub.core_pull WHERE repo_id = %s AND number = %s", (repo, OPEN_WITH_FACTS)
    ).fetchone()
    assert row is not None
    return row[0]


SEEDED_REPO_REVISION = 1
"""The repository's revision after `_seed` inserted its row (the trigger `core_repo_decision_revision`, #2383)."""


def _write(
    connection: psycopg.Connection[Any],
    repo: UUID,
    computed: tuple[Any, ...],
    revision: int = 0,
    *,
    repo_revision: int = SEEDED_REPO_REVISION,
    at: Any = NOW,
) -> int:
    """`decide._WRITE_GUARDED` (the switch `records_decide` on) of one computation (`computed`: head, assessed head,
    verdict, blockers, the facts' build time and the pull request's `changed_at` it read, the freeze revision
    `revision`, 0 for an organization without a freeze row, and the repository's revision `repo_revision`) made at
    `at`; the rows it wrote."""
    head, assessed, verdict, blockers, built, changed = computed
    params = (repo, OPEN_WITH_FACTS, ORG, head, assessed, verdict, blockers, engine.VERSION, at, built, changed)
    ready = decide.Decision(verdict, assessed, tuple(blockers)).ready()
    kept = (None, ready, None, None)  # no outcomes of the rules, none to show
    return int(connection.execute(decide._WRITE_GUARDED, (*params, revision, repo_revision, *kept)).rowcount)


def _ready_sha(owner: psycopg.Connection[Any], repo: UUID) -> Any:
    row = owner.execute(
        "SELECT ready_sha FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s", (repo, OPEN_WITH_FACTS)
    ).fetchone()
    assert row is not None
    return row[0]


def test_the_ready_head_stays_only_while_the_same_head_waits_for_github(owner: psycopg.Connection[Any]) -> None:
    """`decide.READY_KEPT`: a push to the base makes the hub wait for GitHub's state again on a head it found ready; any
    other open condition, and a later head, end that."""
    repo = _seed(owner)

    def decided(head: str, assessed: str | None, verdict: str, *blockers: str) -> Any:
        computed = (head, assessed, verdict, list(blockers), NOW - timedelta(minutes=1), _changed_at(owner, repo))
        assert _write(owner, repo, computed) == 1
        return _ready_sha(owner, repo)

    assert decided(HEAD, None, "unknown", "facts") is None
    assert decided(HEAD, HEAD, "blocked", "protected_path") == HEAD
    assert decided(HEAD, None, "unknown", "facts") == HEAD
    assert decided(HEAD, HEAD, "wait", "not_mergeable", "protected_path") == HEAD
    assert decided(HEAD, HEAD, "wait", "not_mergeable", "pr_text") is None
    assert decided(HEAD, None, "unknown", "facts") is None  # once ended, waiting alone never brings it back
    assert decided(HEAD, HEAD, "merge") == HEAD
    owner.execute(
        "UPDATE hub.core_pull SET head_sha = %s, read_at = %s WHERE repo_id = %s AND number = %s",
        ("b" * 40, NOW, repo, OPEN_WITH_FACTS),
    )
    assert decided("b" * 40, None, "unknown", "facts") is None
    assert decided("b" * 40, "b" * 40, "person") == "b" * 40
    owner.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s", (NOW, repo))
    owner.execute(decide._END, (NOW, decide.ENDED_BATCH))
    assert _ready_sha(owner, repo) is None


@pytest.mark.parametrize("records", [False, True])
def test_what_the_page_shows_stays_with_its_head_and_no_other_one_gets_it(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]], records: bool
) -> None:
    """`decide.view_of`: outcomes on facts that grew too old are stored as read again with the time of these facts,
    those of the decision before stay over a failed build, a new head without facts has none, neither the verdict nor
    the history follows them, and the end of the pull request stores the view as read again."""
    repo = _seed(owner)
    switches = Switches("dev", frozenset((*ALL_ON, *((RECORDS_DECIDE,) if records else ()))))
    built = NOW - timedelta(minutes=1)

    def shown() -> tuple[Any, ...]:
        found = owner.execute(
            "SELECT verdict, blockers, shown_rules ->> 'head', (shown_rules -> 'refreshing')::boolean,"
            " shown_facts_built_at FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s",
            (repo, OPEN_WITH_FACTS),
        ).fetchone()
        assert found is not None
        return tuple(found)

    def decided(at: Any) -> tuple[Any, ...]:
        with hub_pool.connection() as connection, connection.transaction():
            assert decide.decided(connection, repo, OPEN_WITH_FACTS, at, switches) is not None
        return shown()

    fresh = decided(NOW)
    assert fresh[0] != "unknown"
    assert fresh[2:] == (HEAD, False, built)
    late = NOW + timedelta(hours=1)
    assert decided(late) == ("unknown", ["facts"], HEAD, True, built)
    facts = "UPDATE hub.core_pull_facts SET failure = %s, built_at = %s WHERE repo_id = %s"
    owner.execute(facts, ("timeout", late, repo))
    later = late + timedelta(minutes=1)
    assert decided(later) == ("unknown", ["facts"], HEAD, True, built), "the outcomes keep the time of their facts"
    versions = _versions(owner, OPEN_WITH_FACTS)
    owner.execute("UPDATE hub.core_pull_decision SET shown_rules = NULL, shown_facts_built_at = NULL")
    assert _versions(owner, OPEN_WITH_FACTS) == versions, "what is only shown is no decision"
    owner.execute(facts, (None, late, repo))
    assert decided(later + timedelta(hours=1))[2:] == (HEAD, True, late), "facts no decision saw while they were fresh"
    # the end marks a view that says its facts are current, and leaves one that does not as it is
    query = "SELECT shown_rules FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s"
    [(before,)] = owner.execute(query, (repo, OPEN_WITH_FACTS)).fetchall()
    for view in (before, before[tree.BEFORE]):
        owner.execute(
            "UPDATE hub.core_pull_decision SET shown_rules = %s, verdict = 'unknown'"
            " WHERE repo_id = %s AND number = %s",
            (Jsonb(view), repo, OPEN_WITH_FACTS),
        )
        owner.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s", (NOW, repo))
        with hub_pool.connection() as connection, connection.transaction():
            assert decide.end(connection, NOW) >= 1
        assert shown() == ("ended", [], HEAD, True, late), "one opened again shows nothing old as current"
        assert owner.execute(query, (repo, OPEN_WITH_FACTS)).fetchall() == [(before,)]
    owner.execute(
        "UPDATE hub.core_pull SET state = 'open', closed_at = NULL WHERE repo_id = %s AND number = %s",
        (repo, OPEN_WITH_FACTS),
    )
    owner.execute(
        "UPDATE hub.core_pull SET head_sha = %s, read_at = %s WHERE repo_id = %s AND number = %s",
        ("b" * 40, later + timedelta(hours=1), repo, OPEN_WITH_FACTS),
    )
    # of the new head the hub knows its reviews alone, and those only while the records decide
    nothing = ("b" * 40, False, None) if records else (None, None, None)
    assert decided(later + timedelta(hours=2)) == ("unknown", ["facts"], *nothing)


def _recorded(owner: psycopg.Connection[Any], repo: UUID, run: int, blockers: int) -> None:
    """A review record at `HEAD` with its review row and the review columns of its pull request, as the records storage
    writes them, and the signal the registration sends after its commit."""
    ident, result = _record(owner, repo, HEAD, run, blockers), "defects" if blockers else "no_defect"
    owner.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'dev-one', %s, %s)",
        (uuid7(), ORG, repo, OPEN_WITH_FACTS, ident, run, HEAD, result, blockers, NOW, NOW),
    )
    owner.execute(
        f"UPDATE hub.core_pull SET review{run}_count = 1, review{run}_result = %s, review{run}_head_sha = %s,"
        f" review{run}_on_head = true WHERE repo_id = %s AND number = %s",
        (result, HEAD, repo, OPEN_WITH_FACTS),
    )
    signals.on_recorded(signals.RECORDED, {"repo_id": repo, "number": OPEN_WITH_FACTS})


def test_the_stored_reviews_of_a_release_follow_each_record_also_after_the_end(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-101. Red before: the view held no reviews and the request combined them. The pass a record begins
    decides its pull request although its turn in the cycle is far off, and writes what a record after the end of the
    pull request says into the view kept of it."""
    repo, clock = _seed(owner), FixedClock(NOW)
    monkeypatch.setattr(handoff, "QUEUE", DirtyQueue())
    asks = {"heads": ["staging"], "reviews": "a38", "merge": "human"}  # the shipped policy asks for none into `main`
    policy = load({**SHIPPED, "bases": {**SHIPPED["bases"], "main": asks}})
    monkeypatch.setattr(engine, "_policy", lambda: policy)
    owner.execute(
        "UPDATE hub.core_pull SET base = 'main', head = 'staging' WHERE repo_id = %s AND number = %s",
        (repo, OPEN_WITH_FACTS),
    )
    owner.execute("UPDATE hub.core_pull_facts SET base_ref = 'main' WHERE repo_id = %s", (repo,))

    def passed() -> tuple[Any, Any]:
        clock.advance(1)
        decide._after[0] = (UUID(int=2**128 - 1), 0)  # no pull request has its turn in this pass
        decide.sweep(_context(hub_pool, clock, *ALL_ON, RECORDS_DECIDE))
        [(view,)] = owner.execute(
            "SELECT shown_rules FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s", (repo, OPEN_WITH_FACTS)
        ).fetchall()
        return view["reviews"], view["reviews_at"]

    decide.sweep(_context(hub_pool, clock, *ALL_ON, RECORDS_DECIDE))
    first, read_at = passed()
    assert first["release_reviews"] == [tree.OPEN, "review_missing"]
    assert read_at == format_time(NOW), "a pass that is not asked for it leaves the view as it is"
    _recorded(owner, repo, 1, 1)
    blocked, read_at = passed()
    assert blocked["release_reviews"] == blocked["review1"] == [tree.OPEN, "review_blocked"]
    assert read_at == format_time(clock())
    owner.execute(
        "UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s AND number = %s",
        (NOW, repo, OPEN_WITH_FACTS),
    )
    assert passed()[0] == blocked, "the end keeps the last ones"
    _recorded(owner, repo, 2, 0)
    after, read_at = passed()
    assert after["review2"] == [tree.MET, "review_clean"]
    assert (after["review1"], read_at) == (blocked["review1"], format_time(clock()))


FIRST_COPY, LAST = 100, 230
"""More open pull requests than one batch, the last of them outside the first one."""
THROTTLED = (
    "UPDATE hub.core_repo SET reader = 'throttled', reader_reset_at = now(), reconcile_seconds = NULL WHERE id = %s"
)


def _many(owner: psycopg.Connection[Any], pool: ConnectionPool[psycopg.Connection[Any]]) -> UUID:
    """`_seed` with a stored decision on fresh facts, and copies of its pull request, facts and decision up to `LAST`,
    a draft."""
    repo = _seed(owner)
    assert _view(owner, pool, repo, NOW)[1]["refreshing"] is False
    keys = (FIRST_COPY, LAST, repo, OPEN_WITH_FACTS)
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by, changed_at)"
        " SELECT gen_random_uuid(), org_id, repo_id, n, title, author, draft, state, base, head, head_sha, created_at,"
        " updated_at, class, counted, merge_ready, release, read_at, written_by, changed_at FROM hub.core_pull,"
        " generate_series(%s::integer, %s::integer) AS n WHERE repo_id = %s AND number = %s",
        keys,
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, n, org_id, head_sha, base_ref, facts, checks_read, built_at, source_read_at"
        " FROM hub.core_pull_facts, generate_series(%s::integer, %s::integer) AS n WHERE repo_id = %s AND number = %s",
        keys,
    )
    owner.execute(
        "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers,"
        " rule_version, assessed_at, facts_built_at, source_changed_at, rules, shown_rules, shown_facts_built_at)"
        " SELECT repo_id, n, org_id, head_sha, assessed_sha, verdict, blockers, rule_version, assessed_at,"
        " facts_built_at, source_changed_at, rules, shown_rules, shown_facts_built_at FROM hub.core_pull_decision,"
        " generate_series(%s::integer, %s::integer) AS n WHERE repo_id = %s AND number = %s",
        keys,
    )
    owner.execute("UPDATE hub.core_pull SET draft = true WHERE repo_id = %s AND number = %s", (repo, LAST))
    owner.execute(  # the draft is what the facts were built with: no change since
        "UPDATE hub.core_pull_facts f SET source_read_at = p.changed_at FROM hub.core_pull p"
        " WHERE p.repo_id = f.repo_id AND p.number = f.number AND f.repo_id = %s",
        (repo,),
    )
    return repo


def _marks(owner: psycopg.Connection[Any]) -> dict[int, bool]:
    rows = owner.execute(
        "SELECT number, (shown_rules -> 'refreshing')::boolean FROM hub.core_pull_decision"
        " WHERE shown_facts_built_at IS NOT NULL"
    ).fetchall()
    return {int(row[0]): bool(row[1]) for row in rows}


@pytest.mark.parametrize("why", ["aged", "changed", "throttled"])
def test_the_ageing_step_alone_marks_a_view_outside_the_batch_and_lets_no_merge_pass(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]], why: str
) -> None:
    """Red before: the flag turned only when the cycle reached the pull request again. The pass here decides the first
    batch, which `LAST` is not in; its decision stays the one stored before, only its view is marked."""
    repo, clock = _many(owner, hub_pool), FixedClock(NOW)
    clock.advance(1)
    decide.sweep(_context(hub_pool, clock, *ALL_ON))
    assert not any(_marks(owner).values()), "views of facts that decide stay as they are"
    decide._after[0] = decide.FIRST
    before, versions = _rows(owner, repo)[LAST], _versions(owner, LAST)
    if why == "aged":
        old = NOW - timedelta(seconds=hubfacts.MAX_AGE_S)
        for table, column in (("core_pull_facts", "built_at"), ("core_pull_decision", "shown_facts_built_at")):
            update = sql.SQL("UPDATE hub.{} SET {} = %s WHERE repo_id = %s AND number = %s")
            owner.execute(update.format(sql.Identifier(table), sql.Identifier(column)), (old, repo, LAST))
    elif why == "changed":
        owner.execute(
            "UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s AND number = %s",
            (repo, LAST),
        )
    else:
        owner.execute(THROTTLED, (repo,))
    counted = decide.sweep(_context(hub_pool, clock, *ALL_ON))
    marks = _marks(owner)
    assert marks[LAST] is True
    assert counted[decide.AGED] == (len(marks) if why == "throttled" else 1)
    assert sum(marks.values()) == counted[decide.AGED], "a view of facts that decide stays unmarked"
    assert (_rows(owner, repo)[LAST], _versions(owner, LAST)) == (before, versions)
    stored = "SELECT shown_rules FROM hub.core_pull_decision ORDER BY repo_id, number"
    views = owner.execute(stored).fetchall()
    assert decide.age(hub_pool, clock()) == (0, []), "the step finds nothing twice"
    assert owner.execute(stored).fetchall() == views
    with hub_pool.connection() as connection, connection.transaction():
        found = decide.decided(connection, repo, LAST, clock(), Switches("dev", frozenset(ALL_ON)))
    assert found == decide.Decision("unknown", None, ("facts",))


def test_looks_beside_every_step_change_no_decision_and_mark_every_view(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5392: a look on a connection of its own beside each decision stores the same as a sweep
    without one, and marks the view that aged."""
    repo, clock = _many(owner, hub_pool), FixedClock(NOW)
    clock.advance(1)
    old, beside, original = NOW - timedelta(seconds=hubfacts.MAX_AGE_S), list[str](), decide._beside
    for table, column in (("core_pull_facts", "built_at"), ("core_pull_decision", "shown_facts_built_at")):
        update = sql.SQL("UPDATE hub.{} SET {} = %s WHERE repo_id = %s AND number = %s")
        owner.execute(update.format(sql.Identifier(table), sql.Identifier(column)), (old, repo, LAST))
    alone = decide.sweep(_context(hub_pool, clock, *ALL_ON))
    before = {number: row[:4] for number, row in _rows(owner, repo).items()}
    decide._after[0] = decide.FIRST
    owner.execute("UPDATE hub.core_pull_decision SET shown_rules = jsonb_set(shown_rules, '{refreshing}', 'false')")

    def counted(look: Any, work: Any) -> Any:
        beside.append("step")
        return original(look, work)

    monkeypatch.setattr(decide, "_beside", counted)
    always, ordered = float("-inf"), decide._next
    due = {"first": always, "looked_at": always}
    monkeypatch.setattr(decide, "_next", lambda seen: ordered(dataclasses.replace(seen, **due)))
    found = decide.sweep(_context(hub_pool, clock, *ALL_ON))
    alone.pop(decide.ENDED)  # the first sweep ended it for good
    assert found == alone
    assert len(beside) >= decide.BATCH
    assert {number: row[:4] for number, row in _rows(owner, repo).items()} == before
    assert [number for number, marked in _marks(owner).items() if marked] == [LAST]


def test_views_that_age_together_are_all_marked_and_a_newer_decision_keeps_its_own(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """More views than `decide.AGED_BATCH`; the view of a decision written after the step read it is left alone."""
    repo = _many(owner, hub_pool)
    late = NOW + timedelta(seconds=hubfacts.MAX_AGE_S)
    built = NOW - timedelta(minutes=1)
    assert decide._expires_in(hub_pool, NOW) == [hubfacts.MAX_AGE_S - 60], "one time for all views of one build time"
    with hub_pool.connection() as connection, connection.transaction():
        keys = {"oldest": NOW, "repo": repo, "number": LAST - 1, "most": 5}
        [(_repo, number, read_at, view, newer, org)] = connection.execute(decide._AGED, keys).fetchall()
        assert (number, newer, org) == (LAST, False, ORG)
        params = ([repo], [number], [read_at - timedelta(seconds=1)], [Jsonb(tree.refreshed(view))])
        assert connection.execute(decide._MARK_AGED, params).rowcount == 0
    owner.execute(  # the hub built newer facts of one of them, which a pass then decides at once
        "UPDATE hub.core_pull_facts SET built_at = %s WHERE repo_id = %s AND number = %s", (late, repo, LAST)
    )
    assert decide.age(hub_pool, late) == (LAST - FIRST_COPY + 2, [(repo, LAST)])
    assert set(_marks(owner).values()) == {True}
    assert decide._expires_in(hub_pool, late) == []
    counted = decide.sweep(_context(hub_pool, FixedClock(built), *ALL_ON), batch=False)
    assert counted == {}


REPO_SET, PULL_SET, FACTS_SET = (
    "UPDATE hub.core_repo SET {} WHERE id = %s",
    "UPDATE hub.core_pull SET {} WHERE repo_id = %s AND number = 7",
    "UPDATE hub.core_pull_facts SET {} WHERE repo_id = %s",
)


def test_a_repository_that_can_be_read_again_restores_only_the_views_of_facts_that_decide(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """`decide._readable`: the view of the very same facts is stored as before its mark, in one step for all; one of
    facts of another base, of a newer build or of facts no decision takes (`hubfacts.decidable`) stays marked until its
    decision, which every one of them gets. Red before (Review 2 of #4848): facts without GitHub's merge state were
    shown as met again, although the decision does not take them."""
    repo, now = _many(owner, hub_pool), NOW + timedelta(seconds=1)
    owner.execute("UPDATE hub.core_pull_decision SET repo_revision = %s", (_repo_revision(owner, repo),))
    stored = "SELECT number, shown_rules FROM hub.core_pull_decision WHERE shown_facts_built_at IS NOT NULL"
    before = dict(owner.execute(stored).fetchall())
    owner.execute(THROTTLED, (repo,))
    assert decide.age(hub_pool, now) == (len(before), [])
    assert decide._readable(hub_pool, now, records=False) == [], "it cannot be read yet"
    owner.execute(
        "UPDATE hub.core_repo SET reader = 'ok', reader_reset_at = NULL, reconcile_seconds = 60 WHERE id = %s", (repo,)
    )
    changed: dict[int, LiteralString] = {
        LAST: "base_ref = 'main'",
        LAST - 1: "built_at = built_at + interval '1 second'",
        LAST - 2: "facts = facts - 'heavy_rows_v2'",
        LAST - 3: "facts = facts || jsonb_build_object('mergeable_unread', true)",
    }
    update = sql.SQL("UPDATE hub.core_pull_facts SET {} WHERE repo_id = %s AND number = %s")
    for number, change in changed.items():
        owner.execute(update.format(sql.SQL(change)), (repo, number))
    assert decide._readable(hub_pool, now, records=False) == [(repo, number) for number in sorted(before)]
    marks = _marks(owner)
    assert {number for number, marked in marks.items() if marked} == set(changed)
    after = dict(owner.execute(stored).fetchall())
    assert {number: after[number] for number in after if number not in changed} == {
        number: before[number] for number in before if number not in changed
    }
    assert decide._readable(hub_pool, now, records=False) == [(repo, number) for number in sorted(changed)]


@pytest.mark.parametrize(
    ("statement", "seconds"),
    [
        (None, 0),
        (None, 540),
        (None, 541),
        (PULL_SET.format("changed_at = changed_at + interval '1 day'"), 0),
        (PULL_SET.format("head_sha = repeat('b', 40)"), 0),
        (FACTS_SET.format("failure = 'timeout'"), 0),
        (FACTS_SET.format("source_read_at = source_read_at - interval '1 day'"), 0),
        (THROTTLED, 0),
        (REPO_SET.format("reader = 'not_configured', reconcile_seconds = NULL"), 0),
        (REPO_SET.format("read_error = 'forbidden'"), 0),
        (REPO_SET.format("read_failure = 'timeout', read_failure_at = now()"), 0),
        (REPO_SET.format("read_failure = 'rate_limited', read_failure_at = now()"), 0),
    ],
)
def test_the_ageing_step_finds_exactly_the_facts_a_decision_refuses(
    owner: psycopg.Connection[Any],
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    statement: LiteralString | None,
    seconds: int,
) -> None:
    """`decide._STALE` is `hubfacts.current` in SQL: whatever one of them refuses, the other does."""
    repo = _seed(owner)
    _view(owner, hub_pool, repo, NOW)
    if statement is not None:
        owner.execute(statement, (repo,))
    now = NOW + timedelta(seconds=seconds)
    row = owner.execute(
        "SELECT p.head_sha, f.head_sha, f.facts, f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader,"
        " r.read_error, r.read_failure FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
        " JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number WHERE p.repo_id = %s",
        (repo,),
    ).fetchone()
    assert row is not None
    stale = not hubfacts.current(row, now)
    assert decide.age(hub_pool, now)[0] == int(stale)
    assert _marks(owner) == {OPEN_WITH_FACTS: stale}


def _check(owner: psycopg.Connection[Any], repo: UUID, ident: int, conclusion: str, *, head: str, at: Any) -> None:
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) VALUES (%s, %s, %s, %s, 'check_run', 'CI', %s, 'completed', %s, %s, %s)",
        (uuid7(), ORG, repo, head, f"check {ident}", conclusion, ident, at),
    )


def _view(
    owner: psycopg.Connection[Any], pool: ConnectionPool[psycopg.Connection[Any]], repo: UUID, at: Any
) -> tuple[decide.Decision, Any, Any]:
    """Decide at `at`: the decision, the view it stored and the time of the facts behind it."""
    with pool.connection() as connection, connection.transaction():
        found = decide.decided(connection, repo, OPEN_WITH_FACTS, at, Switches("dev", frozenset(ALL_ON)))
    assert found is not None
    [(view, built)] = owner.execute(
        "SELECT shown_rules, shown_facts_built_at FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s",
        (repo, OPEN_WITH_FACTS),
    ).fetchall()
    return found, view, built


def test_a_new_decision_on_fresh_facts_of_the_old_base_shows_nothing_of_it_and_stays_as_it_was(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """Review 2 of #4664: a pull request retargeted at an unchanged commit while its facts are fresh. Red before: the
    view of the new decision named the new base and showed the outcomes of the facts of the old one with their time.
    The decision itself is the one of the same rows without this check; facts of the new base show again."""
    repo = _seed(owner)
    _found, before, built = _view(owner, hub_pool, repo, NOW)
    assert (before["base"], before["refreshing"], built) == ("develop", False, NOW - timedelta(minutes=1))
    owner.execute(
        "UPDATE hub.core_pull SET base = 'staging' WHERE repo_id = %s AND number = %s", (repo, OPEN_WITH_FACTS)
    )
    row = owner.execute(decide.row_statement(classes=False, records=False), (repo, OPEN_WITH_FACTS)).fetchone()
    assert row is not None
    alone = decide.decision_of(row, str(row[16]), "staging", NOW)
    assert (alone.aged, alone.shown is None) == (False, False), "the decision is made on these facts, as before"
    found, view, at = _view(owner, hub_pool, repo, NOW)
    assert (found.verdict, found.assessed_sha, found.blockers, found.rules) == (
        alone.verdict, alone.assessed_sha, alone.blockers, alone.rules,
    )  # fmt: skip
    assert at is None
    assert view == tree.view(alone.branches or tree.of_branches((), HEAD), "staging")
    owner.execute("UPDATE hub.core_pull_facts SET base_ref = 'staging' WHERE repo_id = %s", (repo,))
    _found, view, at = _view(owner, hub_pool, repo, NOW)
    assert (view["base"], view["refreshing"], at) == ("staging", False, built)


def test_the_view_names_exactly_the_checks_its_facts_read(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """`decide._EXCUSED`, KONZEPT E-101: the checks of the head and of GitHub's merge commit the facts read, whatever
    was read again since without a change, and none that turned red after them, so no request compares these times."""
    repo, merged = _seed(owner), "c" * 40
    before, late = NOW - timedelta(minutes=10), NOW + timedelta(hours=1)
    owner.execute("UPDATE hub.core_pull_facts SET merge_sha = %s WHERE repo_id = %s", (merged, repo))
    for ident, conclusion, head in ((1, "failure", HEAD), (2, "success", HEAD), (3, "skipped", merged)):
        _check(owner, repo, ident, conclusion, head=head, at=before)
    _check(owner, repo, 4, "failure", head=merged, at=NOW)  # of a later build of the facts
    _check(owner, repo, 5, "failure", head="d" * 40, at=before)
    owner.execute("UPDATE hub.core_check SET read_at = %s WHERE repo_id = %s AND github_id = 1", (NOW, repo))

    def excused(at: Any) -> dict[int, str]:
        return {one[1]: one[4] for one in _view(owner, hub_pool, repo, at)[1]["excused"]}

    assert excused(NOW) == {1: "not_applicable", 3: "not_applicable"}
    assert excused(late) == {1: "unasked", 3: "not_applicable"}, "facts too old keep what the view before names"
    owner.execute("UPDATE hub.core_pull_decision SET shown_rules = NULL, shown_facts_built_at = NULL")
    assert excused(late) == {3: "not_applicable"}, "without it only what the row's own time proves"
    # a check that turns red between the decision's read and this one moved the pull request: it excuses nothing
    keys = {"repo": repo, "number": OPEN_WITH_FACTS, "head": HEAD, "built": NOW - timedelta(minutes=1), "fresh": True}
    changed = _changed_at(owner, repo)
    _check(owner, repo, 6, "failure", head=HEAD, at=NOW)
    rows = owner.execute(decide._EXCUSED, {**keys, "changed": changed}).fetchall()
    assert [row[5] for row in rows] == [3]


@pytest.mark.parametrize("statement", ["_EXCUSED", "_KEPT_VIEW"])
def test_a_statement_that_fails_for_the_view_neither_loses_nor_changes_the_decision(
    owner: psycopg.Connection[Any],
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    monkeypatch: pytest.MonkeyPatch,
    statement: str,
) -> None:
    """Red before: the error of PostgreSQL ended the transaction of the decision with the view (`decide.page_view`). The
    savepoint takes it: the decision is stored, and the page keeps the view of before while the kept one can be read;
    else the view says nothing, without a time."""
    repo = _seed(owner)
    nothing = (tree.view(tree.of_branches((), HEAD), "develop"), None)
    late = NOW + timedelta(hours=1)
    _whole, fresh, built = _view(owner, hub_pool, repo, NOW)
    whole, before, _built = _view(owner, hub_pool, repo, late)
    owner.execute("UPDATE hub.core_pull_decision SET shown_rules = %s WHERE repo_id = %s", (Jsonb(fresh), repo))
    monkeypatch.setattr(decide, statement, "SELECT 1 / 0")
    found, view, at = _view(owner, hub_pool, repo, late)
    assert (found, found.rules, found.stored) == (whole, whole.rules, True)
    assert _rows(owner, repo)[OPEN_WITH_FACTS][:4] == (HEAD, None, "unknown", ["facts"])
    assert (view, at) == ((before, built) if statement == "_EXCUSED" else nothing)


@pytest.mark.parametrize("fails", ["the view", "the kept one as well"])
def test_a_view_that_cannot_be_built_after_a_retarget_brings_nothing_of_the_old_base_back(
    owner: psycopg.Connection[Any],
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    monkeypatch: pytest.MonkeyPatch,
    fails: str,
) -> None:
    """Review 2 of #4848: the decision after the retarget still judges the fresh facts of the old base. Red before: no
    view was stored beside it, so the page took its rules, those of the old base, as the ones of the new."""
    repo = _seed(owner)
    nothing = tree.view(tree.of_branches((), HEAD), "staging")
    _view(owner, hub_pool, repo, NOW)
    owner.execute(
        "UPDATE hub.core_pull SET base = 'staging' WHERE repo_id = %s AND number = %s", (repo, OPEN_WITH_FACTS)
    )

    def broken(*_args: Any, **_named: Any) -> Any:
        raise ValueError("the view cannot be built")

    monkeypatch.setattr(tree, "view", broken)
    if fails != "the view":
        monkeypatch.setattr(decide, "_KEPT_VIEW", "SELECT 1 / 0")
    found, view, at = _view(owner, hub_pool, repo, NOW)
    assert found.rules is not None, "the decision is made on the facts of the old base, as before"
    assert found.rules["rules"]
    assert (view, at) == (nothing, None)


def test_the_number_of_blockers_is_kept_with_every_write_of_a_decision(owner: psycopg.Connection[Any]) -> None:
    """KONZEPT E-101, migration 20261229125830_decision_blockers_total: the row holds the number, also after a write of
    the previous hub code, which names no number, and a writer never sets it. The fill of the rows of before the
    migration: `test_replay.py`."""
    repo = _seed(owner)

    def kept(number: int) -> Any:
        query = "SELECT blockers_total FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s"
        return owner.execute(query, (repo, number)).fetchall()

    def decided(*blockers: str) -> Any:
        computed = (HEAD, HEAD, "blocked", list(blockers), NOW - timedelta(minutes=1), _changed_at(owner, repo))
        assert _write(owner, repo, computed) == 1
        return kept(OPEN_WITH_FACTS)

    assert kept(CLOSED) == [(1,)]
    assert decided("checks", "review2") == [(2,)]
    assert decided("checks", "review2", "draft") == [(3,)]
    before = _versions(owner, OPEN_WITH_FACTS)
    for sent in (None, 9):
        owner.execute("UPDATE hub.core_pull_decision SET blockers_total = %s", (sent,))
        assert (kept(OPEN_WITH_FACTS), _versions(owner, OPEN_WITH_FACTS)) == ([(3,)], before)
    owner.execute(decide._END, (NOW, decide.ENDED_BATCH))
    assert kept(CLOSED) == [(0,)]


def _waiting(watch: psycopg.Connection[Any], backend: list[int]) -> None:
    """Wait until the backend in `backend` waits on a lock (`pg_stat_activity.wait_event_type` `Lock`; `watch` is of
    the same role, so it sees the wait); fails when it never waits within ten seconds. Each look is a transaction of its
    own: the activity a transaction reads is a snapshot taken at its first read."""
    deadline = time.monotonic() + 10.0
    while True:
        if backend:
            with watch.transaction():
                found = watch.execute("SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", (backend[0],))
                row = found.fetchone()
            if row is not None and row[0] == "Lock":
                return
        assert time.monotonic() < deadline, "the older write never waited on the lock of the newer one"
        time.sleep(0.005)


def test_an_older_write_that_waited_on_the_lock_of_a_newer_one_writes_nothing(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """ADR-2363 under READ COMMITTED with two writers: the older computation's statement starts before the push, so
    its snapshot still finds its inputs current (the join of the inputs matches), and it waits on the decision row
    that the newer computation holds. The push commits, the newer decision is written and commits; the older statement
    then reads the conflicting row at its newest version, whose times are newer than its own, and writes nothing."""
    repo = _seed(owner)
    built = NOW - timedelta(minutes=1)
    older: tuple[Any, ...] = (HEAD, HEAD, "merge", [], built, _changed_at(owner, repo))
    assert _write(owner, repo, older) == 1  # the decision of the inputs before the push is stored
    backend: list[int] = []
    wrote: list[int] = []

    def write_older() -> None:
        with hub_pool.connection() as connection:
            backend.append(int(connection.info.backend_pid))
            wrote.append(_write(connection, repo, older))

    with hub_pool.connection() as newer, hub_pool.connection() as watch:
        with newer.transaction():
            newer.execute(  # the newer computation holds the decision row from here to its commit
                "SELECT 1 FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s FOR UPDATE",
                (repo, OPEN_WITH_FACTS),
            )
            thread = threading.Thread(target=write_older)
            thread.start()
            _waiting(watch, backend)  # its snapshot is taken: it saw the inputs before the push
            owner.execute(  # the push commits while the older statement waits
                "UPDATE hub.core_pull SET head_sha = %s, read_at = %s WHERE repo_id = %s AND number = %s",
                ("b" * 40, NOW, repo, OPEN_WITH_FACTS),
            )
            assert _write(newer, repo, ("b" * 40, None, "unknown", ["facts"], built, _changed_at(owner, repo))) == 1
        thread.join(timeout=10.0)
    assert not thread.is_alive()
    assert wrote == [0]
    assert _rows(owner, repo)[OPEN_WITH_FACTS][:4] == ("b" * 40, None, "unknown", ["facts"])


def _set_freeze(connection: psycopg.Connection[Any], frozen: bool) -> None:
    """A change of the organization's freeze as the freeze route writes it: the trigger `merge_freeze_revision` moves
    its revision, the route's own statements name none."""
    connection.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen",
        (ORG, frozen, ORG, NOW),
    )


def _freeze_revision(owner: psycopg.Connection[Any]) -> int:
    """The organization's freeze revision, 0 without a freeze row (as `decide.row_statement` reads it)."""
    row = owner.execute("SELECT revision FROM hub.merge_freeze WHERE org_id = %s", (ORG,)).fetchone()
    return 0 if row is None else int(row[0])


def _stored_revision(owner: psycopg.Connection[Any], repo: UUID) -> Any:
    row = owner.execute(
        "SELECT freeze_revision FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s", (repo, OPEN_WITH_FACTS)
    ).fetchone()
    assert row is not None
    return row[0]


FREEZE_CHANGES = [(True, True), (False, True), (True, False)]
"""(`freezing`, `existing`): a freeze and a thaw of an organization with a freeze row, and the first freeze of one
without a row (no row is no freeze, so it has no thaw)."""


def _before(owner: psycopg.Connection[Any], freezing: bool, existing: bool) -> int:
    """The state before the change - thawed for a freeze, frozen for a thaw, no row when not `existing` - and its
    revision."""
    if existing:
        _set_freeze(owner, not freezing)
    return _freeze_revision(owner)


class _Wrapped:
    """A connection of the pool whose statements a test sees first; its savepoints are the connection's own."""

    connection: Any

    def transaction(self) -> Any:
        return self.connection.transaction()


class _Freezing(_Wrapped):
    """A connection on which the freeze changes (`freezing`) and commits right before the decision's write, after the
    decision read the freeze and its revision."""

    def __init__(self, connection: Any, owner: psycopg.Connection[Any], freezing: bool) -> None:
        self.connection = connection
        self.owner = owner
        self.freezing = freezing

    def execute(self, sql: str, params: Any = None) -> Any:
        if sql == decide._WRITE_GUARDED:
            _set_freeze(self.owner, self.freezing)
        return self.connection.execute(sql, params)


@pytest.mark.parametrize(("freezing", "existing"), FREEZE_CHANGES)
def test_a_decision_of_the_freeze_before_a_change_is_not_stored_after_it(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]], freezing: bool, existing: bool
) -> None:
    """ADR-2363 point 5, the join of the inputs (Review 2 at 33fd5ff5): the same head and unchanged facts, so only the
    freeze differs between two computations. The older one reads the freeze and its revision `r`; the change (a freeze,
    or a thaw) commits before its write, whose snapshot sees revision `r + 1`, so it stores nothing (`superseded`). A
    newer computation reads `r + 1` and the new state, and its decision is the one stored. Nobody waited."""
    repo = _seed(owner)
    revision = _before(owner, freezing, existing)
    switches = Switches("dev", frozenset((*ALL_ON, RECORDS_DECIDE)))
    with hub_pool.connection() as connection, connection.transaction():
        older = decide.decided(_Freezing(connection, owner, freezing), repo, OPEN_WITH_FACTS, NOW, switches)
    assert older is not None
    assert older.stored is False
    assert (older.blockers[:1] == (decide.FROZEN,)) is not freezing  # computed on the state before the change
    assert _rows(owner, repo).get(OPEN_WITH_FACTS) is None  # not even the first decision is inserted
    assert _freeze_revision(owner) == revision + 1
    later = NOW + timedelta(seconds=30)
    with hub_pool.connection() as connection, connection.transaction():
        newer = decide.decided(connection, repo, OPEN_WITH_FACTS, later, switches)
    assert newer is not None
    assert newer.stored is True
    assert (newer.blockers[:1] == (decide.FROZEN,)) is freezing
    kept = _rows(owner, repo)[OPEN_WITH_FACTS]
    assert (kept[3][:1] == [decide.FROZEN]) is freezing  # the newer state's decision is the stored one
    assert kept[5] == later
    assert _stored_revision(owner, repo) == revision + 1


@pytest.mark.parametrize(("freezing", "existing"), FREEZE_CHANGES)
def test_an_older_freeze_state_that_waited_on_the_newer_decision_writes_nothing(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]], freezing: bool, existing: bool
) -> None:
    """ADR-2363 point 5, the guard on the stored decision (Review 2 at 33fd5ff5): the older computation read revision
    `r` and its statement starts before the change of the freeze, so its snapshot still finds `r` current, and it waits
    on the decision row that a newer computation holds. The change commits without waiting for anybody, the newer
    computation stores its decision of revision `r + 1` and commits; the older statement then reads the conflicting row
    at its newest version, whose freeze revision is newer than its own, and writes nothing."""
    repo = _seed(owner)
    revision = _before(owner, freezing, existing)
    built = NOW - timedelta(minutes=1)
    frozen_first: tuple[str, list[str]] = ("blocked", [decide.FROZEN])
    free: tuple[str, list[str]] = ("merge", [])
    verdict, blockers = free if freezing else frozen_first
    older: tuple[Any, ...] = (HEAD, HEAD, verdict, blockers, built, _changed_at(owner, repo))
    assert _write(owner, repo, older, revision) == 1  # the decision of the state before the change is stored
    backend: list[int] = []
    wrote: list[int] = []

    def write_older() -> None:
        with hub_pool.connection() as connection:
            backend.append(int(connection.info.backend_pid))
            wrote.append(_write(connection, repo, older, revision))

    with hub_pool.connection() as newer, hub_pool.connection() as watch:
        with newer.transaction():
            newer.execute(  # the newer computation holds the decision row from here to its commit
                "SELECT 1 FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s FOR UPDATE",
                (repo, OPEN_WITH_FACTS),
            )
            thread = threading.Thread(target=write_older)
            thread.start()
            _waiting(watch, backend)  # its snapshot is taken: it saw revision `r`
            _set_freeze(owner, freezing)  # the change commits at once: it waits for no decision
            assert _freeze_revision(owner) == revision + 1
            verdict, blockers = frozen_first if freezing else free
            current = (HEAD, HEAD, verdict, blockers, built, _changed_at(owner, repo))
            assert _write(newer, repo, current, revision + 1) == 1
        thread.join(timeout=10.0)
    assert not thread.is_alive()
    assert wrote == [0]
    assert _rows(owner, repo)[OPEN_WITH_FACTS][:4] == (HEAD, HEAD, verdict, blockers)
    assert _stored_revision(owner, repo) == revision + 1


LATER = sql.SQL("{column} + interval '1 second'")
"""A stored time one second newer."""


@pytest.mark.parametrize(
    ("column", "moved"),
    [
        ("source_changed_at", LATER),
        ("facts_built_at", LATER),
        ("freeze_revision", sql.SQL("COALESCE({column}, 0) + 1")),
        ("repo_revision", sql.SQL("COALESCE({column}, 0) + 1")),
    ],
)
def test_a_write_never_replaces_a_stored_decision_of_newer_inputs(
    owner: psycopg.Connection[Any], column: str, moved: sql.SQL
) -> None:
    """ADR-2363: the guard on the stored decision's own inputs alone, while the join of the inputs matches. A stored
    decision whose time or freeze revision `column` is newer than the one the write read is kept (`rowcount` 0); a
    stored NULL is no bound, and the same inputs again still write."""
    repo = _seed(owner)
    current: tuple[Any, ...] = (HEAD, HEAD, "merge", [], NOW - timedelta(minutes=1), _changed_at(owner, repo))
    assert _write(owner, repo, current) == 1
    name = sql.Identifier(column)
    newer = sql.SQL("UPDATE hub.core_pull_decision SET {column} = ").format(column=name) + moved.format(column=name)
    owner.execute(newer + sql.SQL(" WHERE repo_id = %s AND number = %s"), (repo, OPEN_WITH_FACTS))
    assert _write(owner, repo, current) == 0
    unbound = sql.SQL("UPDATE hub.core_pull_decision SET {column} = NULL").format(column=sql.Identifier(column))
    owner.execute(unbound + sql.SQL(" WHERE repo_id = %s AND number = %s"), (repo, OPEN_WITH_FACTS))
    assert _write(owner, repo, current) == 1
    assert _write(owner, repo, current) == 1


def test_of_the_same_inputs_an_earlier_computation_never_replaces_a_later_one(owner: psycopg.Connection[Any]) -> None:
    """#2383: the assessment reads its own time too (the age of the facts), so of two computations of exactly the same
    inputs the later one's decision stays: a write computed earlier than the stored one writes nothing, one computed at
    the same time or later still writes (`decide._STORED_ORDER`)."""
    repo = _seed(owner)
    current: tuple[Any, ...] = (HEAD, HEAD, "merge", [], NOW - timedelta(minutes=1), _changed_at(owner, repo))
    assert _write(owner, repo, current) == 1
    earlier = (HEAD, None, "unknown", ["facts"], *current[4:])
    assert _write(owner, repo, earlier, at=NOW - timedelta(seconds=1)) == 0
    assert _rows(owner, repo)[OPEN_WITH_FACTS][:4] == (HEAD, HEAD, "merge", [])
    assert _write(owner, repo, current) == 1
    assert _write(owner, repo, earlier, at=NOW + timedelta(seconds=1)) == 1
    assert _rows(owner, repo)[OPEN_WITH_FACTS][:4] == (HEAD, None, "unknown", ["facts"])


def _read_error(connection: psycopg.Connection[Any], repo: UUID) -> None:
    """A read error of the repository as the reader commits it alone (`agent_hub.pulls.store.set_read_error`): it moves
    neither the pull request's `changed_at` nor the facts' build time, only the repository's revision (#2383)."""
    connection.execute("UPDATE hub.core_repo SET read_error = %s, read_at = %s WHERE id = %s", ("forbidden", NOW, repo))


def _repo_revision(owner: psycopg.Connection[Any], repo: UUID) -> int:
    row = owner.execute("SELECT decision_revision FROM hub.core_repo WHERE id = %s", (repo,)).fetchone()
    assert row is not None
    return int(row[0])


class _ReadFailing(_Wrapped):
    """A connection on which the reader commits a read error of the repository right before the decision's write,
    after the decision read the repository's row and its revision."""

    def __init__(self, connection: Any, owner: psycopg.Connection[Any], repo: UUID) -> None:
        self.connection = connection
        self.owner = owner
        self.repo = repo

    def execute(self, sql: str, params: Any = None) -> Any:
        if sql == decide._WRITE_GUARDED:
            _read_error(self.owner, self.repo)
        return self.connection.execute(sql, params)


def test_the_repository_revision_moves_only_with_a_column_the_decision_reads(owner: psycopg.Connection[Any]) -> None:
    """#2383, the trigger `core_repo_decision_revision`: 1 after the insert; a read error, a change of the reader's
    state and of the scope each move it by one; a write of the reader's times alone, a reconciliation mark or the same
    values again move nothing; a restore (`agent_hub.restoring`) writes the value it is given."""
    repo = _seed(owner)
    assert _repo_revision(owner, repo) == SEEDED_REPO_REVISION
    owner.execute("UPDATE hub.core_repo SET read_at = %s, reconciled_at = %s WHERE id = %s", (NOW, NOW, repo))
    owner.execute("UPDATE hub.core_repo SET reader = 'ok' WHERE id = %s", (repo,))
    assert _repo_revision(owner, repo) == SEEDED_REPO_REVISION
    _read_error(owner, repo)
    assert _repo_revision(owner, repo) == SEEDED_REPO_REVISION + 1
    owner.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reader_reset_at = %s, reconcile_seconds = NULL WHERE id = %s",
        (NOW, repo),
    )
    owner.execute("UPDATE hub.core_repo SET read_failure = 'timeout', read_failure_at = %s WHERE id = %s", (NOW, repo))
    owner.execute("UPDATE hub.core_repo SET coordinated = NOT coordinated WHERE id = %s", (repo,))
    assert _repo_revision(owner, repo) == SEEDED_REPO_REVISION + 4
    owner.execute("UPDATE hub.core_repo SET decision_revision = 0 WHERE id = %s", (repo,))
    assert _repo_revision(owner, repo) == SEEDED_REPO_REVISION + 4  # never back
    with owner.transaction():
        owner.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        owner.execute(
            "UPDATE hub.core_repo SET decision_revision = 2, reader = 'ok', reader_reset_at = NULL,"
            " reconcile_seconds = 60 WHERE id = %s",
            (repo,),
        )
    assert _repo_revision(owner, repo) == 2  # a restore writes the exported value


def test_a_decision_of_the_reader_state_before_a_read_error_is_not_stored_after_it(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """#2383, the join of the inputs (Review 2 of #2363): the older computation reads the repository readable, so it
    decides on the kept facts; the reader commits a read error before its write, which moves no time the write
    compares, only the repository's revision, so the older write stores nothing (`superseded`). The newer computation
    reads the read error, its facts are not decided on, and its `unknown` decision is the one stored."""
    repo = _seed(owner)
    switches = Switches("dev", frozenset((*ALL_ON, RECORDS_DECIDE)))
    with hub_pool.connection() as connection, connection.transaction():
        older = decide.decided(_ReadFailing(connection, owner, repo), repo, OPEN_WITH_FACTS, NOW, switches)
    assert older is not None
    assert older.stored is False
    assert older.unread() is False  # computed on the readable repository's facts
    assert _rows(owner, repo).get(OPEN_WITH_FACTS) is None  # not even the first decision is inserted
    assert _repo_revision(owner, repo) == SEEDED_REPO_REVISION + 1
    with hub_pool.connection() as connection, connection.transaction():
        newer = decide.decided(connection, repo, OPEN_WITH_FACTS, NOW, switches)
    assert newer is not None
    assert newer.stored is True
    assert (newer.verdict, newer.unread()) == ("unknown", True)
    assert _rows(owner, repo)[OPEN_WITH_FACTS][2] == "unknown"


def test_an_older_reader_state_that_waited_on_the_newer_decision_writes_nothing(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """#2383, the guard on the stored decision: the older computation read the readable repository (revision `r`) and
    its statement starts before the read error commits, so its snapshot still finds `r` current, and it waits on the
    decision row that a newer computation holds. The read error commits without waiting for anybody (`r + 1`), the
    newer computation stores its `unknown` of revision `r + 1` and commits; the older statement then reads the
    conflicting row at its newest version, whose repository revision is newer than its own, and writes nothing."""
    repo = _seed(owner)
    built = NOW - timedelta(minutes=1)
    older: tuple[Any, ...] = (HEAD, HEAD, "merge", [], built, _changed_at(owner, repo))
    assert _write(owner, repo, older) == 1  # the decision of the readable repository is stored
    backend: list[int] = []
    wrote: list[int] = []

    def write_older() -> None:
        with hub_pool.connection() as connection:
            backend.append(int(connection.info.backend_pid))
            wrote.append(_write(connection, repo, older))

    with hub_pool.connection() as newer, hub_pool.connection() as watch:
        with newer.transaction():
            newer.execute(  # the newer computation holds the decision row from here to its commit
                "SELECT 1 FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s FOR UPDATE",
                (repo, OPEN_WITH_FACTS),
            )
            thread = threading.Thread(target=write_older)
            thread.start()
            _waiting(watch, backend)  # its snapshot is taken: it saw revision `r`
            _read_error(owner, repo)  # the read error commits at once: it waits for no decision
            current = (HEAD, None, "unknown", ["facts"], built, _changed_at(owner, repo))
            assert current[5] == older[5]  # no time the write compares moved
            assert _write(newer, repo, current, repo_revision=SEEDED_REPO_REVISION + 1) == 1
        thread.join(timeout=10.0)
    assert not thread.is_alive()
    assert wrote == [0]
    assert _rows(owner, repo)[OPEN_WITH_FACTS][:4] == (HEAD, None, "unknown", ["facts"])


def _record(owner: psycopg.Connection[Any], repo: UUID, head: str, run: int, blockers: int) -> UUID:
    """A review record of `run` at `head` with `blockers` merge blockers, as the records storage keeps it; its ID."""
    ident = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, %s, 1,"
        " ARRAY['model-x'], %s, 0, 0)",
        (ident, ORG, uuid7(), repo, OPEN_WITH_FACTS, head, uuid7(), uuid7(), NOW, run, blockers),
    )
    return ident


def _classes_decided(pool: ConnectionPool[psycopg.Connection[Any]], repo: UUID) -> decide.Decision:
    """The decision through `decide.decided` with the switch `finding_classes` on (`records_decide` off: the comments
    the facts were built from decide Review 1 and Review 2)."""
    switches = Switches("dev", frozenset((*ALL_ON, FINDING_CLASSES)))
    with pool.connection() as connection, connection.transaction():
        found = decide.decided(connection, repo, OPEN_WITH_FACTS, NOW, switches)
    assert found is not None
    return found


@pytest.mark.parametrize("old_blockers", [0, 2])
def test_with_classes_the_merge_blockers_are_counted_at_the_assessed_head(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]], old_blockers: int
) -> None:
    """ADR-2294 as amended by #2383: the rule `merge_blockers` counts the review records of exactly the head the
    statement reads (`engine.HEAD_BLOCKERS`, the executor's expression too), never the kept `p.open_blockers`, which
    keeps the count of the older head after a push. Before the push the head's records decide; after it a head without
    a record is unknown and holds the merge, whether the older head had no merge blocker (the old 0 would pass) or had
    some (the old count would block for ever); the new head's own records then decide."""
    repo = _seed(owner)
    _record(owner, repo, HEAD, 1, 0)
    _record(owner, repo, HEAD, 2, old_blockers)
    owner.execute(  # the kept count, as the records storage writes it for a record of the current head
        "UPDATE hub.core_pull SET open_blockers = %s WHERE repo_id = %s AND number = %s",
        (old_blockers, repo, OPEN_WITH_FACTS),
    )
    at_head = _classes_decided(hub_pool, repo)
    assert (at_head.verdict == "merge") is (old_blockers == 0)
    assert ("merge_blockers" in at_head.blockers) is (old_blockers > 0)
    pushed = "b" * 40
    owner.execute(  # the push, read a minute before the facts of the new head were built
        "UPDATE hub.core_pull SET head_sha = %s, read_at = %s WHERE repo_id = %s AND number = %s",
        (pushed, NOW - timedelta(minutes=2), repo, OPEN_WITH_FACTS),
    )
    owner.execute(
        "UPDATE hub.core_pull_facts SET head_sha = %s, built_at = %s, source_read_at = %s"
        " WHERE repo_id = %s AND number = %s",
        (pushed, NOW - timedelta(minutes=1), NOW - timedelta(minutes=1), repo, OPEN_WITH_FACTS),
    )
    kept = owner.execute(
        "SELECT open_blockers FROM hub.core_pull WHERE repo_id = %s AND number = %s", (repo, OPEN_WITH_FACTS)
    ).fetchone()
    assert kept == (old_blockers,)  # the kept column still counts the older head
    unrecorded = _classes_decided(hub_pool, repo)
    assert (unrecorded.verdict, unrecorded.assessed_sha, unrecorded.blockers) == ("wait", pushed, ("merge_blockers",))
    _record(owner, repo, pushed, 1, 0)
    _record(owner, repo, pushed, 2, 0)
    assert _classes_decided(hub_pool, repo) == decide.Decision("merge", pushed, ())
    _record(owner, repo, "c" * 40, 2, 1)  # a record of another head counts for nothing
    assert _classes_decided(hub_pool, repo) == decide.Decision("merge", pushed, ())


@pytest.mark.parametrize("newer_first", [False, True])
def test_an_older_computation_never_replaces_the_decision_of_a_newer_one(
    owner: psycopg.Connection[Any], newer_first: bool
) -> None:
    """ADR-2363: two computations of the same pull request, one on the inputs before a push (its head, `changed_at`
    and the facts' build time) and one after it, write in either order; the decision of the newer inputs stays. A
    write of the older computation after the newer one writes nothing (`rowcount` 0), and so does any write whose
    inputs are no longer the pull request's current ones."""
    repo = _seed(owner)
    built = NOW - timedelta(minutes=1)
    older: tuple[Any, ...] = (HEAD, HEAD, "merge", [], built, _changed_at(owner, repo))
    if not newer_first:
        assert _write(owner, repo, older) == 1  # its inputs were current when it wrote
    owner.execute(  # the push: a new head, read now (the trigger `core_pull_changed` moves `changed_at`)
        "UPDATE hub.core_pull SET head_sha = %s, read_at = %s WHERE repo_id = %s AND number = %s",
        ("b" * 40, NOW, repo, OPEN_WITH_FACTS),
    )
    newer = ("b" * 40, None, "unknown", ["facts"], built, _changed_at(owner, repo))
    assert newer[5] != older[5]
    assert _write(owner, repo, newer) == 1
    assert _write(owner, repo, older) == 0  # the older computation writes last: nothing
    assert _rows(owner, repo)[OPEN_WITH_FACTS][:4] == ("b" * 40, None, "unknown", ["facts"])
    assert _write(owner, repo, newer) == 1  # the newer one's own repetition still writes


class _Moving(_Wrapped):
    """A connection on which another writer moves the pull request's `changed_at` right before the decision's write,
    after the decision read its inputs (a check or a review record that arrived meanwhile)."""

    def __init__(self, connection: Any, owner: psycopg.Connection[Any], repo: UUID) -> None:
        self.connection = connection
        self.owner = owner
        self.repo = repo

    def execute(self, sql: str, params: Any = None) -> Any:
        if sql in (decide._WRITE, decide._WRITE_GUARDED):
            self.owner.execute(
                "UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second'"
                " WHERE repo_id = %s AND number = %s",
                (self.repo, OPEN_WITH_FACTS),
            )
        return self.connection.execute(sql, params)


@pytest.mark.parametrize("records", [True, False])
@pytest.mark.parametrize("swept", [True, False])
def test_a_decision_whose_inputs_moved_before_its_write_is_not_stored(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]], swept: bool, records: bool
) -> None:
    """ADR-2363 through `decide.decided` on PostgreSQL, switch `records_decide` on: the pull request changed between
    the decision's read and its write, so the write stores nothing, `decided` says so (`stored` false, the executor then
    waits instead of passing, `engine.held`) and the stored decision stays the earlier one until a computation of the
    current inputs writes. Without a stored decision (no pass before) the first insert is guarded the same way: no row
    is inserted. With the switch off the write is the one from before: it stores the decision as it did."""
    repo = _seed(owner)
    switched = (*ALL_ON, RECORDS_DECIDE) if records else ALL_ON
    if swept:
        decide.sweep(_context(hub_pool, FixedClock(NOW), *switched))
    before = _rows(owner, repo).get(OPEN_WITH_FACTS)
    assert (before is not None) is swept
    switches = Switches("dev", frozenset(switched))
    later = NOW + timedelta(seconds=30)
    with hub_pool.connection() as connection, connection.transaction():
        found = decide.decided(_Moving(connection, owner, repo), repo, OPEN_WITH_FACTS, later, switches)
    assert found is not None
    assert found.stored is not records
    kept = _rows(owner, repo).get(OPEN_WITH_FACTS)
    assert kept == before if records else (kept is not None and kept[5] == later)
    with hub_pool.connection() as connection, connection.transaction():
        current = decide.decided(connection, repo, OPEN_WITH_FACTS, later, switches)
    assert current is not None
    assert current.stored is True
    assert _rows(owner, repo)[OPEN_WITH_FACTS][5] == later


def test_the_job_stores_decisions_keeps_versions_and_ends_the_ended(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    repo = _seed(owner)
    clock = FixedClock(NOW)
    counted = decide.sweep(_context(hub_pool, clock, *ALL_ON))
    assert (counted.pop("merge"), counted.pop("ended"), sum(counted.values())) == (1, 1, 1)
    rows = _rows(owner, repo)
    assert rows[OPEN_WITH_FACTS][:5] == (HEAD, HEAD, "merge", [], engine.VERSION)
    assert rows[OPEN_WITH_FACTS][5:] == (NOW, NOW - timedelta(minutes=1))
    without = rows[OPEN_WITHOUT]
    assert (without[0], without[1], without[4]) == (HEAD, None, engine.VERSION)
    assert without[2] not in ("merge", "person")
    assert without[3]  # the missing facts block
    assert rows[CLOSED][2:4] == ("ended", [])
    assert _versions(owner, CLOSED) == 1  # the end overwrote the live decision: its old row is kept
    assert _versions(owner, OPEN_WITH_FACTS) == 0

    # the verdict CHECK holds on the stored rows: a `merge` with a blocker or another head is refused
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "UPDATE hub.core_pull_decision SET blockers = '{checks}' WHERE repo_id = %s AND number = %s",
            (repo, OPEN_WITH_FACTS),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "UPDATE hub.core_pull_decision SET assessed_sha = %s WHERE repo_id = %s AND number = %s",
            ("b" * 40, repo, OPEN_WITH_FACTS),
        )
    with pytest.raises(psycopg.errors.CheckViolation):  # a `merge` without an assessed head
        owner.execute(
            "UPDATE hub.core_pull_decision SET assessed_sha = NULL WHERE repo_id = %s AND number = %s",
            (repo, OPEN_WITH_FACTS),
        )

    # a later pass on the same data changes only the times: no version
    clock.advance(60)
    decide.sweep(_context(hub_pool, clock, *ALL_ON))
    assert _rows(owner, repo)[OPEN_WITH_FACTS][5] == NOW + timedelta(seconds=60)
    assert (_versions(owner, OPEN_WITH_FACTS), _versions(owner, OPEN_WITHOUT), _versions(owner, CLOSED)) == (0, 0, 1)

    # the owner's switch merge_criteria_hub off: the executor refuses every request, so the decision is no `merge`
    clock.advance(60)
    counted = decide.sweep(_context(hub_pool, clock, E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR))
    assert counted.get("merge", 0) == 0
    gated = _rows(owner, repo)[OPEN_WITH_FACTS]
    assert gated[1:4] == (HEAD, "blocked", [engine.CRITERIA])
    assert _rows(owner, repo)[OPEN_WITHOUT][3][0] == engine.CRITERIA
    assert _versions(owner, OPEN_WITH_FACTS) == 1  # the verdict changed: the merge decision is kept

    # the pull request closes: the end batch ends its decision, the other open one stays live
    owner.execute(
        "UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s AND number = %s",
        (NOW, repo, OPEN_WITH_FACTS),
    )
    clock.advance(60)
    assert decide.sweep(_context(hub_pool, clock, *ALL_ON)).get("ended") == 1
    rows = _rows(owner, repo)
    assert rows[OPEN_WITH_FACTS][1:4] == (None, "ended", [])
    assert rows[OPEN_WITHOUT][2] != "ended"
    assert _versions(owner, OPEN_WITH_FACTS) == 2


def test_the_reads_and_the_end_of_the_job_are_bounded_by_their_indexes(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The measured scene (`test_decide_timing.py`) at a small volume. The read of the open pull requests begins in the
    partial index `core_pull_open_number`, behind all closed ones, and takes one batch; the end of the ended decisions
    goes by `core_pull_decision_live` and ends at most `decide.ENDED_BATCH` in one statement, the next ones the rest;
    the merge blockers are counted over the records of the read head alone, by an index of the records."""
    batches = 3
    monkeypatch.setattr(volume, "CLOSED", 2_000)
    monkeypatch.setattr(volume, "OPEN", 300)
    monkeypatch.setattr(volume, "ENDED_LIVE", batches * decide.ENDED_BATCH)
    repo, now, middle = volume._seed(owner, clock), clock(), volume.CLOSED + volume.OPEN // 2
    for cursor, first in ((decide.FIRST, volume.CLOSED + 1), ((repo, middle), middle + 1)):
        rows = writer.execute(decide._OPEN, (*cursor, decide.BATCH)).fetchall()
        assert [(row[0], row[1]) for row in rows] == [(repo, first + index) for index in range(decide.BATCH)]
        plan = volume._plan(writer, decide._OPEN, (*cursor, decide.BATCH))
        assert "core_pull_open_number" in plan, plan
        assert "Index Cond: (ROW(repo_id, number) > ROW(" in plan, plan  # from the cursor on, not from the start
        assert "Sort" not in plan, plan  # in the order of the index: a sort would read every open one behind the cursor
    # the count of the open merge blockers (`pull_record b`) reads the records of the head, not those of older heads
    of_the_head = re.compile(
        r"using pull_record_(?:review|head) on pull_record b +\([^)]*\) +"
        r"Index Cond: \(\(repo_id = p\.repo_id\) AND \(number = p\.number\) AND \(head_sha = p\.head_sha\)"
    )
    for statement in (decide._ROW_BLOCKERS, decide._ROW_RECORDED_BLOCKERS):
        found = writer.execute(statement, (repo, middle)).fetchone()
        assert found is not None
        assert found[decide.OPEN_BLOCKERS] == 1  # the two records of its head, never those of the older head
        plan = volume._plan(writer, statement, (repo, middle))
        assert of_the_head.search(plan) is not None, plan
    plan = volume._plan(writer, decide._END, (now, decide.ENDED_BATCH))
    assert "core_pull_decision_live" in plan, plan
    ended = [writer.execute(decide._END, (now, decide.ENDED_BATCH)).rowcount for _ in range(batches + 1)]
    assert ended == [decide.ENDED_BATCH] * batches + [0]  # those of the closed ones, and of no open one
