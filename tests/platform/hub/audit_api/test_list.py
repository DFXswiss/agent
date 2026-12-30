"""U-HUB-audit (view): `GET /v1/orgs/{org}/audit` - admin and member rights, filters, newest first, paging and
validation (03-api.md section 4.11, 06-web.md section 9.2; R-6.7, R-8.9)."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from random import Random
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.audit import bound as bounds
from agent_hub.audit import query as audit_query
from agent_hub.audit import walk
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.query import (
    CREDENTIAL_VERSIONS,
    HIDDEN,
    NO_JIT,
    READ_AHEAD,
    SEQ_MAX,
    TARGET_SCAN,
    Window,
    account_rows_statement,
    account_statement,
    account_view,
    decode_before,
    decode_place,
    encode_before,
    encode_place,
    history_count,
    list_account_audit,
    list_audit,
    org_view,
    parse_window,
    task_tail_statement,
    task_window_statement,
)
from agent_hub.audit.search import Search
from agent_hub.crypto.encoding import b64u_encode, canonical, format_time
from agent_hub.errors import HubError
from agent_hub.events import ahead, paging, tally
from agent_hub.http.readlog import ReadLog
from tests.platform.contracts.audit_details import valid_detail
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.seeding import storing
from tests.platform.hub.sessions.test_routing_indexes import _vacuum
from tests.platform.hub.walking import refused

EVERY_TIME = Window()
KEY = bytes(range(32))
"""The key of the bounds of a search (`agent_hub.audit.bound`)."""


def add(
    watch: Watch,
    action: str,
    actor: Actor,
    *,
    wg: str | None = None,
    org: str | None = None,
    at: datetime | None = None,
    account: bool = False,
    agent: UUID | None = None,
    cause: str | None = None,
    **ids: str,
) -> int:
    """One audit row of the org (`mine` unless `org`; none for an `account` row) at `at` (default now), written by a
    request of `agent` if given, with another `cause` in its detail if given; its `seq`. Its commit does not wait for
    the disk (`seeding.storing`)."""
    with storing(watch.hub.pool) as connection:
        stored = append_audit(
            connection,
            AuditRow(
                at=at or watch.now(),
                actor_kind=actor.kind,
                actor_id=UUID(actor.id),
                action=action,
                result="ok",
                org_id=None if account else UUID(org or watch.mine.id),
                wg_id=None if wg is None else UUID(wg),
                task_id=UUID(ids["task"]) if "task" in ids else None,
                session_id=UUID(ids["session"]) if "session" in ids else None,
                target_kind="test",
                target_id=action,
                detail=valid_detail(action) if cause is None else {**valid_detail(action), "cause": cause},
                agent_id=agent,
            ),
        )
    return stored.seq


def rows(watch: Watch, who: Actor, org: str | None = None, **query: str) -> list[dict[str, Any]]:
    response = who.browser.get(f"/v1/orgs/{org or watch.mine.id}/audit", params={"limit": "200", **query})
    assert response.status_code == 200, response.text
    assert response.json()["next_before"] is None
    return list(response.json()["rows"])


def seqs(found: list[dict[str, Any]]) -> list[int]:
    return [row["seq"] for row in found]


def test_the_admin_sees_every_row_of_the_org_newest_first(watch: Watch) -> None:
    default = watch.mine.default_wg
    mine = [
        add(watch, "operation.accepted", watch.admin, wg=default),
        add(watch, "operation.failed", watch.member, wg=watch.hidden),
        add(watch, "hook.denied", watch.own, wg=watch.hidden),
    ]
    foreign = add(watch, "task.create", watch.other.founder, org=watch.other.id)
    found = rows(watch, watch.admin)
    assert seqs(found) == sorted(seqs(found), reverse=True)
    assert set(mine) <= set(seqs(found))
    assert foreign not in seqs(found)
    assert {row["org_id"] for row in found} == {watch.mine.id}
    assert any(row["action"].startswith("log.") for row in found)  # the org's own log appends
    first = next(row for row in found if row["seq"] == mine[0])
    assert first == {
        "seq": mine[0],
        "at": first["at"],
        "actor_id": watch.admin.id,
        "actor_kind": "user",
        "action": "operation.accepted",
        "result": "ok",
        "org_id": watch.mine.id,
        "wg_id": default,
        "task_id": None,
        "session_id": None,
        "device_id": None,
        "target_kind": "test",
        "target_id": "operation.accepted",
        "detail": valid_detail("operation.accepted"),
        "event_id": None,
    }


def test_a_member_sees_readable_workgroups_and_own_actions(watch: Watch) -> None:
    default, hidden = watch.mine.default_wg, watch.hidden
    readable = add(watch, "operation.accepted", watch.admin, wg=default)
    own_hidden = add(watch, "operation.failed", watch.member, wg=hidden)
    own_org = add(watch, "task.create", watch.member)
    foreign_hidden = add(watch, "hook.denied", watch.own, wg=hidden)
    foreign_org = add(watch, "task.close", watch.admin)
    found = seqs(rows(watch, watch.member))
    assert {readable, own_hidden, own_org} <= set(found)
    assert foreign_hidden not in found
    assert foreign_org not in found
    # the member's read itself is recorded before its answer (ADR-063 section 3): actions only here
    actions = [row for row in rows(watch, watch.admin) if not row["action"].startswith("read.")]
    assert seqs(actions)[:5] == [foreign_org, foreign_hidden, own_org, own_hidden, readable]


def test_a_revoked_grant_hides_the_workgroup_rows(watch: Watch) -> None:
    readable = add(watch, "operation.accepted", watch.admin, wg=watch.mine.default_wg)
    assert readable in seqs(rows(watch, watch.member))
    watch.desk.execute(
        "UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %s AND user_id = %s",
        watch.mine.default_wg,
        watch.member.id,
    )
    assert readable not in seqs(rows(watch, watch.member))


WRITTEN_MEANWHILE = """
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, target_id,
  detail, prev_hash, hash)
SELECT s.base + n, date_trunc('milliseconds', now()), %(actor)s, 'user', 'operation.accepted', 'ok', %(org)s, %(wg)s,
  %(task)s, %(session)s, 'operation.accepted', '{}', repeat('a', 64), repeat('b', 64)
  FROM (SELECT max(seq) AS base FROM hub.audit) s, generate_series(1, 1000) n RETURNING seq
