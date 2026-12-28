"""U-HUB-subscriptions (summary, SUB-SUMMARY, ADR-091 sections 3b-3d): `GET /v1/me/subscriptions/summary` through the
running hub with a real PostgreSQL against fixed readings - the own records with their readings and mirrored uses, the
client's verdicts and name keys, the token files of a granted organization for the holder of the platform role
`operator`, the course from the stored samples, the rights and the read log.

The answer of the fixed scene is the shared fixture
`contracts/fixtures/api/subscriptions-summary.response/valid/fixed-readings.json`, and what the page and the agent tool
must show of it is `subscriptions-summary.shown.json` beside this test (`shown`): the web test renders the page from
the one and checks the other, the tool's test prints the summary from the one and checks the other, so page and tool
show the same figures for the same readings. `AGENT_WRITE_FIXTURES=1` writes both files again (after a change of the
rule).
"""

from __future__ import annotations

import json
import math
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.models import limits
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import summary
from agent_hub.subscriptions.summary import name_key
from agent_runner.sync.http import MAX_RESPONSE_BYTES
from tests.platform.hub import statement_budget
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.steps_support import filled
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_quotas import _subscription
from tests.platform.hub.orgs.support import Actor, PlatformLog, insert_platform_entries, new_id
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.walking import refused, walk

FIXTURES = Path(__file__).resolve().parents[4] / "contracts" / "fixtures" / "api" / "subscriptions-summary.response"
SHOWN = Path(__file__).with_name("subscriptions-summary.shown.json")
PRIMARY = "0193002d-0000-7000-8000-0000000000a1"
POOL = "0193002d-0000-7000-8000-0000000000a2"
NAMED = "0193002d-0000-7000-8000-0000000000a3"
VIEW = "0193002d-0000-7000-8000-0000000000a4"
FORGED = "0193002d-0000-7000-8000-0000000000a5"
"""A record whose stored signature does not verify: the hub's verdict `unverifiable`."""
UNOPENED = "0193002d-0000-7000-8000-0000000000a6"
"""A record that verifies at the hub, whatever a client could open of it (it once came as `unloaded`)."""


def _epoch(meter: Meter, owner: Actor) -> None:
    """The owner's `CK` epoch 1 at the hub (as registration writes it)."""
    meter.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        owner.id,
        meter.hub.clock(),
    )


def _record(meter: Meter, owner: Actor, record: str, *, primary: bool = False, forged: bool = False) -> None:
    """A subscription record sealed under the owner's `CK` epoch 1 and signed by the owner's identity, as the hub
    stores it; `forged`: its signature does not verify (the hub's verdict `unverifiable`, never the client's)."""
    _epoch(meter, owner)
    fields = credential_format.new_header(
        id=record,
        owner=owner.id,
        kind="claude_subscription",
        version=1,
        epoch=1,
        author=owner.id,
        ts=format_time(meter.hub.clock()),
    )
    sealed = credential_format.seal_credential(secrets.token_bytes(32), fields, b"{}", owner.identity.sig)
    sig = secrets.token_bytes(64) if forged else b64u_decode(str(sealed["sig"]))
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, %s, %s, %s, %s, %s, %s)",
        record,
        owner.id,
        canonical(sealed["header"]).decode("ascii"),
        b64u_decode(str(sealed["ct"])),
        sig,
        meter.hub.clock(),
        meter.hub.clock(),
        primary,
    )


def _use(meter: Meter, owner: Actor, record: str, *, pool: bool, orgs: list[str]) -> None:
    meter.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, %s, %s, %s)",
        record,
        owner.id,
        pool,
        json.dumps(orgs),
        meter.hub.clock(),
    )


def _reading(meter: Meter, owner: Actor, record: str, fetched: str, *windows: Json) -> None:
    body = {**meter.quota_body(owner.id, *windows, fetched=fetched), "subscription_id": record}
    assert meter.status("quota", body, meter.low) == ("ok", None)


def _operator(keys: Keys, user: str) -> None:
    """The platform log grants the organization the operator's subscriptions and `user` the role `operator`."""
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    log.add("org_operator_subscriptions", org=keys.org, granted=True)
    log.add("role_grant", subject=user, role="operator")
    insert_platform_entries(keys.hub.pool, log.entries, keys.hub.clock())


