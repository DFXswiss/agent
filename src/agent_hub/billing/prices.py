"""The price list: parsing, versions and the price of one booking (12-billing.md section 2, ADR-062 section 2).

A price list is configuration (a JSON document the operator adds as a new version of `hub.price_list`), never code:

- `parse(document)` checks a document and returns a `PriceList`; anything unexpected - an unknown key, a negative or
  oversized price, a currency other than USD, a missing `default` - is `PriceListInvalid` naming the place, so a typo
  never prices something at 0.
- `in_force(connection, at)` is the version with the greatest `valid_from` at or before `at` (ties: the highest
  version), None before the first version: then nothing is charged and nothing is blocked.
- `token_charge` and `runtime_charge` price one booking in micro-USD, rounded once, half-even, with exact decimals:
  token prices are USD per million tokens (= micro-USD per token) times the factor of the DFX access kind; runtime
  prices are USD per VM hour (micro-USD = runtime_ms x per_hour / 3.6).
- `customer_prices` is what an organization pays under the list, as the billing read serves it: the token prices
  times the factor of the platform access and the hourly prices without `default`.
- The dedicated Mac (ADR-325, ADR-1106): `runtime` may name the package price `per_package_hour` and `mac_packages`
  (the format of ADR-1085), and `mac_minimum_hours`, the hours a Mac booking is charged at least (ADR-1106 section 4;
  never below `LICENCE_MINIMUM_HOURS`, the leasing minimum of Apple's macOS licence, section 3A(ii)). `mac_hourly` is
  `mac_packages` x `per_package_hour` when the list names both - derived, never a second number -, else the list's
  `per_hour.mac` (lists stored before); `mac_minimum_charge` is `mac_minimum_hours` (else the licence minimum) Mac
  hours.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, cast

import psycopg
from psycopg.types.json import Jsonb

Connection = psycopg.Connection[Any]
CURRENCY = "USD"
ACCESS_KINDS = ("platform", "operator")
TOKEN_FIELDS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_read": "cache_read_tokens",
    "cache_write": "cache_write_tokens",
}
SIZES = ("session", "standard", "large", "xlarge", "mac")
"""Runtime price sizes; `mac` is the hour of a dedicated Mac (ADR-325 section 10)."""
DEFAULT = "default"
MAX_PRICE = Decimal(1000)
MAX_FACTOR = Decimal(100)
MAX_NOTE = 500
MAX_MODELS = 200
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
_TOP = frozenset({"currency", "valid_from", "tokens", "runtime", "note"})
_RUNTIME = frozenset({"per_hour", "per_package_hour", "mac_packages", "mac_minimum_hours"})
_HOUR_MS = Decimal(3600) / Decimal(1000)
HOUR = 3_600_000
"""Milliseconds of one hour."""
LICENCE_MINIMUM_HOURS = 24
"""The leasing minimum of Apple's macOS licence (section 3A(ii): "each lease period must be for a minimum period of
twenty-four (24) consecutive hours"): no booking of a dedicated Mac is shorter (ADR-1106 section 1)."""
MAX_MAC_PACKAGES = 64
MAX_MINIMUM_HOURS = 10080
"""The longest minimum a list may set: the longest duration of a `mac.request` (one week)."""


class PriceListInvalid(ValueError):
    """The document is not a valid price list; the message names the place (never a secret: prices are public)."""


@dataclass(frozen=True)
class TokenPrice:
    """Purchase prices in USD per million tokens."""

    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal


@dataclass(frozen=True)
class PriceList:
    """One checked price list (module docstring)."""

    valid_from: datetime | None
    factors: Mapping[str, Decimal]
    models: Mapping[str, TokenPrice]
    default_tokens: TokenPrice
    per_hour: Mapping[str, Decimal]
    document: Mapping[str, Any]
    per_package_hour: Decimal | None = None
    mac_packages: int | None = None
    mac_minimum_hours: int | None = None

    def tokens_for(self, model: str | None) -> TokenPrice:
        """The purchase prices of the model; the `default` entry for a model without its own."""
        return self.models.get(model or "", self.default_tokens)

    def hourly(self, size: str) -> Decimal:
        """The price of one VM hour of the size; the `default` entry for an unknown size."""
        return self.per_hour.get(size, self.per_hour[DEFAULT])

    def mac_hourly(self) -> Decimal:
        """The price of one hour of a dedicated Mac (module docstring): the price of `mac_packages` packages when the
        list names the package price, else its `mac` size."""
        if self.per_package_hour is not None and self.mac_packages is not None:
            return self.per_package_hour * self.mac_packages
        return self.hourly("mac")

    def minimum_hours(self) -> int:
        """The hours a Mac booking is charged at least (module docstring)."""
        return self.mac_minimum_hours if self.mac_minimum_hours is not None else LICENCE_MINIMUM_HOURS


