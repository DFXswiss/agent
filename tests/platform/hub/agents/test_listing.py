"""U-HUB-agents (the paged list, 11-agent-access.md section 4, contracts/changes/LISTS-ACCOUNT.md): `GET /v1/me/agents`
with `state`, `before` or `limit` answers one page newest first and the total under the state; without a parameter it
answers every agent as before. The live agents of a user are read from their own partial index, and each request of the
timing test stays within the maximum at its volume (ADR-1191)."""

from __future__ import annotations

import time
import uuid
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.agents import listing
from agent_hub.agents.store import LISTED_COLUMNS
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.db.pool import transaction
from agent_hub.events import totals, views
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.agents.support import ensure_user, stored_agent
from tests.platform.hub.conftest import HubDatabase, HubHarness, uuid7
from tests.platform.hub.quiet import quiet

PATH = "/v1/me/agents"
BOUND_MS = maximum.of_ms("GET /v1/me/agents")
ENDED, LIVE = 60_000, 60
EXPIRED_EVERY = 30
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
_SEED = (
    "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at,"
    " expires_at, confirmed_at, claimed_at, revoked_at, held_identity)"
    f" SELECT {V7}, %(user)s, sha256(('k' || n)::bytea), sha256(('s' || n)::bytea),"
    " CASE WHEN n > %(ended)s THEN 'active' WHEN n %% %(every)s::int = 0 THEN 'confirmed' ELSE 'revoked' END,"
    " CASE WHEN n > %(ended)s OR n %% %(every)s::int = 0 THEN decode(repeat('00', 140), 'hex') END,"
    " decode(repeat('00', 80), 'hex'),"
    " sha256(('c' || n)::bytea), %(now)s - make_interval(mins => n::int), %(now)s, %(now)s,"
    " CASE WHEN n > %(ended)s OR n %% %(every)s::int <> 0 THEN %(now)s::timestamptz END,"
    " CASE WHEN n <= %(ended)s AND n %% %(every)s::int <> 0 THEN %(now)s::timestamptz END, false"
    " FROM generate_series(1, %(ended)s::int + %(live)s::int) AS n"
)


def _get(hub: HubHarness, user: uuid.UUID, **params: str) -> dict[str, Any]:
    response = hub.client(hub.keys.session(user)).get(PATH, params=params)
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def _ids(answer: dict[str, Any]) -> list[str]:
    return [agent["agent_id"] for agent in answer["agents"]]


def _scene(hub: HubHarness) -> tuple[uuid.UUID, dict[str, str]]:
    """A user with one agent of each state of the list, `active` the oldest and `revoked` the newest."""
    user = uuid7(hub.clock())
    made: dict[str, str] = {}
    for name, state, minutes in (("active", "active", 10), ("expired", "confirmed", 1), ("confirmed", "confirmed", 60)):
        made[name] = str(stored_agent(hub, user, state=state, expires_in=timedelta(minutes=minutes)).agent_id)
        hub.clock.advance(60)
    made["revoked"] = str(stored_agent(hub, user, state="revoked").agent_id)
    stored_agent(hub)  # another user's agent is in no list and no total
    return user, made


def test_without_a_parameter_the_answer_is_the_whole_list(hub: HubHarness) -> None:
    user, made = _scene(hub)
    answer = _get(hub, user)
    assert set(answer) == {"agents"}
    assert _ids(answer) == [made[name] for name in ("revoked", "confirmed", "expired", "active")]


def test_the_pages_read_on_and_name_the_total(hub: HubHarness) -> None:
    user, made = _scene(hub)
    first = _get(hub, user, limit="3")
    assert _ids(first) == [made[name] for name in ("revoked", "confirmed", "expired")]
    second = _get(hub, user, limit="3", before=first["next_before"])
    assert (_ids(second), second["next_before"]) == ([made["active"]], None)
    assert (first["total"], second["total"]) == (4, 4)
    assert first["agents"] + second["agents"] == _get(hub, user)["agents"]


