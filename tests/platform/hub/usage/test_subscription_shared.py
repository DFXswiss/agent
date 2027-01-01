"""U-HUB-usage (ADR-703): `shared` of `GET /v1/me/subscriptions` and the rows with the source `shared` the figures of
`GET /v1/me/subscriptions/summary` count - every subscription of another owner the caller's sessions may use (a
person's one whose use names an organization the caller and its owner are both active members of, one an organization
of the caller owns, or one of the operator's pool for a granted organization), with its reading without the
measuring device, the hub's states, the caller's own use per running
window and the caller's tasks on it; of the owner only the ID of an organization share in the list (ADR-754), nothing
of other people in the list - their use of the caller's workspace is on "Who used how much" and in the hours
(ADR-896)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.db.pool import transaction
from agent_hub.orgs import rights
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import addresses, history, stepcourse, store, usage
from agent_hub.subscriptions.hours import Shown, still_shown
from agent_hub.subscriptions.outbox import slot_of
from agent_hub.subscriptions.shared import Shared, usable_by
from tests.platform.hub.models.test_subscription_summary import _record as sealed_record
from tests.platform.hub.orgs.support import Actor, PlatformLog, insert_platform_entries, new_id
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.usage.test_subscription_one_rule import _second_org
from tests.platform.hub.usage.test_subscription_usage import (
    COUNTS,
    _prompts,
    _push,
    _reading,
    _record,
    _usage,
    _use,
)
from tests.platform.hub.walking import walk
from tests.platform.kind_cases import each_kind

TOKENS = sum(COUNTS.values())


def _platform(meter: Meter, *, operator: Actor | None = None, granted: bool = True) -> PlatformLog:
    """The verified platform log: the operator's subscriptions granted to the scene's org, `operator` its holder."""
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    if operator is not None:
        log.add("role_grant", subject=operator.id, role="operator")
    log.add("org_operator_subscriptions", org=meter.desk.org, granted=granted)
    insert_platform_entries(meter.hub.pool, log.entries, meter.hub.clock())
    return log


def _signed(meter: Meter, owner: Actor, *, forged: bool = False) -> str:
    """A further subscription record of `owner` that verifies by the hub's verdict (`forged`: one that does not)."""
    record = new_id()
    sealed_record(meter, owner, record, forged=forged)
    return record


def _shared(actor: Actor) -> list[dict[str, Any]]:
    response = actor.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    return list(response.json()["shared"])


def _later(meter: Meter, record: str) -> None:
    """A newer change of the record: it is listed first."""
    meter.execute(
        "UPDATE hub.credential SET updated_at = %s WHERE id = %s", meter.hub.clock() + timedelta(seconds=1), record
    )


