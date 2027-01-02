"""U-HUB-automerge (ADR-1153, amendment of 2026-12-26; `agent_hub.automerge.mergerules`): when the hub merges is an
organization's setting per repository and base - read by every member, written by an admin, audited with the values
before and after, never written by a session, refused for a release branch - and every decision reads it live.

Red on the old state: the rule was a constant of the code, so a change needed a deploy and nobody saw who made it."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

import agent_hub
from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.automerge import asked, conditions, hubdecide, hubfacts, mergerules, mergestore, selfmerge
from agent_hub.errors import HubError
from agent_hub.merging import policy
from agent_hub.operations import releases
from agent_hub.stream import publish
from tests.platform.hub.automerge.support import NUMBER, adopted, merge_rule, sha_of
from tests.platform.hub.automerge.test_decision import facts, setting
from tests.platform.hub.automerge.test_hubdecide import hub_pass, requests
from tests.platform.hub.automerge.test_merge_orders import admin_session_agent, order, owner
from tests.platform.hub.automerge.test_selfmerge import (
    AGENT,
    OTHER,
    UNCLASSED,
    members,
    pull_of,
    switched,
    unreviewed,
)
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch import scene
from tests.platform.hub.pulls.routes.support import Seed

MIGRATIONS = Path(agent_hub.__file__).parent / "db" / "migrations"
MIGRATION = MIGRATIONS / "20261227090552_core_merge_rule.sql"
VERIFIED_ROWS = MIGRATIONS / "20261228083000_merge_rule_verified_rows.sql"
RELEASE_GATE = MIGRATIONS / "20261227185500_core_merge_rule_release_gate.sql"
GATES_OF_THE_CONSTANT = MIGRATIONS / "20261227235950_release_gates_of_the_constant.sql"
MERGE_RESULT = MIGRATIONS / "20270102130500_merge_rule_merge_result.sql"


def seeding_of(migration: Path) -> str:
    """The statement of the migration that writes its rules."""
    source = migration.read_text(encoding="utf-8")
    start = source.index("INSERT INTO hub.core_merge_rule")
    return source[start : source.index(";", start)]


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    """Nothing another test of this process left: also no ask for `mergestore`, which would send a frame of its own."""
    asked.ASKED.clear()
    hubdecide.WAITING.clear()
    before = selfmerge._BOUND[0]
    yield
    selfmerge._BOUND[0] = before
    asked.ASKED.clear()
    hubdecide.WAITING.clear()
    policy.set_hand_over(False)
    policy.configure()


def path_of(checkpoints: Checkpoints) -> str:
    return f"/v1/orgs/{checkpoints.scene.org}/merge-rules"


def put(checkpoints: Checkpoints, actor: Any = None, *, refused: bool = False, **changes: Any) -> tuple[int, Any]:
    """The admin's (or `actor`'s) save of `AGENT`'s rule `review1` for everybody into `develop`, with `changes`."""
    body = {"repo": AGENT, "base": "develop", "merge_after": "review1", "pulls": "all", **changes}
    client = (actor or checkpoints.scene.admin).browser
    return error(client.put(path_of(checkpoints), json=body, extensions=NOT_CONTRACT if refused else {}))


def seed_of(checkpoints: Checkpoints) -> Seed:
    desk = checkpoints.outbox.desk
    return Seed(desk.hub.pool, desk.org, desk.hub.clock())


def stored(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT repo, base, merge_after, pulls, set_by::text FROM hub.core_merge_rule ORDER BY org_id, repo, base"
    )


def audited(checkpoints: Checkpoints) -> list[tuple[str, Any]]:
    rows = checkpoints.outbox.desk.rows(
        "SELECT actor_id::text, detail FROM hub.audit WHERE action = %s ORDER BY seq", mergerules.AUDIT
    )
    return [(str(actor), detail) for actor, detail in rows]


def frames(published: publish.MemoryPublisher) -> int:
    return len([item for item in published.items() if item.frame == "pulls"])


# --------------------------------------------------------------------------------------------- the routes


def test_an_organization_without_a_rule_has_none_and_reads_the_repositories_one_may_name(
    checkpoints: Checkpoints,
) -> None:
    seed = seed_of(checkpoints)
    seed.repo(AGENT)
    seed.repo("example-org/overview-only", coordinated=False)
    seed.repo("example-org/gone", unlisted_at=seed.now)
    seed.repo("example-org/elsewhere", org=seed.id())
    status, body = error(checkpoints.scene.reader.browser.get(path_of(checkpoints)))
    assert (status, body) == (200, {"rules": [], "total": 0, "repos": [AGENT]})


