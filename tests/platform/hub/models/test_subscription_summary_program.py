"""U-HUB-subscriptions (summary of the second agent program, owner decision of 2026-12-14): `GET
/v1/me/subscriptions/summary` and the tile "Needs a decision" (`GET /v1/me/attention/summary`) through the running hub
with a real PostgreSQL, for an owner with the first program's own subscription and the second program's own
subscription login (`openai_subscription`).

While the switch `multi_agent` is on (the test hub's own state) the second program's login is a row of its own
(`agent_hub.subscriptions.summary.program_rows`, source `program`): by its record's ID, provider its family, with the
newest reading the hub keeps of it (`quota` with `family`, `hub.subscription_quota`) and the state and block of the
family's own key (`own:<family>:<owner>`); its figure stays in a line and a group of its own. Switched off it is not
read and nothing of it shows, also not in the tile.

The answer of the scene with both programs is the shared fixture
`contracts/fixtures/api/subscriptions-summary.response/valid/second-program.json` (the web test reads every valid
fixture whole); `AGENT_WRITE_FIXTURES=1` writes it again.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.attention import routes as attention_routes
from agent_hub.credentials.records import MAX_SUBSCRIPTIONS, SUBSCRIPTION
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.models import limits
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.scheduler import settings
from agent_hub.subscriptions import routes as subscription_routes
from agent_hub.subscriptions import usage, verdict
from agent_hub.subscriptions.shared import SHARED_ANSWER
from agent_hub.subscriptions.store import FAMILY_KINDS
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_program_limits import FAMILY
from tests.platform.hub.models.test_program_quota import announce, as_central
from tests.platform.hub.models.test_subscription_summary import (
    FIXTURES,
    FORGED,
    PRIMARY,
    VIEW,
    _epoch,
    _fixture,
    _limit,
    _record,
)
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import window
from tests.platform.hub.usage.test_subscription_need import _needs

PROGRAM = "0193002d-0000-7000-8000-0000000000b1"
"""The writer's own subscription login of the second program."""
FURTHER = "0193002d-0000-7000-8000-0000000000b2"
"""A further login of the writer of that program."""
FURTHER_FORGED = "0193002d-0000-7000-8000-0000000000b3"
"""A further login of that program whose stored signature does not verify."""
OFF = "multi_agent_switched_off"
"""A switch no hub has: `enabled` answers false for it, as for `multi_agent` switched off."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the outbox handlers of the readings need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture(autouse=True)
def central(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The device that polls the writer (`meter.low`) is a central executor that takes the measurement
    (`test_program_quota.as_central`)."""
    as_central(keys, monkeypatch, keys.bill.meter.low)


KIND = f"{FAMILY}_subscription"


