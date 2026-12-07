"""U-HUB-usage (ADR-703): `shared` of `GET /v1/me/subscriptions` and of `GET /v1/me/subscriptions/history` - every
subscription of another owner the caller's sessions may use (its use names an organization of the caller, or the
operator's pool for a granted organization), with its reading without the measuring device, the hub's states, the
caller's own use per running window and the caller's tasks on it; of the owner only the ID of an organization share
(ADR-754), nothing of other people."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.orgs import rights
from agent_hub.subscriptions import history, shared, store, usage
from tests.platform.hub.orgs.support import Actor, PlatformLog, insert_platform_entries, new_id
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.usage.test_subscription_usage import COUNTS, _prompts, _push, _reading, _record, _use

TOKENS = sum(COUNTS.values())


def _platform(meter: Meter, *, operator: Actor | None = None, granted: bool = True) -> None:
    """The verified platform log: the operator's subscriptions granted to the scene's org, `operator` its holder."""
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    if operator is not None:
        log.add("role_grant", subject=operator.id, role="operator")
    log.add("org_operator_subscriptions", org=meter.desk.org, granted=granted)
    insert_platform_entries(meter.hub.pool, log.entries, meter.hub.clock())


def _shared(actor: Actor) -> list[dict[str, Any]]:
    response = actor.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    return list(response.json()["shared"])


def _later(meter: Meter, record: str) -> None:
    """A newer change of the record: it is listed first."""
    meter.execute(
        "UPDATE hub.credential SET updated_at = %s WHERE id = %s", meter.hub.clock() + timedelta(seconds=1), record
    )


def test_only_the_subscriptions_the_callers_sessions_may_use_are_listed(meter: Meter) -> None:
    writer, reader, admin = meter.scene.writer, meter.scene.reader, meter.scene.admin
    org = meter.desk.org
    own = _record(meter, writer, primary=False)
    _use(meter, own, writer, orgs=[org])  # the caller's own: in `subscriptions`, never in `shared`
    _record(meter, reader, primary=True)  # another person's own sessions
    _record(meter, reader, primary=False)  # measure only
    elsewhere = _record(meter, reader, primary=False)
    _use(meter, elsewhere, reader, orgs=[new_id()])  # another organization
    shared = _record(meter, reader, primary=False)
    other = new_id()
    _use(meter, shared, reader, orgs=[other, org])
    pooled = _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True)
    not_operator = _record(meter, reader, primary=False)
    _use(meter, not_operator, reader, pool=True)
    both = _record(meter, reader, primary=False)
    _use(meter, both, reader, pool=True, orgs=[org])
    _later(meter, both)
    # no platform log: the pool counts for nobody; newest change first; an organization share names its owner
    # (ADR-754)
    assert [(row["id"], row["via"], row["owner_id"]) for row in _shared(writer)] == [
        (both, {"pool": False, "orgs": [org]}, reader.id),
        (shared, {"pool": False, "orgs": [org]}, reader.id),
    ]
    # the caller's own record is another member's shared one
    assert own in {row["id"] for row in _shared(reader)}
    # somebody who is no member of the organization sees none of them
    assert _shared(meter.scene.stranger) == []
    # nor does an outsider's record count for the organization its mirror names: the owner must be a member too
    outsider = _record(meter, meter.scene.stranger, primary=False)
    _use(meter, outsider, meter.scene.stranger, orgs=[org])
    _later(meter, outsider)
    assert outsider not in {row["id"] for row in _shared(writer)}
    # the pool of the operator counts once the log grants it; the pool flag of somebody who is no operator never
    _platform(meter, operator=admin)
    assert {row["id"]: (row["via"], row["owner_id"]) for row in _shared(writer)} == {
        both: ({"pool": False, "orgs": [org]}, reader.id),
        shared: ({"pool": False, "orgs": [org]}, reader.id),
        # the operator's pool stays without owner (ADR-754)
        pooled: ({"pool": True, "orgs": []}, None),
    }
    # the owner lists it among the own subscriptions only
    assert pooled not in {row["id"] for row in _shared(admin)}


def test_an_organization_counts_only_while_the_owner_is_an_active_member(meter: Meter) -> None:
    """The owner's client writes the mirror: an organization it names counts only while the owner is an active member
    of it as well (ADR-703 section 1); the pool of an operator stays, with `via` narrowed to the pool."""
    writer, reader, org = meter.scene.writer, meter.scene.reader, meter.desk.org
    named = _record(meter, reader, primary=False)
    _use(meter, named, reader, orgs=[org])
    both = _record(meter, reader, primary=False)
    _use(meter, both, reader, pool=True, orgs=[org])
    _platform(meter, operator=reader)
    assert {row["id"]: (row["via"], row["owner_id"]) for row in _shared(writer)} == {
        named: ({"pool": False, "orgs": [org]}, reader.id),
        both: ({"pool": True, "orgs": [org]}, reader.id),
    }
    # the owner left the organization: its name in the mirror counts no more, and with it the owner's name goes
    # (ADR-754: only an organization both are active members of shows the owner)
    meter.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE principal_id = %s AND org_id = %s",
        reader.id,
        org,
    )
    assert {row["id"]: (row["via"], row["owner_id"]) for row in _shared(writer)} == {
        both: ({"pool": True, "orgs": []}, None)
    }


def test_a_withdrawn_release_or_an_ended_membership_removes_the_subscription(meter: Meter) -> None:
    """ADR-754: a subscription stops being listed with its owner as soon as it is no longer usable for the caller - the
    owner withdraws the release (`store.set_use`, measure only), or the caller's membership ends - and nobody outside
    the organization ever sees it."""
    writer, reader, org = meter.scene.writer, meter.scene.reader, meter.desk.org
    released = _record(meter, reader, primary=False)
    _use(meter, released, reader, orgs=[org])
    assert [(row["id"], row["owner_id"]) for row in _shared(writer)] == [(released, reader.id)]
    assert _shared(meter.scene.stranger) == []
    with meter.hub.pool.connection() as connection:
        store.set_use(connection, UUID(released), UUID(reader.id), pool=False, orgs=[], now=meter.hub.clock())
    assert _shared(writer) == []
    with meter.hub.pool.connection() as connection:
        store.set_use(connection, UUID(released), UUID(reader.id), pool=False, orgs=[org], now=meter.hub.clock())
    assert [row["id"] for row in _shared(writer)] == [released]
    meter.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE principal_id = %s AND org_id = %s",
        writer.id,
        org,
    )
    assert _shared(writer) == []


def test_another_owners_subscription_stays_read_only_for_the_caller(meter: Meter) -> None:
    """ADR-754: naming the owner opens nothing - the record itself stays the owner's: read and delete by a member it is
    shared with answer as for any record of somebody else (`404 not_found`), and nothing of it changes; a write under
    its ID is `409 id_conflict` (`tests/platform/hub/subscriptions/test_use.py`)."""
    writer, reader = meter.scene.writer, meter.scene.reader
    released = _record(meter, reader, primary=False)
    _use(meter, released, reader, orgs=[meter.desk.org])
    assert [row["id"] for row in _shared(writer)] == [released]
    before = meter.rows("SELECT owner_id::text, version, ct FROM hub.credential WHERE id = %s", released)
    assert writer.browser.get(f"/v1/subscriptions/{released}").status_code == 404
    assert writer.browser.delete(f"/v1/subscriptions/{released}").status_code == 404
    assert meter.rows("SELECT owner_id::text, version, ct FROM hub.credential WHERE id = %s", released) == before
    # its release stays as the owner set it
    assert [row["id"] for row in _shared(writer)] == [released]


def test_the_answer_is_bounded_newest_change_first(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-086 section 2: at most `MAX_SHARED` subscriptions of other owners, the newest changes first."""
    writer, reader = meter.scene.writer, meter.scene.reader
    older = _record(meter, reader, primary=False)
    _use(meter, older, reader, orgs=[meter.desk.org])
    newer = _record(meter, reader, primary=False)
    _use(meter, newer, reader, orgs=[meter.desk.org])
    _later(meter, newer)
    answer = writer.browser.get("/v1/me/subscriptions").json()
    assert answer["shared_truncated"] is False
    monkeypatch.setattr(shared, "MAX_SHARED", 1)
    answer = writer.browser.get("/v1/me/subscriptions").json()
    # the cut is said: the page and the tool tell the user that more may be used than listed (ADR-086 section 2)
    assert ([row["id"] for row in answer["shared"]], answer["shared_truncated"]) == ([newer], True)