@pytest.mark.parametrize("kind", ["claude_subscription", "openai_subscription"])
def test_the_check_of_single_pairs_is_the_rule_of_the_list(meter: Meter, kind: str) -> None:
    """`still_shown` says of every subscription and organization what the list (`usable_by`) says, in each state the
    rule knows, before and after a membership, a release or the grant of the pool ended, for either program."""
    writer, reader, admin, org = meter.scene.writer, meter.scene.reader, meter.scene.admin, meter.desk.org
    stranger, elsewhere = meter.scene.stranger, new_id()
    log = _platform(meter, operator=admin)
    records = [_record(meter, reader, primary=True, kind=kind), _record(meter, reader, primary=False, kind=kind)]
    uses: tuple[tuple[Actor, bool, list[str]], ...] = (
        (writer, True, [org]),
        (reader, False, [org]),
        (reader, False, [elsewhere, org]),
        (reader, False, [elsewhere]),
        (reader, True, []),
        (admin, True, []),
        (admin, True, [org]),
        (stranger, True, [org]),
    )
    for owner, pool, orgs in uses:
        records.append(_record(meter, owner, primary=False, kind=kind))
        _use(meter, records[-1], owner, pool=pool, orgs=orgs)
    records.append(_record(meter, admin, primary=False, kind=kind))
    meter.execute(
        "UPDATE hub.credential SET owner_id = %s, owner_kind = 'org' WHERE id = %s",
        org,
        records[-1],
    )
    # the list shows a record of the organization with the address the organization holds (ADR-1892 section 6e)
    meter.execute(
        "INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at)"
        " VALUES (%s, %s, 1, repeat('A', 496), 'written', %s, %s)",
        records[-1],
        org,
        admin.id,
        meter.hub.clock(),
    )
    # its use names the organization, as the client or the database writes it
    meter.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
        " VALUES (%s, %s, false, jsonb_build_array(%s::text), now()) ON CONFLICT (credential_id) DO NOTHING",
        records[-1],
        org,
        org,
    )
    pairs = [(UUID(record), place) for record in records for place in (org, elsewhere)]

    def usable() -> int:
        found = 0
        with transaction(meter.hub.pool) as connection:
            platform = platform_state(connection, meter.hub.app.state.hub.config.platform_root_key)
            for person in (writer, reader, admin, stranger):
                caller = UUID(str(person.id))
                items = usable_by(connection, caller, platform)
                listed = {(item.id, place) for item in items for place in item.workspace()}

                def still(shown: set[tuple[UUID, str]], caller: UUID = caller) -> bool:
                    return still_shown(connection, caller, Shown(shared=frozenset(shown)), platform)

                assert {pair for pair in pairs if still({pair})} == listed, person
                assert still(listed)
                assert still(set(pairs)) is (listed == set(pairs))
                if person is writer:
                    found = len(listed)
        return found

    assert usable() == 5  # two of the reader's, two of the admin's, the organization's
    log.add("org_operator_subscriptions", org=org, granted=False)
    insert_platform_entries(meter.hub.pool, log.entries[-1:], meter.hub.clock(), first=len(log.entries) - 1)
    assert usable() == 4
    meter.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", records[3])
    assert usable() == 3
    left = "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s"
    meter.execute(left, org, reader.id)
    assert usable() == 2
    meter.execute(left, org, writer.id)
    assert usable() == 0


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
    # each names its provider, although the caller can open none of these records
    assert [row["provider"] for row in _shared(writer)] == ["claude", "claude"]
    assert writer.browser.get(f"/v1/subscriptions/{shared}").status_code == 404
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
    page = {"part": "shared", "via": "pool"}
    through = writer.browser.get("/v1/me/subscriptions", params=page).json()
    assert ([row["id"] for row in through["shared"]], through["total"]) == ([pooled], 1)
    assert through["groups"] == [{"via": org, "total": 2}, {"via": "pool", "total": 1}]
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
    # the owner left the organization: its name in the mirror counts no more, and with it the owner's ID goes
    # (ADR-754: a person is shown as the owner only through an organization both are active members of)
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


def test_the_answer_lists_every_one_newest_change_first(meter: Meter) -> None:
    """ADR-788 section 2 l: every subscription of another owner the caller's sessions may use, the newest changes first,
    never cut - there is no `shared_truncated` any more."""
    writer, reader = meter.scene.writer, meter.scene.reader
    older = _record(meter, reader, primary=False)
    _use(meter, older, reader, orgs=[meter.desk.org])
    newer = _record(meter, reader, primary=False)
    _use(meter, newer, reader, orgs=[meter.desk.org])
    _later(meter, newer)
    answer = writer.browser.get("/v1/me/subscriptions").json()
    assert ([row["id"] for row in answer["shared"]], "shared_truncated" in answer) == ([newer, older], False)