def _program_record(keys: Keys, *, forged: bool = False, record: str = PROGRAM) -> None:
    """The writer's own subscription login of the second program - `PROGRAM` the primary one, any other `record` a
    further one -, sealed under the writer's `CK` epoch 1 and signed by the writer's identity, as the hub stores such a
    record (`agent_hub.crypto.credential`, the same form as the first program's records, `_record`); `forged`: its
    signature does not verify (the hub's verdict `unverifiable`)."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _epoch(meter, writer)
    fields = credential_format.new_header(
        id=record, owner=writer.id, kind=KIND, version=1, epoch=1, author=writer.id, ts=format_time(keys.hub.clock())
    )
    sealed = credential_format.seal_credential(secrets.token_bytes(32), fields, b"{}", writer.identity.sig)
    sig = secrets.token_bytes(64) if forged else b64u_decode(str(sealed["sig"]))
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, %s, %s, %s)",
        record,
        writer.id,
        KIND,
        canonical(sealed["header"]).decode("ascii"),
        b64u_decode(str(sealed["ct"])),
        sig,
        keys.hub.clock(),
        keys.hub.clock(),
        record == PROGRAM,
    )
    seen(keys.hub)


def _program_reading(keys: Keys, *windows: Json, unavailable: bool = False) -> str:
    """The writer's reading of the second program's login from the device that polls the writer, a minute ago: its
    `fetched_at`."""
    meter = keys.bill.meter
    fetched = meter.time(-60)
    body: dict[str, Any] = {"owner_id": meter.scene.writer.id, "family": FAMILY, "fetched_at": fetched}
    if unavailable:
        body["unavailable"] = True
    else:
        body["windows"] = list(windows)
    meter.desk.online(meter.low)
    announce(keys, meter.low)  # its runner's features: a test client's own announcement replaces the list
    assert meter.status("quota", body, meter.low) == ("ok", None)
    return str(fetched)


def _scene(keys: Keys, *, reading: bool = True, forged: bool = False) -> dict[str, str]:
    """The writer's first program's own subscription (the primary record) read at 10 % and 30 %, and the second
    program's login read at 40 % and 20 % (`reading`), each reset in the future: the time of that reading
    (`fetched`) and of the reset of the 5 hours (`later`)."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _record(meter, writer, PRIMARY, primary=True)
    _program_record(keys, forged=forged)
    clock = keys.hub.clock()
    later, week = (format_time(clock + timedelta(hours=hours)) for hours in (2, 72))
    assert meter.quota(writer.id, window("five_hour", 10, later), window("seven_day", 30, week)) == ("ok", None)
    fetched = _program_reading(keys, window("five_hour", 40, later), window("seven_day", 20, week)) if reading else ""
    return {"fetched": fetched, "later": later}


ONE = pytest.mark.parametrize("one", [False, True], ids=["before", "one-list"])
"""Asked as an older client does and with `list=one` (PR-3381): there the login is a row of the caller's records like
the first program's (source `record`, no `program`), and its need is in the list."""


def _answer(actor: Actor, one: bool = False) -> Any:
    response = actor.browser.get("/v1/me/subscriptions/summary", params={"list": "one"} if one else {})
    assert response.status_code == 200, response.text
    return response.json()


def _need(actor: Actor, row: Json, one: bool) -> Any:
    """What the login needs: beside its row as before, or in the one list of the caller's subscriptions."""
    if not one:
        assert row["source"] == "program"
        return row["program"]["need"]
    assert (row["source"], "program" in row) == ("record", False)
    response = actor.browser.get("/v1/me/subscriptions", params={"list": "one"})
    assert response.status_code == 200, response.text
    [found] = [item["need"] for item in response.json()["subscriptions"] if item["id"] == row["key"]]
    return found


def _requests(actor: Actor) -> int:
    """`subscription_requests` of `GET /v1/me/attention/summary` (the tile "Needs a decision")."""
    response = actor.browser.get("/v1/me/attention/summary")
    assert response.status_code == 200, response.text
    return int(response.json()["subscription_requests"])


def _rows(answer: Json, variant: str = "general") -> dict[str, Json]:
    return {item["key"]: item for item in answer[variant]["subscriptions"]}


def _ranked(orders: Json) -> dict[str, dict[str, int]]:
    """The rank of every subscription per order, whatever the place of those of one rank."""
    return {name: {item["key"]: item["rank"] for item in found} for name, found in orders.items()}


def _line(answer: Json, provider: str, part: str = "preview") -> Json:
    [found] = [line for line in answer["general"][part]["lines"] if line["provider"] == provider]
    return dict(found)


