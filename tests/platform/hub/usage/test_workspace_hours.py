"""U-HUB-usage (token use per hour of a workspace, ADR-896 section 8, WS-HOURS): every `usage` item adds its tokens to
`hub.token_usage` per slot, session, person, access kind and model - whatever served it -, and `GET
/v1/orgs/{org}/usage/hours` answers every active member of the organization per hour of a span the tokens of every
session of the organization on any access, split per person and per access kind, the sums agreeing with "Who used how
much" for the subscriptions and adding the use on other access; a session of another organization never counts, a
non-member gets `404 not_found`, and the route is no route while the feature `workspace_usage` is off."""

from __future__ import annotations

import dataclasses
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from psycopg.types.json import Jsonb

from agent_hub.config import HubConfig, load_config
from agent_hub.crypto.encoding import format_time
from agent_hub.features import Switches
from agent_hub.subscriptions import tokens
from agent_hub.subscriptions.outbox import slot_of
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.conftest import switched_off as hub_switched_off
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import usage_body
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.usage.support import Meter

COUNTS = {"input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 1000, "cache_write_tokens": 30}
TOKENS = 1150  # the four token counts of one item of `COUNTS`
DAY = datetime(2026, 11, 21, tzinfo=UTC)  # the day of the fixed clock (2026-11-21T12:00:00.123Z)
MIGRATION = Path(tokens.__file__).parent.parent / "db" / "migrations" / "20261212095519_token_usage.sql"


@pytest.fixture
def hub_config(scene_db: HubDatabase, budget_value: str, switches: Switches | None) -> HubConfig:
    """The usage suites' hub (`conftest.hub_config`) with the switches of `switches` (`switched_off`)."""
    config = load_config(hub_environ(scene_db, AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY=budget_value))
    return config if switches is None else dataclasses.replace(config, features=switches)


def _at(hour: int, minute: int = 0) -> datetime:
    return DAY + timedelta(hours=hour, minutes=minute)


def _record(meter: Meter, owner: Actor, *, primary: bool) -> str:
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, 'h', %s, %s, %s, %s, %s)",
        record,
        owner.id,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
        primary,
    )
    seen(meter.hub)
    return record


def _use(meter: Meter, record: str, owner: Actor, *, pool: bool = False, orgs: list[str] | None = None) -> None:
    meter.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, %s, %s, %s)",
        record,
        owner.id,
        pool,
        Jsonb(orgs or []),
        meter.hub.clock(),
    )


def _push(meter: Meter, session: str, subscription: str | None = None, **fields: Any) -> None:
    body: dict[str, Any] = {**usage_body(session, requests=1, **COUNTS), **fields}
    if subscription is not None:
        body["subscription_id"] = subscription
    assert meter.status("usage", body) == ("ok", None)


def _prompts(meter: Meter, task: str, *authors: Actor) -> None:
    scene = meter.scene
    scene.draft.add("grant", scene.admin, subject=scene.reader.id, wg=scene.wg, access="write")
    assert scene.draft.post(scene.admin).status_code == 200
    for author in authors:
        scene.append(author, scene.prompt(author, task))


def _recorded(meter: Meter) -> dict[tuple[str, str, str], tuple[int, ...]]:
    rows = meter.rows(
        "SELECT user_id::text, access, model_id, requests, input_tokens, output_tokens, cache_read_tokens,"
        " cache_write_tokens, cost_micro_usd FROM hub.token_usage"
    )
    return {(row[0], row[1], row[2]): tuple(row[3:]) for row in rows}


def _row(meter: Meter, *, slot: datetime, person: Actor, access: str, tokens: int, org: str | None = None) -> None:
    """A row of `hub.token_usage` (as `tokens.record` writes it) of a new session of `org` (default the scene's)."""
    meter.execute(
        "INSERT INTO hub.token_usage (slot, session_id, org_id, user_id, access, model_id, requests, input_tokens,"
        " output_tokens, cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, %s, 'm', 1, %s, 1, 1, 1)",
        slot,
        new_id(),
        org or meter.desk.org,
        person.id,
        access,
        tokens - 3,
    )


