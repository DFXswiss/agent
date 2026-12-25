"""The plans of the statements of a push that read or write `hub.event`, at several seeded sizes and for production's
number of rows (`measure_outbox_push.py`; what they prove and what not: `docs/platform/measurements/outbox-push.md`).

- **Seeded**: while a push runs, each such statement is first run under `EXPLAIN (ANALYZE, BUFFERS)` with its own
  parameters on the push's own connection and in its transaction, and undone (a savepoint), then run as always. These
  pushes are not measured.
- **Full size, an approximation**: the same statement under `EXPLAIN` with the table's statistics raised to
  production's number of rows, in a transaction that is rolled back (`scaled`). PostgreSQL takes the pages of the table
  and the height of its indexes from the files, never from the catalog, so these two stay those of the seeded size.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest

from agent_hub.http import timing

EVENT = re.compile(r"\bhub\.event\b(?!_)")
_PLACE = re.compile(r"%%|%[sbt]|%\((\w+)\)[sbt]")
INDEXES = (
    "SELECT c.relname, c.relpages, (bt_metap('hub.' || quote_ident(c.relname))).level + 1 FROM pg_index i"
    " JOIN pg_class c ON c.oid = i.indexrelid WHERE i.indrelid = 'hub.event'::regclass ORDER BY 1"
)


@dataclass
class Ran:
    """One statement of a push on `hub.event`: its text and parameters and its plan when the push ran it."""

    text: str
    params: Any
    plan: dict[str, Any]


@dataclass
class Seen:
    """What one statement showed at one size: the plans it had, and the largest figures of its executions."""

    plans: set[str] = field(default_factory=set)
    cost: float = 0.0
    buffers: int = 0
    read: int = 0
    ms: float = 0.0


def nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from nodes(child)


def shape(plan: dict[str, Any]) -> str:
    """The plan without its figures: every node with its index or table, in order."""
    return " > ".join(
        " ".join(str(node[key]) for key in ("Node Type", "Index Name", "Relation Name") if key in node)
        for node in nodes(plan)
    )


def _plan(cursor: psycopg.Cursor[Any], options: str, text: str, params: Any) -> dict[str, Any]:
    [(answer,)] = cursor.execute(f"EXPLAIN ({options}, FORMAT JSON) {text}", params).fetchall()
    return dict(answer[0])


@contextmanager
def recorded(route: str) -> Iterator[list[Ran]]:
    """Every statement on `hub.event` the pushes run meanwhile, each with its plan as run (module docstring)."""
    found: list[Ran] = []
    execute: Callable[..., Any] = timing.TimedCursor.execute

    def explained(self: Any, query: Any, params: Any = None, **options: Any) -> Any:
        owner = timing.CURRENT.get()
        text = timing.query_text(query)
        if owner is not None and owner.route == route and EVENT.search(text):
            connection = self.connection
            with connection.transaction(force_rollback=True):
                found.append(Ran(text, params, _plan(psycopg.Cursor(connection), "ANALYZE, BUFFERS", text, params)))
        return execute(self, query, params, **options)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(timing.TimedCursor, "execute", explained)
        yield found


@contextmanager
def scaled(admin: psycopg.Connection[Any], rows: int) -> Iterator[float]:
    """The statistics of `hub.event` raised to `rows`, visible to this transaction alone and rolled back: the rows of
    the table and its indexes, and the distinct sessions, which are seeded in proportion to the events. The distinct
    values of `id` are a share and grow by themselves; every task has events already at the seeded sizes, so their
    number stays, and so does the share of the largest scope, which is seeded as production has it."""
    with admin.transaction(force_rollback=True):
        [(now,)] = admin.execute("SELECT reltuples FROM pg_class WHERE oid = 'hub.event'::regclass").fetchall()
        factor = rows / now
        admin.execute(
            "UPDATE pg_class SET reltuples = reltuples * %s WHERE oid = 'hub.event'::regclass"
            " OR oid IN (SELECT indexrelid FROM pg_index WHERE indrelid = 'hub.event'::regclass)",
            (factor,),
        )
        admin.execute(
            "UPDATE pg_statistic s SET stadistinct = stadistinct * %s FROM pg_attribute a WHERE a.attrelid = s.starelid"
            " AND a.attnum = s.staattnum AND s.starelid = 'hub.event'::regclass"
            " AND a.attname = 'session_id' AND s.stadistinct > 0",
            (factor,),
        )
        yield factor


def estimated(admin: psycopg.Connection[Any], ran: Ran) -> dict[str, Any]:
    """The plan with the statement's own parameters; nothing is run."""
    return _plan(psycopg.Cursor(admin), "COSTS", ran.text, ran.params)