def test_the_second_programs_subscription_is_a_row_of_its_own_beside_the_first_programs(keys: Keys) -> None:
    writer = keys.bill.meter.scene.writer
    times = _scene(keys)
    answer = _answer(writer)
    for variant in ("general", "fable"):
        rows = _rows(answer, variant)
        # the first program's own record, then the second program's login (`subscription_rows`)
        assert list(rows) == [PRIMARY, PROGRAM]
        program = rows[PROGRAM]
        assert (program["source"], program["provider"], program["category"], program["verdict"]) == (
            "program",
            FAMILY,
            "workspace",
            "verified",
        )
        # shaped as the first program's row: its reading's time, its state and its one figure from its windows
        assert program["measured_at"] == times["fetched"]
        assert (program["state"], program["unreadable"], program["by_file"]) == ("usable", False, False)
        # the reset of its 5 hours, the tightest window
        assert program["figure"] == {"free_percent": pytest.approx(60 * 80 / 100), "usable": True, "at": times["later"]}
        assert [factor["window"] for factor in program["factors"]] == ["five_hour", "seven_day"]
        assert program["program"] == {"need": None}
        assert "program" not in rows[PRIMARY]
        assert rows[PRIMARY]["provider"] == "claude"
        assert rows[PRIMARY]["figure"]["free_percent"] == pytest.approx(90 * 70 / 100)
    general = answer["general"]
    # one group per provider: the second program's figure never mixes into the line of Claude
    [workspace] = general["sections"]
    assert [(group["provider"], group["counted"], group["usable"]) for group in workspace["groups"]] == [
        ("claude", 1, 1),
        (FAMILY, 1, 1),
    ]
    assert [group["headline"]["free_percent"] for group in workspace["groups"]] == pytest.approx([63.0, 48.0])
    assert (workspace["counted"], workspace["usable"]) == (2, 2)
    # every part names its own provider, in the category of both and in the group of each (SUB-PROVIDER)
    named = {PRIMARY: "claude", PROGRAM: FAMILY}
    assert {part["key"]: part["provider"] for part in workspace["subscriptions"]} == named
    assert {part["key"]: part["provider"] for group in workspace["groups"] for part in group["subscriptions"]} == named
    assert [(line["category"], line["provider"]) for line in general["preview"]["lines"]] == [
        ("workspace", "claude"),
        ("workspace", FAMILY),
    ]
    assert [_line(answer, "claude")["values"][0], _line(answer, FAMILY)["values"][0]] == pytest.approx([63.0, 48.0])
    assert _line(answer, FAMILY)["values"][-1] == 100.0
    assert answer["owner_requests"] == {"count": 0, "subscriptions": []}
    assert _requests(writer) == 0
    _fixture(FIXTURES / "valid" / "second-program.json", answer)


def test_the_one_list_changes_the_source_of_the_row_and_no_figure(keys: Keys) -> None:
    """The answer to `list=one` is the one of before but for the row itself: its source, no `program`, and its place by
    its last change among the caller's records (`onelist.records_of`)."""
    writer = keys.bill.meter.scene.writer
    _scene(keys)
    before, one = _answer(writer), _answer(writer, one=True)
    for variant in ("general", "fable"):
        assert list(_rows(one, variant)) == [PROGRAM, PRIMARY]
        assert _need(writer, _rows(one, variant)[PROGRAM], True) is None
        rows = _rows(before, variant)
        rows[PROGRAM] = {name: value for name, value in rows[PROGRAM].items() if name != "program"}
        rows[PROGRAM]["source"] = "record"
        assert _rows(one, variant) == rows
        assert _ranked(one[variant]["orders"]) == _ranked(before[variant]["orders"])
        beside = set(before[variant]) - {"subscriptions", "orders"}
        assert {name: one[variant][name] for name in beside} == {name: before[variant][name] for name in beside}
    assert one["owner_requests"] == before["owner_requests"]