def test_a_member_sees_the_use_of_the_pool_by_the_sessions_of_the_own_organization(meter: Meter) -> None:
    """ADR-896: a subscription of the operator's pool granted to the caller's organization is one of the caller's
    workspace - in "Who used how much" and the hours every use of it by the sessions of that organization counts, the
    use by another organization's sessions the pool serves does not."""
    writer, reader, admin = meter.scene.writer, meter.scene.reader, meter.scene.admin
    pooled = _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True)
    _platform(meter, operator=admin)
    slot = meter.hub.clock() - timedelta(minutes=10)
    for person, org, tokens in ((reader, meter.desk.org, 100), (reader, new_id(), 1000), (writer, new_id(), 1)):
        meter.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
            " VALUES (%s, %s, %s, %s, %s, date_trunc('hour', %s::timestamptz), 1, %s, 0, 0, 0)",
            pooled,
            admin.id,
            person.id,
            org,
            new_id(),
            slot,
            tokens,
        )
    meter.sum_hours()
    [entry] = writer.browser.get("/v1/me/subscriptions/usage", params={"period": "week"}).json()["subscriptions"]
    assert (entry["subscription_id"], entry["workspace"], entry["total"]["tokens"]) == (pooled, True, 101)
    assert sorted((p["user_id"], p["tokens"]) for p in entry["people"]) == sorted([(reader.id, 100), (writer.id, 1)])
    since = format_time(meter.hub.clock() - timedelta(hours=2))
    hours = writer.browser.get("/v1/me/subscriptions/usage/hours", params={"since": since}).json()
    assert [(line["category"], line["provider"], sum(line["tokens"])) for line in hours["lines"]] == [
        ("workspace", "claude", 101)
    ]


def test_a_pool_without_the_grant_shows_the_callers_own_use_only(meter: Meter) -> None:
    """A pool subscription not granted to the caller's organization is outside the workspace (ADR-896 section 4)."""
    writer, reader, admin = meter.scene.writer, meter.scene.reader, meter.scene.admin
    pooled = _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True)
    _platform(meter, operator=admin, granted=False)
    slot = meter.hub.clock() - timedelta(minutes=10)
    for person, tokens in ((reader, 100), (writer, 1)):
        meter.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
            " VALUES (%s, %s, %s, %s, %s, date_trunc('hour', %s::timestamptz), 1, %s, 0, 0, 0)",
            pooled,
            admin.id,
            person.id,
            meter.desk.org,
            new_id(),
            slot,
            tokens,
        )
    meter.sum_hours()
    [entry] = writer.browser.get("/v1/me/subscriptions/usage", params={"period": "week"}).json()["subscriptions"]
    assert (entry["workspace"], entry["total"], [p["user_id"] for p in entry["people"]]) == (False, None, [writer.id])
    since = format_time(meter.hub.clock() - timedelta(hours=2))
    hours = writer.browser.get("/v1/me/subscriptions/usage/hours", params={"since": since}).json()
    assert [(line["category"], line["provider"], sum(line["tokens"])) for line in hours["lines"]] == [
        ("other", "claude", 1)
    ]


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
    asked = {"period": "week", "subscription": shared}
    [entry] = writer.browser.get("/v1/me/subscriptions/usage", params=asked).json()["subscriptions"]
    # a subscription of the writer's workspace (ADR-896): the overview lists the reader's use as well
    assert {person["user_id"] for person in entry["people"]} == {writer.id, reader.id}
    [mine] = [person for person in entry["people"] if person["user_id"] == writer.id]
    last_at = {use["session_id"]: use["last_at"] for use in mine["by_session"]}
    assert [item["last_used_at"] for item in row["tasks"]] == [last_at[session], last_at[older]]
    assert {item["org_id"] for item in row["tasks"]} == {meter.desk.org}
    assert row["tasks_truncated"] is False
    # an organization share names its owner by ID (ADR-754) and nothing else about the owner (no name, no plain
    # address, no device); the caller's client names the row by its sealed address (ADR-1892 section 6c)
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