@dataclass(frozen=True)
class Version:
    """A stored price list version."""

    version: int
    valid_from: datetime
    prices: PriceList


def _object(value: object, where: str, allowed: frozenset[str] | None = None) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise PriceListInvalid(f"{where} must be an object")
    if allowed is not None:
        unknown = sorted(set(value) - allowed)
        if unknown:
            raise PriceListInvalid(f"{where} has the unknown key {unknown[0]}")
    return cast(Mapping[str, Any], value)


def _amount(value: object, where: str, maximum: Decimal) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise PriceListInvalid(f"{where} must be a number")
    try:
        amount = Decimal(str(value))
    except ArithmeticError:
        raise PriceListInvalid(f"{where} must be a number") from None
    if not amount.is_finite() or amount < 0 or amount > maximum:
        raise PriceListInvalid(f"{where} must be a number from 0 to {maximum}")
    return amount


def _token_price(value: object, where: str) -> TokenPrice:
    found = _object(value, where, frozenset(TOKEN_FIELDS))
    missing = [name for name in TOKEN_FIELDS if name not in found]
    if missing:
        raise PriceListInvalid(f"{where}.{missing[0]} is missing")
    return TokenPrice(**{name: _amount(found[name], f"{where}.{name}", MAX_PRICE) for name in TOKEN_FIELDS})


def _valid_from(value: object) -> datetime | None:
    if value is None:
        return None
    return parse_moment(value, "valid_from")


def parse_moment(value: object, where: str) -> datetime:
    """An ISO 8601 time with a zone (`2026-11-24T00:00:00Z`)."""
    if not isinstance(value, str) or len(value) > 40:
        raise PriceListInvalid(f"{where} must be a time with a zone")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise PriceListInvalid(f"{where} must be a time with a zone") from None
    if moment.tzinfo is None:
        raise PriceListInvalid(f"{where} must be a time with a zone")
    return moment.astimezone(UTC)


def parse(document: object) -> PriceList:
    """Check a price list document (module docstring)."""
    top = _object(document, "the price list", _TOP)
    if top.get("currency") != CURRENCY:
        raise PriceListInvalid(f"currency must be {CURRENCY}")
    note = top.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > MAX_NOTE):
        raise PriceListInvalid(f"note must be a text of at most {MAX_NOTE} characters")
    tokens = _object(top.get("tokens"), "tokens", frozenset({"factors", "models", DEFAULT}))
    factors_in = _object(tokens.get("factors"), "tokens.factors", frozenset(ACCESS_KINDS))
    factors = {}
    for kind in ACCESS_KINDS:
        if kind not in factors_in:
            raise PriceListInvalid(f"tokens.factors.{kind} is missing")
        factors[kind] = _amount(factors_in[kind], f"tokens.factors.{kind}", MAX_FACTOR)
    models_in = _object(tokens.get("models", {}), "tokens.models")
    if len(models_in) > MAX_MODELS:
        raise PriceListInvalid(f"tokens.models has more than {MAX_MODELS} models")
    models = {}
    for model, price in sorted(models_in.items()):
        if not _MODEL_RE.fullmatch(model):
            raise PriceListInvalid("tokens.models has an invalid model ID")
        models[model] = _token_price(price, f"tokens.models.{model}")
    if DEFAULT not in tokens:
        raise PriceListInvalid("tokens.default is missing")
    default_tokens = _token_price(tokens[DEFAULT], "tokens.default")
    runtime = _object(top.get("runtime"), "runtime", _RUNTIME)
    hours_in = _object(runtime.get("per_hour"), "runtime.per_hour", frozenset((*SIZES, DEFAULT)))
    if DEFAULT not in hours_in:
        raise PriceListInvalid("runtime.per_hour.default is missing")
    per_hour = {size: _amount(price, f"runtime.per_hour.{size}", MAX_PRICE) for size, price in hours_in.items()}
    package = runtime.get("per_package_hour")
    return PriceList(
        valid_from=_valid_from(top.get("valid_from")),
        factors=factors,
        models=models,
        default_tokens=default_tokens,
        per_hour=per_hour,
        document=json.loads(json.dumps(top)),
        per_package_hour=None if package is None else _amount(package, "runtime.per_package_hour", MAX_PRICE),
        mac_packages=_whole(runtime.get("mac_packages"), "runtime.mac_packages", 1, MAX_MAC_PACKAGES),
        mac_minimum_hours=_whole(
            runtime.get("mac_minimum_hours"), "runtime.mac_minimum_hours", LICENCE_MINIMUM_HOURS, MAX_MINIMUM_HOURS
        ),
    )