@ONE
def test_a_block_of_the_familys_key_holds_only_the_second_programs_row_and_asks_its_owner(
    keys: Keys, one: bool
) -> None:
    """A block of `own:<family>:<owner>` (the provider refused the login, `401`/`403`) makes the second program's row
    not usable without a known end, names its need (a login by its owner, since the block), holds it in the preview of
    its own line and counts it in the tile - the first program's row stays as it is. A block of the first program's
    own key never touches the second program's row."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _scene(keys)
    clock = keys.hub.clock()
    blocked = clock - timedelta(minutes=3)
    _limit(keys, limits.own_key(writer.id, FAMILY), "blocked", blocked)
    answer = _answer(writer, one)
    rows = _rows(answer)
    refused = {"free_percent": 0.0, "usable": False, "at": None}
    assert (rows[PROGRAM]["state"], rows[PROGRAM]["figure"]) == ("exhausted", refused)
    since = format_time(blocked)
    assert _need(writer, rows[PROGRAM], one) == {"cause": "provider_refused", "blocker": "manual", "since": since}
    assert rows[PRIMARY]["state"] == "usable"
    assert _line(answer, FAMILY)["held"] == [{"reason": "blocked", "count": 1, "subscriptions": [PROGRAM]}]
    assert _line(answer, "claude")["held"] == []
    assert answer["owner_requests"] == {"count": 1, "subscriptions": [PROGRAM]}
    assert _requests(writer) == 1
    # the first program's own key blocked as well: each row by its own key
    _limit(keys, limits.own_key(writer.id), "blocked", blocked)
    answer = _answer(writer, one)
    assert _line(answer, "claude")["held"] == [{"reason": "blocked", "count": 1, "subscriptions": [PRIMARY]}]
    assert _line(answer, FAMILY)["held"] == [{"reason": "blocked", "count": 1, "subscriptions": [PROGRAM]}]
    # both ask their owner, in the order of the rows
    asking = [PROGRAM, PRIMARY] if one else [PRIMARY, PROGRAM]
    assert answer["owner_requests"] == {"count": 2, "subscriptions": asking}
    assert _requests(writer) == 2


def test_a_further_login_is_a_row_with_the_limit_of_its_own_record(keys: Keys) -> None:
    """Owner order of 2026-12-27: a person's further login of the second program is a row as the first program's is -
    `view` while its use releases it to nobody, `workspace` once it does -, with the limits kept under its record ID;
    the family's own key is the primary one's alone."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _scene(keys)
    _program_record(keys, record=FURTHER)
    clock = keys.hub.clock()
    later = format_time(clock + timedelta(hours=2))
    keys.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " VALUES (%s, %s, %s::jsonb, false, %s, %s)",
        FURTHER,
        writer.id,
        json.dumps([window("five_hour", 25, later)]),
        clock - timedelta(minutes=1),
        keys.device.id,
    )
    rows = _rows(_answer(writer))
    assert list(rows) == [PRIMARY, PROGRAM, FURTHER]
    further = rows[FURTHER]
    assert (further["source"], further["provider"], further["category"]) == ("program", FAMILY, "view")
    assert further["figure"] == {"free_percent": pytest.approx(75.0), "usable": True, "at": later}
    keys.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        FURTHER,
        writer.id,
        json.dumps([keys.org]),
        clock,
    )
    assert _rows(_answer(writer))[FURTHER]["category"] == "workspace"
    _limit(keys, FURTHER, "blocked", clock - timedelta(minutes=3))
    rows = _rows(_answer(writer))
    assert (rows[FURTHER]["state"], rows[PROGRAM]["state"], rows[PRIMARY]["state"]) == ("exhausted", "usable", "usable")
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", clock, FURTHER)
    _limit(keys, limits.own_key(writer.id, FAMILY), "blocked", clock - timedelta(minutes=3))
    rows = _rows(_answer(writer))
    assert (rows[FURTHER]["state"], rows[PROGRAM]["state"]) == ("usable", "exhausted")