def test_many_shared_subscriptions_are_read_at_once_each_with_its_own_reading_use_and_tasks(
    meter: Meter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list reads the readings, the caller's use per window and the caller's tasks of every shared subscription
    at once (owner rule 2026-12-12: the page loads within the maximum, also with hundreds of them): no read per
    subscription, and every row keeps its own figures."""
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    used, idle, busy = (_record(meter, reader, primary=False) for _ in range(3))
    for record in (used, idle, busy):
        _use(meter, record, reader, orgs=[meter.desk.org])
    _later(meter, busy)
    assert _reading(meter, reader, used, window("five_hour", 40, meter.time(3 * 3600))) == ("ok", None)
    assert _reading(meter, reader, busy, window("seven_day", 70, meter.time(2 * 86400))) == ("ok", None)
    task, session = meter.session("subscription")
    assert _push(meter, session, used) == ("ok", None)
    other_task, other = meter.session("subscription")
    assert _push(meter, other, busy) == ("ok", None)
    assert _push(meter, other, busy, at=meter.time(-3600)) == ("ok", None)

    def one_by_one(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("read per subscription")

    monkeypatch.setattr(usage, "readings_for", one_by_one)
    monkeypatch.setattr(usage, "subscription_usage", one_by_one)
    rows = {row["id"]: row for row in _shared(writer)}
    assert next(iter(rows)) == busy  # the newest change first
    assert rows[used]["mine"]["five_hour"]["measured"]["used_percent"] == 40
    assert (rows[used]["mine"]["five_hour"]["tokens"], rows[used]["mine"]["week"]["tokens"]) == (TOKENS, TOKENS)
    assert [(item["task_id"], item["sessions"]) for item in rows[used]["tasks"]] == [(task, [session])]
    assert rows[busy]["mine"]["week"]["measured"]["used_percent"] == 70
    assert (rows[busy]["mine"]["week"]["tokens"], rows[busy]["mine"]["week"]["sessions"]) == (2 * TOKENS, 1)
    assert rows[busy]["mine"]["week"]["token_share"] == 1.0
    assert [(item["task_id"], item["sessions"]) for item in rows[busy]["tasks"]] == [(other_task, [other])]
    assert rows[idle]["reading"] is None
    assert (rows[idle]["mine"]["week"]["tokens"], rows[idle]["tasks"]) == (0, [])


def test_shared_brief_leaves_out_the_use_and_the_tasks_and_reads_neither(
    meter: Meter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`?shared=brief` (SUB-SHARED-BRIEF): every row of `shared` without `mine`, `tasks` and `tasks_truncated` - the
    hub does not read them -, the rest as without it; without the parameter the rows are the full ones (another value
    the contract refuses, `subscriptions-list.request/invalid/shared-unknown.json`)."""
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    record = _record(meter, reader, primary=False)
    _use(meter, record, reader, orgs=[meter.desk.org])
    assert _reading(meter, reader, record, window("five_hour", 40, meter.time(3 * 3600))) == ("ok", None)
    [full] = _shared(writer)
    assert {"mine", "tasks", "tasks_truncated"} <= set(full)

    def not_read(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("read although brief")

    monkeypatch.setattr(usage, "_window_uses", not_read)
    monkeypatch.setattr(usage, "_shared_tasks", not_read)
    response = writer.browser.get("/v1/me/subscriptions", params={"shared": "brief"})
    assert response.status_code == 200, response.text
    [brief] = response.json()["shared"]
    assert brief == {key: value for key, value in full.items() if key not in {"mine", "tasks", "tasks_truncated"}}


@pytest.mark.parametrize("query", [{}, {"shared": "brief"}])
def test_an_address_that_ends_while_the_list_is_read_takes_out_its_row_alone(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, query: dict[str, str]
) -> None:
    """A login can end the address of a subscription between the read of the usable ones and the read of their addresses
    (ADR-1892 section 6e): its row is left out, and every other row keeps its own reading, use and tasks - also when
    the row left out stood before it, and when no row is left."""
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    kept, ended = (_record(meter, reader, primary=False) for _ in range(2))
    for record in (kept, ended):
        _use(meter, record, reader, orgs=[meter.desk.org])
    _later(meter, ended)
    assert _reading(meter, reader, kept, window("five_hour", 40, meter.time(3 * 3600))) == ("ok", None)
    assert _reading(meter, reader, ended, window("five_hour", 90, meter.time(2 * 3600))) == ("ok", None)
    task, session = meter.session("subscription")
    assert _push(meter, session, kept) == ("ok", None)

    def listed() -> list[dict[str, Any]]:
        response = writer.browser.get("/v1/me/subscriptions", params=query)
        assert response.status_code == 200, response.text
        return list(response.json()["shared"])

    first, row = listed()
    assert (first["id"], row["id"]) == (ended, kept)
    if not query:
        assert row["mine"]["five_hour"]["measured"]["used_percent"] == 40
        assert row["mine"]["week"]["tokens"] == TOKENS
        assert [(item["task_id"], item["sessions"]) for item in row["tasks"]] == [(task, [session])]
    ending = [ended]

    def then_ended(*args: Any, **kwargs: Any) -> list[Shared]:
        found = usable_by(*args, **kwargs)
        assert set(ending) <= {str(item.id) for item in found}
        with transaction(meter.hub.pool) as connection:
            for record in ending:
                addresses.clear(connection, UUID(record), meter.hub.clock())
        return found

    monkeypatch.setattr(usage, "usable_by", then_ended)
    assert listed() == [row]
    ending[:] = [kept]
    assert listed() == []


def test_another_value_of_shared_is_refused(meter: Meter) -> None:
    """`shared` knows only `brief` (SUB-SHARED-BRIEF): another value is `400 request_invalid` with the pointer, also
    when a client sends it against the contract (the test client's request check is off for this request)."""
    writer = meter.scene.writer
    hooks = meter.hub.base.event_hooks
    meter.hub.base.event_hooks = {"request": [], "response": hooks["response"]}
    try:
        refused = writer.browser.get("/v1/me/subscriptions", params={"shared": "full"})
    finally:
        meter.hub.base.event_hooks = hooks
    assert refused.status_code == 400, refused.text
    assert refused.json()["error"] == "request_invalid"
    assert refused.json()["detail"] == {"pointers": ["/shared"]}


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


def test_a_refused_shared_subscription_is_named_apart_in_the_preview(meter: Meter) -> None:
    """ADR-091 section 3d as of 2026-12-12: a subscription of another owner the caller's sessions may use that the
    provider refused (a `blocked` limit of the hub, ADR-818 section 6) does not recover by a reset - not even by the
    future reset of its used-up week. It counts at now as on the page, leaves the line after now and is named per
    line (`held`)."""
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    usable, refused = _signed(meter, reader), _signed(meter, reader)
    for record in (usable, refused):
        _use(meter, record, reader, orgs=[meter.desk.org])
    assert _reading(meter, reader, usable, window("five_hour", 30, meter.time(3600))) == ("ok", None)
    assert _reading(meter, reader, refused, window("seven_day", 100, meter.time(2 * 86_400))) == ("ok", None)
    clock = meter.hub.clock()
    meter.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'blocked', %s, NULL, %s, %s, %s, %s)",
        new_id(),
        refused,
        clock - timedelta(minutes=5),
        meter.desk.org,
        new_id(),
        new_id(),
        clock,
    )
    response = writer.browser.get("/v1/me/subscriptions/summary")
    assert response.status_code == 200, response.text
    general = response.json()["general"]
    states = {item["key"]: (item["source"], item["state"]) for item in general["subscriptions"]}
    assert states == {usable: ("shared", "usable"), refused: ("shared", "exhausted")}
    [line] = general["preview"]["lines"]
    assert line["category"] == "workspace"
    assert line["held"] == [{"reason": "blocked", "count": 1, "subscriptions": [refused]}]
    # at now the page's figure (70 % and 0 %), after it the usable one alone: 70 %, 100 % after its 5 hours reset -
    # the refused one never comes back, also not at the reset of its week in two days
    assert line["values"][0] == 35.0
    assert line["values"][1:] == [70.0, 100.0, 100.0]
    assert [mark["at"] is not None for mark in line["milestones"]] == [True, True, True]
    # only its owner can log it in: the owner's own list asks for that login, and the owner's tile counts it; the
    # caller, who may only use it, sees the same need in `shared` and is asked nothing (ADR-1892 section 6f)
    for actor, requests in ((reader, 1), (writer, 0)):
        listed = actor.browser.get("/v1/me/subscriptions")
        assert listed.status_code == 200, listed.text
        needs = {item["id"]: item["need"] for item in listed.json()["subscriptions"]}
        attention = actor.browser.get("/v1/me/attention/summary")
        assert attention.status_code == 200, attention.text
        assert attention.json()["subscription_requests"] == requests
        if actor is writer:
            assert refused not in needs
            needs = {item["id"]: item["need"] for item in listed.json()["shared"]}
        since = format_time(clock - timedelta(minutes=5))
        assert needs[refused] == {"cause": "provider_refused", "blocker": "manual", "since": since}
        assert needs[usable] is None