"""


@pytest.mark.parametrize("limit", [{}, {"limit": "2"}])
@pytest.mark.parametrize("asked", ["", "target", "action", "task", "session", "wg", "from"])
def test_a_right_withdrawn_during_a_request_shows_in_no_cursor(
    watch: Watch,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    asked: str,
    limit: dict[str, str],
) -> None:
    """The right is withdrawn between the request's look at the workgroups and its page, and others write 1,000 rows in
    the workgroup before it reads on: a request that ends after one step answers as of its beginning, whatever its
    filter, so neither a row nor the cursor names one written after."""
    default, found = watch.mine.default_wg, audit_query._workgroups
    task, session = watch.session(watch.own, default)
    before = [add(watch, "operation.accepted", watch.admin, wg=default, task=task, session=session) for _ in range(3)]
    monkeypatch.setattr(walk, "PAGE_SECONDS", 0)
    ids = {"actor": watch.admin.id, "org": watch.mine.id, "wg": default, "task": task, "session": session}
    withdrawn = list[int]()

    def workgroups(connection: Any, org: UUID, member: UUID) -> frozenset[UUID]:
        readable = found(connection, org, member)
        if not withdrawn:
            watch.desk.execute(
                "UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %s AND user_id = %s", default, watch.member.id
            )
            withdrawn.extend(row[0] for row in owner.execute(WRITTEN_MEANWHILE, ids).fetchall())
        return readable

    monkeypatch.setattr(audit_query, "_workgroups", workgroups)
    values = {
        "target": "operation.accepted",
        "action": "operation.accepted",
        "task": task,
        "session": session,
        "wg": default,
        "from": format_time(watch.now() - timedelta(days=1)),
    }
    params = {**limit, **({asked: values[asked]} if asked else {})}
    page = watch.member.browser.get(f"/v1/orgs/{watch.mine.id}/audit", params=params).json()
    assert len(withdrawn) == 1000
    assert max(before) in seqs(page["rows"])
    assert max(seqs(page["rows"])) < min(withdrawn)
    assert page["next_before"] is None or decode_before(page["next_before"]) < min(withdrawn)


def test_filters(watch: Watch) -> None:
    default = watch.mine.default_wg
    task, session = watch.session(watch.own, default)
    accepted = add(watch, "operation.accepted", watch.own, wg=default, task=task, session=session)
    failed = add(watch, "operation.failed", watch.member, wg=watch.hidden)
    other_task = add(watch, "task.create", watch.member, wg=default, task=new_id())
    assert seqs(rows(watch, watch.admin, action="operation.accepted")) == [accepted]
    assert seqs(rows(watch, watch.admin, action="operation")) == [failed, accepted]
    assert seqs(rows(watch, watch.admin, action="operation.accept")) == []
    assert seqs(rows(watch, watch.admin, action="operation.accepted.more")) == []
    assert seqs(rows(watch, watch.admin, actor=watch.member.id, action="operation")) == [failed]
    assert seqs(rows(watch, watch.admin, task=task)) == [accepted]
    assert seqs(rows(watch, watch.admin, session=session)) == [accepted]
    assert seqs(rows(watch, watch.admin, wg=watch.hidden, action="operation")) == [failed]
    assert seqs(rows(watch, watch.member, wg=default, action="task")) == [other_task]
    assert seqs(rows(watch, watch.member, wg=watch.hidden)) == [failed]


def test_the_time_window(watch: Watch) -> None:
    """`from`/`to` are applied in SQL (rule E-58), both inclusive to the millisecond a row's `at` is shown with."""
    base = watch.now().replace(microsecond=0) - timedelta(hours=1)
    ms = timedelta(milliseconds=1)
    early = add(watch, "operation.received", watch.admin, at=base - ms)
    start = add(watch, "operation.accepted", watch.admin, at=base)
    # stored with microseconds, shown as ...:01.999: inside `to` = ...:01.999
    end = add(watch, "operation.executing", watch.admin, at=base + timedelta(seconds=1, microseconds=999_600))
    late = add(watch, "operation.succeeded", watch.admin, at=base + timedelta(seconds=2))
    window = {"from": format_time(base), "to": format_time(base + timedelta(seconds=1, milliseconds=999))}
    assert seqs(rows(watch, watch.admin, action="operation", **window)) == [end, start]
    assert seqs(rows(watch, watch.admin, action="operation", **{"from": window["from"]})) == [late, end, start]
    assert seqs(rows(watch, watch.admin, action="operation", to=window["to"])) == [end, start, early]
    # combined with the other filters and with paging
    assert seqs(rows(watch, watch.admin, action="operation.executing", **window)) == [end]
    path = f"/v1/orgs/{watch.mine.id}/audit"
    first = watch.admin.browser.get(path, params={"limit": "1", "action": "operation", **window}).json()
    assert seqs(first["rows"]) == [end]
    params = {"limit": "1", "action": "operation", "before": first["next_before"], **window}
    second = watch.admin.browser.get(path, params=params).json()
    assert (seqs(second["rows"]), second["next_before"]) == ([start], None)
    # `from` after `to` matches nothing
    assert rows(watch, watch.admin, action="operation", **{"from": window["to"], "to": window["from"]}) == []
    # the last millisecond a time can name bounds nothing (its end of millisecond cannot be written)
    last = "9999-12-31T23:59:59.999Z"
    assert parse_window(None, last).before is None
    assert parse_window(None, "9999-12-31T23:59:59.998Z").before is not None
    assert seqs(rows(watch, watch.admin, action="operation", to=last)) == [late, end, start, early]
    assert seqs(rows(watch, watch.admin, action="operation", **{"from": window["from"], "to": last})) == [
        late,
        end,
        start,
    ]
    assert watch.admin.browser.get("/v1/me/audit", params={"to": last}).status_code == 200
    # a member sees the window of the rows the member may read
    hidden = add(watch, "operation.failed", watch.own, wg=watch.hidden, at=base)
    assert hidden in seqs(rows(watch, watch.admin, action="operation", **window))
    assert hidden not in seqs(rows(watch, watch.member, action="operation", **window))


class Recording:
    """A connection that records the statements it runs."""

    def __init__(self, connection: Any) -> None:
        self.connection, self.statements = connection, list[str]()

    def execute(self, statement: str, params: Any = None) -> Any:
        self.statements.append(statement)
        return self.connection.execute(statement, params)

    def transaction(self) -> Any:
        return self.connection.transaction()


HISTORY = "pr.merge_request"


def history(watch: Watch, who: Actor, **query: str) -> tuple[list[int], Any]:
    """The rows and the `total` of the history whose target `add` names after its action."""
    params = {"action": HISTORY, "target": HISTORY, **query}
    response = who.browser.get(f"/v1/orgs/{watch.mine.id}/audit", params=params)
    assert response.status_code == 200, response.text
    return seqs(response.json()["rows"]), response.json().get("total")