def _hours(actor: Actor, org: str, **query: str) -> Any:
    response = actor.browser.get(f"/v1/orgs/{org}/usage/hours?{urlencode(query)}")
    assert response.status_code == 200, response.text
    answer = response.json()
    # the hub's sums: every line adds up to its total, each split to the hours, the hours to the total
    hours = [item["tokens"] for item in answer["hours"]]
    for split in ("people", "categories"):
        for line in answer[split]:
            assert len(line["tokens"]) == len(hours)
            assert sum(line["tokens"]) == line["total"]
        assert [sum(line["tokens"][index] for line in answer[split]) for index in range(len(hours))] == hours
        # at most four parts a bar: the first three lines and the hub's sum of the others, or every line
        rest = answer[f"{split}_rest"]
        if len(answer[split]) <= tokens.SERIES:
            assert rest is None
        else:
            drawn = [line["tokens"] for line in answer[split][: tokens.SERIES - 1]] + [rest["tokens"]]
            assert [sum(values[index] for values in drawn) for index in range(len(hours))] == hours
            assert rest["count"] == len(answer[split]) - tokens.SERIES + 1
            assert rest["total"] == sum(line["total"] for line in answer[split][tokens.SERIES - 1 :])
    assert sum(hours) == answer["total"]
    return answer


# ------------------------------------------------------------------------------------------------- the access kind


@pytest.mark.parametrize(
    ("record", "origin", "session_access", "cost_basis", "expected"),
    [
        # one the owner uses for the own sessions is the owner's own, whoever else its use names
        ((True, True, True), "own", "subscription", "provider", "own_subscription"),
        ((True, False, True), "own", "subscription", "provider", "pool"),  # the pool before the organization
        ((False, True, True), "platform", None, "provider", "own_subscription"),
        ((False, False, True), "own", "api_key", "list_price", "shared"),  # released to the session's organization
        ((False, False, False), "platform", "subscription", "list_price", "unknown"),  # may not serve (any more)
        ((False, False, False), "own", "subscription", "list_price", "unknown"),
        (None, "operator", "subscription", "list_price", "pool"),  # a token file, by a runner of before 2026-12-27
        (None, "platform", "api_key", "list_price", "platform"),
        (None, "own", "subscription", "subscription_equivalent", "own_subscription"),
        (None, "own", "api_key", "list_price", "own_key"),
        # the hub does not know yet that the session changed its access: the runner's price says which it was
        (None, "own", "subscription", "list_price", "own_key"),
        (None, "own", "api_key", "subscription_equivalent", "own_subscription"),
        (None, "own", "subscription", "provider", "own_subscription"),
        (None, "own", None, "provider", "own_key"),
        (None, None, "api_key", "provider", "own_key"),  # an older runner: the session's access
        (None, None, "subscription", "provider", "own_subscription"),
        (None, None, "platform", "list_price", "platform"),
        (None, None, None, "provider", "platform"),  # a provider's cost: the platform's access
        (None, None, None, "list_price", "unknown"),
        (None, None, None, "subscription_equivalent", "unknown"),
    ],
)
def test_the_access_kind_of_an_item(
    record: tuple[bool, bool, bool] | None,
    origin: str | None,
    session_access: str | None,
    cost_basis: str,
    expected: str,
) -> None:
    assert tokens.access_of(record, origin, session_access, cost_basis) == expected
    # the runner cannot name the subscription that served it: no kind is derived from what the session runs on now
    assert tokens.access_of(record, origin, session_access, cost_basis, True) == (expected if record else "unknown")


# ------------------------------------------------------------------------------------------------- the recording