def _listed_by_its_outcome(meter: Meter, writer: Actor, reader: Actor) -> None:
    """One whose measurement has no outcome is in no answer; one whose measurement failed is listed without a
    figure, beside the one that was read (ADR-1892 section 6d)."""
    unread = _signed(meter, reader)
    _use(meter, unread, reader, orgs=[meter.desk.org])
    meter.execute("DELETE FROM hub.subscription_failure WHERE credential_id = %s", unread)
    listed = writer.browser.get("/v1/me/subscriptions/summary").json()["general"]
    assert [row for row in listed["subscriptions"] if row["key"] == unread] == []
    failed = {"owner_id": reader.id, "subscription_id": unread, "failure": "unreachable", "fetched_at": meter.time(-1)}
    assert meter.status("quota", failed, meter.low) == ("ok", None)
    listed = writer.browser.get("/v1/me/subscriptions/summary").json()["general"]
    [bare] = [row for row in listed["subscriptions"] if row["key"] == unread]
    assert (bare["source"], bare["figure"], bare["state"], bare["measured_at"]) == ("shared", None, None, None)
    assert bare["failure"]["cause"] == "unreachable"
    assert listed["sections"][0]["counted"] == 2


def test_the_summary_counts_the_shared_subscriptions(meter: Meter) -> None:
    """The figures of the page (`GET /v1/me/subscriptions/summary`, ADR-091 section 3e) count a subscription of
    another owner the caller's sessions may use: listed by its ID with the source `shared` in "DFX Workspace", in the
    total, the orders and the course - figures only, nothing of its owner or the measuring device."""
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    shared = _signed(meter, reader)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    hidden = _record(meter, reader, primary=False)  # measure only: not the caller's to use
    assert _reading(meter, reader, shared, window("five_hour", 30, meter.time(3600))) == ("ok", None)
    assert _reading(meter, reader, hidden, window("five_hour", 50, meter.time(3600))) == ("ok", None)
    query = {"since": meter.time(-3600), "until": meter.time(60), "step": "300"}
    response = writer.browser.get("/v1/me/subscriptions/summary", params=query)
    assert response.status_code == 200, response.text
    general = response.json()["general"]
    [item] = general["subscriptions"]
    assert (item["key"], item["source"], item["category"], item["verdict"]) == (
        shared,
        "shared",
        "workspace",
        "verified",
    )
    assert (item["figure"]["free_percent"], item["figure"]["usable"], item["state"]) == (70, True, "usable")
    [section] = general["sections"]
    assert (section["category"], section["counted"], section["usable"]) == ("workspace", 1, 1)
    assert section["headline"]["free_percent"] == 70
    assert [part["key"] for part in section["subscriptions"]] == [shared]
    assert [found["key"] for found in general["orders"]["least_free"]] == [shared]
    # the course counts its samples: the step that holds the reading has the figure
    [line] = general["history"]["lines"]
    assert [value for value in line["values"] if value is not None][-1] == 70
    # figures only: no owner, no device
    assert reader.id not in response.text
    assert "device_id" not in response.text
    # the newest sample before a span counts as well
    now = meter.hub.clock()
    later = history.checked(meter.time(600), meter.time(1200), "300", now)
    with meter.hub.pool.connection() as connection:
        ids = [UUID(shared), UUID(hidden)]
        parts = stepcourse.record_parts(connection, later, stepcourse.grid(later, now), ids, [None, None])
    assert [(part.run, len(part.newest)) for part in parts] == [(None, 1), (None, 1)]
    # the owner reads the same record among the own ones
    owned = reader.browser.get("/v1/me/subscriptions/summary").json()["general"]["subscriptions"]
    assert [row["source"] for row in owned if row["key"] == shared] == ["record"]
    _listed_by_its_outcome(meter, writer, reader)
    # a record the hub does not verify: the verdict its owner reads, and no figure, however its reading stands
    forged = _signed(meter, reader, forged=True)
    _use(meter, forged, reader, orgs=[meter.desk.org])
    assert _reading(meter, reader, forged, window("five_hour", 10, meter.time(3600))) == ("ok", None)
    listed = writer.browser.get("/v1/me/subscriptions/summary").json()["general"]
    [found] = [row for row in listed["subscriptions"] if row["key"] == forged]
    assert (found["source"], found["verdict"], found["figure"]) == ("shared", "unverifiable", None)
    owned = reader.browser.get("/v1/me/subscriptions/summary").json()["general"]["subscriptions"]
    assert [row["verdict"] for row in owned if row["key"] == forged] == ["unverifiable"]