def test_an_admin_sets_a_rule_every_member_reads_it_and_a_change_is_audited_and_kept(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    seed_of(checkpoints).repo(AGENT)
    admin, desk = str(checkpoints.scene.admin.id), checkpoints.outbox.desk
    before = frames(published)
    status, answer = put(checkpoints, repo="DFXswiss/Agent")  # GitHub's names ignore the case: kept in lower case
    assert status == 200, answer
    [rule] = answer["rules"]
    assert {name: rule[name] for name in ("repo", "base", "merge_after", "pulls", "set_by")} == {
        "repo": AGENT,
        "base": "develop",
        "merge_after": "review1",
        "pulls": "all",
        "set_by": admin,
    }
    for actor in (checkpoints.scene.reader, checkpoints.scene.writer, checkpoints.scene.admin):
        assert error(actor.browser.get(path_of(checkpoints))) == (200, answer)
    values: dict[str, object] = {"repository": AGENT, "base": "develop"}
    values |= {"before_repair_ignores": False, "repair_ignores": False}
    values |= {"before_verified_rows": False, "verified_rows": False}
    values |= {"before_database_notice": False, "database_notice": False}
    values |= {"before_merge_result": False, "merge_result": False}
    first = {**values, "before_merge_after": "both", "before_pulls": "all", "merge_after": "review1", "pulls": "all"}
    assert audited(checkpoints) == [(admin, first)]
    context = desk.hub.app.state.hub
    assert frames(published) == before  # the pages are told once what they read is stored (`mergestore`)
    mergestore.run_job(context)
    assert frames(published) == before + 1
    # unchanged: nothing written, no audit row, no frame
    assert put(checkpoints) == (200, answer)
    mergestore.run_job(context)
    assert (len(audited(checkpoints)), frames(published)) == (1, before + 1)
    # a change: audited with the values before and after, the old row kept (E-66)
    assert put(checkpoints, pulls="admins")[0] == 200
    changed = {**values, "before_merge_after": "review1", "before_pulls": "all"}
    assert audited(checkpoints)[-1] == (admin, {**changed, "merge_after": "review1", "pulls": "admins"})
    # back to the default: the row stays and names it
    assert put(checkpoints, merge_after="both")[0] == 200
    assert stored(checkpoints) == [(AGENT, "develop", "both", "all", admin)]
    assert audited(checkpoints)[-1][1]["before_pulls"] == "admins"
    assert desk.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'core_merge_rule'") == [(2,)]


def test_the_default_for_a_repository_without_a_rule_writes_nothing(checkpoints: Checkpoints) -> None:
    seed_of(checkpoints).repo(AGENT)
    assert put(checkpoints, merge_after="both") == (200, {"rules": [], "total": 0, "repos": [AGENT]})
    assert (stored(checkpoints), audited(checkpoints)) == ([], [])


def test_an_admin_says_where_an_ignored_test_run_names_its_repair(checkpoints: Checkpoints) -> None:
    """ADR-3374: a field of the rule - false without a row, kept by a save that does not name it (an older page or
    tool), audited with the value before and after, and enough for a row of its own beside the default."""
    seed_of(checkpoints).repo(AGENT)
    desk, org = checkpoints.outbox.desk, UUID(str(checkpoints.scene.org))

    def asked(repo: str = AGENT, base: str = "develop") -> bool:
        with desk.hub.pool.connection() as connection:
            return base in mergerules.repairing(connection, org, repo)

    def values() -> tuple[bool, bool]:
        detail = audited(checkpoints)[-1][1]
        return detail["before_repair_ignores"], detail["repair_ignores"]

    assert not asked()
    status, answer = put(checkpoints, merge_after="both", repair_ignores=True)
    assert (status, [rule["repair_ignores"] for rule in answer["rules"]]) == (200, [True])
    assert (asked(), asked("DFXswiss/Agent"), asked(base="next"), asked(OTHER)) == (True, True, False, False)
    assert values() == (False, True)
    assert put(checkpoints)[1]["rules"][0]["repair_ignores"] is True  # not named: as stored
    assert values() == (True, True)
    assert put(checkpoints, repair_ignores=True)[0] == 200
    assert len(audited(checkpoints)) == 2  # unchanged
    assert put(checkpoints, repair_ignores=False)[1]["rules"][0]["repair_ignores"] is False
    assert (asked(), values()) == (False, (True, False))
    status, body = put(checkpoints, refused=True, repair_ignores=None)
    assert (status, body["error"]) == (400, "request_invalid")


def test_an_admin_says_where_the_hub_judges_the_database_change_notice(checkpoints: Checkpoints) -> None:
    """ADR-3826, amendment of 2026-12-28: a field of the rule like `repair_ignores` - false without a row, kept by a
    save that does not name it, audited with the value before and after, read by the build for its repository alone
    (`mergerules.noticing`) and enough for a row of its own beside the default."""
    seed_of(checkpoints).repo(AGENT)
    desk, org = checkpoints.outbox.desk, UUID(str(checkpoints.scene.org))

    def judged(repo: str = AGENT, base: str = "develop") -> bool:
        with desk.hub.pool.connection() as connection:
            return base in mergerules.noticing(connection, org, repo)

    def values() -> tuple[bool, bool]:
        detail = audited(checkpoints)[-1][1]
        return detail["before_database_notice"], detail["database_notice"]

    assert not judged()
    status, answer = put(checkpoints, merge_after="both", database_notice=True)
    assert (status, [rule["database_notice"] for rule in answer["rules"]]) == (200, [True])
    assert [rule["repair_ignores"] for rule in answer["rules"]] == [False]
    assert (judged(), judged("DFXswiss/Agent"), judged(base="next"), judged(OTHER)) == (True, True, False, False)
    assert values() == (False, True)
    assert put(checkpoints, repair_ignores=True)[1]["rules"][0]["database_notice"] is True  # not named: as stored
    assert values() == (True, True)
    assert put(checkpoints, database_notice=True)[0] == 200
    assert len(audited(checkpoints)) == 2  # unchanged
    assert put(checkpoints, database_notice=False)[1]["rules"][0]["database_notice"] is False
    assert (judged(), values()) == (False, (True, False))
    status, body = put(checkpoints, refused=True, database_notice=None)
    assert (status, body["error"]) == (400, "request_invalid")


def test_an_admin_says_where_the_light_checks_run_on_the_merge_result(checkpoints: Checkpoints) -> None:
    """ADR-1660 section 4: a field of the rule like `database_notice` - false without a row, kept by a save that does
    not name it, audited with the value before and after and enough for a row of its own beside the default. Who reads
    it is in `tests/platform/hub/merging/test_mergecheck.py`."""
    seed_of(checkpoints).repo(AGENT)

    def values() -> tuple[bool, bool]:
        detail = audited(checkpoints)[-1][1]
        return detail["before_merge_result"], detail["merge_result"]

    status, answer = put(checkpoints, merge_after="both", merge_result=True)
    assert (status, [rule["merge_result"] for rule in answer["rules"]]) == (200, [True])
    assert [rule["database_notice"] for rule in answer["rules"]] == [False]
    assert values() == (False, True)
    assert put(checkpoints, database_notice=True)[1]["rules"][0]["merge_result"] is True  # not named: as stored
    assert values() == (True, True)
    assert put(checkpoints, merge_result=True)[0] == 200
    assert len(audited(checkpoints)) == 2  # unchanged
    assert put(checkpoints, merge_result=False)[1]["rules"][0]["merge_result"] is False
    assert values() == (True, False)
    status, body = put(checkpoints, refused=True, merge_result=None)
    assert (status, body["error"]) == (400, "request_invalid")


def test_an_admin_says_which_repository_owes_the_verdict_on_its_rows(checkpoints: Checkpoints) -> None:
    """ADR-3478, amendment of 2026-12-28: a field of the rule like `repair_ignores`, which it leaves alone, but one
    rule with it holds for the whole repository, since the verdict belongs to a head whatever its base."""
    seed_of(checkpoints).repo(AGENT)
    desk, org = checkpoints.outbox.desk, UUID(str(checkpoints.scene.org))

    def asked(repo: str = AGENT, whose: UUID = org) -> bool:
        with desk.hub.pool.connection() as connection:
            return mergerules.verified_rows(connection, whose, repo)

    def values() -> tuple[bool, bool]:
        detail = audited(checkpoints)[-1][1]
        return detail["before_verified_rows"], detail["verified_rows"]

    assert not asked()
    status, answer = put(checkpoints, base="next", merge_after="both", verified_rows=True)
    assert (status, [rule["verified_rows"] for rule in answer["rules"]]) == (200, [True])
    assert (asked(), asked("DFXswiss/Agent"), asked(OTHER), asked(whose=UUID(int=1))) == (True, True, False, False)
    assert values() == (False, True)
    assert put(checkpoints, base="next", repair_ignores=True)[1]["rules"][0]["verified_rows"] is True  # as stored
    assert (values(), audited(checkpoints)[-1][1]["repair_ignores"]) == ((True, True), True)
    assert put(checkpoints, base="next", verified_rows=True)[0] == 200
    assert len(audited(checkpoints)) == 2  # unchanged
    assert put(checkpoints)[0] == 200  # a rule of another base takes nothing back
    assert asked()
    assert put(checkpoints, base="next", verified_rows=False)[0] == 200
    assert (asked(), values()) == (False, (True, False))
    status, body = put(checkpoints, refused=True, verified_rows=None)
    assert (status, body["error"]) == (400, "request_invalid")


def test_only_an_admin_writes_a_stranger_reads_nothing_and_a_session_only_reads(checkpoints: Checkpoints) -> None:
    seed_of(checkpoints).repo(AGENT)
    who = checkpoints.scene
    for actor in (who.writer, who.reader):
        assert put(checkpoints, actor, refused=True)[0] == 403
    assert put(checkpoints, who.stranger, refused=True)[0] in (403, 404)
    assert error(who.stranger.browser.get(path_of(checkpoints), extensions=NOT_CONTRACT))[0] == 404
    # the admin's own session: it reads the rules and changes none
    _task, session = scene(checkpoints)
    agent = admin_session_agent(checkpoints, session)
    assert error(agent.get(path_of(checkpoints)))[0] == 200
    body = {"repo": AGENT, "base": "develop", "merge_after": "review1", "pulls": "all"}
    assert error(agent.put(path_of(checkpoints), json=body)) == (403, {"error": "mode_needs_instruction"})
    assert (stored(checkpoints), audited(checkpoints)) == ([], [])


@pytest.mark.parametrize(
    ("changes", "pointer"),
    [
        ({"base": "staging"}, "/base"),
        ({"base": "main"}, "/base"),
        ({"base": "Main"}, "/base"),
        ({"base": "staging", "merge_after": "both"}, "/base"),
        ({"base": "staging", "merge_after": "release_gate"}, "/base"),
        ({"base": "Main", "merge_after": "release_gate"}, "/base"),
        ({"merge_after": "release_gate"}, "/base"),
        ({"merge_after": "both", "pulls": "admins"}, "/pulls"),
        ({"base": "main", "merge_after": "release_gate", "pulls": "admins"}, "/pulls"),
        ({"base": "main", "merge_after": "both", "repair_ignores": True}, "/repair_ignores"),
        ({"base": "main", "merge_after": "release_gate", "repair_ignores": True}, "/repair_ignores"),
        ({"base": "main", "merge_after": "both", "verified_rows": True}, "/verified_rows"),
        ({"base": "main", "merge_after": "release_gate", "verified_rows": True}, "/verified_rows"),
        ({"base": "main", "merge_after": "both", "database_notice": True}, "/database_notice"),
        ({"base": "main", "merge_after": "release_gate", "database_notice": True}, "/database_notice"),
        ({"base": "main", "merge_after": "both", "merge_result": True}, "/merge_result"),
        ({"base": "main", "merge_after": "release_gate", "merge_result": True}, "/merge_result"),
        ({"base": "staging", "merge_after": "both", "merge_result": True}, "/base"),
        ({"repo": OTHER, "merge_result": True}, "/merge_result"),  # no light workflow the hub starts
        ({"repo": "example-org/unknown"}, "/repo"),
        ({"repo": "example-org/overview-only"}, "/repo"),
        ({"repo": "example-org/gone"}, "/repo"),
        ({"repo": "example-org/elsewhere"}, "/repo"),
    ],
)
def test_a_rule_that_cannot_hold_is_refused_at_its_field(
    checkpoints: Checkpoints, changes: dict[str, Any], pointer: str
) -> None:
    seed = seed_of(checkpoints)
    seed.repo(AGENT)
    seed.repo("example-org/overview-only", coordinated=False)
    seed.repo("example-org/gone", unlisted_at=seed.now)
    seed.repo("example-org/elsewhere", org=seed.id())
    seed.repo(OTHER)
    refused = (400, {"error": "params_invalid", "detail": {"pointers": [pointer]}})
    assert put(checkpoints, refused=True, **changes) == refused
    assert (stored(checkpoints), audited(checkpoints)) == ([], [])


def test_the_rules_are_bounded_and_a_stored_one_can_still_change(checkpoints: Checkpoints) -> None:
    seed_of(checkpoints).repo(AGENT)
    desk = checkpoints.outbox.desk
    for index in range(mergerules.RULES_MAX):
        merge_rule(desk, AGENT, base=f"base-{index}")
    refused = (400, {"error": "params_invalid", "detail": {"pointers": [""]}})
    assert put(checkpoints, refused=True) == refused
    assert put(checkpoints, base="base-0", pulls="admins")[0] == 200
    assert len(stored(checkpoints)) == mergerules.RULES_MAX


NOTICE_SEED = MIGRATIONS / "20261228201500_merge_rule_database_notice.sql"
JUDGED = "dfxswiss/backend"
"""The repository the seed of the notice names (`coordinator.light.PLATFORM`)."""


def test_an_organization_at_capacity_keeps_every_seeded_rule_in_force_and_in_the_list(checkpoints: Checkpoints) -> None:
    """Finding 5 of Review 2 of #3884: an organization at `RULES_MAX` rules, each of the repository concerned with the
    notice judged into a base ordered before `develop`, gets the migration's rule as its 101st. The build's reader of
    the repository's bases names `develop` among all of them, and the list without `limit` names every stored rule;
    before, both read the first 100 by base and left the seeded one out without a word."""
    seed = seed_of(checkpoints)
    seed.repo(AGENT)
    seed.repo(JUDGED)
    desk, org = checkpoints.outbox.desk, UUID(str(checkpoints.scene.org))
    desk.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, database_notice, set_at)"
        " SELECT %s, %s, 'a-' || lpad(i::text, 3, '0'), 'both', 'all', true, now() FROM generate_series(1, %s) i",
        desk.org,
        JUDGED,
        mergerules.RULES_MAX,
    )
    desk.execute(seeding_of(NOTICE_SEED))
    with desk.hub.pool.connection() as connection:
        bases = mergerules.noticing(connection, org, JUDGED)
    assert (len(bases), bases[-1]) == (mergerules.RULES_MAX + 1, "develop")
    status, body = error(checkpoints.scene.reader.browser.get(path_of(checkpoints)))
    assert (status, body["total"], len(body["rules"])) == (200, mergerules.RULES_MAX + 1, mergerules.RULES_MAX + 1)
    assert body["rules"][-1]["base"] == "develop"
    # an admin's save of a new rule is still refused at the bound
    refused = (400, {"error": "params_invalid", "detail": {"pointers": [""]}})
    assert put(checkpoints, refused=True) == refused