def _whole(value: object, where: str, lowest: int, highest: int) -> int | None:
    """An optional whole number from `lowest` to `highest` (None when absent)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not lowest <= value <= highest:
        raise PriceListInvalid(f"{where} must be a whole number from {lowest} to {highest}")
    return value


def _micro(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def token_charge(prices: PriceList, access: str, model: str | None, counts: Mapping[str, int]) -> int:
    """micro-USD of one request with DFX access `access` (`platform` or `operator`)."""
    price = prices.tokens_for(model)
    total = sum(
        (Decimal(counts.get(count, 0)) * getattr(price, name) for name, count in TOKEN_FIELDS.items()),
        Decimal(0),
    )
    return _micro(total * prices.factors[access])


def runtime_charge(prices: PriceList, size: str, runtime_ms: int) -> int:
    """micro-USD of `runtime_ms` of a VM of the size."""
    return _micro(Decimal(runtime_ms) * prices.hourly(size) / _HOUR_MS)


def mac_charge(prices: PriceList, runtime_ms: int) -> int:
    """micro-USD of `runtime_ms` of a dedicated Mac at `PriceList.mac_hourly`."""
    return _micro(Decimal(runtime_ms) * prices.mac_hourly() / _HOUR_MS)


def mac_minimum_charge(prices: PriceList) -> int:
    """micro-USD of the minimum period of a Mac booking (`PriceList.minimum_hours` Mac hours, module docstring)."""
    return mac_charge(prices, prices.minimum_hours() * HOUR)


def customer_prices(prices: PriceList) -> dict[str, list[dict[str, Any]]]:
    """The prices an organization pays under the list (`price_list.customer` of `GET /v1/orgs/{org}/billing`): per
    model of the list, in the order of its document, USD per million input and output tokens times the factor of the
    platform access; per VM size except `default`, USD per hour."""
    factor = prices.factors["platform"]
    tokens = [
        {
            "model": model,
            "input_usd_per_million": float(prices.models[model].input * factor),
            "output_usd_per_million": float(prices.models[model].output * factor),
        }
        for model in prices.document["tokens"].get("models", {})
    ]
    hourly = [
        {"size": size, "usd_per_hour": float(price)} for size, price in prices.per_hour.items() if size != DEFAULT
    ]
    return {"tokens": tokens, "hourly": hourly}


def in_force(connection: Connection, at: datetime) -> Version | None:
    """The version in force at `at` (module docstring)."""
    row = connection.execute(
        "SELECT version, valid_from, document FROM hub.price_list WHERE valid_from <= %s"
        " ORDER BY valid_from DESC, version DESC LIMIT 1",
        (at,),
    ).fetchone()
    if row is None:
        return None
    return Version(version=int(row[0]), valid_from=row[1], prices=parse(row[2]))


def add(connection: Connection, prices: PriceList, valid_from: datetime, now: datetime) -> int:
    """Store the price list as the next version valid from `valid_from` (not before `now`); its version number."""
    if valid_from < now:
        raise PriceListInvalid("valid_from must not lie in the past")
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('hub.price_list'))")
    row = cast(tuple[int], connection.execute("SELECT COALESCE(max(version), 0) + 1 FROM hub.price_list").fetchone())
    version = int(row[0])
    connection.execute(
        "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (%s, %s, %s, %s)",
        (version, valid_from, Jsonb(dict(prices.document)), now),
    )
    return version