def _blocked(meter: Meter, key: str, at: datetime) -> None:
    """A block of the provider the hub keeps for an access (`hub.access_limit` of kind `blocked`, a `401`/`403`)."""
    meter.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, 'blocked', %s, NULL, %s, %s, %s, %s)",
        new_id(),
        key,
        at,
        meter.desk.org,
        new_id(),
        new_id(),
        meter.hub.clock(),
    )


def _asking(actor: Actor) -> tuple[dict[str, Any], list[str], int]:
    """`owner_requests` of the summary, the keys of its rows in their order and `subscription_requests` of the
    attention summary (the tile "Needs a decision")."""
    summary = actor.browser.get("/v1/me/subscriptions/summary")
    assert summary.status_code == 200, summary.text
    attention = actor.browser.get("/v1/me/attention/summary")
    assert attention.status_code == 200, attention.text
    answer = summary.json()
    rows = [row["key"] for row in answer["general"]["subscriptions"]]
    return answer["owner_requests"], rows, int(attention.json()["subscription_requests"])


def test_the_hub_names_every_subscription_that_asks_its_owner_and_counts_exactly_them(meter: Meter) -> None:
    """Owner, 2026-12-14: the figure "Action needed" and the list "Waiting for your login or check" show the same
    subscriptions, refused ones included, and their number is the hub's. `owner_requests` of the summary names them
    (`summary.owner_keys`) and its `count` is their number; the tile "Needs a decision" (`subscription_requests`) counts
    by the same rule. They are the caller's records the hub verifies whose need names a blocker: a further and the own
    subscription the provider refused, one whose device stored a need with a blocker - not one the platform logs in
    again by itself, one that does not verify, one without a need or a subscription of another owner the provider
    refused, which only its owner can log in."""
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    clock = meter.hub.clock()
    refused, checked, renewing, fine = (_signed(meter, writer) for _ in range(4))
    primary = new_id()
    sealed_record(meter, writer, primary, primary=True)
    forged = _signed(meter, writer, forged=True)
    shared = _signed(meter, reader)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    for owner, record in ((writer, refused), (writer, fine), (writer, forged), (reader, shared)):
        assert _reading(meter, owner, record, window("five_hour", 30, meter.time(3600))) == ("ok", None)
    assert _asking(writer)[0] == {"count": 0, "subscriptions": []}
    for key in (refused, forged, shared, f"own:{writer.id}"):
        _blocked(meter, key, clock - timedelta(minutes=5))
    # the measuring device's needs: one that waits for the owner's check, one the platform renews itself
    for record, need in (
        (checked, {"cause": "token_refused", "blocker": "human_check"}),
        (renewing, {"cause": "token_expiring", "blocker": None}),
    ):
        body = {"owner_id": writer.id, "subscription_id": record, "unavailable": True, "fetched_at": meter.time(-2)}
        assert meter.status("quota", {**body, "need": need}, meter.low) == ("ok", None)
    named, rows, tile = _asking(writer)
    # the refused further one, the refused own one and the one waiting for a check, in the order of the rows
    assert set(named["subscriptions"]) == {refused, primary, checked}
    assert named["subscriptions"] == [key for key in rows if key in named["subscriptions"]]
    assert named["count"] == len(named["subscriptions"]) == tile == 3
    # the page of the list: every one of them once, the longest waiting first
    listed, totals = walk(writer.browser, "/v1/me/subscriptions/summary", "entries", limit=1, part="owner_requests")
    own = writer.browser.get("/v1/me/subscriptions").json()["subscriptions"]
    since = {row["id"]: row["need"]["since"] for row in own if row["need"] is not None}
    assert listed == sorted(named["subscriptions"], key=lambda key: (since[key], key))
    assert totals == {3}
    first = writer.browser.get("/v1/me/subscriptions/summary", params={"limit": "1"}).json()["owner_requests"]
    assert first == {"count": 3, "subscriptions": listed[:1]}
    nothing = meter.scene.stranger.browser.get("/v1/me/subscriptions/summary", params={"part": "owner_requests"}).json()
    assert (nothing["entries"], nothing["total"]) == ([], 0)
    # every other row is listed and asks nothing: the renewing, the fine, the forged and the shared refused one
    assert {renewing, fine, forged, shared} <= set(rows) - set(named["subscriptions"])
    # the shared one asks only its owner, in the owner's own figure and tile
    assert _asking(reader)[0] == {"count": 1, "subscriptions": [shared]}
    assert _asking(reader)[2] == 1


