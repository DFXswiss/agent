"""U-HUB-orgs access (timing, ADR-1811 section 5, ADR-1191): `GET /v1/orgs/{org}/access` answers every single call
within the maximum in the hub's process, and every database statement of it stays within the maximum, on a real
PostgreSQL with an organization of `MEMBERS` members whose accounts carry the history the hub keeps forever (E-66): per
member `PASSKEYS` passkeys and one removed, `LIVE` valid sessions and `ENDED` ended or expired ones, `AGENTS` active
agent pairings and `REVOKED` revoked ones; beside it `OTHERS` accounts of other organizations with the same history. The
seeded members join at the organization's genesis entry (`joined_seq` 0), an entry its log holds: the route reads a
member only with its joining entry, as the log projection writes every member.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`): the first page of the hub's largest size and the next page, and the members a page of a list shows
(`members`, `CHOSEN_MAX` of them), and the figures alone (`detail=false`) of those and of a first and a next page of
`FIGURES_MAX`, `CALLS` times each.
Every statement of the route is taken from the hub's own figures (`agent_hub.http.timing.TIMINGS`, a fresh instance for
the test): its largest single duration under the route's owner. The 99th percentile and the median are printed only as
an aid.

The totals of the organization are counted by the job `orgs.access_totals`, never by the route: every step of that
count (one transaction of at most `STEP_MEMBERS` members) is measured on its own and held to the same bound, so neither
the route nor a step grows with the organization.
"""

from __future__ import annotations

import gc
import time
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.events.chosen import CHOSEN_MAX
from agent_hub.http import limits, timing
from agent_hub.orgs import access, access_totals
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import World
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

CALLS = 100
WARM = 10
MEMBERS = 1000
OTHERS = 3000
PASSKEYS, LIVE, ENDED = 3, 4, 150
AGENTS, REVOKED = 2, 40
SEEDED = ("hub.principal", "hub.org_member", "hub.passkey", "hub.browser_session", "hub.agent")

VOLUME = f"""
CREATE TEMP TABLE seed_user ON COMMIT DROP AS
  SELECT {V7} AS id, i < %(members)s AS here FROM generate_series(0, %(members)s + %(others)s - 1) i;
INSERT INTO hub.principal (id, kind, created_at) SELECT id, 'user', %(now)s - interval '90 days' FROM seed_user;
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
  SELECT %(org)s, id, 'user', 'member', 0 FROM seed_user WHERE here;
INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at, removed_at)
  SELECT decode(md5(u.id::text || k), 'hex'), u.id, decode('04' || repeat('00', 64), 'hex'),
    %(now)s - k * interval '1 day', %(now)s - interval '1 hour',
    CASE WHEN k = 0 THEN %(now)s - interval '2 days' END
  FROM seed_user u CROSS JOIN generate_series(0, %(passkeys)s) k;
INSERT INTO hub.browser_session (key_id, user_id, credential_id, public_key, statement, created_at, expires_at,
  ended_at)
  SELECT 'session.' || md5(u.id::text || s), u.id, decode(md5(u.id::text || (1 + s %% %(passkeys)s)), 'hex'),
    decode('04' || repeat('00', 64), 'hex'), 'seed', %(now)s - s * interval '1 hour',
    CASE WHEN s < %(live)s OR s %% 2 = 0 THEN %(now)s + interval '30 days'
      ELSE %(now)s - s * interval '1 hour' + interval '1 minute' END,
    CASE WHEN s >= %(live)s AND s %% 2 = 0 THEN %(now)s - s * interval '1 hour' + interval '1 minute' END
  FROM seed_user u CROSS JOIN generate_series(0, %(live)s + %(ended)s - 1) s;
INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at, expires_at,
  confirmed_at, claimed_at, last_used_at, revoked_at)
  SELECT {V7}, u.id, decode(repeat('00', 32), 'hex'), decode(md5(u.id::text || a) || md5(a::text), 'hex'),
    CASE WHEN a < %(agents)s THEN 'active' ELSE 'revoked' END,
    CASE WHEN a < %(agents)s THEN decode(repeat('00', 64), 'hex') END, decode(repeat('00', 64), 'hex'),
    decode(repeat('00', 32), 'hex'), %(now)s - a * interval '1 hour',
    %(now)s - a * interval '1 hour' + interval '1 hour',
    %(now)s - a * interval '1 hour', CASE WHEN a < %(agents)s THEN %(now)s - a * interval '1 hour' END,
    CASE WHEN a < %(agents)s THEN %(now)s END, CASE WHEN a >= %(agents)s THEN %(now)s END
  FROM seed_user u CROSS JOIN generate_series(0, %(agents)s + %(revoked)s - 1) a;
ANALYZE hub.principal, hub.org_member, hub.passkey, hub.browser_session, hub.agent
"""