def _scene(keys: Keys) -> dict[str, str]:
    """The fixed readings (module docstring); the query of the page for them."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    for record in (PRIMARY, POOL, NAMED, VIEW, FORGED, UNOPENED):
        _record(meter, writer, record, primary=record == PRIMARY, forged=record == FORGED)
    _use(meter, writer, POOL, pool=True, orgs=[])
    _use(meter, writer, NAMED, pool=False, orgs=[keys.org])
    clock = meter.hub.clock()
    soon, later, week = (format_time(clock + timedelta(hours=hours)) for hours in (1, 2, 72))
    earlier = format_time(bucket_start(clock) - timedelta(minutes=40))
    assert meter.quota(writer.id, window("five_hour", 10, later), window("seven_day", 30, week), fetched=earlier) == (
        "ok",
        None,
    )
    fetched = meter.time(-60)
    assert meter.quota(
        writer.id,
        window("five_hour", 40, later),
        window("seven_day", 30, week),
        window("weekly:Fable", 80, week),
        fetched=fetched,
    ) == ("ok", None)
    _reading(meter, writer, POOL, fetched, window("five_hour", 20, later), window("seven_day", 100, soon))
    _reading(meter, writer, VIEW, fetched, window("five_hour", 33, later), window("seven_day", 50, week))
    _reading(meter, writer, FORGED, fetched, window("seven_day", 10, week))
    _reading(meter, writer, UNOPENED, fetched, window("seven_day", 30, week))
    keys.bill.platform(keys.issuer)
    snapshot = [
        _subscription("Seat-A", "usable", fetched_at=fetched, windows=[window("five_hour", 60, later)]),
        _subscription(
            "seat-b", "exhausted", fetched_at=fetched, until=later, windows=[window("seven_day", 100, later)]
        ),
    ]
    assert keys.status("operator_quota", {"at": fetched, "subscriptions": snapshot}) == ("ok", None)
    since = bucket_start(clock) - timedelta(hours=1)
    return {
        "names": f"{NAMED}:{name_key('seat-a')},{VIEW}:{name_key('View')}",
        "since": format_time(since),
        "until": format_time(since + timedelta(hours=1, minutes=30)),
        "step": "1800",
        # the chart's preview as long as its range (an hour; ADR-091 section 3d)
        "ahead": "3600",
    }


def _summary(actor: Actor, **query: str) -> Any:
    return actor.browser.get("/v1/me/subscriptions/summary", params=query)


def percent(value: float | None) -> str | None:
    """A share as the page writes it (`percent` of `web/src/ui/subscriptions/texts.ts`: one decimal, rounded half
    up)."""
    if value is None:
        return None
    rounded = math.floor(value * 10 + 0.5) / 10
    return f"{int(rounded)}%" if rounded == int(rounded) else f"{rounded}%"


def shown(answer: dict[str, Any]) -> dict[str, Any]:
    """What the page and the tool show of an answer: per category its count, "usable now x of y", "net x% free" and
    the next release, per subscription its "net x% free"."""
    variants = {}
    for name in ("general", "fable"):
        found = answer[name]
        variants[name] = {
            "sections": [
                {
                    "category": section["category"],
                    "subscriptions": len(section["subscriptions"]),
                    "usable": section["usable"],
                    "counted": section["counted"],
                    "net": None if section["headline"] is None else percent(section["headline"]["free_percent"]),
                    "next_release": section["next_release"],
                }
                for section in found["sections"]
            ],
            "accounts": [
                {
                    "key": item["key"],
                    "net": None if item["figure"] is None else percent(item["figure"]["free_percent"]),
                }
                for item in found["subscriptions"]
            ],
        }
    return {"variants": variants}


def _fixture(path: Path, value: Any) -> None:
    text = json.dumps(value, indent=2, sort_keys=True) + "\n"
    if os.environ.get("AGENT_WRITE_FIXTURES") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    assert json.loads(path.read_text()) == value, f"{path} is not in step with the hub: AGENT_WRITE_FIXTURES=1"


def test_the_summary_of_the_fixed_readings_is_the_shared_fixture(keys: Keys) -> None:
    writer = keys.bill.meter.scene.writer
    start = keys.hub.clock()
    query = _scene(keys)
    filled(keys.hub)  # the course is complete (`history_page.prepared`)
    _operator(keys, writer.id)
    response = _summary(writer, **query)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["at"] == format_time(keys.hub.clock())
    general = answer["general"]
    by_key = {item["key"]: item for item in general["subscriptions"]}
    # the records in the hub's order, then the token file that is no record (Seat-A is the record named seat-a)
    assert set(by_key) == {PRIMARY, POOL, NAMED, VIEW, FORGED, UNOPENED, "operator:seat-b"}
    assert by_key[PRIMARY]["figure"] == {
        "free_percent": 60 * 70 / 100,
        "usable": True,
        # the reset of its 5 hours, the tightest window
        "at": format_time(start + timedelta(hours=2)),
    }
    assert [factor["window"] for factor in by_key[PRIMARY]["factors"]] == ["five_hour", "seven_day"]
    # with the switch "Fable" off no Fable information at all (ADR-091 section 3a)
    assert by_key[PRIMARY]["uncounted"] == []
    assert by_key[POOL]["figure"]["usable"] is False
    assert by_key[POOL]["state"] == "exhausted"
    # the record named like the token file has the file's reading
    assert by_key[NAMED]["figure"]["free_percent"] == 40.0
    assert [factor["window"] for factor in by_key[NAMED]["factors"]] == ["fullest"]
    # its reading is the file's, as that of a token file; a record's own is not
    assert (by_key[NAMED]["by_file"], by_key["operator:seat-b"]["by_file"], by_key[PRIMARY]["by_file"]) == (
        True,
        True,
        False,
    )
    # the hub's own verdicts from the stored records (owner rule 2026-12-10), never the client's
    assert (by_key[VIEW]["category"], by_key[FORGED]["verdict"], by_key[UNOPENED]["verdict"]) == (
        "view",
        "unverifiable",
        "verified",
    )
    assert by_key[FORGED]["figure"] is None
    assert by_key[UNOPENED]["figure"]["free_percent"] == 70.0
    assert by_key["operator:seat-b"]["entry"]["label"] == "seat-b"
    workspace, view = general["sections"]
    assert (workspace["category"], workspace["counted"], workspace["usable"], workspace["unverifiable"]) == (
        "workspace",
        4,
        2,
        1,
    )
    assert workspace["headline"]["accounts"] == 4
    assert view["headline"]["free_percent"] == (67 * 50 / 100 + 70) / 2
    assert view["view_only"] == 2
    # both used up (0 %): one rank, first
    assert {item["key"] for item in general["orders"]["least_free"] if item["rank"] == 0} == {POOL, "operator:seat-b"}
    assert general["history"]["step"] == 1800
    assert len(general["history"]["x"]) == 3
    # with Fable the week of Fable binds the primary record
    fable = {item["key"]: item for item in answer["fable"]["subscriptions"]}
    assert fable[PRIMARY]["figure"]["free_percent"] == 60 * 20 / 100
    assert [item["mark"] for item in general["preview"]["lines"][0]["milestones"]] == [50, 75, 100]
    # the chart's preview: from the same now, an hour long; the milestones' preview keeps the 7 days
    now = keys.hub.clock()
    assert (general["ahead"]["from"], general["ahead"]["to"]) == (answer["at"], format_time(now + timedelta(hours=1)))
    assert general["preview"]["to"] == format_time(now + timedelta(days=7))
    # the holds by urgency (ADR-1148 section 7 point 3): the thresholds, and no organization, as the caller's holds no
    # task (an organization that holds none is left out)
    assert answer["urgency_holds"] == {"thresholds": {"low": 10.0, "normal": 6.0, "high": 3.0}, "orgs": []}
    _fixture(FIXTURES / "valid" / "fixed-readings.json", answer)
    _fixture(SHOWN, shown(answer))
    assert audit_rows(keys.bill.meter.desk, "read.me.subscriptions.summary")


def test_a_subscription_the_provider_refused_is_named_apart_in_the_preview(keys: Keys) -> None:
    """ADR-091 section 3d as of 2026-12-12: a subscription with a block of the hub (`hub.access_limit` of kind
    `blocked`, a `401`/`403`: it needs a new login, or for a record a reading or an answered request that shows its
    current version works) does not recover by a reset. It counts at now as on the page and is
    left out of the preview after it, named per line (`held`), so the line reaches 100 % - before, it stayed at 0 % for
    ever and the line stopped below 100 %."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    query = _scene(keys)
    _operator(keys, writer.id)

    def preview() -> Json:
        response = _summary(writer, **query)
        assert response.status_code == 200, response.text
        found: Json = response.json()["general"]["preview"]["lines"][0]
        assert found["category"] == "workspace"
        return found

    assert preview()["held"] == []
    clock = meter.hub.clock()

    def limit(key: str, kind: str, until: datetime | None) -> None:
        _limit(keys, key, kind, clock - timedelta(minutes=5), until)

    # limits of other kinds end: deferred for minutes, then used up for 3 hours - the pool's further record is not held
    limit(POOL, "deferred", clock + timedelta(minutes=5))
    assert preview()["held"] == []
    limit(POOL, "exhausted", clock + timedelta(hours=3))
    assert preview()["held"] == []
    # refused: the pool's further record (not the primary one) by its own record ID, named by its key
    limit(POOL, "blocked", None)
    assert preview()["held"] == [{"reason": "blocked", "count": 1, "subscriptions": [POOL]}]
    # and the writer's own subscription (the primary record) by the owner's key, in the order of the rows
    limit(f"own:{writer.id}", "blocked", None)
    found = preview()
    assert found["held"] == [{"reason": "blocked", "count": 2, "subscriptions": [POOL, PRIMARY]}]
    # a page names the first `limit` of them, with the number of all
    page = _summary(writer, **query, limit="1").json()["general"]["preview"]["lines"][0]
    assert page["held"] == [{"reason": "blocked", "count": 2, "subscriptions": [POOL]}]
    # the others recover to 100 % within the week
    assert found["values"][-1] == 100.0


