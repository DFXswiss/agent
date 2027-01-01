"""Test support of the billing suites (U-HUB-billing).

`Bill` wraps the usage helper (`tests/platform/hub/usage/support.py`: the outbox scene with the org devices `device`
and `other_device` assigned to `wg`, sessions, usage pushes). `platform(device)` turns a scene device into a platform
device (DFX hardware) the way the hub stores one (`kind = platform`, no owning org). `price_list` is a valid document;
`dfx_price_list` adds every other model the test catalog offers through DFX access at the catalog's price, as
`agent-hub billing price-list add` requires (`missing_models`); `add_prices` stores a document as a version.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.billing import jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.outbox import process
from agent_hub.outbox.bodies import RawItem
from tests.platform.hub.conftest import TEST_MODEL_CATALOG
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import item, usage_body
from tests.platform.hub.usage.support import Meter

PRICES: Json = {
    "currency": "USD",
    "valid_from": "2026-11-21T00:00:00Z",
    "tokens": {
        "factors": {"platform": 1.06, "operator": 1},
        "models": {
            "deepseek/deepseek-v4.1-flash-1017": {"input": 0.3, "output": 1.2, "cache_read": 0.006, "cache_write": 0.3},
            "deepseek/deepseek-v4-pro": {"input": 1.32, "output": 3.96, "cache_read": 0.044, "cache_write": 1.32},
            "claude-opus-5-5": {"input": 4, "output": 20, "cache_read": 0.2, "cache_write": 5},
            "claude-sonnet-5-5": {"input": 2, "output": 10, "cache_read": 0.1, "cache_write": 2.5},
            "claude-haiku-5-5": {"input": 0.1, "output": 0.5, "cache_read": 0.01, "cache_write": 0.125},
            "claude-fable-5-2": {"input": 8, "output": 40, "cache_read": 0.2, "cache_write": 10},
        },
        "default": {"input": 8, "output": 40, "cache_read": 0.2, "cache_write": 10},
    },
    "runtime": {"per_hour": {"session": 0.36, "standard": 0.36, "large": 0.72, "xlarge": 1.44, "default": 1.44}},
    "note": "test",
}
FLASH = "deepseek/deepseek-v4.1-flash-1017"


def price_list(**changes: Any) -> Json:
    document = copy.deepcopy(PRICES)
    document.update(changes)
    return document


def package_list(**changes: Any) -> Json:
    """`price_list` of the package form (VM packages, 12-billing.md section 2): 0.072 USD per package hour, a
    dedicated Mac 12 packages per hour."""
    return price_list(runtime={"per_package_hour": 0.072, "mac_packages": 12}, **changes)


def _catalog_prices() -> dict[str, Json]:
    """The catalog price of every model the test catalog offers through DFX access (`platform` and `subscription`, the
    access kinds `missing_models` reads)."""
    catalog = json.loads(TEST_MODEL_CATALOG.read_text(encoding="utf-8"))
    offered = [model for kind in ("platform", "subscription") for model in catalog["access"][kind]["allowed"]]
    return {model: dict(catalog["models"][model]["price_per_mtok"]) for model in offered}


def dfx_price_list(**changes: Any) -> Json:
    """`price_list` that names, after its own models, every other model of the catalog's DFX access at the catalog's
    price: the list `agent-hub billing price-list add` takes (`missing_models`)."""
    document = price_list(**changes)
    models = document["tokens"]["models"]
    document["tokens"]["models"] = {
        **models,
        **{key: value for key, value in _catalog_prices().items() if key not in models},
    }
    return document


Measured = Sequence[tuple[int, int]]
"""The ticks of a runner's meter, one after the other: `(length, share)` in milliseconds."""


def combined(seq: int, session: str, begin: datetime, measured: Measured, **fields: Any) -> Json:
    """The `runtime` item of the ticks `measured` from `begin` on, as the runner combines them (one tick: without
    `ticks`): a session VM of one core unless `fields` say otherwise."""
    body: Json = {
        "session_id": session,
        "vm_id": "vm-0000abcd",
        "vm_kind": "session",
        "cpus": 1,
        "memory_mib": 2048,
        "disk_gib": 15,
        "from": format_time(begin),
        "to": format_time(begin + timedelta(milliseconds=sum(length for length, _share in measured))),
        "runtime_ms": sum(share for _length, share in measured),
    }
    if len(measured) > 1:
        body["ticks"] = [list(tick) for tick in measured]
    return item(seq, "runtime", {**body, **fields})


def one_by_one(seq: int, session: str, begin: datetime, measured: Measured, **fields: Any) -> list[Json]:
    """The ticks `measured` as an item each, as a runner sent them before it combined them."""
    found = []
    for number, tick in enumerate(measured):
        found.append(combined(seq + number, session, begin, [tick], **fields))
        begin += timedelta(milliseconds=tick[0])
    return found