def test_the_history_of_a_merge_request_names_its_total(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """A page of the rows `pr.merge_request` of one target counts what its reader may read, whatever the cursor; no
    other request of the list names a total."""
    now, shown, hidden = watch.now(), watch.mine.default_wg, watch.hidden
    found = [add(watch, HISTORY, watch.admin, wg=shown, at=now - timedelta(hours=n)) for n in (3, 2, 1)]
    found.append(add(watch, HISTORY, watch.admin, wg=hidden))
    add(watch, HISTORY, watch.admin, org=watch.other.id)
    found.reverse()
    assert history(watch, watch.admin, limit="2") == (found[:2], 4)
    assert history(watch, watch.admin, limit="2", before=encode_before(found[1])) == (found[2:], 4)
    assert history(watch, watch.admin, limit="2", before=encode_before(found[-1])) == ([], 4)
    assert history(watch, watch.member, limit="2") == (found[1:3], 3)  # nothing of a workgroup the member does not read
    assert history(watch, watch.admin, limit="1", wg=hidden) == (found[:1], 1)
    assert history(watch, watch.admin, limit="1", wg=new_id()) == ([], 0)
    since = format_time(now - timedelta(hours=2))
    assert history(watch, watch.admin, limit="1", **{"from": since}) == (found[:1], 3)
    ended = {"from": format_time(now), "to": since}
    assert history(watch, watch.admin, limit="1", **ended) == ([], 0)
    assert history(watch, watch.admin) == (found, None)
    assert history(watch, watch.admin, limit="9", actor=watch.admin.id) == (found, None)
    assert history(watch, watch.admin, limit="9", action="pr") == (found, None)
    monkeypatch.setattr("agent_hub.audit.query.HISTORY_MAX", 2)
    assert history(watch, watch.admin, limit="1") == (found[:1], 3)


def test_the_total_of_a_history_counts_only_what_a_member_reads(watch: Watch) -> None:
    """Of the rows of one history a member counts those of readable workgroups and the member's own, each once, on every
    page."""
    shown, hidden = watch.mine.default_wg, watch.hidden
    readable = add(watch, HISTORY, watch.admin, wg=shown)
    foreign = add(watch, HISTORY, watch.admin, wg=hidden)
    placeless = add(watch, HISTORY, watch.member)
    own = add(watch, HISTORY, watch.member, wg=hidden)
    both = add(watch, HISTORY, watch.member, wg=shown)
    newest = add(watch, HISTORY, watch.admin, wg=hidden)
    assert history(watch, watch.member, limit="1") == ([both], 4)
    assert history(watch, watch.member, limit="1", before=encode_before(both)) == ([own], 4)
    assert history(watch, watch.member, limit="9") == ([both, own, placeless, readable], 4)
    assert history(watch, watch.member, limit="9", wg=hidden) == ([own], 1)
    assert history(watch, watch.member, limit="9", wg=shown) == ([both, readable], 2)
    assert history(watch, watch.admin, limit="9") == ([newest, both, own, placeless, foreign, readable], 6)


def test_a_history_too_long_to_count_names_no_total(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """The count reads at most `HISTORY_SCAN` rows; when they do not settle the total, none is named. Rows a member may
    not read never take the member's total away."""
    rows = [add(watch, HISTORY, watch.admin, wg=wg) for wg in (watch.mine.default_wg, watch.hidden, watch.hidden)]
    monkeypatch.setattr("agent_hub.audit.query.HISTORY_SCAN", 3)
    assert history(watch, watch.member, limit="9") == (rows[:1], 1)
    assert history(watch, watch.admin, limit="9") == (rows[::-1], 3)
    monkeypatch.setattr("agent_hub.audit.query.HISTORY_SCAN", 1)
    assert history(watch, watch.member, limit="9") == (rows[:1], 1)
    assert history(watch, watch.admin, limit="9") == (rows[::-1], None)
    own = add(watch, HISTORY, watch.member, wg=watch.hidden)
    assert history(watch, watch.member, limit="9") == ([own, rows[0]], None)
    monkeypatch.setattr("agent_hub.audit.query.HISTORY_SCAN", 2)
    assert history(watch, watch.member, limit="9") == ([own, rows[0]], 2)
    monkeypatch.setattr("agent_hub.audit.query.HISTORY_MAX", 1)
    assert history(watch, watch.member, limit="9") == ([own, rows[0]], 2)
    assert history(watch, watch.admin, limit="9") == ([own, *rows[::-1]], 2)


def test_a_target_of_rows_a_member_may_not_read_answers_like_an_unknown_one(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More rows of the target than a page looks at, without a workgroup or in one the member does not read: the
    member's page is empty and at its end, and a history of them has the total 0."""
    monkeypatch.setattr("agent_hub.audit.query.TARGET_SCAN", 2)
    monkeypatch.setattr("agent_hub.audit.query.HISTORY_SCAN", 2)
    for wg in (None, watch.hidden) * 3:
        add(watch, HISTORY, watch.admin, wg=wg)
    for query in ({}, {"action": HISTORY}, {"action": "pr"}, {"wg": watch.hidden}, {"wg": watch.mine.default_wg}):
        answers = []
        for target in (HISTORY, "no such target"):
            params = {"target": target, "limit": "9", **query}
            response = watch.member.browser.get(f"/v1/orgs/{watch.mine.id}/audit", params=params)
            assert response.status_code == 200, response.text
            answers.append(response.json())
        assert answers[0] == answers[1], query
        assert (answers[0]["rows"], answers[0]["next_before"]) == ([], None)
        assert answers[0].get("total") == (0 if query == {"action": HISTORY} else None)


LONG_HISTORY = f"""
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, wg_id, target_kind, target_id, detail, prev_hash,
  hash)
SELECT s.base + n, date_trunc('milliseconds', now()), 'user', '{HISTORY}', 'ok', %(org)s::uuid, %(wg)s::uuid, 'test',
  '{HISTORY}', '{{}}'::jsonb, repeat('a', 64), repeat('b', 64)
  FROM (SELECT max(seq) AS base FROM hub.audit) s, generate_series(1, %(rows)s::integer) n
"""
"""More rows of the history, after the chain's newest row: the hub records the reads of the test there as well."""


def test_the_total_of_a_history_stops_at_a_thousand_and_after_five_thousand_rows(
    watch: Watch, owner: psycopg.Connection[Any]
) -> None:
    """With both bounds as they are: 1,000 rows are counted, one more reads as 1,001 however many there are, and a
    member who reads 1,000 of them gets that total however many others there are."""
    wg = watch.mine.default_wg
    for more, admin, member in ((1000, 1000, 1000), (1, 1001, 1000), (3999, 1001, 1000), (1, 1001, 1000)):
        owner.execute(LONG_HISTORY, {"org": watch.mine.id, "wg": wg, "rows": more})
        assert history(watch, watch.admin, limit="1")[1] == admin
        assert history(watch, watch.member, limit="1")[1] == member
        wg = watch.hidden  # the member reads the first thousand alone


def test_the_total_of_a_history_reads_its_index_alone(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """The count never reads a row from the table, whatever the reader and the filters (`history_count`,
    `agent_hub.audit.walk.count_statement`). The history is a fifth of the audit: in a table of a few pages that holds
    nothing else, reading all of it is the cheapest plan."""
    for _ in range(300):
        add(watch, HISTORY, watch.admin, wg=watch.mine.default_wg)
        for _ in range(4):
            add(watch, "operation.accepted", watch.admin)
    _vacuum(owner, "hub.audit")
    org, start = UUID(watch.mine.id), format_time(watch.now() - timedelta(days=1))
    reader = (UUID(watch.member.id), frozenset({UUID(watch.mine.default_wg)}))

    def scans(statement: str, params: Any, prepare: str = "SELECT 1") -> list[str]:
        """The scans of the audit in the plan of a statement run behind `prepare`."""
        with watch.hub.pool.connection() as connection, connection.transaction():
            connection.execute(prepare)
            rows = connection.execute(f"EXPLAIN (ANALYZE) {statement}", params).fetchall()
        lines = [str(line[0]) for line in rows]
        found = [line.split("->")[-1].split(" on audit")[0].strip() for line in lines if " on audit" in line]
        read = "\n".join(lines)
        # all by the organization and the target: by less the count would read other histories too
        assert len(re.findall(r"Index Cond: .*org_id = .*target_id [>=]", read)) == len(found), read
        assert re.findall(r"Heap Fetches: (\d+)", read) == ["0"] * len(found), read  # as run, not only as planned
        return found

    for extra in ({}, {"wg": UUID(watch.mine.default_wg)}):
        for window in (EVERY_TIME, parse_window(start, None)):
            filters: dict[str, Any] = {"action": HISTORY, "target": HISTORY, **extra}
            admin = scans(*history_count(org, filters=filters, window=window))
            assert admin == ["Index Only Scan using audit_merge_history"] * 2
            asked = walk.Asked(org, filters, window.since, window.before, [], [], reader)
            with watch.hub.pool.connection() as connection:
                run = walk.narrow_run(connection, asked, "target")
            assert run is not None
            member = scans(*walk.count_statement(asked, run, 5000, 1000), walk.PINNED)
            own = ["Index Only Scan using audit_own_target"] * (0 if extra else 1)
            assert sorted(member) == ["Index Only Scan using audit_org_target_wg", *own]


def test_from_after_to_is_answered_without_a_query(watch: Watch) -> None:
    """An empty window reads no audit row; the rights and the cursor are still checked first."""
    add(watch, "operation.accepted", watch.admin, at=watch.now() - timedelta(minutes=5))
    later, earlier = format_time(watch.now()), format_time(watch.now() - timedelta(hours=1))
    empty = parse_window(later, earlier)
    assert empty.empty
    assert not parse_window(earlier, later).empty
    assert not parse_window(None, earlier).empty
    assert not parse_window(later, None).empty
    with watch.hub.pool.connection() as connection:
        recording: Any = Recording(connection)
        page = list_audit(
            recording,
            UUID(watch.mine.id),
            UUID(watch.admin.id),
            filters={},
            before=None,
            limit=50,
            window=empty,
            key=KEY,
        )
        assert page == {"rows": [], "next_before": None, "actors": {}}
        assert not any("FROM hub.audit" in statement for statement in recording.statements)
        account: Any = Recording(connection)
        assert list_account_audit(account, UUID(watch.admin.id), before=None, limit=50, window=empty) == {
            "rows": [],
            "next_before": None,
        }
        assert account.statements == []
        with pytest.raises(HubError):  # a malformed cursor is refused also for an empty window
            list_account_audit(account, UUID(watch.admin.id), before="abc", limit=50, window=empty)
    # through the routes as well
    assert rows(watch, watch.admin, **{"from": later, "to": earlier}) == []
    response = watch.admin.browser.get("/v1/me/audit", params={"from": later, "to": earlier})
    assert response.json() == {"rows": [], "next_before": None}


def plan(watch: Watch, owner: psycopg.Connection[Any], clauses: list[str], params: list[Any]) -> str:
    """The plan of a page of `hub.audit` with `clauses` and a one-minute window 30 days back, on the statistics of the
    rows written so far (`ANALYZE` needs the owner of the table)."""
    owner.execute("ANALYZE hub.audit")
    start = watch.now() - timedelta(days=30)
    window = parse_window(format_time(start), format_time(start + timedelta(minutes=1)))
    window.apply(clauses, params)
    with watch.hub.pool.connection() as connection, connection.transaction():
        return "\n".join(
            str(line[0])
            for line in connection.execute(
                f"EXPLAIN SELECT seq FROM hub.audit WHERE {' AND '.join(clauses)} ORDER BY seq DESC LIMIT 51", params
            ).fetchall()
        )


def test_the_time_window_has_its_indexes(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """A window in the past is found by `at` (migration 0084_audit_time_window), not by walking every newer row."""
    now = watch.now()
    for hour in range(24 * 60, 0, -1):  # sixty days of the org's audit, one row an hour
        add(watch, "operation.accepted", watch.admin, at=now - timedelta(hours=hour))
    found = plan(watch, owner, ["org_id = %s"], [UUID(watch.mine.id)])
    assert "audit_org_at" in found, found


def account_plans(
    watch: Watch,
    user: UUID,
    *,
    cursor: int | None = None,
    window: Window = EVERY_TIME,
    counted: bool = True,
    oldest: bool = False,
) -> tuple[str, str, int]:
    """The plans of the two statements of a page of the account audit, each run as the hub runs it, and the number of
    the page's rows. The second is explained as a prepared statement: only so `EXPLAIN` shows the generic plan the hub
    runs it with (`READ_AHEAD`)."""
    statement, params = account_statement(user, cursor=cursor, limit=10, window=window, counted=counted, oldest=oldest)
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute(NO_JIT)
        found = connection.execute(f"EXPLAIN (ANALYZE, TIMING OFF) {statement}", params).fetchall()
        keys = connection.execute(statement, params).fetchall()
        keys = (tally.split(keys)[1] if counted else keys)[:10]
        assert keys
        rows, values = account_rows_statement(user, keys, oldest=oldest)
        connection.execute(READ_AHEAD)
        connection.execute("SET LOCAL enable_seqscan = off")  # the audit of this test is small
        *parts, end = rows.split("%s")
        numbered = "".join(f"{part}${n}" for n, part in enumerate(parts, 1)) + end
        connection.execute(f"PREPARE account_rows AS {numbered}")
        try:
            given = sql.SQL(", ").join(sql.Literal(value) for value in values)
            read = connection.execute(
                sql.SQL("EXPLAIN (ANALYZE, TIMING OFF) EXECUTE account_rows ({})").format(given)
            ).fetchall()
        finally:
            connection.execute("DEALLOCATE account_rows")
    return "\n".join(str(line[0]) for line in found), "\n".join(str(line[0]) for line in read), len(keys)


ACCOUNT_INDEXES = {
    "audit_account_own",
    "audit_account_own_month",
    "audit_account_agent",
    "audit_account_agent_month",
}


def test_the_account_audit_reads_its_indexes_and_the_rows_of_its_page(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rows of the account audit are found from the entries of its four indexes alone, and those of the page are
    read from the table in one bitmap scan, each by the entry that found it, whatever the window, the cursor and the
    number of the account's rows: no plan walks the audit of everyone (`account_statement`,
    `account_rows_statement`). Every page is all-visible before (`_vacuum`): with a few that are not, an index-only scan
    seems dearer and the plan of a short window takes `audit_actor_at` instead."""
    now = watch.now()
    user = UUID(watch.admin.id)
    agent = stored_agent(watch.hub, user).agent_id
    for hour in range(24 * 60, 0, -1):  # sixty days of the user's account audit and of the agent, one row an hour each
        add(watch, "auth.login", watch.admin, account=True, at=now - timedelta(hours=hour))
        add(watch, "operation.accepted", watch.admin, at=now - timedelta(hours=hour), agent=agent)
    _vacuum(owner, "hub.audit")
    start = now - timedelta(days=30)
    past = parse_window(format_time(start), format_time(start + timedelta(minutes=1)))
    ended = parse_window(None, format_time(start))
    newest = watch.world.rows("SELECT max(seq) FROM hub.audit")[0][0]
    for bound, oldest in ((tally.TOTAL_MAX, False), (5, False), (5, True)):
        monkeypatch.setattr(tally, "TOTAL_MAX", bound)
        for window in (EVERY_TIME, past, ended):
            # with the oldest first a cursor names a row before the page, never the newest of all
            places = (None, 1, newest // 4) if oldest else (None, newest, newest // 2)
            for cursor in places[:2] if window is past else places:
                found, read, count = account_plans(watch, user, cursor=cursor, window=window, oldest=oldest)
                assert set(re.findall(r"(?:using|Index Scan on) (audit_\w+)", found)) == ACCOUNT_INDEXES, found
                assert re.search(r"(?<!Only )Scan (?:Backward )?(?:using \w+ )?on audit\b", found) is None, found
                used = re.findall(r"(?:using|Index Scan on) (audit_\w+)", read)
                assert len(used) == count, read
                assert set(used) <= ACCOUNT_INDEXES, read
                assert count == 1 or read.count("Bitmap Heap Scan on audit") == 1, read


def test_the_account_audit_counts_only_when_the_total_is_asked_for(watch: Watch) -> None:
    """A request without `before` and `limit` names no `total`, so nothing is counted for it."""
    user = UUID(watch.member.id)
    seq = add(watch, "auth.login", watch.member, account=True)
    with watch.hub.pool.connection() as connection:
        for counted in (False, True):
            recording: Any = Recording(connection)
            page = list_account_audit(recording, user, before=None, limit=10, window=EVERY_TIME, counted=counted)
            assert seq in seqs(page["rows"])
            assert ("total" in page) == counted
            assert any("AS total" in statement for statement in recording.statements) == counted


ACCOUNT_DEFINITION = f"""
SELECT seq FROM hub.audit
WHERE ((actor_id = %(user)s AND org_id IS NULL)
    OR agent_id = ANY(ARRAY(SELECT id FROM hub.agent WHERE user_id = %(user)s))) AND {HIDDEN}
  AND (%(since)s::timestamptz IS NULL OR at >= %(since)s) AND (%(until)s::timestamptz IS NULL OR at < %(until)s)
"""
"""The rows of the account audit as they are defined (03-api.md, KOR-24), without a thought for their cost."""


def test_the_account_audit_answers_what_its_definition_names(watch: Watch) -> None:
    """Every page and total equals the one of the plain definition, for windows, cursors and limits drawn at random. The
    time of a row does not follow its place in the chain: a row that waited (`agent_hub.audit.readwait`) is older than
    its neighbours, here by up to nine days; a row the user wrote outside any org is the user's whatever its agent."""
    draw = Random(2850)
    user = UUID(watch.member.id)
    mine = [stored_agent(watch.hub, user).agent_id for _ in range(3)]
    stranger = stored_agent(watch.hub).agent_id
    base = watch.now().replace(microsecond=0) - timedelta(days=10)
    for number in range(240):
        at = base + timedelta(hours=number, microseconds=draw.randrange(10**6))
        if number % 7 == 0:
            at -= timedelta(seconds=draw.randrange(9 * 86400))
        writer = draw.choice([None, None, *mine, stranger])
        outside = draw.random() < 0.7
        who = watch.admin if draw.random() < 0.2 else watch.member
        if draw.random() < 0.1:
            add(watch, "task.rank", who, account=outside, at=at, agent=writer, cause="spread")
        else:
            add(watch, "auth.login", who, account=outside, at=at, agent=writer)
    filled = 0
    with watch.hub.pool.connection() as connection:
        newest = connection.execute("SELECT max(seq) FROM hub.audit").fetchone()
        assert newest is not None
        for _ in range(300):
            ends = sorted(base + timedelta(seconds=draw.randrange(-10 * 86400, 11 * 86400)) for _ in range(2))
            if draw.random() < 0.3:  # the very start of a day or a month, where the periods a window is read by change
                ends[1] = ends[1].replace(day=draw.choice([1, ends[1].day]), hour=0, minute=0, second=0)
            window = Window(draw.choice([None, ends[0]]), draw.choice([None, ends[1]]))
            if window.empty:
                continue
            cursor, limit = draw.choice([None, draw.randint(1, newest[0] + 1)]), draw.choice([1, 3, 10, 200])
            values = {"user": user, "since": window.since, "until": window.before}
            defined = connection.execute(f"{ACCOUNT_DEFINITION} ORDER BY seq DESC", values).fetchall()
            every = [int(record[0]) for record in defined]
            for oldest in (False, True):  # the same rows the other way round (LISTS-VIEWS)
                listed = every[::-1] if oldest else every
                behind = [seq for seq in listed if cursor is None or (seq > cursor if oldest else seq < cursor)]
                sort = "oldest" if oldest else None
                view = account_view(sort, window)
                before = None if cursor is None else encode_before(cursor, view=view)
                page = list_account_audit(
                    connection, user, before=before, limit=limit, window=window, counted=True, sort=sort
                )
                drawn = (window, cursor, limit, oldest)
                assert seqs(page["rows"]) == behind[:limit], drawn
                assert page["total"] == len(every), drawn
                following = encode_before(behind[limit - 1], view=view) if len(behind) > limit else None
                assert page["next_before"] == following, drawn
                filled += len(behind) > limit
    assert filled > 100  # the draw holds pages that go on, not only short ones


def test_the_account_audit_is_read_oldest_first_page_by_page(watch: Watch) -> None:
    """LISTS-VIEWS: `sort` asks for a page with its total; a cursor belongs to its order and its time window, and
    `credential` has no order."""
    base = watch.now().replace(microsecond=0) - timedelta(hours=1)
    mine = [add(watch, "auth.login", watch.member, account=True, at=base + timedelta(minutes=n)) for n in range(5)]
    span = {"from": format_time(base), "to": format_time(base + timedelta(minutes=5))}
    browser = watch.member.browser
    whole = browser.get("/v1/me/audit", params={**span, "sort": "oldest"}).json()
    assert (seqs(whole["rows"]), whole["total"], whole["next_before"]) == (mine, 5, None)
    first = browser.get("/v1/me/audit", params={**span, "sort": "oldest", "limit": "3"}).json()
    asked = {**span, "sort": "oldest", "limit": "3", "before": first["next_before"]}
    rest = browser.get("/v1/me/audit", params=asked).json()
    assert (seqs(first["rows"]), seqs(rest["rows"]), rest["next_before"]) == (mine[:3], mine[3:], None)
    named = browser.get("/v1/me/audit", params={**span, "sort": "newest", "limit": "3"}).json()
    unnamed = browser.get("/v1/me/audit", params={**span, "limit": "3"}).json()
    assert {**named, "next_before": None} == {**unnamed, "next_before": None}
    # without `sort` the cursor is the one clients before the order hold; both go on behind the same row
    assert unnamed["next_before"] == encode_before(mine[2])
    for more, page in (({"sort": "newest"}, named), ({}, unnamed)):
        behind = browser.get("/v1/me/audit", params={**span, **more, "before": page["next_before"]}).json()
        assert (seqs(behind["rows"]), behind["next_before"]) == (mine[1::-1], None)
    # every order a request names is in its cursor, also the list's own one over every time
    assert account_view(None, Window()) == ""
    assert len({account_view(sort, one) for sort in ("newest", "oldest") for one in (Window(), Window(base))}) == 4
    newest = browser.get("/v1/me/audit", params={"sort": "newest", "limit": "1"}).json()
    asked = {"sort": "newest", "limit": "1", "before": newest["next_before"]}
    assert seqs(browser.get("/v1/me/audit", params=asked).json()["rows"]) < seqs(newest["rows"])
    record = "01a2c534-be37-7903-9b2b-5244528124aa"
    shorter = {**span, "to": format_time(base + timedelta(minutes=4))}
    for query, pointer in (
        ({"sort": "action"}, "/sort"),
        ({"sort": "oldest", "credential": record}, "/sort"),
        ({**span, "sort": "newest", "before": first["next_before"]}, "/before"),
        ({**span, "before": first["next_before"]}, "/before"),
        ({**span, "sort": "oldest", "before": named["next_before"]}, "/before"),
        # another time window, and none
        ({**shorter, "sort": "oldest", "before": first["next_before"]}, "/before"),
        ({"from": span["from"], "sort": "oldest", "before": first["next_before"]}, "/before"),
        ({"sort": "oldest", "before": first["next_before"]}, "/before"),
        ({**shorter, "sort": "newest", "before": named["next_before"]}, "/before"),
        ({"sort": "newest", "before": named["next_before"]}, "/before"),
        ({**span, "sort": "newest", "before": unnamed["next_before"]}, "/before"),
        # a cursor without `sort` does not say of which window it is: taken here, it would skip the newer rows silently
        ({"sort": "newest", "before": unnamed["next_before"]}, "/before"),
        ({"sort": "oldest", "before": unnamed["next_before"]}, "/before"),
    ):
        response = browser.get("/v1/me/audit", params=query, extensions={"contract": False})
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": [pointer]}), query


def test_the_account_audit_names_the_total_of_what_it_lists(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """`total` is the number of the rows every page together lists: the user's own rows outside any org and every row of
    the user's agents, each once, without the spread rows no list answers and without anyone else's."""
    base = watch.now().replace(microsecond=0) - timedelta(hours=1)
    user = UUID(watch.member.id)
    agent = stored_agent(watch.hub, user).agent_id
    stranger = stored_agent(watch.hub).agent_id
    mine: list[int] = []
    for minute in range(3):
        at = base + timedelta(minutes=minute)
        mine += [
            add(watch, "auth.login", watch.member, account=True, at=at),
            add(watch, "auth.login", watch.member, account=True, at=at, agent=agent),  # both sets would hold it
            add(watch, "operation.accepted", watch.member, at=at, agent=agent),
        ]
        add(watch, "operation.accepted", watch.member, at=at)  # an org's row the user wrote without an agent
        add(watch, "operation.accepted", watch.admin, at=at, agent=stranger)
        add(watch, "auth.login", watch.admin, account=True, at=at)
        for hidden in (None, agent):
            add(watch, "task.rank", watch.member, account=hidden is None, at=at, agent=hidden, cause="spread")
    span = {"from": format_time(base), "to": format_time(base + timedelta(minutes=3))}

    def pages(limit: int, **query: str) -> tuple[list[int], set[int]]:
        found, named, before = list[int](), set[int](), None
        while True:
            params = {"limit": str(limit), **query, **({} if before is None else {"before": before})}
            page = watch.member.browser.get("/v1/me/audit", params=params).json()
            found += seqs(page["rows"])
            named.add(page["total"])
            before = page["next_before"]
            if before is None:
                return found, named

    newest = sorted(mine, reverse=True)
    assert pages(4, **span) == (newest, {9})
    assert pages(9, **span) == (newest, {9})
    assert pages(2, **{**span, "to": format_time(base)}) == (newest[-3:], {3})
    assert "total" not in watch.member.browser.get("/v1/me/audit", params=span).json()
    later, earlier = span["to"], span["from"]
    none = watch.member.browser.get("/v1/me/audit", params={"from": later, "to": earlier, "limit": "1"}).json()
    assert none == {"rows": [], "next_before": None, "total": 0}
    for bound in (1, 4, 8, 9):  # an account with more rows than the bound: the same pages, `total` one above it
        monkeypatch.setattr(tally, "TOTAL_MAX", bound)
        assert pages(4, **span) == (newest, {min(bound + 1, 9)})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("before", ""),
        ("before", "abc"),
        ("limit", ""),
        ("limit", "0"),
        ("limit", "201"),
        pytest.param("limit", "1" * 4301, id="more digits than Python converts"),
    ],
)
def test_a_malformed_page_of_the_account_audit_is_refused(watch: Watch, name: str, value: str) -> None:
    response = watch.member.browser.get("/v1/me/audit", params={name: value}, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_the_time_window_of_the_account_audit(watch: Watch) -> None:
    base = watch.now().replace(microsecond=0) - timedelta(hours=1)
    before = add(watch, "auth.login", watch.admin, account=True, at=base - timedelta(seconds=1))
    inside = add(watch, "auth.login", watch.admin, account=True, at=base)
    after = add(watch, "auth.login", watch.admin, account=True, at=base + timedelta(seconds=1))

    def mine(**query: str) -> list[int]:
        response = watch.admin.browser.get("/v1/me/audit", params={"limit": "200", **query})
        assert response.status_code == 200, response.text
        return [seq for seq in seqs(response.json()["rows"]) if seq in (before, inside, after)]

    assert mine() == [after, inside, before]
    assert mine(**{"from": format_time(base), "to": format_time(base)}) == [inside]
    assert mine(**{"from": format_time(base)}) == [after, inside]
    assert mine(to=format_time(base)) == [inside, before]
    for query, pointer in (({"from": "now"}, "/from"), ({"to": "2026-11-21T12:00:00Z"}, "/to")):
        response = watch.admin.browser.get("/v1/me/audit", params=query, extensions={"contract": False})
        assert (response.status_code, response.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": [pointer]}},
        )


def test_the_account_audit_answers_at_both_ends_of_the_calendar(watch: Watch) -> None:
    """A window that begins in the last month a date can name or ends in the first one holds no whole month: it answers
    the rows of its days, here none, and is no error. The row at the end of the calendar is another user's, so no window
    asks for every month between it and a row of today."""
    other = watch.world.user()
    seq = add(watch, "auth.login", watch.member, account=True, at=watch.now())
    late = add(watch, "auth.login", other, account=True, at=datetime(9999, 12, 15, tzinfo=UTC))
    start, end = "0001-01-01T00:00:00.000Z", "9999-12-31T23:59:59.999Z"

    def answer(actor: Actor, /, **query: str) -> dict[str, Any]:
        response = actor.browser.get("/v1/me/audit", params=query)
        assert response.status_code == 200, response.text
        return dict(response.json())

    empty: list[dict[str, str]] = [
        {"from": "9999-12-16T00:00:00.000Z"},
        {"from": end},
        {"from": end, "to": end},
        {"to": start},
        {"to": "0001-01-31T23:59:59.999Z"},
        {"from": start, "to": start},
        {"from": start, "to": "0001-01-31T23:59:59.999Z"},
        {"to": "0001-02-28T23:59:59.999Z"},  # the month before can be named: one whole month
    ]
    for window in empty:
        assert answer(watch.member, **window) == {"rows": [], "next_before": None}, window
        page = answer(watch.member, **window, limit="10")
        assert page == {"rows": [], "next_before": None, "total": 0}, window
    for first in ("9999-12-01T00:00:00.000Z", "9999-11-30T23:59:59.999Z"):
        page = answer(other, **{"from": first, "limit": "10"})
        assert (seqs(page["rows"]), page["next_before"], page["total"]) == ([late], None, 1), first
        assert seqs(answer(other, **{"from": first})["rows"]) == [late], first
    for whole in ({"from": start}, {"from": start, "to": end}, {"to": end}):
        found = seqs(answer(watch.member, **whole, limit="200")["rows"])
        assert seq in found, whole
        assert late not in found, whole


def version(watch: Watch, owner: Actor, record: str, number: int, *, agent: UUID | None = None, **other: Any) -> int:
    """The account's row of version `number` of the credential record `record`; `other` replaces fields; its `seq`."""
    row = AuditRow(
        at=watch.now(),
        actor_kind="user",
        actor_id=UUID(owner.id),
        action="credential.put",
        result="ok",
        target_kind="credential",
        target_id=record,
        detail={"kind": "orchestrator_state", "version": number, "owner_kind": "user"},
        agent_id=agent,
    )
    with watch.hub.pool.connection() as connection:
        return append_audit(connection, replace(row, **other)).seq


def test_the_versions_of_one_credential(watch: Watch) -> None:
    """`credential` lists the rows `credential.put` of one own record, newest first and in pages: no other record, no
    other action, no row of an organization and nothing of another person's record."""
    record, other = new_id(), new_id()
    agent = stored_agent(watch.hub, UUID(watch.admin.id)).agent_id
    written = [
        version(watch, watch.admin, record, number, agent=agent if number == 3 else None) for number in range(1, 6)
    ]
    version(watch, watch.admin, other, 1)
    version(watch, watch.admin, record, 6, action="credential.delete")
    version(
        watch,
        watch.admin,
        record,
        7,
        org_id=UUID(watch.mine.id),
        detail={"kind": "github", "version": 7, "owner_kind": "org"},
    )
    client = watch.admin.browser

    def page(**query: str) -> tuple[list[int], str | None]:
        response = client.get("/v1/me/audit", params={"credential": record, **query})
        assert response.status_code == 200, response.text
        return seqs(response.json()["rows"]), response.json()["next_before"]

    assert page() == (written[::-1], None)
    first, cursor = page(limit="2")
    assert first == written[:2:-1]
    assert cursor is not None
    second, cursor = page(limit="2", before=cursor)
    assert second == written[2:0:-1]
    assert cursor is not None
    assert page(limit="2", before=cursor) == ([written[0]], None)
    named = client.get("/v1/me/audit", params={"credential": record}).json()["rows"][2]
    assert (named["agent_id"], named["detail"]["version"]) == (str(agent), 3)
    foreign = watch.member.browser.get("/v1/me/audit", params={"credential": record}).json()
    assert foreign == {"rows": [], "next_before": None}


@pytest.mark.parametrize("name", ["from", "to"])
def test_the_versions_of_a_credential_take_no_time_window(watch: Watch, name: str) -> None:
    query = {"credential": new_id(), name: format_time(watch.now())}
    response = watch.admin.browser.get("/v1/me/audit", params=query, extensions={"contract": False})
    refused = {"error": "request_invalid", "detail": {"pointers": ["/credential"]}}
    assert (response.status_code, response.json()) == (400, refused)


@pytest.mark.parametrize("text", ["", "nope", "01930014-0000-7000-8000-00000000001A"])
def test_a_malformed_credential_is_refused(watch: Watch, text: str) -> None:
    response = watch.admin.browser.get("/v1/me/audit", params={"credential": text}, extensions={"contract": False})
    refused = {"error": "request_invalid", "detail": {"pointers": ["/credential"]}}
    assert (response.status_code, response.json()) == (400, refused)


def test_the_versions_of_a_credential_have_their_index(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """A page is a range of `audit_account_credential` in its order, also when the account has many newer rows: no sort
    and no filter over the rows of the account. On this small table a bitmap scan of the same index and a sort of the
    record's own rows is as cheap, so it is off."""
    record = new_id()
    for number in range(1, 200):
        version(watch, watch.admin, record if number < 60 else new_id(), number)
    owner.execute("ANALYZE hub.audit")
    with watch.hub.pool.connection() as connection, connection.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            connection.execute(f"SET LOCAL {setting} = off")
        found = "\n".join(
            str(line[0])
            for line in connection.execute(
                f"EXPLAIN {CREDENTIAL_VERSIONS}", (UUID(watch.admin.id), record, -(SEQ_MAX + 1), 51)
            ).fetchall()
        )
    assert "Index Scan using audit_account_credential" in found, found
    assert "Sort" not in found, found
    assert "Filter" not in found, found


def test_paging(watch: Watch) -> None:
    added = [add(watch, "operation.accepted", watch.admin, wg=watch.mine.default_wg) for _ in range(5)]
    client = watch.admin.browser
    path = f"/v1/orgs/{watch.mine.id}/audit"
    first = client.get(path, params={"limit": "2", "action": "operation"}).json()
    assert seqs(first["rows"]) == added[:2:-1]
    second = client.get(path, params={"limit": "2", "action": "operation", "before": first["next_before"]}).json()
    assert seqs(second["rows"]) == added[2:0:-1]
    third = client.get(path, params={"limit": "2", "action": "operation", "before": second["next_before"]}).json()
    assert (seqs(third["rows"]), third["next_before"]) == ([added[0]], None)
    default = client.get(path).json()
    assert len(default["rows"]) == 50 or default["next_before"] is None


def test_the_audit_of_an_org_is_read_oldest_first_page_by_page(watch: Watch) -> None:
    """LISTS-VIEWS-DEVICES: a cursor belongs to its order, its filters and its time window, and names a place that is
    no `seq`; `target` has no order."""
    base = watch.now().replace(microsecond=0) - timedelta(hours=1)
    shown = watch.mine.default_wg
    added = [
        add(watch, "operation.accepted", watch.admin, wg=shown, at=base + timedelta(minutes=n)) for n in range(5)
    ]
    path = f"/v1/orgs/{watch.mine.id}/audit"
    asked = {"action": "operation", "from": format_time(base), "limit": "2"}
    for who in (watch.admin, watch.member):
        found, before = list[int](), dict[str, str]()
        for left in (3, 1, 0):
            page = who.browser.get(path, params={**asked, "sort": "oldest", **before}).json()
            found += seqs(page["rows"])
            assert (len(added) - len(found), page["next_before"] is None) == (left, not left)
            before = {"before": page["next_before"]}
        assert found == added
    client = watch.admin.browser
    oldest = client.get(path, params={**asked, "sort": "oldest"}).json()["next_before"]
    newest = client.get(path, params={**asked, "sort": "newest"}).json()
    unnamed = client.get(path, params=asked).json()
    assert newest["rows"] == unnamed["rows"]
    assert unnamed["next_before"] == encode_before(added[3])  # the cursor of before
    for query, pointer in (
        ({"sort": "action"}, "/sort"),
        ({"sort": "oldest", "target": "a target"}, "/sort"),
        ({**asked, "before": oldest}, "/before"),
        ({**asked, "sort": "newest", "before": oldest}, "/before"),
        ({**asked, "sort": "oldest", "before": newest["next_before"]}, "/before"),
        ({**asked, "sort": "newest", "before": unnamed["next_before"]}, "/before"),
        ({**asked, "action": "read", "sort": "oldest", "before": oldest}, "/before"),
        ({**asked, "wg": shown, "sort": "oldest", "before": oldest}, "/before"),
        ({"action": "operation", "sort": "oldest", "before": oldest}, "/before"),
    ):
        response = client.get(path, params=query, extensions={"contract": False})
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": [pointer]}), query


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ({"before": "abc"}, "/before"),
        ({"action": "Operation"}, "/action"),
        ({"action": "a" * 97}, "/action"),
        ({"actor": "nope"}, "/actor"),
        ({"task": "01930014-0000-7000-8000-00000000001A"}, "/task"),
        ({"session": "1"}, "/session"),
        ({"wg": ""}, "/wg"),
        ({"from": "yesterday"}, "/from"),
        ({"to": "2026-11-21T12:00:00Z"}, "/to"),
    ],
)
def test_invalid_queries(watch: Watch, query: dict[str, str], pointer: str) -> None:
    response = watch.admin.browser.get(f"/v1/orgs/{watch.mine.id}/audit", params=query, extensions={"contract": False})
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": [pointer]}},
    )


def test_limits_and_refusals(watch: Watch) -> None:
    for limit in ("0", "201", "01", "9" * 5000):
        response = watch.admin.browser.get(
            f"/v1/orgs/{watch.mine.id}/audit", params={"limit": limit}, extensions={"contract": False}
        )
        assert response.status_code == 400
    for org in (watch.mine.id, new_id(), "nope"):
        response = watch.other.founder.browser.get(f"/v1/orgs/{org}/audit")
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    watch.desk.execute(
        "UPDATE hub.org_member SET removed_seq = 99 WHERE org_id = %s AND principal_id = %s",
        watch.mine.id,
        watch.member.id,
    )
    assert watch.member.browser.get(f"/v1/orgs/{watch.mine.id}/audit").status_code == 404


@pytest.mark.parametrize(
    "text",
    [
        encode_before(0),
        encode_before(-3),
        "eyJzZXEiOnRydWV9",  # {"seq":true}
        "eyJzZXEiOiIxIn0",  # {"seq":"1"}
        "eyJzZXEiOjEuNX0",  # {"seq":1.5}
        "eyAic2VxIjogMX0",  # { "seq": 1} (not canonical)
        "WzFd",  # [1]
        "e30",  # {}
        "!!",
        # beyond the largest cursor (`SEQ_MAX`) and beyond a bigint, which the driver would send as numeric, no bound of
        # the window's index (Review 2 of #1709); canonical JSON cannot write them, so the texts are built by hand
        *(b64u_encode(f'{{"seq":{seq}}}'.encode()) for seq in (SEQ_MAX + 1, 2**63 - 1, 2**63, 2**64)),
    ],
)
def test_cursors(text: str) -> None:
    with pytest.raises(HubError) as raised:
        decode_before(text)
    assert raised.value.code == "request_invalid"
    assert decode_before(encode_before(17)) == 17
    # the largest cursor decode_before admits (2^53 - 1) is still a cursor
    assert decode_before(encode_before(SEQ_MAX)) == SEQ_MAX


def test_the_cursor_of_a_search_has_one_form() -> None:
    """The cursor of a search of many workgroups is read by the organization's audit list alone; each part has one
    writing. One of the form before the kept workgroups (`newest`) begins its search again at its place."""
    searched = Search(b"digest", 300, 5, ((299, 1000), (0, 16)))
    text = encode_place(17, searched)
    assert decode_place(text) == (17, searched)
    assert decode_place(encode_before(17)) == (17, None)
    begun = replace(searched, bound=bytes(range(bounds.SEALED)))
    assert decode_place(encode_place(SEQ_MAX + 1, begun)) == (SEQ_MAX, begun)
    assert encode_place(17, begun) == text  # a list that has reached a row needs no bound
    assert decode_place(b64u_encode(canonical({"newest": 16, "seq": 17, "wg": new_id()}))) == (17, None)
    view, other = org_view("oldest", {}, Window()), org_view("newest", {}, Window())
    viewed = replace(begun, view=bytes.fromhex(view))
    for place, whole in ((17, replace(viewed, bound=b"")), (SEQ_MAX, viewed)):
        named = encode_place(place, viewed, view=view)
        assert decode_place(named, view=view) == (place, whole)
        for wrong, asked in ((named, ""), (named, other), (text, view), (encode_before(17), view)):
            with pytest.raises(HubError):
                decode_place(wrong, view=asked)
    packed = searched.packed(17)
    forged = [
        packed[:1],
        packed[:7],
        packed[:-1],  # a workgroup without a place
        packed + b"\x80",  # a cut number
        packed[:7] + b"\x91\x00" + packed[8:],  # 17 in two bytes
        replace(searched, floor=17, best=((299, 1000),)).packed(17),
        replace(searched, searched=299).packed(17),
        replace(searched, best=((299, SEQ_MAX + 1),)).packed(17),
        searched.packed(SEQ_MAX + 1),
        searched.packed(SEQ_MAX),  # without its bound
        begun.packed(SEQ_MAX)[:-1],
        begun.packed(SEQ_MAX) + b"\x00",
        begun.packed(SEQ_MAX)[: -bounds.SEALED + 1],
        *(viewed.packed(17)[:end] for end in (1, 5, 9, 12)),
        canonical({"newest": 16, "seq": 0, "wg": new_id()}),
        canonical({"newest": 16, "seq": "17", "wg": new_id()}),
        canonical({"newest": 16, "seq": 17}),
        canonical({"newest": "x", "seq": 17, "wg": new_id()}),
        canonical({"newest": True, "seq": 17, "wg": new_id()}),
        canonical({"newest": -1, "seq": 17, "wg": new_id()}),
        canonical({"newest": 17, "seq": 17, "wg": new_id()}),
        canonical({"newest": 16, "seq": 17, "wg": 7}),
        canonical({"newest": 16, "seq": 17, "wg": "7"}),
        canonical({"newest": 16, "seq": 17, "wg": new_id().upper()}),
        b'{"seq":17,"newest":16,"wg":"' + new_id().encode() + b'"}',
        canonical([17]),
        b"no JSON",
    ]
    for bad in [text + "A", "x" * 300, "", *map(b64u_encode, forged)]:
        with pytest.raises(HubError) as raised:
            decode_place(bad)
        assert (raised.value.code, raised.value.detail) == ("request_invalid", {"pointers": ["/before"]})
    with pytest.raises(HubError):
        decode_before(text)


def test_only_the_hub_reads_the_bound_of_a_search() -> None:
    """Two bounds of one place differ and all are equally long. None opens for another member or organization, under the
    key of another seed, changed or cut."""
    key, (org, member) = bounds.derive("ab" * 32), (UUID(new_id()), UUID(new_id()))
    first, second = (bounds.sealed(key, org, member, 1_060_001) for _ in range(2))
    assert first != second
    assert {len(first), len(bounds.sealed(key, org, member, 0)), len(bounds.sealed(key, org, member, SEQ_MAX))} == {
        bounds.SEALED
    }
    assert [bounds.opened(key, org, member, blob) for blob in (first, second)] == [1_060_001] * 2
    assert bounds.opened(key, UUID(new_id()), member, first) is None
    assert bounds.opened(key, org, UUID(new_id()), first) is None
    assert bounds.opened(bounds.derive("ac" * 32), org, member, first) is None
    changed = [first[:at] + bytes([first[at] ^ 1]) + first[at + 1 :] for at in range(len(first))]
    for blob in [*changed, first[:-1], b"", bytes(bounds.SEALED)]:
        assert bounds.opened(key, org, member, blob) is None


def test_a_search_keeps_as_many_workgroups_as_a_cursor_holds() -> None:
    """The newest places of all parts, at most as many as asked for and never more than the contract's length holds;
    `floor` is the newest place left out. The largest numbers there can be leave room for some."""
    random = Random(4162)
    for highest in (50_000, SEQ_MAX):
        places = [(number, random.randrange(highest)) for number in range(5000)]
        sealed = bytes(bounds.SEALED)
        ordered, searched = sorted(places, key=lambda entry: -entry[1]), Search(b"digest", bound=sealed)
        for first in range(0, 5000, 100):
            searched = searched.joined(places[first : first + 100], first + 100, 100)
            assert len(encode_place(SEQ_MAX, searched)) <= paging.CURSOR_MAX
        kept = len(searched.best)
        assert kept >= (12 if highest == SEQ_MAX else 38)
        assert searched == Search(b"digest", 5000, ordered[kept][1], tuple(ordered[:kept]), sealed)
        without = Search(b"digest").joined(places, 5000, 100)  # a later search of the list
        assert len(without.best) >= (15 if highest == SEQ_MAX else 50)
        assert len(encode_place(SEQ_MAX - 1, without)) <= paging.CURSOR_MAX
        viewed = Search(b"digest", bound=sealed, view=bytes(8)).joined(places, 5000, 100)
        assert 0 <= kept - len(viewed.best) <= 3  # the view of an order takes its bytes from the workgroups
        assert len(encode_place(SEQ_MAX, viewed)) <= paging.CURSOR_MAX
    few = Search(b"digest").joined([(0, 9), (1, 0), (2, 7), (3, 8)], 4, 2)
    assert few == Search(b"digest", 4, 7, ((0, 9), (3, 8)))
    assert few.joined([(4, 7), (5, 3)], 6, 2) == replace(few, searched=6)
    assert Search(b"digest").joined([(0, 0)], 1, 2) == Search(b"digest", 1)


def test_a_cursor_too_long_or_nested_too_deep_is_refused(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both audit lists refuse a cursor longer than the contract admits; JSON nested deeper than the parser reads (a
    `RecursionError`, reached here only without the length bound) is refused as well."""
    deep = b64u_encode(b"[" * 12000)
    for text in (deep, "A" * (paging.CURSOR_MAX + 1)):
        for url in ("/v1/me/audit", f"/v1/orgs/{watch.mine.id}/audit"):
            response = watch.admin.browser.get(url, params={"before": text}, extensions={"contract": False})
            assert (response.status_code, response.json()) == (
                400,
                {"error": "request_invalid", "detail": {"pointers": ["/before"]}},
            )
    monkeypatch.setattr(paging, "CURSOR_MAX", len(deep))
    with pytest.raises(HubError) as raised:
        decode_before(deep)
    assert raised.value.detail == {"pointers": ["/before"]}


def test_rows_are_logged_as_reads(watch: Watch) -> None:
    rows(watch, watch.member)
    watch.hub.flush_read_log()
    found = rows(watch, watch.admin, action="read.org.audit", actor=watch.member.id)
    assert [(row["result"], row["target_kind"], row["target_id"]) for row in found] == [("ok", "org", watch.mine.id)]


def of_task(watch: Watch, who: Actor, task: str, **query: str) -> tuple[list[int], Any, Any]:
    """The rows, the `total` and the `next_before` of a task's audit."""
    response = who.browser.get(f"/v1/orgs/{watch.mine.id}/audit", params={"task": task, **query})
    assert response.status_code == 200, response.text
    body = response.json()
    return seqs(body["rows"]), body.get("total"), body["next_before"]


@pytest.fixture
def unread(monkeypatch: pytest.MonkeyPatch) -> None:
    """No row of a read: the hub records the first read of a task's audit as a row of that task, which the next answer
    lists and counts as well."""
    monkeypatch.setattr(ReadLog, "admit", lambda *_: None)


@pytest.mark.usefixtures("unread")
def test_the_first_page_of_a_task_names_its_total_on_request(watch: Watch) -> None:
    """`total=true` counts the rows of the task the reader may read and the filters keep; no other request does."""
    task, shown = new_id(), watch.mine.default_wg
    found = [add(watch, "operation.accepted", watch.admin, wg=shown, task=task) for _ in range(3)][::-1]
    add(watch, "operation.accepted", watch.admin, wg=shown, task=new_id())
    assert of_task(watch, watch.admin, task, limit="2") == (found[:2], None, encode_before(found[1]))
    asked = {"limit": "2", "total": "true"}
    for who in (watch.admin, watch.member):
        assert of_task(watch, who, task, **asked) == (found[:2], 3, encode_before(found[1]))
        assert of_task(watch, who, task, total="true", wg=shown) == (found, 3, None)
    assert of_task(watch, watch.admin, new_id(), **asked) == ([], 0, None)
    closed = add(watch, "task.close", watch.admin, wg=shown, task=task)
    for action in ("operation.accepted", "operation"):  # one action, a dotted group
        assert of_task(watch, watch.member, task, action=action, **asked)[:2] == (found[:2], 3)
    assert of_task(watch, watch.admin, task, action="task.close", **asked) == ([closed], 1, None)
    ended = {"to": format_time(watch.now() - timedelta(days=1))}
    assert of_task(watch, watch.admin, task, **asked, **ended) == ([], 0, None)
    nothing = {"from": format_time(watch.now()), **ended}
    assert of_task(watch, watch.admin, task, **asked, **nothing) == ([], 0, None)
    hidden = add(watch, "operation.accepted", watch.admin, wg=watch.hidden, task=task)
    own = add(watch, "operation.accepted", watch.member, wg=watch.hidden, task=task)
    assert of_task(watch, watch.member, task, total="true") == ([own, closed, *found], 5, None)
    assert of_task(watch, watch.admin, task, total="true") == ([own, hidden, closed, *found], 6, None)


@pytest.mark.usefixtures("unread")
def test_the_total_of_a_task_is_never_a_wrong_one(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """The request reads the newest `TARGET_SCAN` rows of the task: when they do not settle the total none is named, and
    the next page goes on below them, so no row is lost."""
    task, shown = new_id(), watch.mine.default_wg
    closed = add(watch, "task.close", watch.admin, wg=shown, task=task)
    found = [add(watch, "operation.accepted", watch.admin, wg=shown, task=task) for _ in range(4)][::-1]
    monkeypatch.setattr("agent_hub.audit.query.TARGET_SCAN", 4)
    assert of_task(watch, watch.admin, task, limit="2", total="true") == (found[:2], None, encode_before(found[1]))
    assert of_task(watch, watch.admin, task, limit="9", total="true") == (found, None, encode_before(found[-1]))
    asked = {"action": "task.close", "limit": "9"}
    assert of_task(watch, watch.admin, task, total="true", **asked) == ([], None, encode_before(found[-1]))
    assert of_task(watch, watch.admin, task, before=encode_before(found[-1]), **asked) == ([closed], None, None)
    monkeypatch.setattr("agent_hub.audit.query.TASK_MAX", 3)
    assert of_task(watch, watch.admin, task, limit="1", total="true")[:2] == (found[:1], 4)  # more than 3
    monkeypatch.setattr("agent_hub.audit.query.TARGET_SCAN", 6)
    assert of_task(watch, watch.admin, task, limit="1", total="true")[:2] == (found[:1], 4)
    assert of_task(watch, watch.admin, task, limit="1", total="true", action="task.close")[:2] == ([closed], 1)


TASK_ROWS = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, wg_id, task_id, detail, prev_hash, hash)
SELECT 1000000 + n, date_trunc('milliseconds', now()), 'user', 'operation.accepted', 'ok', %(org)s::uuid,
  %(wg)s::uuid, %(task)s::uuid, '{}'::jsonb, repeat('a', 64), repeat('b', 64)
  FROM generate_series(%(first)s::integer, %(last)s::integer) n
"""


@pytest.mark.usefixtures("unread")
def test_a_task_the_member_cannot_read_answers_like_an_unknown_one(
    watch: Watch, owner: psycopg.Connection[Any]
) -> None:
    """More rows than a window holds, in a workgroup the member does not read: no total, cursor or row tells them from
    no rows. Red on the old state: an empty page without a `total` and with the `seq` of a foreign row as its cursor."""
    task, unknown, full = new_id(), new_id(), TARGET_SCAN + 50
    own = add(watch, "operation.accepted", watch.member, wg=watch.hidden, task=task)  # older than the whole window
    alone = add(watch, "operation.accepted", watch.member, wg=watch.hidden, task=unknown)
    foreign = new_id()
    for number, named in enumerate((task, foreign)):
        first = number * full + 1
        values = {"org": watch.mine.id, "wg": watch.hidden, "task": named, "first": first, "last": first + full - 1}
        owner.execute(TASK_ROWS, values)
    nothing = new_id()
    since = format_time(watch.now() - timedelta(days=1))
    filters = {"limit": "10", "action": "operation", "wg": watch.hidden, "from": since}
    cases: list[dict[str, str]] = [{}, *({name: value} for name, value in filters.items())]
    totalled: list[dict[str, str]] = [{}, {"total": "true"}]
    for asked in cases:
        for total in totalled:
            expected: tuple[list[int], int | None, None] = ([], 0 if total else None, None)
            assert of_task(watch, watch.member, nothing, **asked, **total) == expected
            assert of_task(watch, watch.member, foreign, **asked, **total) == expected, (asked, total)
            counted = 1 if total else None  # the member's own action, and nothing of the rows above it
            assert of_task(watch, watch.member, unknown, **asked, **total) == ([alone], counted, None)
            assert of_task(watch, watch.member, task, **asked, **total) == ([own], counted, None), (asked, total)
    listed, total_rows, following = of_task(watch, watch.admin, task, limit="10", total="true")
    newest = 1000000 + full
    assert (listed, total_rows) == (list(range(newest, newest - 10, -1)), 201)
    assert following == encode_before(newest - 9)


@pytest.mark.usefixtures("unread")
def test_the_window_of_a_member_holds_the_rows_the_member_reads(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """A member who reads the task gets the total and the cursor of the admin, and rows of another workgroup above and
    between them take no place in the window."""
    task, full = watch.session(watch.own, watch.mine.default_wg)[0], TARGET_SCAN + 50
    values = {"org": watch.mine.id, "task": task}
    owner.execute(TASK_ROWS, {**values, "wg": watch.mine.default_wg, "first": 1, "last": full})
    newest = 1000000 + full
    page = (list(range(newest, newest - 10, -1)), 201, encode_before(newest - 9))
    rare = {"action": "task.close", "total": "true"}
    for who in (watch.admin, watch.member):
        assert of_task(watch, who, task, limit="10", total="true") == page
        assert of_task(watch, who, task, **rare) == ([], None, encode_before(newest - TARGET_SCAN + 1))
    owner.execute(TASK_ROWS, {**values, "wg": watch.hidden, "first": full + 1, "last": 2 * full})
    assert of_task(watch, watch.member, task, limit="10", total="true") == page
    assert of_task(watch, watch.member, task, **rare) == ([], None, encode_before(newest - TARGET_SCAN + 1))
    above = encode_before(newest + full - TARGET_SCAN + 1)
    assert of_task(watch, watch.admin, task, **rare) == ([], None, above)


def test_the_total_of_a_task_goes_with_the_first_page_of_a_task_alone(watch: Watch) -> None:
    path, task = f"/v1/orgs/{watch.mine.id}/audit", new_id()
    for asked in (
        {"total": "true"},
        {"total": "false", "task": task},
        {"total": "true", "task": task, "before": encode_before(9)},
        {"total": "true", "task": task, "target": task},
    ):
        assert refused(watch.admin.browser, path, **asked) == ["/total"], asked


OLD_TASK = """
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, detail, prev_hash, hash)
SELECT 1000000 + n, date_trunc('milliseconds', now()), CASE WHEN n %% 10 = 5 THEN %(member)s::uuid END, 'user',
  'operation.accepted', 'ok', CASE WHEN n %% 10 < 4 THEN %(other)s::uuid ELSE %(org)s::uuid END,
  CASE WHEN n %% 10 IN (4, 8) OR n %% 10 < 3 THEN %(wg)s::uuid END,
  CASE WHEN n <= 5000 AND n %% 10 < 7 THEN %(task)s::uuid END, '{}'::jsonb, repeat('a', 64), repeat('b', 64)
  FROM generate_series(1, 200000) n
"""
"""The rows of a task, all older than 195,000 others: of ten rows four belong to another organization, one to the
workgroup and two to no workgroup, of which the member wrote the first. In a table a third as long and
without statistics the planner holds every index for as good as the other."""


def _audit_rows(found: dict[str, Any]) -> int:
    """The rows and index entries every scan of `hub.audit` below a plan read."""
    own = 0
    if found.get("Relation Name") == "audit" or found["Node Type"] == "Bitmap Index Scan":
        removed = found.get("Rows Removed by Filter", 0) + found.get("Rows Removed by Index Recheck", 0)
        own = round((found["Actual Rows"] + removed) * found["Actual Loops"])
    return own + sum(_audit_rows(part) for part in found.get("Plans", ()))


def test_the_first_page_of_an_old_task_reads_its_window_alone(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """At most `TARGET_SCAN` entries of each range and rows of the task in each step, before the table has statistics
    and after, with a plan for the task and with one for every task. The task has more rows than that between the ones
    of the window which the reader may not read: of another organization, and for the member of no workgroup."""
    org, task, member = UUID(watch.mine.id), UUID(new_id()), UUID(watch.member.id)
    wg, head = UUID(watch.mine.default_wg), 1200000
    owner.execute("ALTER TABLE hub.audit SET (autovacuum_enabled = false)")
    owner.execute(OLD_TASK, {"org": org, "other": UUID(watch.other.id), "task": task, "wg": wg, "member": member})
    clauses, params = ["org_id = %s", HIDDEN, "task_id = %s"], [org, task]
    admin = walk.Asked(org, {"task": task}, None, None, clauses, params)
    reader = walk.Asked(org, {"task": task}, None, None, clauses, params, (member, frozenset({wg})))
    steps = list[tuple[str, tuple[str, Any], int]]()
    for asked, tens in ((admin, (4, 5, 6)), (reader, (4, 5))):  # the last digits of the rows of the task each one reads
        with watch.hub.pool.connection() as connection:
            run = walk.task_run(connection, asked)
            assert run is not None
            every = walk.every_entry(asked)
            newest = walk.scan_statement(every, [run], head + 1, walk.ENTRIES)
            entries = walk.Entries(connection, every)
            entries.enter(run, head + 1)
            found = entries.newest(TARGET_SCAN)
            assert found is not None
            seqs, held = found
            assert held == tuple(part for part in run if part[1][-1] is not None or asked is admin)
            readable = [seq for seq in range(1005000, 1000000, -1) if seq % 10 in tens]
            assert seqs == readable[:TARGET_SCAN]
            window = task_window_statement(asked, run, seqs[-1], seqs[0], limit=10)
            records = connection.execute(*window).fetchall()
        assert [record[3] for record in records] == seqs[:11]
        assert {record[:3] for record in records} == {(TARGET_SCAN, seqs[-1], TARGET_SCAN)}
        steps += [
            (ahead.ON, task_tail_statement(asked, run, head), 0),
            (walk.PINNED, newest, 2 * TARGET_SCAN),
            (ahead.ON, window, 2 * TARGET_SCAN),  # the entries of the index and their rows, by a bitmap scan
        ]
    for analyzed in (False, True):
        if analyzed:
            owner.execute("ANALYZE hub.audit")
        for mode in ("force_custom_plan", "force_generic_plan"):
            for pinned, (statement, values), read in steps:
                with watch.hub.pool.connection() as connection:
                    connection.execute(pinned)
                    connection.execute(sql.SQL("SET LOCAL plan_cache_mode = {}").format(sql.Identifier(mode)))
                    explained = f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}"
                    line = connection.execute(explained, values, prepare=True).fetchone()
                assert line is not None
                assert _audit_rows(line[0][0]["Plan"]) == read, (analyzed, mode, line)
