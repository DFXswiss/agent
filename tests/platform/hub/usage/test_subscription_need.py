"""U-HUB-usage (SUB-NEED, 2026-12-01: a subscription is never "not readable"): `quota.need` of the measuring device is
kept per record (a further subscription, or the owner's primary record), `GET /v1/me/subscriptions` names it with
since when, a new blocker notifies the owner once (`subscription.attention`, account level) and the need stays until a
reading without one clears it (no job of the hub removes it)."""

from __future__ import annotations

import re
import secrets
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials.records import LOGIN_AT, SAME_LOGIN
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
    meter: Meter,
    kind: str,
    record: str,
    at: str,
    *,
    worked: bool,
    wanted: dict[str, Any] | None = None,
    device: Actor | None = None,
    copy: dict[str, Any] | None = None,
    **extra: Any,
) -> None:
    """A reading of the writer's further `record`, `worked` or refused, with what the login needs: in the reading itself
    for the first program, in an item beside it for the second one. `device`: the low one without it; `copy`: the
    version it read, the stored one without it."""
    family = dict(PROGRAMS)[kind]
    read = copy_of(meter, record) if copy is None else copy
    base = {"owner_id": meter.scene.writer.id, "subscription_id": record, "fetched_at": at, **read}
    body = {**base, **({"windows": [window("seven_day", 3)]} if worked else {"unavailable": True}), **extra}
    items = [body] if family is None else [{**body, "family": family}]
    if wanted is not None and family is None:
        body["need"] = wanted
    elif wanted is not None:
        items.append({**base, "unavailable": True, "need": wanted})
    for item in items:
        assert meter.status("quota", item, device or meter.low) == ("ok", None)


def _word(meter: Meter, record: str, at: str, copy: dict[str, Any]) -> None:
    """The low device says that the login ends soon, without a reading that shows that it works now."""
    body = {"owner_id": meter.scene.writer.id, "subscription_id": record, "unavailable": True, "fetched_at": at}
    assert meter.status("quota", {**body, "need": ENDING, **copy}, meter.low) == ("ok", None)


def _stored(meter: Meter, record: str) -> tuple[str, bool]:
    """The cause the hub keeps of the record, and whether that takes the record out of service."""
    [(cause,)] = meter.rows("SELECT cause FROM hub.subscription_need WHERE credential_id = %s", record)
    with meter.hub.pool.connection() as connection:
        return cause, access.needing_login(connection, [UUID(record)]) == {record}


def _written(meter: Meter, record: str, *, kept: bool = False) -> None:
    """A new version of the record is stored one second later, with a new login or with the one it held (`kept`)."""
    meter.hub.clock.advance(1)
    same = f"{SAME_LOGIN.format(c='credential', version='version + 1')}, " if kept else ""
    meter.execute(
        f"UPDATE hub.credential SET {same}version = version + 1, sig = %s, updated_at = %s WHERE id = %s",
        secrets.token_bytes(64),
        meter.hub.clock(),
        record,
    )
    meter.hub.clock.advance(1)


OUT_OF_SERVICE = {
    "token_expiring": False,
    "token_expired": True,
    "token_refused": True,
    "renewal_failed": True,
    "address_unknown": False,
    "login_incomplete": True,
    "unreadable": False,
}
"""Every cause the hub keeps beside `login_ending`, and whether it takes the record out of service. `login_ending`
follows none of them on the word of a device, and each of them once the login is known to have worked since."""


def test_every_cause_the_hub_keeps_is_judged_beside_the_end_of_a_login(meter: Meter) -> None:
    [(check,)] = meter.rows(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'subscription_need_cause_check'"
    )
    assert set(re.findall(r"'(\w+)'", check)) == {*OUT_OF_SERVICE, "login_ending"}


@each_kind()
@pytest.mark.parametrize("cause", OUT_OF_SERVICE)
def test_the_end_of_a_login_follows_another_cause_only_after_a_reading_that_worked_since(
    meter: Meter, subscription_kind: str, cause: str
) -> None:
    writer, kind = meter.scene.writer, subscription_kind
    record = _record(meter, writer, kind, further=True)
    meter.hub.clock.advance(20)
    at = [meter.time(-10 + 2 * step) for step in range(5)]
    _report(meter, kind, record, at[0], worked=True)  # from before the cause: it proves nothing
    meter.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id,"
        " record_version) VALUES (%s, %s, %s, 'manual', %s, %s, %s, 1)",
        record, writer.id, cause, at[1], at[1], meter.low.id,
    )  # fmt: skip
    kept = (cause, OUT_OF_SERVICE[cause])
    assert _stored(meter, record) == kept
    for place, copy in ((2, copy_of(meter, record)), (3, {})):  # a runner from before names no copy
        _word(meter, record, at[place], copy)
        assert _stored(meter, record) == kept
    _report(meter, kind, record, at[4], worked=True, wanted=ENDING)
    assert _stored(meter, record) == ("login_ending", False)


@each_kind()
def test_a_device_that_comes_back_never_ends_the_refusal_another_one_reported(
    meter: Meter, subscription_kind: str
) -> None:
    """The low device read the login, went offline, and the other one reported that its renewal was refused. Back again
    the low one still goes by its own reading, also after a restart and without naming the version it read: the record
    stays out of service until a reading works."""
    kind = subscription_kind
    record = _record(meter, meter.scene.writer, kind, further=True)
    meter.hub.clock.advance(20)
    at = [meter.time(-12 + 2 * step) for step in range(6)]
    _report(meter, kind, record, at[0], worked=True)
    meter.desk.offline(meter.low)
    refused = {"cause": "renewal_failed", "blocker": "manual"}
    _report(meter, kind, record, at[1], worked=False, wanted=refused, device=meter.high)
    assert _stored(meter, record) == ("renewal_failed", True)
    meter.desk.offline(meter.high)
    meter.desk.online(meter.low, seen=meter.hub.clock())
    copy = copy_of(meter, record)
    for place, named in ((2, copy), (3, copy), (4, {})):  # back again, restarted, and as an older runner
        _word(meter, record, at[place], named)
        assert _stored(meter, record) == ("renewal_failed", True)
    _report(meter, kind, record, at[5], worked=True, wanted=ENDING)
    assert _stored(meter, record) == ("login_ending", False)


@each_kind()
def test_the_end_of_a_login_counts_for_the_version_the_device_read_alone(meter: Meter, subscription_kind: str) -> None:
    """The mark of a refused renewal is a new version of the record. The access token of the version before may still
    work, and a reading with it is no word about the marked one. A login stored after the refusal ends it."""
    kind = subscription_kind
    record = _record(meter, meter.scene.writer, kind, further=True)
    former = copy_of(meter, record)
    _written(meter, record)
    refused = {"cause": "renewal_failed", "blocker": "manual"}
    _report(meter, kind, record, meter.time(), worked=False, wanted=refused)
    assert _stored(meter, record) == ("renewal_failed", True)
    meter.hub.clock.advance(1)
    _report(meter, kind, record, meter.time(), worked=True, wanted=ENDING, copy=former)
    assert _stored(meter, record) == ("renewal_failed", True)
    assert need.LOGIN_AT == LOGIN_AT
    _written(meter, record, kept=True)  # a new key or an address: the refused login is still the one it holds
    _word(meter, record, meter.time(), copy_of(meter, record))
    assert _stored(meter, record) == ("renewal_failed", True)
    _written(meter, record)
    _word(meter, record, meter.time(), copy_of(meter, record))
    assert _stored(meter, record) == ("login_ending", False)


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