def test_the_state_splits_the_list_and_its_total(hub: HubHarness) -> None:
    user, made = _scene(hub)
    live = _get(hub, user, state="live")
    assert (_ids(live), live["total"], live["next_before"]) == ([made["confirmed"], made["active"]], 2, None)
    ended = _get(hub, user, state="ended", limit="1")
    assert (_ids(ended), ended["total"]) == ([made["revoked"]], 2)
    rest = _get(hub, user, state="ended", limit="1", before=ended["next_before"])
    assert (_ids(rest), rest["total"], rest["next_before"]) == ([made["expired"]], 2, None)
    assert [agent["state"] for agent in ended["agents"] + rest["agents"]] == ["revoked", "expired"]
    newest = _get(hub, user, state="live", limit="1")
    older = _get(hub, user, state="live", limit="1", before=newest["next_before"])
    assert newest["agents"] + older["agents"] == live["agents"]
    assert (newest["total"], older["total"], older["next_before"]) == (2, 2, None)


def test_the_pages_come_oldest_first_when_asked(hub: HubHarness) -> None:
    """LISTS-VIEWS-ACCOUNT: `sort` alone asks for a page, `oldest` is the list the other way round, of a half too, and a
    cursor belongs to its order."""
    user, made = _scene(hub)
    newest = _get(hub, user, sort="newest")
    assert newest == _get(hub, user, limit="50")
    listed: list[dict[str, Any]] = []
    before: dict[str, str] = {}
    for _ in range(4):
        page = _get(hub, user, sort="oldest", limit="1", **before)
        assert page["total"] == 4
        listed += page["agents"]
        before = {"before": page["next_before"]}
    assert before == {"before": None}
    assert listed == newest["agents"][::-1]
    assert _ids(_get(hub, user, sort="oldest", state="live")) == [made["active"], made["confirmed"]]
    assert _ids(_get(hub, user, sort="oldest", state="ended")) == [made["expired"], made["revoked"]]
    cursors = {sort: _get(hub, user, sort=sort, limit="1")["next_before"] for sort in views.SORTS}
    client = hub.client(hub.keys.session(user))
    for sort, other in (("newest", "oldest"), ("oldest", "newest")):
        params = {"sort": sort, "before": cursors[other]}
        response = client.get(PATH, params=params)
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/before"]})
    # the cursors of the newest first are those of a request without an order
    assert _ids(_get(hub, user, before=cursors["newest"], limit="1")) == [made["confirmed"]]


def test_a_cursor_of_the_oldest_first_belongs_to_its_state(hub: HubHarness) -> None:
    """A cursor of one half used for the other, or for every agent, would skip agents without a word; the cursor of the
    newest first names no half, as before `sort` (LISTS-VIEWS-ACCOUNT)."""
    user, made = _scene(hub)
    halves: dict[str, dict[str, str]] = {"all": {}, "live": {"state": "live"}, "ended": {"state": "ended"}}
    second = {"all": "expired", "live": "confirmed", "ended": "revoked"}
    client = hub.client(hub.keys.session(user))
    for name, half in halves.items():
        first = _get(hub, user, sort="oldest", limit="1", **half)
        for other, asked in halves.items():
            params = {"sort": "oldest", "limit": "1", "before": first["next_before"], **asked}
            if other == name:
                assert _ids(_get(hub, user, **params)) == [made[second[name]]]
                continue
            response = client.get(PATH, params=params)
            assert (response.status_code, response.json().get("detail")) == (400, {"pointers": ["/before"]}), other
    newest = _get(hub, user, limit="1", state="ended")
    for asked, found in (({"state": "live"}, "confirmed"), ({}, "confirmed"), ({"state": "ended"}, "expired")):
        assert _ids(_get(hub, user, limit="1", before=newest["next_before"], **asked)) == [made[found]]


def test_a_live_agent_with_the_identity_is_named_on_every_page(hub: HubHarness) -> None:
    user, made = _scene(hub)

    def hold(name: str) -> None:
        with hub.pool.connection() as connection:
            connection.execute("UPDATE hub.agent SET held_identity = (id = %s) WHERE user_id = %s", (made[name], user))

    hold("revoked")
    assert _get(hub, user, state="ended")["live_held"] is False
    assert _get(hub, user, limit="1")["live_held"] is False
    hold("active")
    # the page shows the revoked agent alone
    assert _get(hub, user, limit="1")["live_held"] is True