def _limit(keys: Keys, key: str, kind: str, at: datetime, until: datetime | None = None, **columns: Any) -> None:
    """A limit the hub keeps for an access (`hub.access_limit`) since `at` (`identity`: only while the record has
    that version)."""
    keys.bill.meter.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, identity, org_id, session_id, device_id,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        new_id(),
        key,
        kind,
        at,
        until,
        columns.get("identity"),
        keys.org,
        new_id(),
        new_id(),
        keys.hub.clock(),
    )


def _needs(actor: Actor) -> dict[str, Any]:
    """The `need` of every row of `GET /v1/me/subscriptions`, by record ID."""
    response = actor.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    return {item["id"]: item["need"] for item in response.json()["subscriptions"]}


def _requests(actor: Actor) -> int:
    """`subscription_requests` of `GET /v1/me/attention/summary` (the tile "Needs a decision")."""
    response = actor.browser.get("/v1/me/attention/summary")
    assert response.status_code == 200, response.text
    return int(response.json()["subscription_requests"])


def _held(actor: Actor, query: dict[str, str]) -> list[Json]:
    """`held` of the workspace line in `preview` and `ahead` of both variants, which name the same subscriptions."""
    response = _summary(actor, **query)
    assert response.status_code == 200, response.text
    answer = response.json()
    found = [answer[name][part]["lines"][0] for name in ("general", "fable") for part in ("preview", "ahead")]
    assert {line["category"] for line in found} == {"workspace"}
    assert all(line["held"] == found[0]["held"] for line in found)
    held: list[Json] = found[0]["held"]
    return held