def test_every_usage_item_is_recorded_whatever_served_it(meter: Meter) -> None:
    scene = meter.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task, session = meter.session("subscription")
    _prompts(meter, task, writer, reader)
    own = _record(meter, writer, primary=True)
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    pooled = _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True)
    elsewhere = _record(meter, reader, primary=False)
    _use(meter, elsewhere, reader, orgs=[new_id()])
    _push(meter, session, own, triggered_by=writer.id, access_origin="own", model="m-1")
    _push(meter, session, own, triggered_by=writer.id, access_origin="own", model="m-1")  # the same row: added
    _push(meter, session, shared, triggered_by=reader.id, access_origin="own", model="m-1")
    _push(meter, session, pooled, access_origin="operator", model="m-1")  # nobody named: the session's owner
    # a record that may not serve the session and one the hub does not hold: `access_origin` is of another access, the
    # one the session ran on when the runner handled the usage (Review 1 of #3329)
    _push(meter, session, elsewhere, triggered_by=reader.id, access_origin="platform", model="m-1")
    _push(meter, session, new_id(), triggered_by=reader.id, access_origin="own", model="m-4")
    _push(meter, session, None, access_origin="operator", model="m-2")  # a token file, by a former runner
    _push(meter, session, None, triggered_by=meter.scene.stranger.id)  # no prompt of the stranger: the owner's
    # ADR-103 section 1: the runner cannot say which subscription served it, so the session's access now says nothing
    _push(meter, session, None, access_origin="own", model="m-3", subscription_unknown=True)
    # an own key the session took in place, before the hub hears of it (Review 2 of #4317)
    _push(meter, session, None, access_origin="own", cost_basis="list_price", model="m-5")
    one = (1, 100, 20, 1000, 30, 1500)
    assert _recorded(meter) == {
        (writer.id, "unknown", "m-3"): one,
        (writer.id, "own_key", "m-5"): one,
        (writer.id, "own_subscription", "m-1"): (2, 200, 40, 2000, 60, 3000),
        (reader.id, "shared", "m-1"): one,
        (writer.id, "pool", "m-1"): one,
        (reader.id, "unknown", "m-1"): one,
        (reader.id, "unknown", "m-4"): one,
        (writer.id, "pool", "m-2"): one,
        # an older runner names no model and no access: the session's model and its access kind
        (writer.id, "own_subscription", _model(meter, session)): one,
    }
    # every row in the slot of its request time, of the session and its organization
    rows = meter.rows("SELECT DISTINCT slot, session_id::text, org_id::text FROM hub.token_usage")
    assert rows == [(slot_of(meter.hub.clock()), session, meter.desk.org)]
    # the subscription rows stay as they were: the kept records only (ADR-103 section 1)
    kept = meter.rows("SELECT DISTINCT credential_id::text FROM hub.subscription_usage")
    assert {row[0] for row in kept} == {own, shared, pooled}


def _model(meter: Meter, session: str) -> str:
    rows = meter.rows("SELECT model_id FROM hub.session WHERE id = %s", session)
    return str(rows[0][0] or "")


def test_the_migration_takes_the_subscription_rows_over_slot_by_slot(meter: Meter) -> None:
    """The history of `hub.subscription_usage` (`20261212095519_token_usage`): one row per slot, session, person and
    access kind with the summed counts of its records, the model the session's, no cost."""
    scene = meter.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    _task, session = meter.session("subscription")
    own = _record(meter, writer, primary=True)
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    pooled, pooled_too = _record(meter, admin, primary=False), _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True)
    _use(meter, pooled_too, admin, pool=True)
    theirs = _record(meter, reader, primary=True)  # the reader's own record in a session of the writer
    for record, person, slot in (
        (own, writer, _at(9, 5)),
        (shared, reader, _at(9, 5)),
        (pooled, writer, _at(10, 0)),
        (pooled_too, writer, _at(10, 0)),  # two pool records in one slot: one row
        (theirs, reader, _at(11, 0)),  # primary, but not of the session's owner: no own subscription (tokens.RECORD)
    ):
        meter.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
            " VALUES (%s, (SELECT owner_id FROM hub.credential WHERE id = %s), %s, %s, %s, %s, 1, 4, 3, 2, 1)",
            record,
            record,
            person.id,
            meter.desk.org,
            session,
            slot,
        )
    text = MIGRATION.read_text(encoding="utf-8")
    take_over = re.search(r"INSERT INTO hub\.token_usage .*?;", text, re.DOTALL)
    assert take_over is not None
    meter.execute(take_over.group(0))
    model = _model(meter, session)
    rows = meter.rows(
        "SELECT slot, session_id::text, org_id::text, user_id::text, access, model_id, requests, input_tokens,"
        " output_tokens, cache_read_tokens, cache_write_tokens, cost_micro_usd FROM hub.token_usage ORDER BY slot,"
        " access"
    )
    org = meter.desk.org
    assert rows == [
        (_at(9, 5), session, org, writer.id, "own_subscription", model, 1, 4, 3, 2, 1, 0),
        (_at(9, 5), session, org, reader.id, "shared", model, 1, 4, 3, 2, 1, 0),
        (_at(10, 0), session, org, writer.id, "pool", model, 2, 8, 6, 4, 2, 0),
        (_at(11, 0), session, org, reader.id, "shared", model, 1, 4, 3, 2, 1, 0),
    ]