def test_a_short_answer_names_the_first_rules_and_the_number_of_all(checkpoints: Checkpoints) -> None:
    """The first rules of the page (06-web.md 12.3c, C3): `limit` rules by repository and base, `total` of all."""
    seed_of(checkpoints).repo(AGENT)
    for base in ("c", "a", "b"):
        merge_rule(checkpoints.outbox.desk, AGENT, base=base)
    client, path = checkpoints.scene.reader.browser, path_of(checkpoints)
    status, whole = error(client.get(path))
    assert (status, whole["total"], [rule["base"] for rule in whole["rules"]]) == (200, 3, ["a", "b", "c"])
    assert error(client.get(path, params={"limit": "2"})) == (200, {**whole, "rules": whole["rules"][:2]})
    assert error(client.get(path, params={"limit": "100"})) == (200, whole)
    for value in ("", "0", "101", "-1", "x", "1" * 4301):
        status, body = error(client.get(path, params={"limit": value}, extensions=NOT_CONTRACT))
        assert (status, body["error"]) == (400, "request_invalid"), value[:60]


def two_saves(checkpoints: Checkpoints, first: mergerules.Rule, second: mergerules.Rule) -> bool | BaseException:
    """The admin saves `first`, which stores a new row; `second` starts before the commit and waits for it. What
    `second` returned, or its failure."""
    desk, admin = checkpoints.outbox.desk, UUID(str(checkpoints.scene.admin.id))
    pool, org, now = desk.hub.pool, UUID(str(desk.org)), desk.hub.clock()
    ended: list[bool | BaseException] = []
    pids: list[int] = []

    def later() -> None:
        try:
            with pool.connection() as connection, connection.transaction():
                pids.append(connection.info.backend_pid)
                changed = mergerules.put(connection, org, admin, second, now=now)
            ended.append(changed)
        except BaseException as found:
            ended.append(found)

    def waits() -> bool:
        if not pids:
            return False
        [(blocked,)] = desk.rows("SELECT cardinality(pg_blocking_pids(%s)) > 0", pids[0])
        return bool(blocked)

    thread = threading.Thread(target=later, name="second-first-save")
    with pool.connection() as connection, connection.transaction():
        assert mergerules.put(connection, org, admin, first, now=now) is True
        thread.start()
        end = time.monotonic() + 10
        while not waits() and thread.is_alive() and time.monotonic() < end:
            time.sleep(0.01)
        assert waits(), ended  # it has read no row of its own and waits for the first one's commit
    thread.join(10)
    assert not thread.is_alive()
    return ended[0]