def test_a_record_the_provider_refused_asks_its_owner_for_a_login(keys: Keys) -> None:
    """A record the provider refused (a `blocked` limit of the hub, a `401`/`403`, ADR-818 section 6) is usable again
    only after a new login or, for a further record whose block is not confirmed, once a reading or an answered request
    shows its current version works after the block. `GET /v1/me/subscriptions` names that need (cause
    `provider_refused`, blocker `manual`, since the first block that holds) - a further record by its ID, the primary
    record by its owner's key - unless the measuring device stored a need of its own; it is never stored and ends with
    the block. The tile "Needs a decision" counts it, and the summary names the record behind `held`."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    query = _scene(keys)
    clock = meter.hub.clock()
    assert list(_needs(writer).values()) == [None] * 6
    assert (_requests(writer), _held(writer, query)) == (0, [])
    # two blocks of the pool's record made while it has version 1, and one of the primary record; a deferral and a
    # block that ended name nothing
    first, second, own = (clock - timedelta(minutes=minutes) for minutes in (10, 5, 3))
    _limit(keys, POOL, "blocked", second, identity="1")
    _limit(keys, POOL, "blocked", first, identity="1")
    _limit(keys, f"own:{writer.id}", "blocked", own)
    _limit(keys, VIEW, "deferred", first, clock + timedelta(minutes=5))
    _limit(keys, NAMED, "blocked", first, identity="0")
    refused = {"cause": "provider_refused", "blocker": "manual"}
    needs = _needs(writer)
    assert needs[POOL] == {**refused, "since": format_time(first)}
    assert needs[PRIMARY] == {**refused, "since": format_time(own)}
    assert [needs[record] for record in (NAMED, VIEW, FORGED, UNOPENED)] == [None] * 4
    assert _requests(writer) == 2
    assert _held(writer, query) == [{"reason": "blocked", "count": 2, "subscriptions": [POOL, PRIMARY]}]
    # a record that does not verify shows its need but is no decision of the tile
    _limit(keys, FORGED, "blocked", first)
    assert _needs(writer)[FORGED] == {**refused, "since": format_time(first)}
    assert _requests(writer) == 2
    # the measuring device's own need is the more specific word and wins while it is stored
    check = {"cause": "token_refused", "blocker": "human_check"}
    reported = meter.time(-2)
    body = {"owner_id": writer.id, "subscription_id": POOL, "unavailable": True, "fetched_at": reported, "need": check}
    assert meter.status("quota", body, meter.low) == ("ok", None)
    assert _needs(writer)[POOL] == {**check, "since": reported}
    # a reading without a need clears it; an unreadable reading of an older device asks for a login since the block
    unread = meter.time(-1)
    unreadable = {"owner_id": writer.id, "subscription_id": POOL, "unavailable": True, "fetched_at": unread}
    assert meter.status("quota", unreadable, meter.low) == ("ok", None)
    assert _needs(writer)[POOL] == {**refused, "since": format_time(first)}
    # a new login is a new version of the record: the block ends, and only the unreadable reading still asks
    meter.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", POOL)
    assert _needs(writer)[POOL] == {"cause": "unreadable", "blocker": "manual", "since": unread}
    assert _held(writer, query) == [{"reason": "blocked", "count": 1, "subscriptions": [PRIMARY]}]
    # the primary record's block ends when its owner stores it again (`limits.renewed`); nothing was stored
    with keys.hub.pool.connection() as connection, connection.transaction():
        limits.renewed(connection, UUID(writer.id), keys.hub.clock())
    assert _needs(writer)[PRIMARY] is None
    assert (_requests(writer), _held(writer, query)) == (1, [])
    assert meter.rows("SELECT count(*) FROM hub.subscription_need") == [(0,)]


def test_the_need_of_a_refused_record_ends_when_a_reading_ends_its_block(keys: Keys) -> None:
    """The need `provider_refused` is derived from the blocks that hold (`limits.active`): when a readable reading of
    the record's current version taken after the block ends it (`ended_at`, `ended_by` `reading`, ADR-818 section
    6), the record needs nothing any more, the tile no longer counts it and the preview no longer holds it."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    query = _scene(keys)
    keys.hub.clock.advance(60)  # the block comes after the record's version was written
    blocked = meter.hub.clock()
    _limit(keys, POOL, "blocked", blocked, identity="1")
    assert _needs(writer)[POOL] == {"cause": "provider_refused", "blocker": "manual", "since": format_time(blocked)}
    assert _requests(writer) == 1
    keys.hub.clock.advance(60)
    later = format_time(meter.hub.clock() + timedelta(hours=2))
    meter.desk.online(meter.low)
    _reading(meter, writer, POOL, meter.time(-1), window("five_hour", 20, later))
    assert meter.rows("SELECT ended_by FROM hub.access_limit WHERE access_key = %s", POOL) == [("reading",)]
    assert _needs(writer)[POOL] is None
    assert (_requests(writer), _held(writer, query)) == (0, [])