# ------------------------------------------------------------------------------------------------- the answer


@pytest.fixture
def scene(meter: Meter) -> dict[str, Actor]:
    """The use of the organization's sessions by the writer and the reader on several access kinds, a row before and
    after the span of the tests, and the writer's use in another organization."""
    writer, reader = meter.scene.writer, meter.scene.reader
    for person, slot, access, used in (
        (writer, _at(7, 55), "pool", 5000),  # before the span
        (writer, _at(9, 5), "pool", 1000),
        (writer, _at(9, 5), "own_key", 100),  # the same slot, another access
        (reader, _at(9, 55), "own_subscription", 200),  # the reader's own subscription, for a task of the workspace
        (reader, _at(10, 10), "shared", 7),
        (writer, _at(11, 25), "platform", 50),
        (writer, _at(11, 30), "unknown", 70),
        (writer, _at(12, 0), "pool", 4),  # the slot that holds the end of the span
    ):
        _row(meter, slot=slot, person=person, access=access, tokens=used)
    # the writer's own subscription for a task of another organization: private outside the workspace
    _row(meter, slot=_at(9, 5), person=writer, access="own_subscription", tokens=999_999, org=new_id())
    meter.sum_hours()
    return {"writer": writer, "reader": reader}


def test_every_member_sees_the_whole_use_of_the_workspace(meter: Meter, scene: dict[str, Actor]) -> None:
    since, until = format_time(_at(8)), format_time(_at(12))
    writer, reader = scene["writer"], scene["reader"]
    answer = _hours(reader, meter.desk.org, since=since, until=until)
    assert (answer["since"], answer["until"], answer["minute"]) == (since, until, 0)
    assert [(item["start"], item["tokens"]) for item in answer["hours"]] == [
        (format_time(_at(8)), 0),
        (format_time(_at(9)), 1300),
        (format_time(_at(10)), 7),
        (format_time(_at(11)), 120),
    ]
    assert answer["total"] == 1427
    # the largest first; the reader sees the writer's use on every access
    assert [(line["user_id"], line["total"], line["tokens"]) for line in answer["people"]] == [
        (writer.id, 1220, [0, 1100, 0, 120]),
        (reader.id, 207, [0, 200, 7, 0]),
    ]
    assert [(line["category"], line["total"], line["tokens"]) for line in answer["categories"]] == [
        ("pool", 1000, [0, 1000, 0, 0]),
        ("shared", 7, [0, 0, 7, 0]),
        ("own_subscription", 200, [0, 200, 0, 0]),
        ("own_key", 100, [0, 100, 0, 0]),
        ("platform", 50, [0, 0, 0, 50]),
        ("unknown", 70, [0, 0, 0, 70]),
    ]
    # six access kinds, four colours: the first three and the hub's sum of the other three; two people: no rest
    assert answer["categories_rest"] == {"count": 3, "total": 220, "tokens": [0, 100, 0, 120]}
    assert answer["people_rest"] is None
    # the writer, the admin: the same figures for every member
    assert _hours(writer, meter.desk.org, since=since, until=until) == answer
    assert _hours(meter.scene.admin, meter.desk.org, since=since, until=until) == answer
    assert audit_rows(meter.desk, "read.org.usage.hours")


