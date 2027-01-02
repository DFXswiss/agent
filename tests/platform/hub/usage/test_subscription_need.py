"""U-HUB-usage (SUB-NEED, 2026-12-01: a subscription is never "not readable"): `quota.need` of the measuring device is
kept per record (a further subscription, or the owner's primary record), `GET /v1/me/subscriptions` names it with
since when, a new blocker notifies the owner once (`subscription.attention`, account level) and the need stays until a
reading without one clears it (no job of the hub removes it)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.outbox.bodies import QuotaNeed
from agent_hub.subscriptions import need
from tests.platform.hub import subscription_addresses as scenes
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.usage.test_subscription_quotas import _further
from tests.platform.kind_cases import each_kind

CAUSES = ("token_expiring", "token_expired", "token_refused", "renewal_failed")
"""Every cause a measuring device names."""


def _needs(owner: Actor) -> dict[str, Any]:
    response = owner.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    return {item["id"]: item["need"] for item in response.json()["subscriptions"]}


def _notices(owner: Actor) -> list[dict[str, Any]]:
    response = owner.browser.get("/v1/notifications?account=1")
    assert response.status_code == 200, response.text
    rows: list[dict[str, Any]] = response.json()["notifications"]
    return [row for row in rows if row["kind"] == need.KIND]


def _unavailable(meter: Meter, owner: Actor, at: str, wanted: dict[str, Any] | None, **extra: str) -> object:
    body: dict[str, Any] = {"owner_id": owner.id, "unavailable": True, "fetched_at": at, **extra}
    if wanted is not None:
        body["need"] = wanted
    return meter.status("quota", body, meter.low)


def test_a_need_is_kept_named_with_since_and_notified_once_per_new_blocker(meter: Meter) -> None:
    writer = meter.scene.writer
    meter.subscribe(writer)
    record = _further(meter, writer)
    first, second, third = meter.time(-30), meter.time(-20), meter.time(-10)
    # the platform logs it in by itself: named, nobody is asked
    renewing = {"cause": "token_expired", "blocker": None}
    assert _unavailable(meter, writer, first, renewing, subscription_id=record) == ("ok", None)
    assert _needs(writer)[record] == {**renewing, "since": first}
    assert _notices(writer) == []
    # the platform's own login stopped at a check for humans: the owner is asked once, since stays
    check = {"cause": "token_expired", "blocker": "human_check"}
    assert _unavailable(meter, writer, second, check, subscription_id=record) == ("ok", None)
    assert _needs(writer)[record] == {**check, "since": first}
    [notice] = _notices(writer)
    assert notice["org_id"] is None
    assert notice["ref"] == f"human_check:{record}:token_expired"
    assert notice["read_at"] is None
    # the same blocker again (the next reading) asks nobody again; a late report of before changes nothing
    assert _unavailable(meter, writer, third, check, subscription_id=record) == ("ok", None)
    assert _unavailable(meter, writer, meter.time(-40), renewing, subscription_id=record) == ("ok", None)
    assert _needs(writer)[record] == {**check, "since": first}
    assert len(_notices(writer)) == 1
    # a reading without a need - the owner logged it in - clears it; an older one would not
    body = {**meter.quota_body(writer.id, window("seven_day", 3), fetched=meter.time(-1)), "subscription_id": record}
    assert meter.status("quota", body, meter.low) == ("ok", None)
    assert _needs(writer)[record] is None
    # rule E-66: the cleared need is kept in row_history (by its owner)
    [(op, key, old, kind, sel)] = history(meter.hub.pool, "subscription_need", "delete")
    assert (op, key, old["cause"], old["blocker"], kind, sel) == (
        "delete",
        {"credential_id": record},
        "token_expired",
        "human_check",
        "user",
        writer.id,
    )
    # the need goes with its record
    assert _unavailable(meter, writer, meter.time(0), check, subscription_id=record) == ("ok", None)
    meter.execute("DELETE FROM hub.credential WHERE id = %s", record)
    assert meter.rows("SELECT count(*) FROM hub.subscription_need") == [(0,)]


def test_a_login_the_platform_gave_up_is_told_apart_from_one_it_still_tries(meter: Meter) -> None:
    writer = meter.scene.writer
    meter.subscribe(writer)
    record = _further(meter, writer)
    first, ended = meter.time(-50), meter.time(-35)
    failed = {"cause": "token_expired", "blocker": "login_failed"}
    shown = {**failed, "since": first}
    # still tried again, then given up, then tried again after a person's login that ended as well
    for ago, sent, told in (
        (50, failed, shown),
        (30, {**failed, "given_up_at": ended}, {**shown, "given_up_at": ended}),
        (20, failed, shown),
        (10, {**failed, "given_up_at": ended}, {**shown, "given_up_at": ended}),
    ):
        at = first if ago == 50 else meter.time(-ago)
        assert _unavailable(meter, writer, at, sent, subscription_id=record) == ("ok", None)
        assert _needs(writer)[record] == told
    assert len(_notices(writer)) == 1  # the same blocker and cause: nobody is asked again
    # the clock of a device may be ahead: nothing was given up after the hub got the report
    ahead = {**failed, "given_up_at": meter.time(3600)}
    assert _unavailable(meter, writer, meter.time(-5), ahead, subscription_id=record) == ("ok", None)
    assert _needs(writer)[record] == {**shown, "given_up_at": meter.time(0)}
    # a login that never completed is none the platform makes
    incomplete = {"cause": "login_incomplete", "blocker": "manual", "version": 1}
    assert QuotaNeed.model_validate(incomplete).given_up_at is None
    with pytest.raises(ValueError, match="never completed"):
        QuotaNeed.model_validate({**incomplete, "given_up_at": ended})


def test_the_need_of_the_primary_record_and_of_records_that_are_not_the_owners(meter: Meter) -> None:
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(writer)
    meter.subscribe(reader)
    primary = str(meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s AND is_primary", writer.id)[0][0])
    expiring = {"cause": "token_expiring", "blocker": "manual"}
    at = meter.time(-5)
    body = {**meter.quota_body(writer.id, window("seven_day", 3), fetched=at), "need": expiring}
    assert meter.status("quota", body, meter.low) == ("ok", None)
    assert _needs(writer)[primary] == {**expiring, "since": at}
    assert [notice["ref"] for notice in _notices(writer)] == [f"manual:{primary}:token_expiring"]
    # a record of somebody else, or one that does not exist, keeps nothing
    check = {"cause": "token_refused", "blocker": "human_check"}
    theirs = _further(meter, reader)
    assert _unavailable(meter, writer, meter.time(-4), check, subscription_id=theirs) == ("ok", None)
    assert _unavailable(meter, writer, meter.time(-4), check, subscription_id=new_id()) == ("ok", None)
    assert _unavailable(meter, writer, meter.time(-4), None, subscription_id=theirs) == ("ok", None)
    assert meter.rows("SELECT count(*) FROM hub.subscription_need") == [(1,)]
    assert _notices(reader) == []
    # an owner without a primary record (still measured for a further one): nothing to keep
    _further(meter, writer)
    meter.execute("DELETE FROM hub.credential WHERE id = %s", primary)
    assert _unavailable(meter, writer, meter.time(-3), check) == ("ok", None)
    assert meter.rows("SELECT count(*) FROM hub.subscription_need") == [(0,)]


@pytest.mark.parametrize("which", ["primary", "further"])
@pytest.mark.parametrize("blocker", [None, "human_check"])
def test_a_403_alone_is_shown_as_unreadable_and_a_stored_need_goes_before_it(
    meter: Meter, which: str, blocker: str | None
) -> None:
    """The usage endpoint refused the reading alone (`403`): the device reports it unreadable without a need, and
    the hub names `unreadable`. A need of a `401` the device reports goes before it, while the platform's own login runs
    (blocker null) and after it stopped at a check for humans; a later report without a need withdraws it. The owner is
    told once of the refusal and once of the check, and `since` is the first refusal (ADR-1892 section 6f)."""
    writer = meter.scene.writer
    meter.subscribe(writer)
    if which == "further":
        record, extra = (found := _further(meter, writer)), {"subscription_id": found}
    else:
        record, extra = str(meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s", writer.id)[0][0]), {}
    first, second, third = meter.time(-30), meter.time(-20), meter.time(-10)
    assert _unavailable(meter, writer, first, None, **extra) == ("ok", None)
    assert _needs(writer)[record] == {"cause": "unreadable", "blocker": "manual", "since": first}
    told = [f"manual:{record}:unreadable"]
    assert [notice["ref"] for notice in _notices(writer)] == told
    wanted = {"cause": "renewal_failed", "blocker": blocker}
    assert _unavailable(meter, writer, second, wanted, **extra) == ("ok", None)
    assert _needs(writer)[record] == {**wanted, "since": first}
    told += [] if blocker is None else [f"{blocker}:{record}:renewal_failed"]
    assert sorted(notice["ref"] for notice in _notices(writer)) == sorted(told)
    assert _unavailable(meter, writer, third, None, **extra) == ("ok", None)
    assert _needs(writer)[record] == {"cause": "unreadable", "blocker": "manual", "since": first}
    assert sorted(notice["ref"] for notice in _notices(writer)) == sorted(told)  # still unread: not told again


def test_a_read_notification_is_sent_again_for_the_next_occasion(meter: Meter) -> None:
    writer = meter.scene.writer
    meter.subscribe(writer)
    record = _further(meter, writer)
    check = {"cause": "token_expired", "blocker": "human_check"}
    assert _unavailable(meter, writer, meter.time(-30), check, subscription_id=record) == ("ok", None)
    [notice] = _notices(writer)
    read = writer.browser.post("/v1/notifications/read", json={"ids": [notice["notification_id"]]})
    assert read.status_code == 200, read.text
    # the platform renewed it for a moment (no blocker), then the check came back: asked again
    renewing = {"cause": "token_expired", "blocker": None}
    assert _unavailable(meter, writer, meter.time(-20), renewing, subscription_id=record) == ("ok", None)
    assert _unavailable(meter, writer, meter.time(-10), check, subscription_id=record) == ("ok", None)
    assert len(_notices(writer)) == 2
    # a still unread one of the same kind is not repeated
    assert _unavailable(meter, writer, meter.time(-9), renewing, subscription_id=record) == ("ok", None)
    assert _unavailable(meter, writer, meter.time(-8), check, subscription_id=record) == ("ok", None)
    assert len(_notices(writer)) == 2


def test_a_new_cause_with_the_same_blocker_is_told_once_and_replaces_the_unread_one(meter: Meter) -> None:
    """An early word that a login ends does not silence its end: each cause is told once while the need lasts, also when
    two of them take turns, and the newest one takes the place of an unread one about the cause before it."""
    writer = meter.scene.writer
    meter.subscribe(writer)
    record = _further(meter, writer)

    def report(ago: int, cause: str) -> None:
        wanted = {"cause": cause, "blocker": "manual"}
        assert _unavailable(meter, writer, meter.time(-ago), wanted, subscription_id=record) == ("ok", None)

    def read_all() -> None:
        ids = [notice["notification_id"] for notice in _notices(writer) if notice["read_at"] is None]
        assert writer.browser.post("/v1/notifications/read", json={"ids": ids}).status_code == 200

    def told(*, unread: bool = False) -> list[str]:
        found = [notice for notice in _notices(writer) if not unread or notice["read_at"] is None]
        return sorted(notice["ref"].rpartition(":")[2] for notice in found)

    report(60, "token_expiring")
    report(50, "token_expired")
    assert told() == ["token_expired", "token_expiring"]
    assert told(unread=True) == ["token_expired"]  # the newest cause alone is open
    read_all()
    report(40, "token_expired")
    assert told(unread=True) == []  # the same need as before, no news
    report(30, "token_refused")
    everything = ["token_expired", "token_expiring", "token_refused"]
    assert (told(), told(unread=True)) == (everything, ["token_refused"])
    read_all()
    for ago, cause in ((20, "token_expiring"), (10, "token_refused")):
        report(ago, cause)
        assert (told(), told(unread=True)) == (everything, [])


def elect_for_the_organization(meter: Meter) -> str:
    """The device `low` holds the organization's credential key, so the hub elects it for the organization (ADR-1892);
    the organization's ID."""
    owner, now = str(meter.desk.org), meter.hub.clock()
    meter.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)", owner, now
    )
    meter.execute(
        "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
        " VALUES ('cred', %s, 1, %s, %s, %s, %s, %s)",
        owner, meter.low.id, b"wrap", meter.low.id, bytes(64), now,
    )  # fmt: skip
    return owner