def test_an_unreadable_token_file_asks_the_operator_in_the_decision_tile(keys: Keys) -> None:
    """`subscription_requests` of `GET /v1/me/attention/summary` counts, for the holder of the role `operator`, every
    token file of a granted organization that cannot be read (owner rule 2026-12-10: the hub counts it)."""
    writer = keys.bill.meter.scene.writer
    _scene(keys)

    def requests() -> int:
        response = writer.browser.get("/v1/me/attention/summary")
        assert response.status_code == 200, response.text
        # own ones and token files: none of them is an organization's, whatever the page folds into a record
        assert response.json()["org_subscription_requests"] == 0
        return int(response.json()["subscription_requests"])

    # the scene's token files can be read, and without the role nobody is shown a token file
    assert requests() == 0
    at = keys.bill.meter.time()
    unreadable = [_subscription("seat-c", "exhausted", readable=False, limited_at=at, fetched_at=at)]
    assert keys.status("operator_quota", {"at": at, "subscriptions": unreadable}) == ("ok", None)
    assert requests() == 0
    _operator(keys, writer.id)
    assert requests() == 1
    # the summary names it as the one subscription that asks (the figure "Action needed" and its list)
    assert _owner_requests(writer) == {"count": 1, "subscriptions": ["operator:seat-c"]}
    # one no device has read yet asks as well; one the provider refused that is still readable does not: the block of a
    # token file ends with its next reading (`limits.read`), which no person brings (it counts in `held` only)
    later, read = keys.bill.meter.time(), keys.bill.meter.time(-120)
    resets = format_time(keys.hub.clock() + timedelta(hours=2))
    files = [
        *unreadable,
        _subscription("seat-d", "usable", readable=False),
        _subscription("seat-e", "usable", fetched_at=read, windows=[window("five_hour", 10, resets)]),
    ]
    assert keys.status("operator_quota", {"at": later, "subscriptions": files}) == ("ok", None)
    # refused after its reading
    _limit(keys, "operator:seat-e", "blocked", keys.hub.clock() - timedelta(minutes=1))
    assert requests() == 2
    assert _owner_requests(writer) == {"count": 2, "subscriptions": ["operator:seat-c", "operator:seat-d"]}
    lines = _summary(writer).json()["general"]["preview"]["lines"]
    assert [line["held"] for line in lines if line["category"] == "workspace"] == [
        [{"reason": "blocked", "count": 1, "subscriptions": ["operator:seat-e"]}]
    ]