def _count_in_bounded_steps(world: World, org: UUID) -> None:
    """The job's count of `org`, step by step: each a transaction of its own, each below the bound however large the
    organization."""
    steps: list[float] = []
    while True:
        with world.hub.pool.connection() as connection:
            started = time.perf_counter()
            more = access_totals.count_step(connection, org, world.hub.clock())
            steps.append(time.perf_counter() - started)
        if not more:
            break
    assert len(steps) == MEMBERS // access_totals.STEP_MEMBERS + 1
    ordered = sorted(steps)
    slowest, median = round(ordered[-1] * 1000, 1), round(ordered[len(steps) // 2] * 1000, 1)
    print("ms max/median step of orgs.access_totals", slowest, median)
    assert ordered[-1] < BOUND_SECONDS, [round(value * 1000, 1) for value in steps]


def _pages(org: str, body: dict[str, Any]) -> dict[str, str]:
    """The measured requests by name; `body` is the first page of `PAGE_MAX` members."""
    path = f"/v1/orgs/{org}/access"
    named = ",".join(row["user_id"] for row in body["members"][:: access.PAGE_MAX // CHOSEN_MAX])
    return {
        "first": f"{path}?limit={access.PAGE_MAX}",
        "next": f"{path}?limit={access.PAGE_MAX}&after={body['next_after']}",
        "members": f"{path}?members={named}",
        "members figures alone": f"{path}?members={named}&detail=false",
        "figures alone": f"{path}?detail=false&limit={access.FIGURES_MAX}",
        "next figures alone": f"{path}?detail=false&limit={access.FIGURES_MAX}&after={body['next_after']}",
    }


@pytest.mark.timing
def test_the_access_route_and_each_of_its_statements_stay_below_the_maximum(
    world: World, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub = world.hub
    draft = world.public_org()
    values = {
        "now": hub.clock(),
        "org": draft.id,
        "members": MEMBERS,
        "others": OTHERS,
        "passkeys": PASSKEYS,
        "live": LIVE,
        "ended": ENDED,
        "agents": AGENTS,
        "revoked": REVOKED,
    }
    with owner.transaction():  # the seed through the owner's own connection, outside the hub's figures
        for statement in VOLUME.split(";\n"):
            if statement.strip():
                owner.execute(statement, values)
    quiet(migrated_db, *SEEDED)
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    admin = draft.founder.browser
    path = f"/v1/orgs/{draft.id}/access?limit={access.PAGE_MAX}"
    asked = admin.get(path)  # asks the job for the totals
    assert asked.status_code == 200, asked.text
    assert (asked.json()["totals"], asked.json()["counting"]) == (None, True)
    _count_in_bounded_steps(world, UUID(draft.id))
    first = admin.get(path)
    assert first.status_code == 200, first.text
    body = first.json()
    totals = body["totals"]
    assert (totals["accounts"]["total"], body["counting"]) == (MEMBERS + 1, False)
    assert totals["access"]["passkeys"] == MEMBERS * PASSKEYS + 1
    assert totals["access"]["agents"] == MEMBERS * AGENTS
    assert totals["inactive"] == {"passkeys": MEMBERS, "agents": MEMBERS * REVOKED}
    assert len(body["members"]) == access.PAGE_MAX
    pages = _pages(draft.id, body)
    assert admin.get(pages["members figures alone"]).json()["totals"] == totals

    def call(page: str) -> float:
        before = len(timer.seen)
        response = admin.get(page)
        assert response.status_code == 200, response.text
        assert len(timer.seen) == before + 1
        return timer.seen[-1]

    for _ in range(WARM):
        for page in pages.values():
            call(page)
    gc.collect()
    measured = {name: [call(page) for _ in range(CALLS)] for name, page in pages.items()}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    statements = [item for item in figures_now.snapshot().statements if "/access" in item.owner]
    assert statements, [item.owner for item in figures_now.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    over = {
        name: [round(value * 1000, 1) for value in found if value >= BOUND_SECONDS] for name, found in measured.items()
    }
    assert not any(over.values()), over
    slow = [
        (item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements if item.largest >= BOUND_SECONDS
    ]
    assert slow == []