def test_the_hours_of_the_viewers_clock_and_a_span_without_use(meter: Meter, scene: dict[str, Actor]) -> None:
    # requests without a token (the admin, on an own key): no person and no access kind of the answer
    meter.execute(
        "INSERT INTO hub.token_usage (slot, session_id, org_id, user_id, access, requests) VALUES (%s, %s, %s, %s,"
        " 'own_key', 1)",
        _at(10),
        new_id(),
        meter.desk.org,
        meter.scene.admin.id,
    )
    answer = _hours(meter.scene.reader, meter.desk.org, since=format_time(_at(9, 40)), minute="30")
    # the reader's 207 before the writer's 124 of this span
    assert [line["user_id"] for line in answer["people"]] == [scene["reader"].id, scene["writer"].id]
    assert [line["category"] for line in answer["categories"]] == [
        "pool",
        "shared",
        "own_subscription",
        "platform",
        "unknown",
    ]
    # the hours begin half past; up to now (12:00:00.123), so the slot of 12:00 counts as well
    assert [(item["start"], item["tokens"]) for item in answer["hours"]] == [
        (format_time(_at(9, 30)), 207),
        (format_time(_at(10, 30)), 50),
        (format_time(_at(11, 30)), 74),
    ]
    empty = _hours(meter.scene.reader, meter.desk.org, since=format_time(_at(3)), until=format_time(_at(4)))
    assert (empty["total"], empty["people"], empty["categories"]) == (0, [], [])
    assert [item["tokens"] for item in empty["hours"]] == [0]


def test_more_people_than_colours_end_in_one_part_summed_by_the_hub(meter: Meter) -> None:
    """Five people: the three who used most and one part of the other two (`rest`), so no two parts of a bar share one
    of the four colours; four people, the hour before: every one of them, no rest."""
    people = [new_id() for _ in range(5)]
    uses = list(zip(people, (50, 40, 30, 20, 10), strict=True))
    for slot, person, used in [(_at(9, 5), *use) for use in uses] + [(_at(8, 5), *use) for use in uses[:4]]:
        meter.execute(
            "INSERT INTO hub.token_usage (slot, session_id, org_id, user_id, access, input_tokens) VALUES (%s, %s, %s,"
            " %s, 'pool', %s)",
            slot,
            new_id(),
            meter.desk.org,
            person,
            used,
        )
    meter.sum_hours()
    answer = _hours(meter.scene.reader, meter.desk.org, since=format_time(_at(9)), until=format_time(_at(10)))
    assert [line["total"] for line in answer["people"]] == [50, 40, 30, 20, 10]
    assert answer["people_rest"] == {"count": 2, "total": 30, "tokens": [30]}
    assert answer["categories_rest"] is None
    four = _hours(meter.scene.reader, meter.desk.org, since=format_time(_at(8)), until=format_time(_at(9)))
    assert (len(four["people"]), four["people_rest"]) == (4, None)


def test_a_person_who_is_no_member_sees_nothing(meter: Meter, scene: dict[str, Actor]) -> None:
    del scene
    since = format_time(_at(8))
    for org in (meter.desk.org, new_id(), "not-an-id"):
        response = meter.scene.stranger.browser.get(f"/v1/orgs/{org}/usage/hours?{urlencode({'since': since})}")
        assert (response.status_code, response.json()) == (404, {"error": "not_found"}), org