def _owner_requests(actor: Actor) -> Json:
    """`owner_requests` of `GET /v1/me/subscriptions/summary`."""
    response = _summary(actor)
    assert response.status_code == 200, response.text
    found: Json = response.json()["owner_requests"]
    # an answer of one variant (SUB-VARIANT) names the same ones
    for name in ("general", "fable"):
        assert _summary(actor, variant=name).json()["owner_requests"] == found
    return found


def test_a_variant_asked_for_is_the_one_of_both_and_the_other_is_null(keys: Keys) -> None:
    """SUB-VARIANT: `variant` computes one variant of the switch "Fable", the same as in the answer with both; any other
    value is refused. `owner_requests` is in every answer, the same for both variants."""
    writer = keys.bill.meter.scene.writer
    query = _scene(keys)
    both = _summary(writer, **query).json()
    general = _summary(writer, **query, variant="general").json()
    fable = _summary(writer, **query, variant="fable").json()
    requests = both["owner_requests"]
    # the holds by urgency (ADR-1148) belong to no variant either: every answer names them, the same; so does the
    # page of the course (every subscription)
    holds = {"urgency_holds": both["urgency_holds"], "history_page": both["history_page"]}
    assert general == {"at": both["at"], "owner_requests": requests, "general": both["general"], "fable": None, **holds}
    assert fable == {"at": both["at"], "owner_requests": requests, "general": None, "fable": both["fable"], **holds}
    refused = writer.browser.get(
        "/v1/me/subscriptions/summary", params={"variant": "both"}, extensions={"contract": False}
    )
    assert refused.status_code == 400
    assert refused.json()["error"] == "request_invalid"