def test_the_shared_subscriptions_are_read_by_pages(meter: Meter) -> None:
    """Every row once by its ID, as in the whole answer; the first ones and their number come with `limit`."""
    writer, reader, path = meter.scene.writer, meter.scene.reader, "/v1/me/subscriptions"
    for _ in range(3):
        _use(meter, _record(meter, reader, primary=False), reader, orgs=[meter.desk.org])
    listed = sorted(_shared(writer), key=lambda row: str(row["id"]))
    assert len(listed) == 3
    for limit in (1, 2, 3):
        assert walk(writer.browser, path, "shared", limit=limit, part="shared") == (listed, {3})
    cut = writer.browser.get(path, params={"limit": "2"}).json()
    assert (cut["shared"], cut["shared_total"], cut["subscriptions_total"]) == (listed[:2], 3, 0)
    org = meter.desk.org
    groups = [{"via": org, "total": 3}]
    assert cut["groups"] == groups
    for asked, rows in (({"via": org, "provider": "claude"}, listed), ({"via": "pool"}, []), ({"via": new_id()}, [])):
        found = writer.browser.get(path, params={"part": "shared", **asked}).json()
        # the groups say what is there, whatever `via` leaves
        assert (found["shared"], found["total"], found["groups"]) == (rows, len(rows), groups)
    other = writer.browser.get(path, params={"part": "shared", "provider": "openai"}).json()
    assert (other["shared"], other["total"], other["groups"]) == ([], 0, [])