def _records_of_the_organization(meter: Meter, owner: str, kind: str, count: int) -> list[str]:
    """Records of `kind` of the organization, which the device `low` measures."""
    now, records = meter.hub.clock(), [new_id() for _ in range(count)]
    for record in records:
        meter.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, 'org', %s, false)",
            record, owner, kind, b"ct", bytes(64), now, now,
        )  # fmt: skip
    seen(meter.hub)
    assert meter.poll_owners(meter.low) == [owner]
    return records


@each_kind()
@pytest.mark.parametrize("cause", ["address_unknown", "token_expired"])
def test_a_subscription_in_no_list_is_told_alone_beside_the_notification_of_several(
    meter: Meter, owner: psycopg.Connection[Any], cause: str, subscription_kind: str
) -> None:
    """The notification of several opens a list, and a record from before without an address is in none: whatever its
    need, it is told with its own link, while the notification of several is unread, as the second one that waits, and
    it makes none of several for the next one."""
    org, admin = elect_for_the_organization(meter), meter.scene.admin
    *records, unnamed = _records_of_the_organization(meter, org, subscription_kind, 3)
    scenes.legacy(owner, unnamed)

    def report(record: str, ago: int, why: str) -> None:
        body = {"owner_id": org, "unavailable": True, "fetched_at": meter.time(-ago), "subscription_id": record}
        wanted = {"cause": why, "blocker": "manual"}
        assert meter.status("quota", {**body, "need": wanted}, meter.low) == ("ok", None)

    def unread() -> list[str]:
        return sorted(notice["ref"] for notice in _notices(admin) if notice["read_at"] is None)

    def begin_anew() -> None:
        """The subscription needed nothing for a while, and its notification is gone."""
        meter.execute("DELETE FROM hub.subscription_need WHERE credential_id = %s", unnamed)
        meter.execute("DELETE FROM hub.notification WHERE ref = %s", alone)

    alone, first = f"manual:{unnamed}:{cause}", f"manual:{records[0]}:token_expired"
    several = f"several:{org}:logins"
    report(unnamed, 50, cause)
    report(records[0], 40, "token_expired")
    assert unread() == sorted([alone, first])
    begin_anew()
    report(unnamed, 30, cause)  # the second one that waits
    assert unread() == sorted([alone, first])
    report(records[1], 20, "token_expired")
    assert unread() == sorted([alone, several])
    begin_anew()
    report(unnamed, 10, cause)
    assert unread() == sorted([alone, several])
    [notice] = [found for found in _notices(admin) if found["ref"] == alone]
    assert notice["target"] == {"kind": "subscriptions", "subscription": unnamed}