@pytest.mark.parametrize("second", ["admins", "all"])
def test_two_first_saves_of_one_rule_at_once_follow_each_other(checkpoints: Checkpoints, second: str) -> None:
    """No row is there to lock: the second save waits for the first one's commit, reads its row and is audited as a
    change of it; with the same values it changes and audits nothing."""
    seed_of(checkpoints).repo(AGENT)
    rules = [mergerules.Rule(AGENT, "develop", "review1", pulls) for pulls in ("all", second)]
    changed = two_saves(checkpoints, rules[0], rules[1])
    assert changed is (second == "admins")
    assert stored(checkpoints) == [(AGENT, "develop", "review1", second, str(checkpoints.scene.admin.id))]
    befores = [(detail["before_merge_after"], detail["before_pulls"]) for _actor, detail in audited(checkpoints)]
    assert befores == [("both", "all"), ("review1", "all")][: 1 + changed]


@pytest.mark.parametrize("second", ["next", "last"])
def test_two_first_saves_at_once_never_store_more_than_the_bound(checkpoints: Checkpoints, second: str) -> None:
    """One place is left: the second new rule waits, counts the first one and is refused; the same rule twice takes the
    one place and is no new rule any more. Red before: each save counted without the other's row, and both stored."""
    seed_of(checkpoints).repo(AGENT)
    for index in range(mergerules.RULES_MAX - 1):
        merge_rule(checkpoints.outbox.desk, AGENT, base=f"base-{index}")
    rules = [mergerules.Rule(AGENT, base, "review1", "all") for base in ("last", second)]
    ended = two_saves(checkpoints, rules[0], rules[1])
    if second == "last":
        assert ended is False
    else:
        assert isinstance(ended, HubError)
        assert (ended.code, ended.detail) == ("params_invalid", {"pointers": [""]})
    assert len(stored(checkpoints)) == mergerules.RULES_MAX