@pytest.mark.parametrize("cause", ["token_expiring", "token_expired", "token_refused", "renewal_failed"])
@pytest.mark.parametrize("record", [PRIMARY, PROGRAM])
@ONE
def test_what_the_measuring_device_reports_a_login_needs_asks_its_owner(
    keys: Keys, record: str, cause: str, one: bool
) -> None:
    """The stored need of either program's own record (`hub.subscription_need`) is the need of its row and asks its
    owner on the page and in the tile, before what the hub concludes from a block, until a report without one. For the
    first program that report is a refused reading, which the hub names itself since the first refusal (ADR-1892 section
    6f); the second program's says nothing about a reading."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _scene(keys)
    # the reports below are newer than the scene's readings: a refusal older than a reading that worked asks nobody
    keys.hub.clock.advance(60)
    meter.desk.online(meter.low)
    announce(keys, meter.low)

    def report(ago: int, need: Json | None) -> str:
        at = str(meter.time(-ago))
        body: dict[str, Any] = {
            "owner_id": writer.id,
            "subscription_id": record,
            "unavailable": True,
            "fetched_at": at,
            **({} if need is None else {"need": need}),
        }
        assert meter.status("quota", body, meter.low) == ("ok", None)
        return at

    def shown() -> Any:
        if record == PROGRAM:
            return _need(writer, _rows(_answer(writer, one))[PROGRAM], one)
        return _needs(writer)[PRIMARY]

    wanted = {"cause": cause, "blocker": "manual"}
    since = report(30, wanted)
    asked = {"count": 1, "subscriptions": [record]}
    assert shown() == {**wanted, "since": since}
    assert (_answer(writer, one)["owner_requests"], _requests(writer)) == (asked, 1)
    report(20, None)
    left = None if record == PROGRAM else {"cause": "unreadable", "blocker": "manual", "since": since}
    assert shown() == left
    asks = 0 if left is None else 1
    assert (_answer(writer, one)["owner_requests"]["count"], _requests(writer)) == (asks, asks)
    again = report(10, wanted)
    since = again if left is None else since
    own = limits.own_key(writer.id, FAMILY) if record == PROGRAM else limits.own_key(writer.id)
    _limit(keys, own, "blocked", keys.hub.clock() - timedelta(minutes=3))
    assert shown() == {**wanted, "since": since}
    assert (_answer(writer, one)["owner_requests"], _requests(writer)) == (asked, 1)


@ONE
def test_the_second_programs_row_without_a_reading_and_with_an_unreadable_one(keys: Keys, one: bool) -> None:
    """Without a reading the row has no figure and is left out of its headline (`failed`), and nothing
    asks; an unreadable reading (`unavailable`, the usage endpoint refused the token) asks its owner for a login
    since that reading, as a record of the first program does."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _scene(keys, reading=False)
    rows = _rows(_answer(writer, one))
    assert (rows[PROGRAM]["measured_at"], rows[PROGRAM]["state"], rows[PROGRAM]["figure"]) == (None, None, None)
    assert _need(writer, rows[PROGRAM], one) is None
    [workspace] = _answer(writer, one)["general"]["sections"]
    assert [part for part in workspace["subscriptions"] if part["key"] == PROGRAM] == [
        {"key": PROGRAM, "provider": FAMILY, "free_percent": None, "left": "failed"}
    ]
    fetched = _program_reading(keys, unavailable=True)
    answer = _answer(writer, one)
    program = _rows(answer)[PROGRAM]
    assert (program["unreadable"], program["figure"]) == (True, None)
    assert _need(writer, program, one) == {"cause": "unreadable", "blocker": "manual", "since": fetched}
    assert answer["owner_requests"] == {"count": 1, "subscriptions": [PROGRAM]}
    assert _requests(writer) == 1