@each_kind()
def test_an_admin_is_told_once_of_several_subscriptions_that_wait_at_the_same_time(
    meter: Meter, subscription_kind: str
) -> None:
    """One notification of an organization stands for every subscription that waits while it is unread; once it was read
    the next one is told alone again, and a subscription that needs nothing any more is not counted with it. Those the
    provider refused stay one each."""
    now, owner, admin = meter.hub.clock(), elect_for_the_organization(meter), meter.scene.admin
    records = _records_of_the_organization(meter, owner, subscription_kind, 6)

    def report(record: str, ago: int, blocker: str | None, cause: str = "token_expired") -> None:
        body = {"owner_id": owner, "unavailable": True, "fetched_at": meter.time(-ago), "subscription_id": record}
        assert meter.status("quota", {**body, "need": {"cause": cause, "blocker": blocker}}, meter.low) == ("ok", None)

    def unread() -> list[str]:
        return sorted(notice["ref"] for notice in _notices(admin) if notice["read_at"] is None)

    def read_all() -> None:
        ids = [notice["notification_id"] for notice in _notices(admin) if notice["read_at"] is None]
        assert admin.browser.post("/v1/notifications/read", json={"ids": ids}).status_code == 200

    several = f"several:{owner}:logins"
    report(records[0], 60, "human_check")
    assert unread() == [f"human_check:{records[0]}:token_expired"]
    # another blocker of the same one is no second subscription
    report(records[0], 55, "login_failed")
    assert unread() == sorted(f"{blocker}:{records[0]}:token_expired" for blocker in ("human_check", "login_failed"))
    for ago, record in zip((50, 45, 40), records[1:4], strict=True):
        report(record, ago, "human_check")
        assert unread() == [several]
    [grouped] = [notice for notice in _notices(admin) if notice["ref"] == several]
    assert (grouped["detail"], grouped["target"]) == ({"several": owner}, {"kind": "subscriptions", "org": owner})
    read_all()
    # the next one alone; the platform renewed it meanwhile, so the one after it is alone as well
    report(records[4], 30, "human_check")
    assert unread() == [f"human_check:{records[4]}:token_expired"]
    report(records[4], 25, None)
    report(records[5], 20, "human_check")
    assert unread() == sorted(f"human_check:{record}:token_expired" for record in records[4:])
    # a notification of the provider's refusal is neither counted nor replaced
    read_all()
    refused = f"manual:{records[0]}:provider_refused"
    with meter.hub.pool.connection() as connection:
        need.notify(connection, UUID(admin.id), refused, now)
    report(records[4], 10, "human_check")
    assert unread() == sorted([refused, f"human_check:{records[4]}:token_expired"])


