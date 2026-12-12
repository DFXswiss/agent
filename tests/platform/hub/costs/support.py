"""Test support of the cost monitoring suites (U-HUB-costs, ADR-1010).

`Costs` wraps the billing scene (`tests/platform/hub/billing/support.py`): tasks and sessions of the scene's org,
their `usage` and `runtime` items through the real outbox, market prices, the authors and agents the responsible
person is computed from, and the two routes (`GET /v1/orgs/{org}/costs`, `GET /v1/orgs/{org}/costs/people/{user}`),
whose answers the test client checks against their contracts.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx

from agent_hub.consumption import prices, read
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.orgs.support import Actor, new_id

OPUS, SONNET = "claude-opus-5-5", "claude-sonnet-5-5"
SOURCE = {
    "provider": "Example Cloud",
    "product": "General-purpose VM, on-demand",
    "region": "Test region",
    "url": "https://cloud.example/pricing",
}


class Costs:
    """The scene of a cost monitoring test (module docstring)."""

    def __init__(self, bill: Bill) -> None:
        self.bill = bill

    @property
    def hub(self) -> Any:
        return self.bill.hub

    @property
    def scene(self) -> Any:
        return self.bill.scene

    @property
    def org(self) -> str:
        return self.bill.org

    def now(self) -> datetime:
        return self.hub.clock()  # type: ignore[no-any-return]

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.bill.rows(query, *params)

    def execute(self, query: str, *params: object) -> None:
        self.bill.execute(query, *params)

    # --- the scene ---

    def price(self, resource: str, usd: str, valid_from: datetime) -> int:
        """A market price from `valid_from` on (written as the operator would at that time)."""
        entry = prices.checked(resource, usd, SOURCE, "2026-11-20", valid_from)
        with self.hub.pool.connection() as connection, connection.transaction():
            return prices.add(connection, entry, valid_from)

    def session(self, task: str | None = None, *, model: str | None = None) -> tuple[str, str]:
        """A `working` session of a new task of `writer` (or of `task`) on the scene's device, with `model`."""
        if task is None:
            found_task, session = self.bill.meter.session("platform")
        else:
            found_task, session = task, new_id()
            self.execute(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at,"
                " model_access) SELECT %s, t.id, t.org_id, t.wg_id, t.owner_id, %s, 0, 'working', %s, 'platform'"
                " FROM hub.task t WHERE t.id = %s",
                session,
                self.scene.device.id,
                self.now(),
                task,
            )
            self.scene.sessions[session] = (task, self.scene.wg)
        self.execute("UPDATE hub.session SET model_id = %s WHERE id = %s", model, session)
        return found_task, session

    def usage(self, session: str, model: str | None = None, /, **delta: int) -> None:
        """A `usage` item of the session through the outbox (the item's `model` when given)."""
        fields: dict[str, Any] = {} if model is None else {"model": model}
        assert self.bill.usage(session, tokens=delta, **fields) == ("ok", None)

    def runtime(self, session: str, start: datetime, end: datetime, ms: int | None = None, **fields: Any) -> None:
        """A `runtime` item of the session for `[start, end)` (its share `ms`, default the whole interval)."""
        whole = int((end - start) / timedelta(milliseconds=1))
        extra = {"from": format_time(start), "to": format_time(end)}
        assert self.bill.runtime(session, whole, runtime_ms=ms or whole, extra=extra, **fields) == ("ok", None)

    def meta(self, task: str, author: str, kind: str = "user", scope: str | None = None) -> None:
        """A `task.meta` of the task by `author` (`author_kind` `kind`), the newest of the task's workgroup (or of the
        workgroup `scope`)."""
        wg = scope or self.rows("SELECT wg_id::text FROM hub.task WHERE id = %s", task)[0][0]
        seq = int(self.rows("SELECT coalesce(max(scope_seq), 0) + 1 FROM hub.event WHERE scope_id = %s", wg)[0][0])
        self.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind,"
            " kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at) VALUES (%s, %s, %s, 'wg', %s, %s,"
            " %s, %s, %s, 'task.meta', '', 1, %s, 0, '{}', '\\x00'::bytea, %s, 1, %s)",
            wg,
            seq,
            new_id(),
            self.org,
            wg,
            task,
            author,
            kind,
            self.now(),
            bytes(64),
            self.now(),
        )

    def agent(self, user: str) -> str:
        """An active agent account of `user`."""
        created, now = new_id(), self.now()
        self.execute(
            "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at,"
            " expires_at, confirmed_at, claimed_at) VALUES (%s, %s, %s, %s, 'active', %s, %s, %s, %s, %s, %s, %s)",
            created,
            user,
            secrets.token_bytes(32),
            secrets.token_bytes(32),
            secrets.token_bytes(140),
            secrets.token_bytes(80),
            secrets.token_bytes(32),
            now - timedelta(seconds=1),
            now + timedelta(minutes=10),
            now,
            now,
        )
        return created

    def captured(self, task: str, asking: str) -> None:
        """Marks the task as captured by a `person.request` of the session `asking`."""
        operation = new_id()
        self.execute(
            "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
            " created_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'person.request', 'succeeded',"
            " %s FROM hub.session WHERE id = %s",
            operation,
            self.now(),
            asking,
        )
        self.execute("UPDATE hub.task SET request_operation_id = %s WHERE id = %s", operation, task)

    def charge(self, session: str, amount: int) -> None:
        """A runtime charge of the session's task (booked now, one millisecond ago)."""
        seq = int(self.rows("SELECT coalesce(max(origin_seq), 0) + 1000 FROM hub.charge")[0][0])
        self.execute(
            "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, kind, at,"
            " amount_micro_usd, price_version, quantity) SELECT %s, org_id, wg_id, task_id, id, %s, %s, 'runtime', %s,"
            " %s, 1, %s FROM hub.session WHERE id = %s",
            new_id(),
            self.scene.device.id,
            seq,
            self.now() - timedelta(milliseconds=1),
            amount,
            json.dumps({"runtime_ms": 1000}),
            session,
        )

    def charge_tokens(
        self, session: str, amount: int, model: str | None = None, *, at: datetime | None = None, version: int = 1
    ) -> None:
        """A token charge of the session's task for `model` on the price list `version`, booked at `at` (default: one
        millisecond ago)."""
        quantity: dict[str, Any] = {"input_tokens": 1}
        if model is not None:
            quantity["model"] = model
        seq = int(self.rows("SELECT coalesce(max(origin_seq), 0) + 1000 FROM hub.charge")[0][0])
        self.execute(
            "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, kind, at,"
            " amount_micro_usd, price_version, quantity) SELECT %s, org_id, wg_id, task_id, id, %s, %s, 'tokens', %s,"
            " %s, %s, %s FROM hub.session WHERE id = %s",
            new_id(),
            self.scene.device.id,
            seq,
            at or self.now() - timedelta(milliseconds=1),
            amount,
            version,
            json.dumps(quantity),
            session,
        )

    def charge_without_task(
        self, amount: int, tokens: int, model: str | None = None, at: datetime | None = None
    ) -> None:
        """A token charge of the org without a task (a per-device key's share no session reported), booked at `at`
        (default: now)."""
        quantity: dict[str, Any] = {"input_tokens": tokens}
        if model is not None:
            quantity["model"] = model
        seq = int(self.rows("SELECT coalesce(max(origin_seq), 0) + 1000 FROM hub.charge")[0][0])
        self.execute(
            "INSERT INTO hub.charge (id, org_id, device_id, origin_seq, kind, at, amount_micro_usd, price_version,"
            " quantity) VALUES (%s, %s, %s, %s, 'tokens', %s, %s, 1, %s)",
            new_id(),
            self.org,
            self.scene.device.id,
            seq,
            at or self.now(),
            amount,
            json.dumps(quantity),
        )

    # --- the reads ---

    def get(
        self, actor: Actor | None = None, /, *, contract: bool = True, params: Mapping[str, str] | None = None
    ) -> httpx.Response:
        found: httpx.Response = (actor or self.scene.admin).browser.get(
            f"/v1/orgs/{self.org}/costs", params=dict(params or {}), extensions={} if contract else {"contract": False}
        )
        return found

    def get_person(
        self,
        user: str,
        actor: Actor | None = None,
        /,
        *,
        contract: bool = True,
        params: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        found: httpx.Response = (actor or self.scene.admin).browser.get(
            f"/v1/orgs/{self.org}/costs/people/{user}",
            params=dict(params or {}),
            extensions={} if contract else {"contract": False},
        )
        return found

    def overview(self, actor: Actor | None = None, /, **params: str) -> dict[str, Any]:
        response = self.get(actor, params=params)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def person(self, user: str, actor: Actor | None = None, /, **params: str) -> dict[str, Any]:
        response = self.get_person(user, actor, params=params)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def consumption(self, task: str) -> dict[str, Any]:
        """The task's own figures (ADR-477), the comparison of the sums."""
        with self.hub.pool.connection() as connection:
            return read.task_consumption(connection, UUID(task), self.now())

    def cost_rows(self, session: str | None = None) -> list[tuple[Any, ...]]:
        """`(hour, source, model_id, price_id, quantity, value_micro_usd, spread)` of `hub.cost_hour`, sorted."""
        where, params = ("WHERE session_id = %s", (session,)) if session is not None else ("", ())
        return self.rows(
            "SELECT hour, source, model_id, price_id, quantity, value_micro_usd, spread FROM hub.cost_hour"
            f" {where} ORDER BY hour, source, model_id, price_id, spread",
            *params,
        )