def test_a_user_without_an_agent_reads_an_empty_page(hub: HubHarness) -> None:
    user = uuid7(hub.clock())
    ensure_user(hub, user)
    assert _get(hub, user, limit="10") == {"agents": [], "next_before": None, "total": 0, "live_held": False}


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"state": "active"}, "/state"),
        ({"state": ""}, "/state"),
        ({"sort": ""}, "/sort"),
        ({"sort": "last_used_at"}, "/sort"),
        ({"limit": ""}, None),
        ({"limit": "0"}, None),
        ({"limit": "201"}, None),
        ({"limit": "9" * 5000}, None),
        ({"before": ""}, "/before"),
        ({"before": "x"}, "/before"),
        ({"before": b64u_encode(b'{"at":' + b"9" * 400 + b',"id":"a"}')}, "/before"),
        # longer than the contract allows, the second one nested too deep to read
        ({"before": "A" * 257}, "/before"),
        ({"before": b64u_encode(b"[" * 15_000)}, "/before"),
    ],
)
def test_other_values_are_refused(hub: HubHarness, params: dict[str, str], pointer: str | None) -> None:
    """A `limit` out of bounds is refused without a pointer, as everywhere (`events.routes.parse_count`)."""
    user = uuid7(hub.clock())
    ensure_user(hub, user)
    response = hub.client(hub.keys.session(user)).get(PATH, params=params, extensions={"contract": False})
    named: dict[str, Any] = {} if pointer is None else {"detail": {"pointers": [pointer]}}
    assert (response.status_code, response.json()) == (400, {"error": "request_invalid", **named})


@pytest.fixture
def many(hub: HubHarness, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> uuid.UUID:
    """A user with `ENDED` ended agents, all newer than the `LIVE` live ones; every `EXPIRED_EVERY`th is expired and
    stands in the index of the live ones too, the others are revoked."""
    user = uuid7(hub.clock())
    ensure_user(hub, user)
    with statement_budget.fixture_setup("many"):
        values = {"user": user, "now": hub.clock(), "ended": ENDED, "live": LIVE, "every": EXPIRED_EVERY}
        owner.execute(_SEED, values)
    quiet(migrated_db, "hub.agent")
    return user


@pytest.mark.timing
def test_the_pages_of_many_agents_answer_within_the_maximum(hub: HubHarness, many: uuid.UUID) -> None:
    """The first page and the page after it of every agent, of the live and of the ended ones, each single request held
    to the bound, and with it each of its statements. No live agent holds the identity, so the read for `live_held`
    passes every row of the index."""
    cursor = {state: _get(hub, many, state=state, limit="10")["next_before"] for state in ("live", "ended")}
    newest = _get(hub, many, limit="10")["next_before"]
    asked: list[dict[str, str]] = [
        {"limit": "10"},
        {"limit": "200", "before": newest},
        {"state": "live", "limit": "10"},
        {"state": "ended", "limit": "10"},
        {"state": "live", "limit": "10", "before": cursor["live"]},
        {"state": "ended", "limit": "200", "before": cursor["ended"]},
    ]
    halves: list[dict[str, str]] = [{}, {"state": "live"}, {"state": "ended"}]
    for half in halves:
        oldest = {**half, "sort": "oldest", "limit": "10"}
        asked += [oldest, {**oldest, "before": _get(hub, many, **oldest)["next_before"]}]
    worst: dict[str, float] = {}
    for params in asked:
        spent = []
        for _ in range(10):
            started = time.perf_counter()
            answer = _get(hub, many, **params)
            spent.append((time.perf_counter() - started) * 1000)
            assert answer["total"] == (LIVE if params.get("state") == "live" else totals.TOTAL_MAX + 1)
            assert (len(answer["agents"]), answer["live_held"]) == (int(params["limit"]), False)
        worst[str(params)] = max(spent)
    print(worst)
    assert max(worst.values()) <= BOUND_MS, worst


def test_the_live_page_reads_the_index_of_the_live_agents(hub: HubHarness, many: uuid.UUID) -> None:
    """The statement the route sends, explained with its values and settings: no scan of the table."""
    found = totals.Listing(table="hub.agent", columns=LISTED_COLUMNS, where=listing.WHERE[listing.LIVE])
    values = {"user": many, "now": hub.clock(), "limit": 11, "bound": totals.TOTAL_MAX + 1}
    with transaction(hub.pool) as connection:
        connection.execute(totals.PINNED)
        lines = connection.execute(
            "EXPLAIN (COSTS OFF) " + totals.sql(found, after=False), values, prepare=False
        ).fetchall()
    plan = "\n".join(line for (line,) in lines)
    assert plan.count("agent_user_live") == 2, plan
    assert "Seq Scan" not in plan
