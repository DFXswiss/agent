"""U-HUB-usage, ADR-1892 section 6i: `GET /v1/me/quotas` and the `own` part of `GET /v1/orgs/{org}/quotas` name every
own subscription of both programs by its record ID, each with its own figures, never one of another record, of one that
is gone or of another person; the fields of before stay those of the one record a form without an ID means."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.http.context import HubContext
from agent_hub.subscriptions import store
from agent_hub.usage.routes import my_quotas_state
from tests.platform.hub.conftest import SWITCHED_OFF, contracts_registry
from tests.platform.hub.events.support import Json
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import PROGRAMS, Meter, window
from tests.platform.hub.usage.test_subscription_state_by_record import BOTH, _limited, _record, _report

PROVIDERS = {"claude_subscription": "claude", "openai_subscription": "openai"}


def _mine(actor: Any, **params: str) -> Json:
    response = actor.browser.get("/v1/me/quotas", params=params)
    assert response.status_code == 200, response.text
    contracts_registry().validate("api/me-quotas.response.json", response.json())
    return dict(response.json())


def _in_org(meter: Meter, actor: Any, **params: str) -> Json:
    response = actor.browser.get(f"/v1/orgs/{meter.desk.org}/quotas", params=params)
    assert response.status_code == 200, response.text
    contracts_registry().validate("api/org-quotas.response.json", response.json())
    return dict(response.json()["own"])


def _nothing(record: str, provider: str) -> Json:
    """The entry of a listed record nothing was measured of."""
    return {"subscription_id": record, "provider": provider, "windows": [], "unreadable": None, "limited": None}


def test_every_own_record_of_both_programs_shows_its_own_figures(meter: Meter) -> None:
    writer, reader, admin = meter.scene.writer, meter.scene.reader, meter.scene.admin
    owner, at = str(writer.id), parse_time(meter.time(-60))
    expected: dict[str, tuple[str, float, Json | None]] = {}
    used = 10
    for kind, family in PROGRAMS:
        # two records of the program; the limit is observed of the second one alone
        for primary in (True, False):
            record = _record(meter, owner, kind, primary=primary)
            _report(meter, owner, record, family, meter.time(-10), used)
            until = at + timedelta(hours=used)
            if not primary:
                _limited(meter, owner, record, family, store.Observed(at, until, True))
            limited = None if primary else {"at": format_time(at), "until": format_time(until), "readable": True}
            expected[record] = (PROVIDERS[kind], used, limited)
            used += 10
    theirs = _record(meter, str(reader.id), "openai_subscription", primary=True)
    _report(meter, str(reader.id), theirs, "openai", meter.time(-10), 99)
    seen(meter.hub)
    answer = _mine(writer)
    rows = answer["subscriptions"]
    found = {
        row["subscription_id"]: (row["provider"], row["windows"][0]["used_percent"], row["limited"]) for row in rows
    }
    assert found == expected
    assert all((len(row["windows"]), row["unreadable"]) == (1, None) for row in rows)
    assert [row["subscription_id"] for row in rows] == sorted(expected)
    # the fields of before: the first program's record a form without an ID means
    assert [row["used_percent"] for row in answer["quotas"]] == [10]
    own = _in_org(meter, writer)
    assert own["subscriptions"] == rows
    assert (own["windows"], own["limited"]) == (answer["quotas"], None)
    # a person with one of the second program alone, whom the fields of before show nothing, and one with none
    answer = _mine(reader)
    assert [row["subscription_id"] for row in answer["subscriptions"]] == [theirs]
    assert answer["subscriptions"][0]["windows"][0]["used_percent"] == 99
    assert (answer["quotas"], _in_org(meter, reader)["subscriptions"]) == ([], answer["subscriptions"])
    assert (_mine(admin)["subscriptions"], _in_org(meter, admin)["subscriptions"]) == ([], [])


@BOTH
def test_no_figure_of_a_former_record_is_shown(meter: Meter, kind: str, family: str | None) -> None:
    writer = meter.scene.writer
    owner, provider = str(writer.id), PROVIDERS[kind]
    former, other = _record(meter, owner, kind, primary=True), _record(meter, owner, kind)
    refused = meter.time(-10)
    _report(meter, owner, former, family, refused, None)
    _limited(meter, owner, former, family, store.Observed(meter.hub.clock(), None, True))
    # `other` has no outcome of a measurement yet, so no list shows it ("My subscriptions" neither)
    [entry] = _mine(writer)["subscriptions"]
    assert (entry["subscription_id"], entry["windows"], entry["unreadable"]) == (former, [], {"since": refused})
    assert entry["limited"]["until"] is None
    # one whose measurement failed is listed without a figure, and takes none of the other one's
    seen(meter.hub)
    assert _mine(writer)["subscriptions"] == [entry, _nothing(other, provider)]
    # removed, and another login in its place: nothing of the former one is left
    meter.execute("DELETE FROM hub.credential WHERE id = %s", former)
    assert _mine(writer)["subscriptions"] == [_nothing(other, provider)]
    meter.hub.clock.advance(60)
    later = _record(meter, owner, kind, primary=True)
    seen(meter.hub)
    nothing = [_nothing(other, provider), _nothing(later, provider)]
    assert _mine(writer) == {"quotas": [], "unreadable": None, "subscriptions": nothing}
    own = _in_org(meter, writer)
    assert (own["subscriptions"], own["windows"], own["unreadable"], own["limited"]) == (nothing, [], None, None)


def test_only_the_programs_the_hub_serves_are_listed(meter: Meter) -> None:
    owner = str(meter.scene.writer.id)
    first, _second = (_record(meter, owner, kind, primary=True) for kind, _family in PROGRAMS)
    seen(meter.hub)
    off = replace(meter.hub.config, features=SWITCHED_OFF, platform_budget_usd_per_org_day=None)
    context = cast(HubContext, SimpleNamespace(pool=meter.hub.pool, config=off))
    listed = my_quotas_state(context, UUID(owner))[2]
    assert [row["subscription_id"] for row in listed] == [first]
    assert len(_mine(meter.scene.writer)["subscriptions"]) == 2


def test_a_limit_cuts_the_list_and_names_its_total(meter: Meter) -> None:
    writer = meter.scene.writer
    records = [_record(meter, str(writer.id), kind, primary=True) for kind, _family in PROGRAMS]
    records.append(_record(meter, str(writer.id), PROGRAMS[0][0]))
    seen(meter.hub)
    assert meter.quota(writer.id, window("five_hour", 5), window("seven_day", 50)) == ("ok", None)
    whole = _mine(writer)
    assert "subscriptions_total" not in whole
    cut = _mine(writer, limit="1")
    assert (cut["subscriptions"], cut["subscriptions_total"]) == (whole["subscriptions"][:1], len(records))
    # a later page is one of the windows alone
    page = _mine(writer, limit="1", before=cut["next_before"])
    assert (page["quotas"], page["total"]) == (whole["quotas"][1:], 2)
    assert not {"subscriptions", "subscriptions_total"} & set(page)
    own = _in_org(meter, writer, limit="2")
    assert (own["subscriptions"], own["subscriptions_total"]) == (whole["subscriptions"][:2], len(records))