def test_a_pool_without_the_role_or_the_grant_is_not_listed(meter: Meter) -> None:
    writer, admin = meter.scene.writer, meter.scene.admin
    pooled = _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True)
    _platform(meter)  # granted, but nobody holds the role `operator`
    assert _shared(writer) == []


def test_a_pool_of_an_organization_without_the_grant_is_not_listed(meter: Meter) -> None:
    writer, admin = meter.scene.writer, meter.scene.admin
    pooled = _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True)
    _platform(meter, operator=admin, granted=False)
    assert _shared(writer) == []


def test_a_shared_subscription_with_its_reading_state_and_the_callers_use(meter: Meter) -> None:
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    resets = meter.time(3 * 3600)
    assert _reading(meter, reader, shared, window("five_hour", 40, resets), window("seven_day", 10)) == ("ok", None)
    task, session = meter.session("subscription")
    _prompts(meter, task, writer, reader)
    assert _push(meter, session, shared, triggered_by=writer.id) == ("ok", None)
    assert _push(meter, session, shared, triggered_by=reader.id) == ("ok", None)  # another person's use
    older_task, older = meter.session("subscription")
    assert _push(meter, older, shared, triggered_by=writer.id, at=meter.time(-4 * 3600)) == ("ok", None)
    [row] = _shared(writer)
    assert set(row["reading"]) == {"fetched_at", "unreadable", "windows"}  # no measuring device
    assert [item["window"] for item in row["reading"]["windows"]] == ["five_hour", "seven_day"]
    assert row["state"] == {"usable": True, "binding": "five_hour", "release": None}
    assert row["fable_state"]["usable"] is True
    five = row["mine"]["five_hour"]
    reset = datetime.fromisoformat(resets.replace("Z", "+00:00"))
    assert five["since"] == format_time(reset - timedelta(hours=5))
    assert five["measured"]["used_percent"] == 40
    # the caller's own row only: one of the two people of the running window
    assert (five["requests"], five["tokens"], five["sessions"]) == (1, TOKENS, 1)
    assert (five["token_share"], five["estimated_percent"]) == (0.5, 20.0)
    week = row["mine"]["week"]
    assert (week["measured"], week["tokens"], week["sessions"], week["estimated_percent"]) == (
        None,
        2 * TOKENS,
        2,
        None,
    )
    assert week["token_share"] == 2 / 3
    # the caller's tasks of the running week, the newest use first
    assert [(item["task_id"], item["sessions"]) for item in row["tasks"]] == [
        (task, [session]),
        (older_task, [older]),
    ]
    assert row["tasks"][0]["last_used_at"] > row["tasks"][1]["last_used_at"]
    # the last use is the end of the newest slot, as `last_at` of the usage overview's `by_session` says it
    overview = writer.browser.get("/v1/me/subscriptions/usage", params={"period": "week"}).json()
    [entry] = [item for item in overview["subscriptions"] if item["subscription_id"] == shared]
    [mine] = entry["people"]
    last_at = {use["session_id"]: use["last_at"] for use in mine["by_session"]}
    assert [item["last_used_at"] for item in row["tasks"]] == [last_at[session], last_at[older]]
    assert {item["org_id"] for item in row["tasks"]} == {meter.desk.org}
    assert row["tasks_truncated"] is False
    # an organization share names its owner by ID (ADR-754): the caller's client shows the member name of that
    # organization; nothing else about the owner (no name, no address, no device)
    assert row["owner_id"] == reader.id
    assert not {"name", "email", "device_id", "note"} & set(row)