@each_kind()
def test_a_usable_subscription_without_an_address_there_is_listed_by_the_organization_it_served_the_caller_in(
    meter: Meter, subscription_kind: str
) -> None:
    """ADR-703 section 6: a subscription the caller's sessions may use in one organization counts as one of the
    workspace only while that organization holds its address. Without it the entry of "Who used how much" is the one of
    a subscription that served the caller: the address of the organization it did so in and the caller's own use alone.
    Without an address there either it is not listed."""
    writer, reader, admin, org = meter.scene.writer, meter.scene.reader, meter.scene.admin, meter.desk.org
    other = _second_org(meter, writer)
    record = _record(meter, reader, primary=False, kind=subscription_kind)
    _use(meter, record, reader, orgs=[org])
    # the test database stores an address in each organization a use figure names (`subscription_addresses.FIXTURES`)
    for person, place in ((writer, other), (admin, org)):
        meter.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
            " VALUES (%s, %s, %s, %s, %s, %s, 1, 10, 0, 0, 0)",
            record,
            reader.id,
            person.id,
            place,
            new_id(),
            slot_of(meter.hub.clock() - timedelta(minutes=10)),
        )

    def listed() -> list[tuple[str, bool, str, set[str]]]:
        """Per entry its record, whether it is the workspace's, the organization of its address and its people."""
        return [
            (
                entry["subscription_id"],
                entry["workspace"],
                entry["address"]["sealed"]["org_id"],
                {person["user_id"] for person in entry["people"]},
            )
            for entry in _usage(writer, "period=week")["subscriptions"]
        ]

    def ended(place: str) -> None:
        meter.execute(
            "INSERT INTO hub.subscription_address (record_id, org_id, reason, written_at) VALUES (%s, %s, 'login', %s)",
            record,
            place,
            meter.hub.clock(),
        )

    assert listed() == [(record, True, org, {writer.id, admin.id})]
    assert [row["id"] for row in _shared(writer)] == [record]
    ended(org)
    assert listed() == [(record, False, other, {writer.id})]
    assert _shared(writer) == []
    ended(other)
    assert listed() == []