def test_the_course_line_of_the_second_program_carries_its_figure_from_its_own_samples(keys: Keys) -> None:
    """A reading of the second program's login (`quota` with `family`) keeps a sample of it, as the first program's
    reading does (`history.record_family_reading`): under its own record, with the state of the family's own key, so the
    course of "My subscriptions" has a line of its provider with its figure - apart from the first program's line."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _scene(keys)
    samples = keys.rows(
        "SELECT credential_id::text, count(*) FROM hub.subscription_sample WHERE owner_id = %s GROUP BY 1 ORDER BY 1",
        writer.id,
    )
    # one sample of each program, each under its own record
    assert samples == [(PRIMARY, 1), (PROGRAM, 1)]
    [(state,)] = keys.rows("SELECT state FROM hub.subscription_sample WHERE credential_id = %s", PROGRAM)
    assert state["usable"] is True
    since = bucket_start(keys.hub.clock()) - timedelta(hours=1)
    query = {"since": format_time(since), "until": format_time(since + timedelta(hours=1, minutes=30)), "step": "1800"}
    response = writer.browser.get("/v1/me/subscriptions/summary", params=query)
    assert response.status_code == 200, response.text
    for variant in ("general", "fable"):
        lines = {line["provider"]: line["values"] for line in response.json()[variant]["history"]["lines"]}
        assert set(lines) == {"claude", FAMILY}
        measured = [value for value in lines[FAMILY] if value is not None]
        assert measured, lines
        assert measured == pytest.approx([60 * 80 / 100] * len(measured))
        first = [value for value in lines["claude"] if value is not None]
        assert first == pytest.approx([90 * 70 / 100] * len(first))


@ONE
def test_a_record_of_the_second_program_that_does_not_verify_is_in_no_figure_and_never_usable(
    keys: Keys, one: bool
) -> None:
    """ADR-082 section 9.14, the rule of the first program's records (`agent_hub.subscriptions.verdict`): the second
    program's login is sealed under the owner's `CK` like them, so the hub judges it the same way. One whose stored
    signature does not verify is `unverifiable`: no state, release, figure or need, left out of every headline and
    line, counted as `unverifiable`, and it asks nobody - also with a reading and while its key is blocked."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _scene(keys, forged=True)
    _limit(keys, limits.own_key(writer.id, FAMILY), "blocked", keys.hub.clock() - timedelta(minutes=3))
    answer = _answer(writer, one)
    for variant in ("general", "fable"):
        program = _rows(answer, variant)[PROGRAM]
        assert (program["source"], program["verdict"]) == ("record" if one else "program", "unverifiable")
        assert (program["state"], program["release"], program["figure"]) == (None, None, None)
        assert program.get("program") == (None if one else {"need": None})
        [workspace] = answer[variant]["sections"]
        assert [part for part in workspace["subscriptions"] if part["key"] == PROGRAM] == [
            {"key": PROGRAM, "provider": FAMILY, "free_percent": None, "left": "unverifiable"}
        ]
        [group] = [group for group in workspace["groups"] if group["provider"] == FAMILY]
        assert (group["headline"], group["counted"], group["usable"], group["unverifiable"]) == (None, 0, 0, 1)
        # the section counts only the first program's row
        assert (workspace["counted"], workspace["usable"], workspace["headline"]["accounts"]) == (1, 1, 1)
        # a line only for the providers of the rows that verify (`lines_of`)
        assert [line["provider"] for line in answer[variant]["preview"]["lines"]] == ["claude"]
    assert answer["owner_requests"] == {"count": 0, "subscriptions": []}
    assert _requests(writer) == 0


@ONE
def test_a_further_record_of_either_program_that_does_not_verify_is_in_the_workspace(keys: Keys, one: bool) -> None:
    """One rule for both programs and both forms of the answer: a further record no use releases is `view` while it
    verifies and `workspace` when it does not."""
    _scene(keys)
    writer = keys.bill.meter.scene.writer
    for record, forged in ((VIEW, False), (FORGED, True)):
        _record(keys.bill.meter, writer, record, forged=forged)
    for record, forged in ((FURTHER, False), (FURTHER_FORGED, True)):
        _program_record(keys, record=record, forged=forged)
    for variant in ("general", "fable"):
        rows = _rows(_answer(writer, one), variant)
        found = {key: (rows[key]["verdict"], rows[key]["category"]) for key in (VIEW, FURTHER, FORGED, FURTHER_FORGED)}
        assert found == {
            VIEW: ("verified", "view"),
            FURTHER: ("verified", "view"),
            FORGED: ("unverifiable", "workspace"),
            FURTHER_FORGED: ("unverifiable", "workspace"),
        }