def test_a_save_under_a_held_audit_lock_is_stored_and_its_audit_row_waits_for_its_place(
    checkpoints: Checkpoints,
) -> None:
    """Another writer holds the global audit lock: the save answers and is committed with its row beside the chain, and
    the hub's sweep appends exactly that row once the lock is free."""
    seed_of(checkpoints).repo(AGENT)
    desk, admin = checkpoints.outbox.desk, str(checkpoints.scene.admin.id)
    waiting = "SELECT count(*) FROM hub.audit_read_wait WHERE action = %s AND chained_seq IS NULL"
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert put(checkpoints)[0] == 200
        assert stored(checkpoints) == [(AGENT, "develop", "review1", "all", admin)]
        assert (audited(checkpoints), desk.rows(waiting, mergerules.AUDIT)) == ([], [(1,)])
    readwait.chain_all(desk.hub.pool)
    detail: dict[str, object] = {"before_merge_after": "both", "before_pulls": "all", "before_repair_ignores": False}
    detail |= {"merge_after": "review1", "pulls": "all", "repair_ignores": False}
    detail |= {"before_verified_rows": False, "verified_rows": False}
    detail |= {"before_database_notice": False, "database_notice": False}
    detail |= {"before_merge_result": False, "merge_result": False}
    assert audited(checkpoints) == [(admin, {"repository": AGENT, "base": "develop", **detail})]
    assert desk.rows(waiting, mergerules.AUDIT) == [(0,)]