def test_the_tasks_name_only_readable_ones_and_say_when_the_bound_cut_them(
    meter: Meter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`tasks` of a shared row: past `MAX_SESSIONS` sessions `tasks_truncated` (ADR-086 section 2); a task of a
    workgroup the caller does not read (left, or never read: `wg_access` none) is not named, its use still counts in
    `mine` (as `readable` of `by_session`, ADR-103 section 5)."""
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    for _ in range(2):
        _task, session = meter.session("subscription")  # a task of `writer`: the use is the writer's
        assert _push(meter, session, shared) == ("ok", None)
    [row] = _shared(writer)
    assert (len(row["tasks"]), row["tasks_truncated"]) == (2, False)
    monkeypatch.setattr(usage, "MAX_SESSIONS", 1)
    [row] = _shared(writer)
    assert (len(row["tasks"]), row["tasks_truncated"]) == (1, True)
    monkeypatch.setattr(rights, "wg_access", lambda _connection, _wg, _caller: None)
    [row] = _shared(writer)
    assert (row["tasks"], row["tasks_truncated"]) == ([], True)
    assert row["mine"]["week"]["sessions"] == 2  # the use still counts


def test_a_shared_subscription_without_use_or_reading(meter: Meter) -> None:
    writer, reader = meter.scene.writer, meter.scene.reader
    unread = _record(meter, reader, primary=False)
    _use(meter, unread, reader, orgs=[meter.desk.org])
    measured = _record(meter, reader, primary=False)
    _use(meter, measured, reader, orgs=[meter.desk.org])
    _later(meter, measured)
    assert _reading(meter, reader, measured, window("five_hour", 80, meter.time(3600))) == ("ok", None)
    first, second = _shared(writer)
    assert first["id"] == measured
    nothing = {"requests": 0, "tokens": 0, "sessions": 0, "token_share": 0.0}
    assert {key: first["mine"]["five_hour"][key] for key in nothing} == nothing
    assert first["mine"]["five_hour"]["estimated_percent"] == 0.0  # measured: nothing of it is the caller's
    assert first["mine"]["week"]["estimated_percent"] is None  # no measured week
    assert (second["id"], second["reading"], second["state"], second["fable_state"]) == (unread, None, None, None)
    assert second["mine"]["five_hour"]["measured"] is None
    assert (second["tasks"], first["tasks"]) == ([], [])


def test_the_history_carries_the_samples_of_the_shared_subscriptions(meter: Meter) -> None:
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    hidden = _record(meter, reader, primary=False)  # measure only: not the caller's to use
    assert _reading(meter, reader, shared, window("five_hour", 30, meter.time(3600))) == ("ok", None)
    assert _reading(meter, reader, hidden, window("five_hour", 50, meter.time(3600))) == ("ok", None)
    query = {"since": meter.time(-3600), "until": meter.time(60), "step": "300"}
    answer = writer.browser.get("/v1/me/subscriptions/history", params=query).json()
    [item] = answer["shared"]
    assert item["id"] == shared
    [sample] = item["samples"]
    assert "device_id" not in sample["reading"]
    assert sample["reading"]["windows"][0]["used_percent"] == 30
    assert answer["subscriptions"] == []
    # the newest sample before the span counts as well
    later = {"since": meter.time(600), "until": meter.time(1200), "step": "300"}
    [before] = writer.browser.get("/v1/me/subscriptions/history", params=later).json()["shared"]
    assert len(before["samples"]) == 1
    # the owner reads the same record among the own ones, with its device
    owned = reader.browser.get("/v1/me/subscriptions/history", params=query).json()["subscriptions"]
    [own] = [row for row in owned if row["id"] == shared]
    assert "device_id" in own["samples"][0]["reading"]


def test_the_shared_records_come_in_pages_with_the_own_ones(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pages of `cursor` (2026-12-04) hold the own records and those of `shared` together by ID: every record once,
    each page's own ones in `subscriptions` and its shared ones in `shared` (without the device), the cursor growing
    across both."""
    monkeypatch.setattr(history, "PAGE_BYTES", 1)  # one record per page
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(writer)
    meter.subscribe(reader)
    own = [_record(meter, writer, primary=False) for _ in range(2)]
    others = [_record(meter, reader, primary=False) for _ in range(2)]
    for record in others:
        _use(meter, record, reader, orgs=[meter.desk.org])
    for actor, records in ((writer, own), (reader, others)):
        for record in records:
            assert _reading(meter, actor, record, window("five_hour", 30, meter.time(3600))) == ("ok", None)
    query = {"since": meter.time(-3600), "until": meter.time(60), "step": "300"}
    pages: list[dict[str, Any]] = []
    cursor: str | None = history.FIRST
    while cursor is not None:
        response = writer.browser.get("/v1/me/subscriptions/history", params={**query, "cursor": cursor})
        assert response.status_code == 200, response.text
        pages.append(response.json())
        cursor = pages[-1]["next_cursor"]
    ordered = sorted(own + others)
    assert [[entry["id"] for entry in page["subscriptions"] + page["shared"]] for page in pages] == [
        [record] for record in ordered
    ]
    assert [page["next_cursor"] for page in pages] == [*ordered[:3], None]
    assert sorted(entry["id"] for page in pages for entry in page["shared"]) == sorted(others)
    assert all("device_id" not in entry["samples"][0]["reading"] for page in pages for entry in page["shared"])
    # the whole answer without a cursor holds the same
    whole = writer.browser.get("/v1/me/subscriptions/history", params=query).json()
    assert ([entry["id"] for entry in whole["subscriptions"]], [entry["id"] for entry in whole["shared"]]) == (
        sorted(own),
        sorted(others),
    )
