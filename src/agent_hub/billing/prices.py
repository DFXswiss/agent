"""The price list: parsing, versions and the price of one booking (12-billing.md section 2, ADR-062 section 2).

A price list is configuration (a JSON document the operator adds as a new version of `hub.price_list`), never code:

- `parse(document)` checks a document and returns a `PriceList`; anything unexpected - an unknown key, a negative or
  oversized price, a currency other than USD, a missing `default` - is `PriceListInvalid` naming the place, so a typo
  never prices something at 0.
- `runtime` has one of two forms. The package form (rule E-84, ADR-1085 D11, D16) is
  `{"per_package_hour": {"M6": p}, "mac_packages": m}` (`p` keyed by the device class sold; a bare number `p` is the
  price of M6, as written before the classes): a Lima VM of class M6 costs its packages (`agent_hub.vm_size.packages`:
  its cores) times `p` per hour - a class that is not sold (M5) has no price and is never charged, its consumption is
  computed at market prices (`agent_hub.consumption`) -, and a dedicated Mac, a whole Mac mini, costs `m`
  packages per hour - its price is derived from `p`, never a second number; the optional `mac_minimum_hours` (0 when
  absent) names the hours a Mac costs at least, whose charge is derived the same way. The size form of the lists
  stored before (`{"per_hour": {<size>: price, ..., "default": price}}`) stays valid and is charged as before, by the
  size name. A list with both forms (a key of the one next to `per_hour`) or with neither is invalid.
- `in_force(connection, at)` is the version with the greatest `valid_from` at or before `at` (ties: the highest
  version), None before the first version: then nothing is charged and nothing is blocked.
- `priced(versions, ticks, now)` splits the ticks of a runtime item (`agent_hub.billing.ticks`) at every `valid_from`
  inside its interval: each part is priced by the version in force while it ran.
- `token_charge` and `runtime_charge` price one request and one tick in micro-USD, rounded, half-even, with exact
  decimals; `ticks_charge` adds the rounded amounts of several ticks up, what separate items of them cost:
  token prices are USD per million tokens (= micro-USD per token) times the factor of the DFX access kind; runtime
  prices are USD per VM hour (micro-USD = runtime_ms x hourly price / 3.6), the hourly price of a Lima VM under the
  package form being packages x `per_package_hour`.
- `customer_prices` is what an organization pays under the list, as the billing read serves it: the token prices
  times the factor of the platform access and the hourly prices without `default`; under the package form the price
  of one package hour, the packages of a Mac hour and its price instead of the hourly rows.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, cast

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import vm_size
from agent_hub.billing.ticks import Tick
from agent_hub.db.kept import Read, rows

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
"""Runtime price sizes of the size form; `mac` is the hour of a dedicated Mac (ADR-325 section 10)."""
MAC = "mac"
PACKAGE_KEYS = ("per_package_hour", "mac_packages")
"""The keys of `runtime` of the package form, both required."""
MAC_MINIMUM_HOURS = "mac_minimum_hours"
"""The optional key of the package form: the hours a dedicated Mac costs at least (0 when absent)."""
MAX_MAC_PACKAGES = 1000
"""The most package hours a list may set for one hour of a dedicated Mac (an integer bound of the format)."""
MAX_MAC_MINIMUM_HOURS = 744
"""The most hours a list may set as the minimum of a dedicated Mac: a month of 31 days (an integer bound of the
format)."""
DEFAULT = "default"
MAX_PRICE = Decimal(1000)
MAX_FACTOR = Decimal(100)
MAX_NOTE = 500
MAX_MODELS = 200
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
_TOP = frozenset({"currency", "valid_from", "tokens", "runtime", "note"})
_HOUR_MS = Decimal(3600) / Decimal(1000)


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
    """The price of one package hour (package form); None for a list of the size form."""
    mac_packages: int | None = None
    """The package hours one hour of a dedicated Mac costs (package form); None for a list of the size form."""
    mac_minimum_hours: int = 0
    """The hours a dedicated Mac costs at least (package form, `mac_minimum_hours`; 0 without a minimum)."""

    def tokens_for(self, model: str | None) -> TokenPrice:
        """The purchase prices of the model; the `default` entry for a model without its own."""
        return self.models.get(model or "", self.default_tokens)

    def hourly(self, size: str) -> Decimal:
        """The price of one VM hour of the size (size form; the `default` entry for an unknown size) or of the Mac."""
        return self.per_hour.get(size, self.per_hour[DEFAULT])


@dataclass(frozen=True)
class Held:
    """The VM a runtime booking prices: its kind (`session`, `work`, `ci`, `mac`), the size name of an item of an
    older runner (None from a runner of the packages) and its capacity (None from an older runner)."""

    vm_kind: str
    size: str | None
    cpus: int | None
    memory_mib: int | None


def held_packages(held: Held) -> int:
    """The packages of a held Lima VM (module docstring): from its capacity, else - an item of an older runner - from
    the capacity its size really had (`vm_size.HISTORY_CAPACITY`; a session VM: the device default of 4 cores; an
    unknown size: the largest, as the size form charged it the `default` entry)."""
    if held.cpus is not None:
        return vm_size.packages(
            held.cpus, vm_size.memory_mib(held.cpus) if held.memory_mib is None else held.memory_mib
        )
    if held.vm_kind == "session":
        return vm_size.DEFAULT_SESSION_CPUS
    cpus, memory, _disk = vm_size.HISTORY_CAPACITY.get(held.size or "", max(vm_size.HISTORY_CAPACITY.values()))
    return vm_size.packages(cpus, memory)


def size_of(held: Held) -> str:
    """The price key of a held VM under a list of the size form, charged as before: `session` for a session VM, `mac`
    for a dedicated Mac, else the item's size name; an item of a runner of the packages names none, so its cores choose
    the smallest old size with at least as many (`vm_size.OLD_NAMES`), the `default` entry beyond them."""
    if held.vm_kind in ("session", MAC):
        return held.vm_kind
    if held.size is not None:
        return held.size
    cpus = held.cpus or 0
    fitting = [name for name, cores in vm_size.OLD_NAMES.items() if cores >= cpus]
    return fitting[0] if fitting else DEFAULT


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
    runtime = _runtime(top.get("runtime"))
    return PriceList(
        valid_from=_valid_from(top.get("valid_from")),
        factors=factors,
        models=models,
        default_tokens=default_tokens,
        per_hour=runtime.per_hour,
        document=json.loads(json.dumps(top)),
        per_package_hour=runtime.per_package_hour,
        mac_packages=runtime.mac_packages,
        mac_minimum_hours=runtime.mac_minimum_hours,
    )


@dataclass(frozen=True)
class _Runtime:
    per_hour: dict[str, Decimal]
    per_package_hour: Decimal | None
    mac_packages: int | None
    mac_minimum_hours: int = 0


def _whole(value: object, where: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PriceListInvalid(f"{where} must be an integer from {low} to {high}")
    return value


SOLD_CLASSES = tuple(name for name, found in vm_size.CLASSES.items() if found.sold)
"""The device classes a price list prices (`per_package_hour` keyed by class, ADR-1085 D16): only those sold."""


def _package_price(value: object) -> Decimal:
    """The price of one package hour of the class sold: `per_package_hour` keyed by class (`{"M6": 0.072}`, every key a
    class sold, the class sold required), or a bare number - the price of M6 in a list written before the classes. A
    class that is not sold (M5) is never charged and has no price."""
    if not isinstance(value, dict):
        return _amount(value, "runtime.per_package_hour", MAX_PRICE)
    prices = _object(value, "runtime.per_package_hour", frozenset(SOLD_CLASSES))
    if vm_size.SOLD not in prices:
        raise PriceListInvalid(f"runtime.per_package_hour.{vm_size.SOLD} is missing")
    return _amount(prices[vm_size.SOLD], f"runtime.per_package_hour.{vm_size.SOLD}", MAX_PRICE)


def _runtime(value: object) -> _Runtime:
    """The prices of `runtime`, of exactly one of its two forms (module docstring)."""
    runtime = _object(value, "runtime", frozenset({"per_hour", *PACKAGE_KEYS, MAC_MINIMUM_HOURS}))
    package = [key for key in (*PACKAGE_KEYS, MAC_MINIMUM_HOURS) if key in runtime]
    if package and "per_hour" in runtime:
        raise PriceListInvalid("runtime has both the package form and the size form")
    if not package and "per_hour" not in runtime:
        raise PriceListInvalid("runtime has neither the package form nor the size form")
    if package:
        missing = [key for key in PACKAGE_KEYS if key not in runtime]
        if missing:
            raise PriceListInvalid(f"runtime.{missing[0]} is missing")
        found = _whole(runtime["mac_packages"], "runtime.mac_packages", 1, MAX_MAC_PACKAGES)
        minimum = _whole(runtime.get(MAC_MINIMUM_HOURS, 0), "runtime.mac_minimum_hours", 0, MAX_MAC_MINIMUM_HOURS)
        return _Runtime({}, _package_price(runtime["per_package_hour"]), found, minimum)
    hours_in = _object(runtime["per_hour"], "runtime.per_hour", frozenset((*SIZES, DEFAULT)))
    if DEFAULT not in hours_in:
        raise PriceListInvalid("runtime.per_hour.default is missing")
    per_hour = {size: _amount(price, f"runtime.per_hour.{size}", MAX_PRICE) for size, price in hours_in.items()}
    return _Runtime(per_hour, None, None)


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


def hourly_price(prices: PriceList, held: Held) -> Decimal:
    """USD per hour of the held VM (module docstring): under the package form a Lima VM at its packages and a dedicated
    Mac at `mac_packages`, times the package price; under the size form at the price of its size, as before."""
    if prices.per_package_hour is None:
        return prices.hourly(size_of(held))
    # the package form names both (`_runtime`)
    packages = cast(int, prices.mac_packages) if held.vm_kind == MAC else held_packages(held)
    return packages * prices.per_package_hour


def runtime_charge(prices: PriceList, held: Held, runtime_ms: int) -> int:
    """micro-USD of `runtime_ms` of the held VM."""
    return _micro(Decimal(runtime_ms) * hourly_price(prices, held) / _HOUR_MS)


def ticks_charge(charge: Callable[[int], int], runtimes: Iterable[int]) -> int:
    """micro-USD of several ticks: `charge` of the milliseconds of each, added up. Most ticks of an item have the same
    length, so each length is priced once."""
    return sum(charge(runtime_ms) * count for runtime_ms, count in Counter(runtimes).items())


def customer_prices(prices: PriceList) -> dict[str, Any]:
    """The prices an organization pays under the list (`price_list.customer` of `GET /v1/orgs/{org}/billing`): per
    model of the list, in the order of its document, USD per million input and output tokens times the factor of the
    platform access; per VM size except `default`, USD per hour (`hourly`). Under the package form `hourly` is empty
    and the answer names USD per package (1 core, 2 GiB RAM, 15 GiB disk) and hour (`per_package_hour`), the package
    hours one hour of a dedicated Mac costs (`mac_packages`) and that hour's price (`mac_usd_per_hour`, their product):
    the clients show the figures and compute none (rule E-58)."""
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
    found: dict[str, Any] = {"tokens": tokens, "hourly": hourly}
    if prices.per_package_hour is not None:
        mac = cast(int, prices.mac_packages)  # the package form names both (`_runtime`)
        found["per_package_hour"] = float(prices.per_package_hour)
        found["mac_packages"] = mac
        found["mac_usd_per_hour"] = float(mac * prices.per_package_hour)
    return found


def in_force_read(at: datetime) -> Read:
    """The read of `in_force`."""
    return Read(
        "SELECT version, valid_from, document FROM hub.price_list WHERE valid_from <= %s"
        " ORDER BY valid_from DESC, version DESC LIMIT 1",
        (at,),
    )


def in_force(connection: Connection, at: datetime) -> Version | None:
    """The version in force at `at` (module docstring)."""
    row = next(iter(rows(connection, in_force_read(at))), None)
    return None if row is None else _version(row)


BETWEEN = (
    "SELECT p.version, p.valid_from, p.document FROM hub.price_list p WHERE p.valid_from <= %(end)s"
    " AND p.valid_from >= COALESCE((SELECT max(q.valid_from) FROM hub.price_list q WHERE q.valid_from <= %(start)s),"
    " p.valid_from) ORDER BY p.valid_from, p.version"
)


def between_sent(connection: Connection, start: datetime, end: datetime) -> Callable[[], list[Version]]:
    """The versions in force at any time from `start` to `end`, in the order they begin (of two that begin at once the
    higher one last, which is the one in force), each document parsed once; the answer is taken by the returned call,
    for a statement that goes out in a pipeline."""
    asked = connection.execute(BETWEEN, {"start": start, "end": end})
    return lambda: [_version(row) for row in asked.fetchall()]


@dataclass(frozen=True)
class Priced:
    """The part of a runtime item with one version in force: until when it was, and the ticks that ran meanwhile."""

    end: datetime
    version: Version
    ticks: list[Tick]


def priced(versions: Sequence[Version], ticks: Sequence[Tick], now: datetime) -> list[Priced]:
    """The ticks of an item, one after the other without a gap, in parts of one version each, oldest first: a tick
    within which a version begins is split by the exact length of each part, as the market prices split it
    (`agent_hub.consumption.prices.spread`). `versions` are those of `between_sent` for a span that covers the item up
    to `now`. A part without a version in force is left out, it is free, and so is one too short for a millisecond. The
    device's clock may run ahead of the hub's: a version that begins after `now` prices nothing yet."""
    from agent_hub.consumption import prices as market  # noqa: PLC0415 - its imports lead back to this module

    end = ticks[-1].end
    begun = [version for version in versions if version.valid_from <= min(end, now)]
    known = {"runtime": [(number, version.valid_from) for number, version in enumerate(begun, 1)]}
    periods = market.in_force(known, "runtime", ticks[0].begin, end)
    return [
        Priced(until, begun[number - 1], ran)
        for (number, _begin, until), ran in zip(periods, market.spread(ticks, periods), strict=True)
        if number and ran
    ]


def priced_alone(connection: Connection, ticks: Sequence[Tick], now: datetime) -> list[Priced]:
    """`priced` for an item that reads its versions itself."""
    until = min(ticks[-1].end, now)
    return priced(between_sent(connection, min(ticks[0].begin, until), until)(), ticks, now)


def stored(connection: Connection, version: int, at: datetime) -> Version | None:
    """The version of that number if it was in force at some time up to `at`, also when another one is by now; None for
    an unknown one and alike for one that never was: it is the operator's.

    By the order of `in_force` a version is in force from its `valid_from` on, unless a higher version has the same one:
    that one replaced it before it began. A higher version with an earlier `valid_from` does not keep it from beginning,
    and one with a later `valid_from` follows it."""
    row = connection.execute(
        "SELECT p.version, p.valid_from, p.document FROM hub.price_list p WHERE p.version = %s AND p.valid_from <= %s"
        " AND NOT EXISTS (SELECT 1 FROM hub.price_list h WHERE h.valid_from = p.valid_from AND h.version > p.version)",
        (version, at),
    ).fetchone()
    return None if row is None else _version(row)


def _version(row: tuple[Any, ...]) -> Version:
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
