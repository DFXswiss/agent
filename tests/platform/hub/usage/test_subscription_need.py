"""U-HUB-usage (SUB-NEED, 2026-12-01: a subscription is never "not readable"): `quota.need` of the measuring device is
kept per record (a further subscription, or the owner's primary record), `GET /v1/me/subscriptions` names it with
since when, a new blocker notifies the owner once (`subscription.attention`, account level) and the need stays until a
reading without one clears it (no job of the hub removes it)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.models import access
from agent_hub.subscriptions import need
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import PROGRAMS, Meter, window
from tests.platform.hub.usage.test_subscription_outcomes import _record, copy_of
from tests.platform.hub.usage.test_subscription_quotas import _further
from tests.platform.kind_cases import each_kind

CAUSES = ("login_ending", "token_expiring", "token_expired", "token_refused", "renewal_failed")
"""Every cause a measuring device names of a login."""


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


ENDING = {"cause": "login_ending", "blocker": "manual"}


def _report(
    meter: Meter, kind: str, record: str, at: str, *, worked: bool, wanted: dict[str, Any] | None = None, **extra: Any
) -> None:
    """A reading of the writer's further `record`, `worked` or refused, with what the login needs: in the reading itself
    for the first program, in an item beside it for the second one."""
    family = dict(PROGRAMS)[kind]
    base = {"owner_id": meter.scene.writer.id, "subscription_id": record, "fetched_at": at, **copy_of(meter, record)}
    body = {**base, **({"windows": [window("seven_day", 3)]} if worked else {"unavailable": True}), **extra}
    items = [body] if family is None else [{**body, "family": family}]
    if wanted is not None and family is None:
        body["need"] = wanted
    elif wanted is not None:
        items.append({**base, "unavailable": True, "need": wanted})
    for item in items:
        assert meter.status("quota", item, meter.low) == ("ok", None)


@each_kind()
def test_a_login_that_ends_soon_stays_in_service_and_yields_to_every_other_cause(
    meter: Meter, subscription_kind: str
) -> None:
    """`login_ending` stands behind every other cause (ADR-092 section 2): its record stays a choice for the sessions, a
    refused reading takes its place, and without a reading that worked it takes the place of none. The need on either
    side of it has a `since` of its own, and the one after it is told although its blocker is the same."""
    writer, kind = meter.scene.writer, subscription_kind
    record = _record(meter, writer, kind, further=True)
    meter.hub.clock.advance(20)  # only a report made since the record was stored can take it out of service
    at = [meter.time(-10 + 2 * step) for step in range(5)]

    def out_of_service() -> set[str]:
        with meter.hub.pool.connection() as connection:
            return access.needing_login(connection, [UUID(record)])

    def told() -> list[str]:
        return sorted(notice["ref"].rpartition(":")[2] for notice in _notices(writer))

    def needed() -> dict[str, Any] | None:
        found: dict[str, Any] | None = {item["id"]: item["need"] for item in _items(writer, kind)}[record]
        return found

    _report(meter, kind, record, at[0], worked=True, wanted=ENDING)
    assert (needed(), out_of_service(), told()) == ({**ENDING, "since": at[0]}, set(), ["login_ending"])
    _report(meter, kind, record, at[1], worked=False)
    unreadable = {"cause": "unreadable", "blocker": "manual", "since": at[1]}
    assert (needed(), told()) == (unreadable, ["login_ending", "unreadable"])
    late = {"owner_id": writer.id, "subscription_id": record, "unavailable": True, "fetched_at": at[2], "need": ENDING}
    assert meter.status("quota", late, meter.low) == ("ok", None)
    assert needed() == unreadable
    _report(meter, kind, record, at[3], worked=True, wanted=ENDING)
    assert (needed(), out_of_service()) == ({**ENDING, "since": at[3]}, set())
    refused = {"cause": "token_refused", "blocker": "manual"}
    _report(meter, kind, record, at[4], worked=False, wanted=refused)
    assert (needed(), out_of_service()) == ({**refused, "since": at[4]}, {record})


@each_kind()
def test_the_list_names_the_end_of_a_login_only_as_read_in_the_stored_record(
    meter: Meter, subscription_kind: str
) -> None:
    writer, kind = meter.scene.writer, subscription_kind
    record = _record(meter, writer, kind, further=True)
    ends, other = meter.time(20 * 86_400), meter.time(30 * 86_400)
    copied = {"read_copy": {"id": record, "sig": b64u_encode(bytes(64))}}  # of another version than the stored one
    steps: list[tuple[dict[str, Any], str | None, int]] = [
        ({}, None, 0),
        ({"login_ends_at": None}, None, 0),  # as the record has it already
        ({"login_ends_at": ends}, ends, 1),
        ({"login_ends_at": ends}, ends, 1),  # every reading names the end: the same one writes nothing
        ({}, ends, 1),  # an item that says nothing of it
        ({"login_ends_at": other, **copied}, ends, 1),
        ({"login_ends_at": None}, None, 2),
    ]
    for step, (said, shown, kept) in enumerate(steps):
        _report(meter, kind, record, meter.time(-80 + 10 * step), worked=True, **said)
        assert [(item["id"], item["login_ends_at"]) for item in _items(writer, kind)] == [(record, shown)], said
        former = [old for _op, _key, old, *_ in history(meter.hub.pool, "credential", "update")]
        assert sum("login_ends_at" in old for old in former) == kept, said  # a write leaves its former value
    _report(meter, kind, record, meter.time(-1), worked=False, login_ends_at=other)  # a refused reading opened it too
    assert [item["login_ends_at"] for item in _items(writer, kind)] == [other]


def _items(owner: Actor, kind: str) -> list[dict[str, Any]]:
    """The rows of the one list of the kind."""
    response = owner.browser.get("/v1/me/subscriptions?list=one")
    assert response.status_code == 200, response.text
    return [item for item in response.json()["subscriptions"] if item["kind"] == kind]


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


@pytest.mark.parametrize("kind", ["claude_subscription", "openai_subscription"])
@pytest.mark.parametrize("holder", ["person", "organization"])
def test_the_need_of_every_record_is_kept_by_its_id(meter: Meter, holder: str, kind: str) -> None:
    """ADR-1882, section "Built: the need of every login": the device that renews the records of an owner reports what
    each of them needs by its ID, the same way for both programs and for a person and an organization; a report without
    a need clears exactly that one - for the first program it is a refused reading, so the hub's own need `unreadable`
    takes its place (ADR-1892 section 6f). Who can log in is told once per record: the person, or the organization's
    admin."""
    now = meter.hub.clock()
    if holder == "organization":
        owner, told_to, owner_kind = elect_for_the_organization(meter), meter.scene.admin, "org"
    else:
        owner, told_to, owner_kind = meter.scene.writer.id, meter.scene.writer, "user"
    records = [new_id(), new_id()]
    # an organization's records of the first program are all further ones (migration 20261221110000)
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
    told: list[str] = []
    for ago, cause in zip((9, 8, 7, 6, 5), CAUSES, strict=True):
        for record in records:
            assert report(record, meter.time(-ago), {"cause": cause, "blocker": "manual"}) == ("ok", None)
        assert meter.rows(kept) == [(record, cause, "manual") for record in sorted(records)]
        # told with the first one that waits for them, not again while it does; the login worked while its end was the
        # only need, so the cause after that one is told as well
        if cause in CAUSES[:2]:
            told += [f"manual:{record}:{cause}" for record in records]
        assert sorted(notice["ref"] for notice in _notices(told_to)) == sorted(told)
    assert report(records[-1], meter.time(-3), None) == ("ok", None)
    left = [(record, CAUSES[-1], "manual") for record in records[:-1]]
    if kind == "claude_subscription":
        left.append((records[-1], "unreadable", "manual"))
    assert meter.rows(kept) == sorted(left)