BOOKED = {
    "charges": "SELECT session_id::text, price_version, quantity ? 'mac_request' OR quantity ? 'minimum',"
    " sum(amount_micro_usd)::bigint, sum((quantity->>'runtime_ms')::bigint)::bigint FROM hub.charge"
    " WHERE kind = 'runtime' GROUP BY 1, 2, 3 ORDER BY 1, 2, 3",
    "pending": "SELECT org_id::text, sum(amount_micro_usd)::bigint FROM hub.charge_pending GROUP BY 1 ORDER BY 1",
    "daily": "SELECT t::text FROM hub.charge_daily t ORDER BY 1",
    "person": "SELECT t::text FROM hub.charge_person_daily t ORDER BY 1",
    "reserved": "SELECT t::text FROM hub.reservation_counter t ORDER BY 1",
    "hours": "SELECT t::text FROM hub.cost_hour t ORDER BY 1",
}
"""What `runtime` items leave, however they are divided: the charges per session, price list version and minimum, their
sums and the reserved capacity."""


class Bill:
    """Prices, credit and charges of the scene (module docstring)."""

    def __init__(self, meter: Meter) -> None:
        self.meter = meter

    @property
    def org(self) -> str:
        return str(self.meter.desk.org)

    @property
    def hub(self) -> Any:
        return self.meter.hub

    @property
    def scene(self) -> Any:
        return self.meter.scene

    @property
    def device(self) -> Actor:
        return self.meter.outbox.device

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.meter.rows(query, *params)

    def execute(self, query: str, *params: object) -> None:
        self.meter.execute(query, *params)

    def platform(self, device: Actor | None = None) -> Actor:
        found = device or self.device
        self.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", found.id)
        return found

    def add_prices(self, document: Json | None = None, valid_from: datetime | None = None, version: int = 1) -> None:
        body = document or price_list()
        start = valid_from or datetime.fromisoformat(body["valid_from"])
        self.execute(
            "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (%s, %s, %s, %s)",
            version,
            start,
            Jsonb(body),
            self.hub.clock(),
        )

    def set_rate(self, day: str, chf_per_usd_e8: int, n: int | None = None, reason: str | None = None) -> None:
        """A USD/CHF rate row as `agent-hub billing fx set` writes it (without its audit row)."""
        number = n if n is not None else len(self.rows("SELECT n FROM hub.fx_rate")) + 1
        self.execute(
            "INSERT INTO hub.fx_rate (n, day, chf_per_usd_e8, source, set_at, actor, reason)"
            " VALUES (%s, %s, %s, 'BAZG', %s, 'operator', %s)",
            number,
            day,
            chf_per_usd_e8,
            self.hub.clock(),
            reason,
        )

    def settle(self) -> list[str]:
        return jobs.settle_pass(self.hub)

    def account(self, org: str | None = None) -> tuple[int, int] | None:
        found = self.rows(
            "SELECT balance_micro_usd, booked_micro_usd FROM hub.credit_account WHERE org_id = %s", org or self.org
        )
        return None if not found else (int(found[0][0]), int(found[0][1]))

    def entries(self, org: str | None = None) -> list[tuple[Any, ...]]:
        return self.rows(
            "SELECT kind, amount_micro_usd, balance_micro_usd, reason, actor FROM hub.credit_entry WHERE org_id = %s"
            " ORDER BY n",
            org or self.org,
        )

    def charges(self) -> list[tuple[Any, ...]]:
        return self.rows(
            "SELECT kind, amount_micro_usd, price_version, quantity FROM hub.charge ORDER BY at, origin_seq"
        )

    def pending(self) -> int:
        return int(self.rows("SELECT COALESCE(sum(amount_micro_usd), 0) FROM hub.charge_pending")[0][0])

    def booked(self, items: Sequence[Json]) -> dict[str, list[tuple[Any, ...]]]:
        """What the hub has stored (`BOOKED`) after a push of the device with `items`, which must all be taken; the
        push is rolled back."""
        raw = [RawItem.model_validate(found) for found in items]
        config = self.hub.config
        with self.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
            done: process.Outcome | None = None
            while done is None or done.following is not None:
                part = process.process(
                    connection,
                    UUID(self.device.id),
                    raw,
                    now=self.hub.clock(),
                    root_key=config.platform_root_key,
                    before=done,
                )
                assert {result.status for result in part.results} == {"ok"}, part.results
                done = part
            return {name: connection.execute(query).fetchall() for name, query in BOOKED.items()}

    def usage(
        self, session: str, *, device: Actor | None = None, tokens: Mapping[str, int] | None = None, **fields: Any
    ) -> tuple[str, str | None]:
        body = usage_body(session, **dict(tokens or {}))
        body.update(fields)
        return self.meter.status("usage", body, device)

    def runtime(
        self,
        session: str,
        ms: int = 30_000,
        *,
        device: Actor | None = None,
        valid: bool = True,
        extra: Mapping[str, Any] | None = None,
        **fields: Any,
    ) -> tuple[str, str | None]:
        end = self.hub.clock()
        body: Json = {
            "session_id": session,
            "vm_id": "vm-0000abcd",
            "vm_kind": "session",
            "size": "session",
            "from": format_time(end - timedelta(milliseconds=ms)),
            "to": format_time(end),
            "runtime_ms": ms,
        }
        body.update(fields)
        body.update(extra or {})
        if body["size"] is None:
            del body["size"]  # an item of a runner of the VM packages names no size
        if not valid:
            response = self.meter.push("runtime", body, device, extensions={"contract": False})
            assert response.status_code == 200, response.text
            result = response.json()["results"][0]
            return result["status"], result.get("error")
        return self.meter.status("runtime", body, device)