def test_the_summary_is_the_callers_own_and_needs_the_role_for_token_files(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    query = _scene(keys)
    # without the role the token files are not listed, the record named like one has no reading
    general = _summary(writer, **query).json()["general"]
    keys_listed = [item["key"] for item in general["subscriptions"]]
    assert not any(key.startswith("operator:") for key in keys_listed)
    assert {item["key"]: item for item in general["subscriptions"]}[NAMED]["measured_at"] is None
    # another person sees none of the writer's subscriptions, whatever its query names
    stranger = _summary(meter.scene.stranger, **query).json()
    assert stranger["general"]["subscriptions"] == []
    assert stranger["general"]["sections"] == []
    assert stranger["general"]["history"]["lines"] == []
    # no span: no course
    plain = _summary(writer).json()
    assert plain["general"]["history"] is None
    assert plain["fable"]["history"] is None
    refused = writer.browser.get(
        "/v1/me/subscriptions/summary", params={"names": "nope"}, extensions={"contract": False}
    )
    assert refused.status_code == 400
    assert refused.json()["error"] == "request_invalid"
    # the route of the raw samples is gone: the summary gives the course (with a query, the pipeline refuses its
    # parameters first: no route declares them)
    gone = writer.browser.get("/v1/me/subscriptions/history", extensions={"contract": False})
    assert gone.status_code == 404, gone.text


NINETY_DAYS_STEP = 21600
"""The longest range of the page: 6-hour steps."""


@pytest.fixture
def ninety_days(keys: Keys) -> tuple[list[str], datetime]:
    """200 subscriptions of the writer measured every 6 hours for the 90 days up to the returned end (their record
    ids and that end): the samples are written straight into the table outside any request and job of the hub and
    before the test's call, so the bulk insert is fixture setup, reported with the test and never hidden
    (`tests/platform/hub/statement_budget.py`); a slow statement of a request the records make still fails."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    ids = [new_id() for _ in range(200)]
    step = NINETY_DAYS_STEP
    with statement_budget.fixture_setup("ninety_days"):
        for record in ids:
            _record(meter, writer, record)
        until = datetime.fromtimestamp((int(meter.hub.clock().timestamp()) // step + 1) * step, UTC)
        since = until - timedelta(days=90)
        windows = [
            window("five_hour", 12.5, format_time(until + timedelta(hours=1))),
            window("seven_day", 40, format_time(until + timedelta(days=3))),
            window("weekly:opus", 3, format_time(until + timedelta(days=3))),
            window("weekly:claude-fable-5-2", 61, format_time(until + timedelta(days=3))),
        ]
        reading = {"fetched_at": format_time(since), "device_id": meter.low.id, "unreadable": False, "windows": windows}
        state = {"usable": True, "binding": "seven_day", "release": None}
        meter.execute(
            "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
            " SELECT c.id, c.owner_id, b, b, %s, %s, %s FROM hub.credential c CROSS JOIN"
            " generate_series(%s::timestamptz, %s::timestamptz, interval '6 hours') b"
            " WHERE c.owner_id = %s AND c.kind = 'claude_subscription'",
            Jsonb(reading),
            Jsonb(state),
            Jsonb(state),
            since - timedelta(hours=6),
            until - timedelta(hours=6),
            writer.id,
        )
    # the samples written straight into the table have no steps yet: the hub's backfill writes them, as its job
    # `subscriptions.fill_steps` does for the samples kept before the write path (hub work, never fixture setup)
    filled(meter.hub)
    return ids, until


def test_two_hundred_subscriptions_over_90_days_fit_into_one_answer(
    keys: Keys, ninety_days: tuple[list[str], datetime]
) -> None:
    """2026-12-04 (the limit of 200 subscriptions per user): 200 subscriptions measured for 90 days, read with the
    longest range of the page (6-hour steps, the newest sample before the span and 360 in it) - the raw samples alone
    would be far more than the 8 MiB a signed client accepts; the summary sends figures only, so its one answer stays
    below that, with every subscription and every step of the course of all 200 (SUB-SUMMARY-ORDER)."""
    writer = keys.bill.meter.scene.writer
    ids, until = ninety_days
    step = NINETY_DAYS_STEP
    since = until - timedelta(days=90)
    span = {"since": format_time(since), "until": format_time(until), "step": str(step)}
    response = _summary(writer, **span)
    assert response.status_code == 200, response.text
    assert len(response.content) < MAX_RESPONSE_BYTES
    general = response.json()["general"]
    assert sorted(item["key"] for item in general["subscriptions"]) == sorted(ids)
    [line] = general["history"]["lines"]
    assert len(line["values"]) == 360
    page = response.json()["history_page"]
    assert page == {"next": None, "counted": 200, "total": 200, "restarted": False, "prepared": True}


def _by_figure(parts: list[Json]) -> list[Json]:
    """The parts of a total as a page lists them: the least free first, then what is left out, each by its key."""
    return sorted(parts, key=lambda item: (item["free_percent"] is None, item["free_percent"] or 0, item["key"]))


@pytest.mark.parametrize("sort", ["least_free", "usable_again"])
def test_the_subscriptions_of_a_variant_are_read_by_pages(keys: Keys, sort: str) -> None:
    """Every subscription once in the order asked for, with its rank and in its section as in the whole answer; the
    figures stay those of all of them."""
    query = {**_scene(keys), "variant": "fable"}
    writer = keys.bill.scene.writer
    whole = _summary(writer, **query).json()["fable"]
    ranks = {item["key"]: item["rank"] for item in whole["orders"][sort]}
    by_key = {item["key"]: item for item in whole["subscriptions"]}
    seen: list[str] = []
    page: Json = {"next_before": ""}
    while page["next_before"] is not None:
        after = {"before": page["next_before"]} if page["next_before"] else {}
        response = _summary(writer, **query, sort=sort, limit="2", **after)
        assert response.status_code == 200, response.text
        page = response.json()["fable"]
        found = [item["key"] for item in page["subscriptions"]]
        assert page["subscriptions"] == [by_key[key] for key in found]
        assert {item["key"]: item["rank"] for item in page["orders"][sort]} == {key: ranks[key] for key in found}
        for mine, all_of in zip(page["sections"], whole["sections"], strict=True):
            for part, every in zip([mine, *mine["groups"]], [all_of, *all_of["groups"]], strict=True):
                assert part["subscriptions"] == _by_figure(every["subscriptions"])[:2]
                assert part["total"] == len(every["subscriptions"])
            assert (mine["usable"], mine["counted"], mine["headline"]) == (
                all_of["usable"],
                all_of["counted"],
                all_of["headline"],
            )
        assert (page["total"], page["preview"]) == (len(ranks), whole["preview"])
        seen += found
        assert len(seen) <= len(ranks)
    assert sorted(seen) == sorted(ranks)
    assert [ranks[key] for key in seen] == sorted(ranks.values())


def test_a_page_of_the_summary_names_its_variant_and_an_order(keys: Keys) -> None:
    writer, path = keys.bill.scene.writer, "/v1/me/subscriptions/summary"
    assert refused(writer.browser, path, sort="name") == ["/sort"]
    assert refused(writer.browser, path, before="x") == ["/before"]
    assert refused(writer.browser, path, before="x", variant="general") == ["/before"]
    assert refused(writer.browser, path, limit="0") == ["/limit"]


SUMMARY = "/v1/me/subscriptions/summary"


def test_the_lists_of_the_summary_are_read_by_pages(keys: Keys) -> None:
    """`part`: the subscriptions of a variant and the parts of each total, as the whole answer names them."""
    query, writer = _scene(keys), keys.bill.scene.writer
    names = {"names": query["names"]} if "names" in query else {}
    whole = _summary(writer, **names).json()["fable"]
    by_key = {item["key"]: item for item in whole["subscriptions"]}
    asked = {**names, "variant": "fable"}
    for sort in ("least_free", "usable_again"):
        ranks = {item["key"]: item["rank"] for item in whole["orders"][sort]}
        rows, totals = walk(writer.browser, SUMMARY, "entries", limit=2, part="subscriptions", sort=sort, **asked)
        assert totals == {len(by_key)}
        assert rows == [by_key[row["key"]] for row in rows]
        assert [row["key"] for row in rows] == sorted(ranks, key=lambda key: (ranks[key], key))
    for section in whole["sections"]:
        own = {**asked, "part": "parts", "section": section["category"]}
        parts = _by_figure(section["subscriptions"])
        assert walk(writer.browser, SUMMARY, "entries", limit=1, **own) == (parts, {len(parts)})
        for group in section["groups"]:
            parts = _by_figure(group["subscriptions"])
            found = walk(writer.browser, SUMMARY, "entries", limit=2, provider=group["provider"], **own)
            assert found == (parts, {len(parts)})
    answer = _summary(writer, part="subscriptions", variant="fable", provider="google").json()
    assert (answer["general"], answer["fable"]) == (None, None)
    assert (answer["entries"], answer["total"], answer["next_before"]) == ([], 0, None)


def test_a_page_of_one_list_of_the_summary_names_its_wrong_parameter(keys: Keys) -> None:
    browser = keys.bill.scene.writer.browser
    span = format_time(keys.hub.clock() - timedelta(days=1))
    for asked, pointer in (
        ({"part": "orders"}, "/part"),
        ({"part": "owner_requests", "since": span, "step": "3600"}, "/since"),
        ({"part": "parts", "section": "view"}, "/variant"),
        ({"part": "parts", "variant": "general"}, "/section"),
        ({"part": "subscriptions", "variant": "general", "section": "view"}, "/section"),
        ({"section": "view"}, "/section"),
        ({"provider": "claude"}, "/provider"),
        ({"part": "urgency_holds", "provider": "claude"}, "/provider"),
        ({"part": "owner_requests", "sort": "least_free"}, "/sort"),
        ({"part": "owner_requests", "before": "x"}, "/before"),
        ({"part": "urgency_holds", "holds": "10"}, "/holds"),
        ({"holds": "0"}, "/holds"),
        ({"holds": "201"}, "/holds"),
        ({"holds": "x"}, "/holds"),
    ):
        assert refused(browser, SUMMARY, **asked) == [pointer], asked


def test_the_first_holds_of_the_summary_name_their_number_and_the_next_page() -> None:
    """`holds` bounds the organizations of the summary, the most held tasks first and then by ID; the cursor is the one
    `part=urgency_holds` reads, and a list that fits has none."""
    orgs: list[dict[str, Any]] = [
        {"org_id": f"0193000d-0000-7000-8000-{index:012x}", "held": 1 + index % 3} for index in range(12)
    ]
    orgs.sort(key=lambda item: (-item["held"], item["org_id"]))
    held: dict[str, Any] = {"thresholds": {"low": 10.0}, "orgs": orgs}
    first = summary.first_holds(held, 10)
    assert (first["thresholds"], first["orgs"], first["orgs_total"]) == (held["thresholds"], held["orgs"][:10], 12)
    part = summary.Part("urgency_holds", 10, first["next_before"], False, None, None, summary.SORTS[0])
    rest = summary.part_page(part, [], held, datetime(2026, 12, 28, tzinfo=UTC))
    assert (rest["entries"], rest["next_before"], rest["total"]) == (held["orgs"][10:], None, 12)
    whole = summary.first_holds(held, 12)
    assert (whole["orgs"], whole["next_before"]) == (held["orgs"], None)