def test_the_use_of_another_organization_is_on_the_page_and_not_in_the_chart(meter: Meter) -> None:
    """Per organization: "Who used how much" counts every use of an own subscription, in any organization (no
    organization filter); the chart of a workspace counts only the use by that organization's sessions."""
    writer = meter.scene.writer
    _task, session = meter.session("subscription")
    own = _record(meter, writer, primary=True)
    _push(meter, session, own, triggered_by=writer.id)
    # the same subscription used by a session of another organization of the writer, as the outbox records it
    elsewhere, other_session, slot = new_id(), new_id(), slot_of(meter.hub.clock())
    meter.execute(
        "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
        " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, %s, %s, 1, 100,"
        " 20, 1000, 30)",
        own,
        writer.id,
        writer.id,
        elsewhere,
        other_session,
        slot,
    )
    meter.execute(
        "INSERT INTO hub.token_usage (slot, session_id, org_id, user_id, access, requests, input_tokens, output_tokens,"
        " cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, 'own_subscription', 1, 100, 20, 1000, 30)",
        slot,
        other_session,
        elsewhere,
        writer.id,
    )
    since, until = format_time(_at(10)), format_time(meter.hub.clock() + timedelta(minutes=5))
    query = urlencode({"period": "range", "since": since, "until": until})
    page = writer.browser.get(f"/v1/me/subscriptions/usage?{query}")
    assert page.status_code == 200, page.text
    (entry,) = page.json()["subscriptions"]
    assert (entry["subscription_id"], entry["total"]["tokens"]) == (own, 2 * TOKENS)
    answer = _hours(writer, meter.desk.org, since=since, until=until)
    assert [(line["user_id"], line["total"]) for line in answer["people"]] == [(writer.id, TOKENS)]
    assert answer["total"] == TOKENS


def test_the_sums_agree_with_who_used_how_much(meter: Meter) -> None:
    """Per organization: the subscription part of the chart equals that page's use by this organization's sessions
    (here every use of the page is by this organization's sessions), and the use on any other access comes on top of
    it."""
    scene = meter.scene
    writer, reader = scene.writer, scene.reader
    task, session = meter.session("subscription")
    _prompts(meter, task, writer, reader)
    own = _record(meter, writer, primary=True)
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    _push(meter, session, own, triggered_by=writer.id)
    _push(meter, session, own, triggered_by=reader.id)
    _push(meter, session, shared, triggered_by=reader.id)
    _push(meter, session, shared, triggered_by=writer.id, at=meter.time(-3600))
    _key_task, keyed = meter.session("api_key")
    _push(meter, keyed, None, triggered_by=writer.id, access_origin="own")  # an own key: not on the page
    meter.sum_hours()
    since, until = format_time(_at(10)), format_time(meter.hub.clock() + timedelta(minutes=5))
    query = urlencode({"period": "range", "since": since, "until": until})
    page = writer.browser.get(f"/v1/me/subscriptions/usage?{query}")
    assert page.status_code == 200, page.text
    listed: dict[str, int] = {}
    for entry in page.json()["subscriptions"]:
        assert entry["own"] or entry["workspace"]
        for person in entry["people"]:
            listed[person["user_id"]] = listed.get(person["user_id"], 0) + person["tokens"]
    assert listed == {writer.id: 2 * TOKENS, reader.id: 2 * TOKENS}
    answer = _hours(reader, meter.desk.org, since=since, until=until)
    people = {line["user_id"]: line["total"] for line in answer["people"]}
    assert people == {writer.id: listed[writer.id] + TOKENS, reader.id: listed[reader.id]}
    categories = {line["category"]: line["total"] for line in answer["categories"]}
    assert categories == {"own_subscription": 2 * TOKENS, "shared": 2 * TOKENS, "own_key": TOKENS}


@hub_switched_off
def test_the_route_is_no_route_while_the_feature_is_off(meter: Meter) -> None:
    """Off, the path answers like an unknown one; the recording goes on (a period switched on later has its past)."""
    _task, session = meter.session("api_key")
    _push(meter, session, None, access_origin="own")
    assert list(_recorded(meter)) == [(meter.scene.writer.id, "own_key", _model(meter, session))]
    response = meter.scene.writer.browser.get(f"/v1/orgs/{meter.desk.org}/usage/hours?since={format_time(_at(8))}")
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