def test_the_verdict_judges_the_kinds_of_both_programs_own_subscriptions() -> None:
    """The kinds the verdict rule judges are the first program's subscription and every family's own login the summary
    reads (`store.FAMILY_KINDS`), so no row of `program_rows` escapes the rule."""
    assert frozenset({SUBSCRIPTION, *FAMILY_KINDS.values()}) == verdict.KINDS


@pytest.mark.parametrize(
    ("contract", "lists", "ranks"), [("subscriptions-summary", 7, 2), ("subscriptions-usage", 2, 0)]
)
def test_the_contract_bounds_the_rows_with_every_own_record_of_each_program(
    contract: str, lists: int, ranks: int
) -> None:
    """The lists of subscriptions of the summary and of the usage hold the caller's records (`MAX_SUBSCRIPTIONS` of the
    first program and of each further one, `store.FAMILY_KINDS`), the 1000 token files an earlier hub listed (the bound
    stays) or subscriptions of others the caller used, and the subscriptions of other owners one answer holds
    (`shared.SHARED_ANSWER`): every `maxItems` of the contracts is that sum, and a rank, which starts at 0, ends one
    below it."""
    text = (FIXTURES.parents[2] / "api" / f"{contract}.response.json").read_text()
    bound = MAX_SUBSCRIPTIONS * (1 + len(FAMILY_KINDS)) + 1000 + SHARED_ANSWER
    assert bound == usage.MAX_ANSWER
    found = [int(value) for value in re.findall(r'"maxItems": (\d+)', text)]
    # every list of subscriptions, parts and ranks; the windows, points and lines have bounds of their own, all
    # below 5000, and the lists of people hold 10000 (the members of an organization)
    assert [value for value in found if 5000 < value < 10_000] == [bound] * lists
    last = re.findall(r'"rank": \{\s*"type": "integer",\s*"minimum": 0,\s*"maximum": (\d+)', text)
    assert [int(value) for value in last] == [bound - 1] * ranks


def test_the_contract_bounds_the_consumption_with_every_subscription_of_the_answer() -> None:
    """`quota_percent` of the usage is a sum over the subscriptions of the answer: its maximum is the most subscriptions
    (`usage.MAX_ANSWER`) with the most percent of each."""
    contract = json.loads((FIXTURES.parents[2] / "api" / "subscriptions-usage.response.json").read_text())
    percent = contract["$defs"]["percent"]["maximum"]
    [number, _null] = contract["$defs"]["quota_percent"]["oneOf"]
    assert number["maximum"] == usage.MAX_ANSWER * percent


@ONE
def test_with_multi_agent_off_nothing_of_the_second_program_shows(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, one: bool
) -> None:
    """Condition 3 of the owner decision of 2026-12-14: while `multi_agent` is off the second program's login is not
    read - no row, no group, no line, nothing in the tile, also while its key is blocked - and the first program's
    rows are as before."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _scene(keys)
    _limit(keys, limits.own_key(writer.id, FAMILY), "blocked", keys.hub.clock())
    monkeypatch.setattr(subscription_routes, "MULTI_AGENT", OFF)
    monkeypatch.setattr(attention_routes, "MULTI_AGENT", OFF)
    answer = _answer(writer, one)
    for variant in ("general", "fable"):
        assert list(_rows(answer, variant)) == [PRIMARY]
        [workspace] = answer[variant]["sections"]
        assert [group["provider"] for group in workspace["groups"]] == ["claude"]
        assert [line["provider"] for line in answer[variant]["preview"]["lines"]] == ["claude"]
    assert answer["owner_requests"] == {"count": 0, "subscriptions": []}
    assert _requests(writer) == 0
