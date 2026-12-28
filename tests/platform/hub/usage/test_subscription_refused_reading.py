"""U-HUB-usage, ADR-1892 section 6f: a reading the provider refused is never "not measured yet". The subscription is not
usable, it names what it needs and since when - to its owner and to everybody whose sessions may use it -, its owner is
told once, and the first reading that works ends it. The same for both agent programs."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.central import store as central_store
from agent_hub.subscriptions import need
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.usage.test_subscription_need import _notices
from tests.platform.hub.usage.test_subscription_outcomes import CLAUDE, PROGRAM, _record
from tests.platform.hub.usage.test_subscription_shared import _shared, _signed
from tests.platform.hub.usage.test_subscription_usage import _use

REFUSED = {"cause": need.UNREADABLE, "blocker": need.MANUAL}
UNUSABLE = {"usable": False, "binding": None, "release": None}


def _listed(owner: Actor) -> dict[str, dict[str, Any]]:
    """The one list of both programs (`list=one`); without it the route names the first program's records alone."""
    response = owner.browser.get("/v1/me/subscriptions?list=one")
    assert response.status_code == 200, response.text
    return {item["id"]: item for item in response.json()["subscriptions"]}


def _report(meter: Meter, record: str | None, at: str, *, family: str | None = None, **extra: Any) -> None:
    """A refused reading of a record of the writer (None: the own one), or with `windows` one that worked."""
    body: dict[str, Any] = {"owner_id": meter.scene.writer.id, "fetched_at": at, **extra}
    if not {"windows", "failure"} & set(extra):
        body["unavailable"] = True
    named = {} if record is None else {"subscription_id": record}
    of = {} if family is None else {"family": family}
    assert meter.status("quota", {**body, **named, **of}, meter.low) == ("ok", None)


def _central(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    """The measuring device is a central executor that takes the measurement: it alone reports the second program's
    quota (ADR-1027), every other device gets `forbidden`."""
    monkeypatch.setattr(central_store, "measuring", lambda _connection, _root: [UUID(meter.low.id)])


def _kept(meter: Meter, record: str) -> list[tuple[Any, ...]]:
    return meter.rows("SELECT cause, blocker FROM hub.subscription_need WHERE credential_id = %s", record)


@pytest.mark.parametrize(
    ("kind", "primary", "family"), [(CLAUDE, False, None), (CLAUDE, True, None), (PROGRAM, True, "openai")]
)
def test_a_refused_reading_is_a_need_since_the_first_refusal(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, kind: str, primary: bool, family: str | None
) -> None:
    if family is not None:
        _central(meter, monkeypatch)
    writer = meter.scene.writer
    record = _record(meter, writer, kind, primary=primary)
    named = None if primary and kind == CLAUDE else record
    first = meter.time(-40)
    for at in (first, meter.time(-30), meter.time(-20)):
        _report(meter, named, at, family=family)
        row = _listed(writer)[record]
        assert row["reading"]["unreadable"] is True
        assert row["need"] == {**REFUSED, "since": first}
        # only the first program has a week of its own per model
        assert (row["state"], row["fable_state"]) == (UNUSABLE, UNUSABLE if kind == CLAUDE else None)
    # the owner is told once, not with every reading
    assert [notice["ref"] for notice in _notices(writer)] == [f"manual:{record}:{need.UNREADABLE}"]
    # the first reading that works ends it
    _report(meter, named, meter.time(-10), family=family, windows=[window("seven_day", 12)])
    row = _listed(writer)[record]
    assert (row["need"], row["state"]["usable"]) == (None, True)
    # a refusal that arrives late, from before that reading, changes nothing
    _report(meter, named, meter.time(-15), family=family)
    assert _kept(meter, record) == []
    assert _listed(writer)[record]["need"] is None


def test_every_reader_of_a_shared_subscription_sees_the_need_and_only_its_owner_is_asked(meter: Meter) -> None:
    writer, reader, org = meter.scene.writer, meter.scene.reader, meter.desk.org
    record = _signed(meter, writer)
    _use(meter, record, writer, orgs=[org])
    first = meter.time(-20)
    _report(meter, record, first)
    _report(meter, record, meter.time(-10))
    [row] = _shared(reader)
    assert (row["id"], row["need"]) == (record, {**REFUSED, "since": first})
    assert (row["state"], row["fable_state"]) == (UNUSABLE, UNUSABLE)
    for person, asked in ((writer, [record]), (reader, [])):
        response = person.browser.get("/v1/me/subscriptions/summary")
        assert response.status_code == 200, response.text
        answer = response.json()
        assert answer["owner_requests"]["subscriptions"] == asked
        [entry] = answer["general"]["subscriptions"]
        assert (entry["key"], entry["state"], entry["figure"], entry["unreadable"]) == (record, "other", None, True)
        [section] = answer["general"]["sections"]
        assert (section["total"], section["usable"], section["unreadable"]) == (1, 0, 1)
    assert _notices(reader) == []


def test_a_need_the_device_names_stands_before_the_hubs_own(meter: Meter) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer)
    first = meter.time(-30)
    _report(meter, record, first)
    check = {"cause": "token_expired", "blocker": "human_check"}
    _report(meter, record, meter.time(-20), need=check)
    assert _listed(writer)[record]["need"] == {**check, "since": first}
    # refused again without one: the device's need has ended, the refusal has not
    _report(meter, record, meter.time(-10))
    assert _listed(writer)[record]["need"] == {**REFUSED, "since": first}


def test_a_renewal_of_the_second_program_says_nothing_about_a_refused_reading(
    meter: Meter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device that renews a login of the second program reports `unavailable` without a need when the renewal
    worked: it ends the need of the renewal, never the one of the reading."""
    _central(meter, monkeypatch)
    writer = meter.scene.writer
    record = _record(meter, writer, PROGRAM)
    # nor about a measurement that failed: the record would else have no outcome and leave every list
    _report(meter, record, meter.time(-50), family="openai", failure="unreachable")
    _report(meter, record, meter.time(-45))
    assert _listed(writer)[record]["failure"]["cause"] == "unreachable"
    failed = {"cause": "renewal_failed", "blocker": "manual"}
    _report(meter, record, meter.time(-40), need=failed)
    _report(meter, record, meter.time(-35), family="openai")
    assert _kept(meter, record) == [("renewal_failed", "manual")]  # the more specific need stands
    _report(meter, record, meter.time(-30))
    assert _kept(meter, record) == []
    _report(meter, record, meter.time(-25), family="openai")
    _report(meter, record, meter.time(-20))
    assert _kept(meter, record) == [(need.UNREADABLE, need.MANUAL)]