@each_kind()
@pytest.mark.parametrize("holder", ["person", "organization"])
def test_the_need_of_every_record_is_kept_by_its_id(meter: Meter, holder: str, subscription_kind: str) -> None:
    """ADR-1882, section "Built: the need of every login": the device that renews the records of an owner reports what
    each of them needs by its ID, the same way for both programs and for a person and an organization; a report without
    a need clears exactly that one - for the first program it is a refused reading, so the hub's own need `unreadable`
    takes its place (ADR-1892 section 6f). Who can log in is told: the person of each record and its newest cause, the
    organization's admin of the first one, and once of several with the second one, whose notification takes the place
    of the first."""
    now = meter.hub.clock()
    if holder == "organization":
        owner, told_to, owner_kind = elect_for_the_organization(meter), meter.scene.admin, "org"
    else:
        owner, told_to, owner_kind = meter.scene.writer.id, meter.scene.writer, "user"
    records = [new_id(), new_id()]
    # an organization's records of the first program are all further ones (migration 20261221110000)
    kind = subscription_kind
    first = None if (holder, kind) == ("organization", "claude_subscription") else records[0]
    for record in records:
        meter.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " owner_kind, created_at, is_primary)"
            " VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s, %s)",
            record, owner, kind, b"ct", bytes(64), now, owner_kind, now, record == first,
        )  # fmt: skip
    seen(meter.hub)
    assert meter.poll_owners(meter.low) == [owner]

    def report(record: str, at: str, need_: dict[str, Any] | None) -> object:
        body: dict[str, Any] = {"owner_id": owner, "unavailable": True, "fetched_at": at, "subscription_id": record}
        return meter.status("quota", body if need_ is None else {**body, "need": need_}, meter.low)

    kept = "SELECT credential_id::text, cause, blocker FROM hub.subscription_need ORDER BY credential_id"
    several = f"several:{owner}:logins"
    told = [f"manual:{records[0]}:{CAUSES[0]}", several] if holder == "organization" else []
    for ago, cause in zip((9, 8, 7, 6), CAUSES, strict=True):
        for record in records:
            assert report(record, meter.time(-ago), {"cause": cause, "blocker": "manual"}) == ("ok", None)
        assert meter.rows(kept) == [(record, cause, "manual") for record in sorted(records)]
        # the person's newest cause of each is open; for an organization the one of several stands for every cause
        newest = [f"manual:{record}:{cause}" for record in records]
        told += [] if holder == "organization" else newest
        assert sorted(notice["ref"] for notice in _notices(told_to)) == sorted(told)
        unread = [notice["ref"] for notice in _notices(told_to) if notice["read_at"] is None]
        assert sorted(unread) == ([several] if holder == "organization" else sorted(newest))
    assert report(records[-1], meter.time(-3), None) == ("ok", None)
    left = [(record, CAUSES[-1], "manual") for record in records[:-1]]
    if kind == "claude_subscription":
        left.append((records[-1], "unreadable", "manual"))
    assert meter.rows(kept) == sorted(left)