def generic(admin: psycopg.Connection[Any], ran: Ran) -> dict[str, Any] | None:
    """The plan without parameter values, which PostgreSQL may use for a statement the hub has prepared; None when the
    types of the parameters cannot be told from the text alone."""
    names: list[str] = []

    def place(match: re.Match[str]) -> str:
        if match[0] == "%%":
            return "%"
        if match[1] is None:
            names.append("")
            return f"${len(names)}"
        if match[1] not in names:
            names.append(match[1])
        return f"${names.index(match[1]) + 1}"

    try:
        with admin.transaction():
            return _plan(psycopg.Cursor(admin), "GENERIC_PLAN", _PLACE.sub(place, ran.text), None)
    except psycopg.Error:
        return None


def without_indexes(admin: psycopg.Connection[Any], ran: Ran) -> float:
    """The cost of the cheapest plan that uses no index: how far the chosen one is from being given up."""
    with admin.transaction(force_rollback=True):
        for name in ("indexscan", "indexonlyscan", "bitmapscan"):
            admin.execute(f"SET LOCAL enable_{name} = off")
        return float(estimated(admin, ran)["Plan"]["Total Cost"])


def gathered(ran: list[Ran]) -> dict[str, Seen]:
    """The statements of the pushes of one size by their text."""
    found: dict[str, Seen] = {}
    for each in ran:
        seen, plan = found.setdefault(each.text, Seen()), each.plan["Plan"]
        seen.plans.add(shape(plan))
        seen.cost = max(seen.cost, plan["Total Cost"])
        # the largest node: a parent holds the pages of its children, but not those of an insert inside a WITH
        seen.buffers = max(seen.buffers, *(n["Shared Hit Blocks"] + n["Shared Read Blocks"] for n in nodes(plan)))
        seen.read = max(seen.read, *(n["Shared Read Blocks"] for n in nodes(plan)))
        seen.ms = max(seen.ms, each.plan["Execution Time"])
    return found


def heights(admin: psycopg.Connection[Any]) -> str:
    """The pages and levels of the indexes of `hub.event`, as they are on the disk."""
    admin.execute("CREATE EXTENSION IF NOT EXISTS pageinspect")
    return ", ".join(f"{name[6:]} {pages}/{levels}" for name, pages, levels in admin.execute(INDEXES).fetchall())


class Names:
    """A letter for every different plan of one statement, in the order they are met."""

    def __init__(self) -> None:
        self.known: dict[str, str] = {}

    def of(self, shapes: set[str]) -> str:
        return "+".join(self.known.setdefault(each, chr(ord("A") + len(self.known))) for each in sorted(shapes))


def compared(admin: psycopg.Connection[Any], sizes: list[tuple[int, list[Ran]]], rows: int) -> list[str]:
    """Both plans of every statement side by side: as run at each seeded size, and at `rows` (`scaled`), with and
    without parameter values, each with the letter of its plan; then whether the largest seeded size and the full one
    have the same plan. Of a statement a push runs several times, every execution is compared."""
    lines: list[str] = []
    by_size = [(size, gathered(ran)) for size, ran in sizes]
    last = sizes[-1][1]
    for number, text in enumerate(dict.fromkeys(each.text for _size, ran in sizes for each in ran), start=1):
        lines.append(f"-- {number}: {' '.join(text.split())[:110]}")
        names = Names()
        for size, found in by_size:
            seen = found.get(text)
            if seen is None:
                lines.append(f"{size} rows: not run")
                continue
            lines.append(
                f"{size} rows, run: plan {names.of(seen.plans)}, cost {seen.cost:.2f}, buffers {seen.buffers}"
                f" (read {seen.read}), {seen.ms:.2f} ms"
            )
        mine = [each for each in last if each.text == text]
        if not mine:
            lines.append("not run at the largest size: not compared")
            continue
        seeded = {shape(each.plan["Plan"]) for each in mine}
        with scaled(admin, rows) as factor:
            estimates = [estimated(admin, each)["Plan"] for each in mine]
            bare = without_indexes(admin, mine[0])
            unbound = generic(admin, mine[0])
        full = {shape(plan) for plan in estimates}
        lines.append(
            f"{rows} rows, statistics times {factor:.2f}: plan {names.of(full)},"
            f" cost {max(plan['Total Cost'] for plan in estimates):.2f}, without an index {bare:.0f}"
        )
        now = generic(admin, mine[0])
        if unbound is None or now is None:
            lines.append("without parameter values: not known")
        else:
            lines.append(
                f"without parameter values: seeded plan {names.of({shape(now['Plan'])})}, cost"
                f" {now['Plan']['Total Cost']:.2f}; full plan {names.of({shape(unbound['Plan'])})}, cost"
                f" {unbound['Plan']['Total Cost']:.2f}"
            )
        lines += [f"{name}: {plan}" for plan, name in names.known.items()]
        lines.append(f"seeded and full size: {'SAME PLAN' if seeded == full else 'DIFFERENT PLANS'}")
    return lines or ["no statement of a push touches hub.event"]
