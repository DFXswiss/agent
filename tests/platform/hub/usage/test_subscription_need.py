"""U-HUB-usage (SUB-NEED, 2026-12-01: a subscription is never "not readable"): `quota.need` of the measuring device is
kept per record (a further subscription, or the owner's primary record), `GET /v1/me/subscriptions` names it with
since when, a new blocker notifies the owner once (`subscription.attention`, account level) and the need stays until a
reading without one clears it (no job of the hub removes it)."""

from __future__ import annotations

from typing import Any

from agent_hub.subscriptions import need
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.usage.test_subscription_quotas import _further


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
