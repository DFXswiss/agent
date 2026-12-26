"""U-HUB-audit (view): `GET /v1/orgs/{org}/audit` - admin and member rights, filters, newest first, paging and
validation (03-api.md section 4.11, 06-web.md section 9.2; R-6.7, R-8.9)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.query import (
    ACCOUNT_ROWS,
    CREDENTIAL_VERSIONS,
    SEQ_MAX,
    decode_before,
    encode_before,
    list_account_audit,
    list_audit,
    parse_window,
)
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.errors import HubError
from tests.platform.contracts.audit_details import valid_detail
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.orgs.support import Actor, new_id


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
    **ids: str,
) -> int:
    """One audit row of the org (`mine` unless `org`; none for an `account` row) at `at` (default now), written by a
    request of `agent` if given; its `seq`."""
    with watch.hub.pool.connection() as connection:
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
                detail=valid_detail(action),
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
            recording, UUID(watch.mine.id), UUID(watch.admin.id), filters={}, before=None, limit=50, window=empty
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


def test_the_time_window_of_the_account_audit_has_its_indexes(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """The account audit finds a window in the past by `at` through both of its indexes (`ACCOUNT_ROWS`): the user's
    own rows through `audit_actor_at`, the rows of the user's agent through `audit_agent_at`."""
    now = watch.now()
    user = UUID(watch.admin.id)
    agent = stored_agent(watch.hub, user).agent_id
    for hour in range(24 * 60, 0, -1):  # sixty days of the user's account audit and of the agent, one row an hour each
        add(watch, "auth.login", watch.admin, account=True, at=now - timedelta(hours=hour))
        add(watch, "operation.accepted", watch.admin, at=now - timedelta(hours=hour), agent=agent)
    found = plan(watch, owner, [ACCOUNT_ROWS], [user, user])
    assert "audit_actor_at" in found, found
    assert "audit_agent_at" in found, found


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
    for limit in ("0", "201", "01"):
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


def test_rows_are_logged_as_reads(watch: Watch) -> None:
    rows(watch, watch.member)
    watch.hub.flush_read_log()
    found = rows(watch, watch.admin, action="read.org.audit", actor=watch.member.id)
    assert [(row["result"], row["target_kind"], row["target_id"]) for row in found] == [("ok", "org", watch.mine.id)]
