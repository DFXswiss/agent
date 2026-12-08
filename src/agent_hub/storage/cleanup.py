"""The one-time cleanup of the stored backlog (HOT-37, ADR-111 section 1): `agent-hub storage-cleanup`.

The rules of ADR-111 bound what the hub keeps from now on; the cleanup applies them once to what was stored before.
It runs beside the live hub, as the hub's writer role (the configuration of the hub process), in small batches - each
object its own short transaction, with a pause of `--pause-ms` between batches - and can be stopped and started again
at any time: every phase finds its remaining work anew. Phases (`--phase` runs a subset):

1. `contexts`: checkpoints the commit rule supersedes (`agent_hub.storage.contexts.superseded`: those of a task beyond
   `AGENT_HUB_CONTEXT_KEEP`), those of tasks closed more than `AGENT_HUB_CONTEXT_CLOSED_DAYS` ago (default 0: every
   closed task) - or `--closed-days` ago -, and the logs of tasks closed more than `AGENT_HUB_LOG_CLOSED_DAYS` ago,
   one object (with its chunks) per transaction.
2. `terminal`: every stored terminal event (`agent_hub.storage.terminal`, rule E-46: the hub refuses the kind, so
   one run removes them all), `--batch` events per transaction.
3. `receipts`: outbox receipts older than an hour below their device's position (`agent_hub.outbox.jobs`).
4. `samples`: raw metric samples older than the raw retention (7 h; `agent_hub.monitoring.rollup`), whose rollups
   stay. Both `--batch` rows per transaction; the jobs do the same from then on.
5. `browser` - only when named with `--phase browser`, never in a default run: every stored `browser.action` event,
   the platform browser's record with a JPEG of the page per action (ADR-085), the same way as `terminal`. Prepared;
   the owner has not decided on these pictures.

It is measurable: one JSON line per phase on stdout - `{"phase", "removed", "bytes", "seconds"}` (`bytes`: the sealed
bytes removed) - framed by a `before` and an `after` line with the size of the database and of
every table (`agent_hub.storage.sizes`), and with `--kinds` the events and sealed bytes per event kind. Deleted rows
free space inside the tables for new rows at once (autovacuum); giving the space back to the file system is the
separate step `agent-hub storage-reclaim` (`agent_hub.storage.reclaim`).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, TextIO

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.config import DEFAULT_LOG_CLOSED_DAYS
from agent_hub.monitoring import rollup
from agent_hub.outbox import jobs as outbox_jobs
from agent_hub.storage import contexts, sizes, terminal
from agent_hub.storage.counts import Pruned

Pool = ConnectionPool[psycopg.Connection[Any]]
PHASES = ("contexts", "terminal", "receipts", "samples", "browser")
DEFAULT_PHASES = ("contexts", "terminal", "receipts", "samples")
"""The phases of a run without `--phase`: all but `browser`."""
DEFAULT_BATCH = 2000
DEFAULT_PAUSE_MS = 50


@dataclass(frozen=True)
class Settings:
    """What the run removes and how gently: the rules of the hub's configuration and the batch and pause."""

    keep: int
    closed_days: int
    """Days after the close at which a task's checkpoints go."""
    log_closed_days: int = DEFAULT_LOG_CLOSED_DAYS
    """Days after the close at which a task's logs go."""
    batch: int = DEFAULT_BATCH
    pause_ms: int = DEFAULT_PAUSE_MS


@dataclass
class Run:
    """One run: the pool, the hub clock, the settings, the output and the pause between batches."""

    pool: Pool
    now: datetime
    settings: Settings
    out: TextIO
    sleep: Callable[[float], None] = time.sleep

    def pause(self) -> None:
        if self.settings.pause_ms:
            self.sleep(self.settings.pause_ms / 1000)

    def emit(self, record: dict[str, Any]) -> None:
        print(json.dumps(record, separators=(",", ":")), file=self.out, flush=True)


def _contexts(run: Run) -> Pruned:
    total = Pruned()
    rules = (
        contexts.superseded(run.settings.keep),
        contexts.closed(run.now - timedelta(days=run.settings.closed_days), "context"),
        contexts.closed(run.now - timedelta(days=run.settings.log_closed_days), "log"),
    )
    for rule in rules:
        while True:  # an object the delete skips no longer meets the rule, so `find` does not name it again
            with run.pool.connection() as connection:
                found = contexts.find(connection, rule, run.settings.batch)
            if not found:
                break
            total += contexts.delete(run.pool, rule, found)
            run.pause()
    return total


def _terminal(run: Run) -> Pruned:
    return terminal.prune_all(run.pool, run.now, run.settings.batch, pause=run.pause)


def _rows(run: Run, prune: Callable[[psycopg.Connection[Any], int], int]) -> Pruned:
    total = 0
    while True:
        with run.pool.connection() as connection, connection.transaction():
            deleted = prune(connection, run.settings.batch)
        total += deleted
        if deleted < run.settings.batch:
            return Pruned(total, 0)
        run.pause()


def _receipts(run: Run) -> Pruned:
    cutoff = run.now - outbox_jobs.RECEIPT_RETENTION
    return _rows(run, lambda connection, batch: outbox_jobs.prune_batch(connection, cutoff, batch))


def _samples(run: Run) -> Pruned:
    # never the raw samples of a bucket the rollup pass has not folded yet: they name a work VM's session (ADR-477)
    return _rows(
        run,
        lambda connection, batch: rollup.prune_samples(connection, rollup.prune_bound(connection, run.now), batch),
    )


def _browser(run: Run) -> Pruned:
    return terminal.prune_all(run.pool, run.now, run.settings.batch, terminal.BROWSER, pause=run.pause)


STEPS: dict[str, Callable[[Run], Pruned]] = {
    "contexts": _contexts,
    "terminal": _terminal,
    "receipts": _receipts,
    "samples": _samples,
    "browser": _browser,
}


def _sizes(run: Run, label: str, kinds: bool) -> None:
    with run.pool.connection() as connection:
        measured = sizes.measure(connection)
        record: dict[str, Any] = {label: {"database": measured.database, "tables": dict(measured.tables)}}
        if kinds:
            record[label]["kinds"] = {kind: list(found) for kind, found in sizes.event_kinds(connection).items()}
    run.emit(record)


def cleanup(run: Run, phases: tuple[str, ...] = DEFAULT_PHASES, *, kinds: bool = False) -> dict[str, Pruned]:
    """Run the phases in their order (module docstring); what each removed."""
    _sizes(run, "before", kinds)
    done: dict[str, Pruned] = {}
    for phase in PHASES:
        if phase not in phases:
            continue
        started = time.monotonic()
        done[phase] = STEPS[phase](run)
        seconds = round(time.monotonic() - started, 3)
        run.emit({"phase": phase, "removed": done[phase].events, "bytes": done[phase].bytes, "seconds": seconds})
    _sizes(run, "after", kinds)
    return done
