"""Test support of the AI value overview (U-HUB-costs-value, ADR-1164).

`Value` wraps the cost monitoring scene (`tests/platform/hub/costs/support.py`): token rows of `hub.cost_hour` written
directly at chosen hours (the recording itself is ADR-1010's and tested there), subscription records with their use
mirror and served tokens, the settings tables, and the three routes, whose answers the test client checks against
their contracts.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any
from uuid import UUID

import httpx

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.subaddress import SEALED_BYTES
from agent_hub.subscriptions import addresses
from tests.platform.hub.costs.support import Costs
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.subscriptions import outcome_support

MONTH_US = 30 * 86_400 * 1_000_000


def even(numerator: int | Decimal, denominator: int) -> int:
    """`numerator / denominator` rounded half-even (the test's own rounding, for the expected figures)."""
    return int((Decimal(numerator) / Decimal(denominator)).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def month_cost(price: int, active: timedelta) -> int:
    """The cost of one subscription at `price` per month for `active`."""
    return even(price * (active // timedelta(microseconds=1)), MONTH_US)


class Value:
    """The scene of an AI value test (module docstring)."""

    def __init__(self, costs: Costs) -> None:
        self.costs = costs

    @property
    def scene(self) -> Any:
        return self.costs.scene

    @property
    def org(self) -> str:
        return self.costs.org

    def hour(self) -> datetime:
        """The start of the hub clock's hour."""
        return self.costs.now().replace(minute=0, second=0, microsecond=0)

    def tokens(
        self, session: str, hour: datetime, quantity: int, value: int, model: str = "", *, spread: bool = False
    ) -> None:
        """A token row of `hub.cost_hour` of the session for `hour`."""
        self.costs.execute(
            "INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, model_id, price_id, quantity,"
            " value_micro_usd, spread) SELECT %s, s.id, s.task_id, s.org_id, s.wg_id, 'tokens', %s, 0, %s, %s, %s"
            " FROM hub.session s WHERE s.id = %s",
            hour,
            model,
            quantity,
            value,
            spread,
            session,
        )

    def subscription(
        self, created: datetime, owner: Actor | None = None, kind: str = "claude_subscription", *, measured: bool = True
    ) -> str:
        """A record of `owner` (default `writer`) without a use, created at `created`, with an outcome of its
        measurement unless `measured` is off (ADR-1892 section 6d)."""
        record = new_id()
        self.costs.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, false)",
            record,
            (owner or self.scene.writer).id,
            kind,
            secrets.token_bytes(32),
            secrets.token_bytes(64),
            created,
            created,
        )
        if measured:
            outcome_support.measured(self.costs.execute, record)
        return record

    def address(self, record: str) -> str:
        """A sealed address of the record for the organization, as long as each one is (random: the hub opens none)."""
        sealed = b64u_encode(secrets.token_bytes(SEALED_BYTES))
        self.costs.execute(
            "INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at,"
            " record_version) VALUES (%s, %s, 1, %s, 'written', %s, %s, 1)",
            record,
            self.org,
            sealed,
            self.scene.admin.id,
            self.costs.now(),
        )
        return sealed

    def hidden(self, record: str) -> None:
        """The record's address in every organization ended."""
        with self.costs.hub.pool.connection() as connection, connection.transaction():
            addresses.clear(connection, UUID(record), self.costs.now())

    def use(self, record: str, *orgs: str, pool: bool = False) -> None:
        """The record's use mirror names `orgs` (and the operator's pool with `pool`)."""
        self.costs.execute(
            "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
            " SELECT id, owner_id, %s, %s::jsonb, updated_at FROM hub.credential WHERE id = %s",
            pool,
            json.dumps(list(orgs)),
            record,
        )

    def own(self, record: str) -> None:
        """The record serves its owner's own sessions."""
        self.costs.execute(
            "INSERT INTO hub.subscription_own_use (credential_id, owner_id, kind, since)"
            " SELECT id, owner_id, kind, created_at FROM hub.credential WHERE id = %s",
            record,
        )

    def stored(self, actor: Actor | None = None, /, *, contract: bool = True) -> httpx.Response:
        """`GET /v1/orgs/{org}/costs/value/settings`."""
        found: httpx.Response = (actor or self.scene.admin).browser.get(
            f"/v1/orgs/{self.org}/costs/value/settings", extensions={} if contract else {"contract": False}
        )
        return found

    def served(self, record: str, session: str, slot: datetime, org: str | None = None) -> None:
        """The record served the session at `slot` (for `org`, default the scene's)."""
        self.costs.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
            " SELECT id, owner_id, owner_id, %s, %s, %s, 1, 10, 0, 0, 0 FROM hub.credential WHERE id = %s",
            org or self.org,
            session,
            slot,
            record,
        )

    def price(self, tier: str, price: int | None, valid_from: datetime) -> None:
        """A price row written directly (the route writes at the hub's clock only)."""
        self.costs.execute(
            "INSERT INTO hub.subscription_tier_price (org_id, tier, valid_from, monthly_price_micro_usd, set_by)"
            " VALUES (%s, %s, %s, %s, %s)",
            self.org,
            tier,
            valid_from,
            price,
            self.scene.admin.id,
        )

    def assign(self, record: str, tier: str | None, at: datetime) -> None:
        """An assignment row written directly."""
        self.costs.execute(
            "INSERT INTO hub.subscription_tier_assignment (org_id, credential_id, set_at, tier, set_by)"
            " VALUES (%s, %s, %s, %s, %s)",
            self.org,
            record,
            at,
            tier,
            self.scene.admin.id,
        )

    def record(
        self,
        kind: str,
        created: datetime,
        owner: Actor | None = None,
        *,
        primary: bool = True,
        measured: bool = True,
    ) -> str:
        """A subscription record of `kind`, created at `created`, in a form both kinds have: one of the organization
        (counted by the ownership), or one that serves the own sessions of `owner` (counted while it served), without
        `primary` one that serves none of them (counted by its use); with an outcome of its measurement unless
        `measured` is off, as `subscription`."""
        record = new_id()
        self.costs.execute(
            "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig,"
            " updated_at, created_at, is_primary) VALUES (%s, %s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
            record,
            self.org if owner is None else owner.id,
            "org" if owner is None else "user",
            kind,
            secrets.token_bytes(32),
            secrets.token_bytes(64),
            created,
            created,
            owner is not None and primary,
        )
        if measured:
            outcome_support.measured(self.costs.execute, record)
        return record

    # --- the routes ---

    def get(
        self, actor: Actor | None = None, /, *, contract: bool = True, params: Mapping[str, str] | None = None
    ) -> httpx.Response:
        found: httpx.Response = (actor or self.scene.admin).browser.get(
            f"/v1/orgs/{self.org}/costs/value",
            params=dict(params or {}),
            extensions={} if contract else {"contract": False},
        )
        return found

    def read(self, actor: Actor | None = None, /, **params: str) -> dict[str, Any]:
        response = self.get(actor, params=params)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def put(self, body: Any, actor: Actor | None = None, /, *, contract: bool = True) -> httpx.Response:
        found: httpx.Response = (actor or self.scene.admin).browser.put(
            f"/v1/orgs/{self.org}/costs/value/settings",
            json=body,
            extensions={} if contract else {"contract": False},
        )
        return found

    def settings(self, body: Any) -> dict[str, Any]:
        response = self.put(body)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def recorded_since(self) -> datetime | None:
        found = self.costs.rows("SELECT applied_at FROM hub.schema_version WHERE version = 20261212093011")
        return None if not found else found[0][0]