@pytest.mark.parametrize("base", ["staging", "main", "Main"])
def test_the_table_itself_refuses_a_release_branch(checkpoints: Checkpoints, base: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        merge_rule(checkpoints.outbox.desk, AGENT, base=base)


@pytest.mark.parametrize(
    ("base", "merge_after", "pulls"),
    [
        ("develop", "release_gate", "all"),
        ("Main", "release_gate", "all"),
        ("staging", "release_gate", "all"),
        ("main", "release_gate", "admins"),
        ("main", "later", "all"),
    ],
)
def test_the_table_takes_the_release_gate_for_main_and_everybody_alone(
    checkpoints: Checkpoints, base: str, merge_after: str, pulls: str
) -> None:
    desk = checkpoints.outbox.desk
    with pytest.raises(psycopg.errors.CheckViolation):
        merge_rule(desk, AGENT, merge_after, pulls, base=base)
    merge_rule(desk, AGENT, "release_gate", base="main")
    merge_rule(desk, AGENT, "both", base="main")


def test_an_admin_sets_the_release_gate_of_main_and_takes_it_back(checkpoints: Checkpoints) -> None:
    """The gate of a release is a value of the setting (ADR-1153, amendment of 2026-12-27), audited like every other;
    the reader's builds read it for its repository and organization alone (`mergerules.gated`)."""
    seed, desk = seed_of(checkpoints), checkpoints.outbox.desk
    seed.repo(AGENT)
    gate: dict[str, Any] = {"repo": "DFXswiss/Agent", "base": "main", "merge_after": "release_gate"}

    def gated(repo: str = "DFXswiss/Agent", org: Any = None) -> tuple[str, ...]:
        with desk.hub.pool.connection() as connection:
            return mergerules.gated(connection, org or desk.org, repo)

    assert put(checkpoints)[0] == 200  # a rule of `develop` names no gate
    assert gated() == ()
    assert put(checkpoints, **gate)[0] == 200
    assert (gated(), gated("DFXswiss/app"), gated(org=seed.id())) == (("main",), (), ())
    change: dict[str, object] = {"repository": AGENT, "base": "main", "before_pulls": "all", "pulls": "all"}
    change |= {"before_repair_ignores": False, "repair_ignores": False}
    change |= {"before_verified_rows": False, "verified_rows": False}
    change |= {"before_database_notice": False, "database_notice": False}
    change |= {"before_merge_result": False, "merge_result": False}
    set_, back = {"merge_after": "release_gate"}, {"merge_after": "both"}
    assert audited(checkpoints)[-1][1] == {**change, "before_merge_after": "both", **set_}
    assert put(checkpoints, **{**gate, **back})[0] == 200
    assert gated() == ()
    assert audited(checkpoints)[-1][1] == {**change, "before_merge_after": "release_gate", **back}


def test_the_refused_bases_are_the_release_bases() -> None:
    assert set(mergerules.REFUSED_BASES) == set(releases.RELEASE_BASES)


# --------------------------------------------------------------------------------------------- the decision


def waiting_for_review_2(checkpoints: Checkpoints, **changes: Any) -> None:
    """A pull request of `OTHER` that is finished but for its Review 2; no rule names its repository. The hub holds its
    IDs, and the task that created it named it by GitHub's (`support.adopted`), so a release of either holds for it."""
    switched(checkpoints, facts(**UNCLASSED, **{"review2": "missing", **changes}))
    unreviewed(checkpoints, "missing")
    desk = checkpoints.outbox.desk
    [(repo, task)] = desk.rows(
        "SELECT repo_id::text, task_id::text FROM hub.core_pull_task WHERE number = %s AND role = 'created'", NUMBER
    )
    adopted(desk, repo, task)


@pytest.mark.parametrize(("rule", "merged"), [(None, 0), (("both", "all"), 0), (("review1", "all"), 1)])
def test_the_rule_of_the_repository_decides(
    checkpoints: Checkpoints, rule: tuple[str, str] | None, merged: int
) -> None:
    waiting_for_review_2(checkpoints)
    if rule is not None:
        merge_rule(checkpoints.outbox.desk, OTHER, *rule)
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


def test_a_rule_of_another_base_or_an_unlisted_repository_decides_nothing(checkpoints: Checkpoints) -> None:
    waiting_for_review_2(checkpoints)
    desk = checkpoints.outbox.desk
    merge_rule(desk, OTHER, base="next")
    assert hub_pass(checkpoints) == 0
    merge_rule(desk, OTHER)
    desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE full_name = %s", OTHER)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


@pytest.mark.parametrize(("pulls_of", "merged"), [("all", 1), ("admins", 0)])
def test_a_rule_for_admins_lifts_review_2_only_for_what_an_admin_created(
    checkpoints: Checkpoints, pulls_of: str, merged: int
) -> None:
    """A member's pull request under an admin's merge order: the hub merges it before Review 2 by a rule for all alone;
    an admin's own is merged by both rules."""
    waiting_for_review_2(checkpoints)
    merge_rule(checkpoints.outbox.desk, OTHER, pulls_of=pulls_of)
    members(checkpoints)
    assert hub_pass(checkpoints) == 0  # without an order it waits for a person, whatever the rule says
    [(task,)] = checkpoints.outbox.desk.rows("SELECT DISTINCT task_id::text FROM hub.pr_link")
    assert order(checkpoints, person_id=owner(checkpoints, task), repo=OTHER)[0] == 200
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == merged
    if not merged:
        members(checkpoints, admin=True)
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


def test_the_role_counts_at_the_decision(checkpoints: Checkpoints) -> None:
    """A creator who is no admin any more loses the rule with the next decision, and one who became one has it."""
    waiting_for_review_2(checkpoints)
    merge_rule(checkpoints.outbox.desk, OTHER, pulls_of="admins")
    members(checkpoints)
    assert hub_pass(checkpoints) == 0
    members(checkpoints, admin=True)
    assert hub_pass(checkpoints) == 1


def test_a_change_acts_at_once_on_the_next_decision(checkpoints: Checkpoints) -> None:
    """An admin's save, no new build of the facts and no restart: the very next pass decides with the new rule, in both
    directions."""
    waiting_for_review_2(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert put(checkpoints, repo=OTHER)[0] == 200
    assert put(checkpoints, repo=OTHER, merge_after="both")[0] == 200
    assert hub_pass(checkpoints) == 0
    assert put(checkpoints, repo=OTHER)[0] == 200
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


@pytest.mark.parametrize("held", ["off", "conflict", "checks", "changes_requested", "review1", "protected"])
def test_the_rule_loosens_no_other_condition(checkpoints: Checkpoints, held: str) -> None:
    changes: dict[str, dict[str, Any]] = {
        "conflict": {"mergeable": False},
        "checks": {"checks": "failure"},
        "changes_requested": {"changes_requested": True},
        "review1": {"review1": "defects"},
        "protected": {"protected": True},
    }
    waiting_for_review_2(checkpoints, **changes.get(held, {}))
    merge_rule(checkpoints.outbox.desk, OTHER)
    if held == "off":
        assert setting(checkpoints, "off")[0] == 200
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_the_live_fact_changes_no_key_of_the_facts(checkpoints: Checkpoints) -> None:
    """The setting is read beside the kept facts and is none of them: a change starts no new facts key, so nothing that
    waits on the facts (a notice told, an attempt) starts again."""
    waiting_for_review_2(checkpoints)
    repo, number = pull_of(checkpoints)
    [(kept,)] = checkpoints.outbox.desk.rows("SELECT facts FROM hub.core_pull_facts WHERE number = %s", NUMBER)
    head = sha_of("head")
    plain, live = (
        hubfacts.facts_of(hubfacts.Kept(UUID(str(repo)), number, head, found, True, ()), conditions.Conditions())
        for found in (kept, {**kept, mergerules.KEY: "develop"})
    )
    assert (plain.facts_key, plain.head_key) == (live.facts_key, live.head_key)


# --------------------------------------------------------------------------------------------- the migration


def test_the_migration_carries_the_rule_of_the_code_over(checkpoints: Checkpoints) -> None:
    """Its statement for the organization that lists the repositories: today's rule of the hub's own repository, and the
    value the owner ordered with the setting; a repository read only for the overview gets none, and a second run keeps
    what an admin changed since."""
    seed, desk = seed_of(checkpoints), checkpoints.outbox.desk
    seed.repo(AGENT)
    seed.repo("dfxswiss/app")
    seed.repo("dfxswiss/api")
    seed.repo("dfxswiss/app", org=seed.id(), coordinated=False)
    statement = seeding_of(MIGRATION)
    desk.execute(statement)
    carried = [(AGENT, "develop", "review1", "all", None), ("dfxswiss/app", "develop", "review1", "admins", None)]
    assert stored(checkpoints) == carried
    status, body = error(checkpoints.scene.reader.browser.get(path_of(checkpoints)))
    assert (status, [rule["set_by"] for rule in body["rules"]]) == (200, [None, None])
    assert put(checkpoints, merge_after="both")[0] == 200
    desk.execute(statement)
    assert stored(checkpoints)[0][2:] == ("both", "all", str(checkpoints.scene.admin.id))


def test_the_migration_asks_for_the_repair_where_the_code_did(checkpoints: Checkpoints) -> None:
    """ADR-3374: `develop` of the hub's own repository alone; the row before stays in the history."""
    desk = checkpoints.outbox.desk
    for repo, base in ((AGENT, "develop"), (AGENT, "next"), ("dfxswiss/app", "develop")):
        merge_rule(desk, repo, base=base)
    source = MIGRATION.with_name("20261227201500_merge_rule_ignores.sql").read_text(encoding="utf-8")
    start = source.index("UPDATE hub.core_merge_rule")
    desk.execute(source[start : source.index(";", start)])
    found = desk.rows("SELECT repo, base FROM hub.core_merge_rule WHERE repair_ignores")
    assert found == [(AGENT, "develop")]
    assert desk.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'core_merge_rule'") == [(1,)]


def test_the_migration_has_the_hub_judge_the_notice_where_the_code_did(checkpoints: Checkpoints) -> None:
    """ADR-3826, amendment of 2026-12-28: `develop` of the one repository whose workflow the judgement implements, for
    the organization that coordinates it, so the judgement holds from the first start; a rule that exists keeps its
    other values (its row before stays in the history), and no other repository or base gets it. Where it changes the
    flag the rule names no admin (`set_by` NULL, item 3 of Review 1 of #3884); a rule with the flag set stays as is."""
    seed, desk, api = seed_of(checkpoints), checkpoints.outbox.desk, "dfxswiss/backend"
    for repo in (AGENT, api):
        seed.repo(repo)
    seed.repo(api, org=seed.id(), coordinated=False)
    merge_rule(desk, AGENT, base="develop")
    source = MIGRATION.with_name("20261228201500_merge_rule_database_notice.sql").read_text(encoding="utf-8")
    statement = source[source.index("INSERT INTO hub.core_merge_rule") :].rstrip().rstrip(";")
    desk.execute(statement)
    found = desk.rows("SELECT repo, base, merge_after, pulls FROM hub.core_merge_rule WHERE database_notice")
    assert found == [(api, "develop", "both", "all")]
    rule = "SELECT merge_after, database_notice, set_by::text, set_at FROM hub.core_merge_rule WHERE repo = %s"
    admin = str(checkpoints.scene.admin.id)
    desk.execute(
        "UPDATE hub.core_merge_rule SET merge_after = 'review1', database_notice = false, set_by = %s,"
        " set_at = now() - interval '1 day' WHERE repo = %s",
        admin, api,
    )  # fmt: skip
    [(_after, _notice, _by, before)] = desk.rows(rule, api)
    desk.execute(statement)
    [(after, notice, by, at)] = desk.rows(rule, api)
    assert (after, notice, by) == ("review1", True, None)
    assert at > before
    desk.execute("UPDATE hub.core_merge_rule SET set_by = %s WHERE repo = %s", admin, api)
    desk.execute(statement)
    assert desk.rows(rule, api) == [("review1", True, admin, at)]
    assert desk.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'core_merge_rule'") == [(3,)]


def test_the_migration_checks_the_merge_result_where_the_code_did(checkpoints: Checkpoints) -> None:
    """20270102130500: `develop` of the hub's own repository, for the organization that coordinates it; a rule that
    exists keeps its other values (its row before stays in the history), and no other repository or base gets it. Where
    it changes the flag the rule names no admin (`set_by` NULL); a rule with the flag set stays as it is."""
    seed, desk = seed_of(checkpoints), checkpoints.outbox.desk
    for repo in (AGENT, OTHER):
        seed.repo(repo)
    seed.repo(AGENT, org=seed.id(), coordinated=False)
    for repo, base in ((AGENT, "next"), (OTHER, "develop")):
        merge_rule(desk, repo, base=base)
    statement = seeding_of(MERGE_RESULT)
    desk.execute(statement)
    found = desk.rows("SELECT repo, base, merge_after, pulls FROM hub.core_merge_rule WHERE merge_result")
    assert found == [(AGENT, "develop", "both", "all")]
    rule = (
        "SELECT merge_after, merge_result, set_by::text, set_at FROM hub.core_merge_rule"
        " WHERE repo = %s AND base = 'develop'"
    )
    admin = str(checkpoints.scene.admin.id)
    desk.execute(
        "UPDATE hub.core_merge_rule SET merge_after = 'review1', merge_result = false, set_by = %s,"
        " set_at = now() - interval '1 day' WHERE repo = %s AND base = 'develop'",
        admin, AGENT,
    )  # fmt: skip
    [(_after, _result, _by, before)] = desk.rows(rule, AGENT)
    desk.execute(statement)
    [(after, result, by, at)] = desk.rows(rule, AGENT)
    assert (after, result, by) == ("review1", True, None)
    assert at > before
    desk.execute("UPDATE hub.core_merge_rule SET set_by = %s WHERE repo = %s AND base = 'develop'", admin, AGENT)
    desk.execute(statement)
    assert desk.rows(rule, AGENT) == [("review1", True, admin, at)]
    assert desk.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'core_merge_rule'") == [(3,)]


def test_the_migration_names_the_release_gate_of_packages(checkpoints: Checkpoints) -> None:
    """The one row of 20261227185500, for the organization that coordinates the repository; a second run keeps what an
    admin changed since."""
    seed, desk, packages = seed_of(checkpoints), checkpoints.outbox.desk, "dfxswiss/packages"
    seed.repo(AGENT)
    seed.repo(packages)
    seed.repo(packages, org=seed.id(), coordinated=False)
    desk.execute(seeding_of(RELEASE_GATE))
    assert stored(checkpoints) == [(packages, "main", "release_gate", "all", None)]
    assert put(checkpoints, repo=packages, base="main", merge_after="both")[0] == 200
    desk.execute(seeding_of(RELEASE_GATE))
    assert [row[2] for row in stored(checkpoints)] == ["both"]


def test_the_migration_keeps_the_gates_the_constant_held(checkpoints: Checkpoints) -> None:
    """20261227235950: the constant held a release of the three repositories whatever the setting and the list said, so
    each gets its row, a stored `both` becomes `release_gate`, and every other rule stays."""
    seed, desk, packages = seed_of(checkpoints), checkpoints.outbox.desk, "dfxswiss/packages"
    app, wallet = "dfxswiss/app", "dfxswiss/wallet-api"
    for repo in (AGENT, app, packages):
        seed.repo(repo)
    seed.repo(wallet, coordinated=False)
    merge_rule(desk, AGENT, base="develop")
    for repo in (app, packages):
        assert put(checkpoints, repo=repo, base="main", merge_after="release_gate")[0] == 200
        assert put(checkpoints, repo=repo, base="main", merge_after="both")[0] == 200
    desk.execute(seeding_of(GATES_OF_THE_CONSTANT))
    found = {(repo, base): merge_after for repo, base, merge_after, _pulls, _by in stored(checkpoints)}
    assert found == {
        (AGENT, "develop"): "review1",
        (AGENT, "main"): "release_gate",
        (app, "main"): "release_gate",
        (wallet, "main"): "release_gate",
        (packages, "main"): "both",
    }
    assert all(row[4] is None for row in stored(checkpoints) if row[:2] == (app, "main"))


@pytest.mark.parametrize("stored_before", [False, True])
def test_the_migration_keeps_the_repository_owing_its_rows(checkpoints: Checkpoints, *, stored_before: bool) -> None:
    """20261228083000: the constant held every head of the hub's own repository, whatever the setting said, so the
    organization that keeps it gets the rule without a manual step; every other rule and value stays, the row before
    is in the history, and a second run changes nothing."""
    seed, desk = seed_of(checkpoints), checkpoints.outbox.desk
    seed.repo(AGENT)
    seed.repo("dfxswiss/app")
    merge_rule(desk, "dfxswiss/app", base="develop")
    if stored_before:
        merge_rule(desk, AGENT, base="develop")
    for _run in range(2):
        desk.execute(seeding_of(VERIFIED_ROWS))
    found = desk.rows(
        "SELECT repo, base, merge_after, pulls, repair_ignores FROM hub.core_merge_rule WHERE verified_rows"
    )
    assert found == [(AGENT, "develop", "review1" if stored_before else "both", "all", False)]
    history = "SELECT count(*) FROM hub.row_history WHERE table_name = 'core_merge_rule'"
    assert desk.rows(history) == [(int(stored_before),)]
    with desk.hub.pool.connection() as connection:
        assert mergerules.verified_rows(connection, UUID(str(checkpoints.scene.org)), "DFXswiss/agent")
