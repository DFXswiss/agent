"""The one-time cleanup of the stored screen content (HOT-37, ADR-111 section 1; E-46): `agent-hub storage-cleanup`.

It runs beside the live hub, as the hub's writer role (the configuration of the hub process), in small batches - each
batch its own short transaction, with a pause of `--pause-ms` between batches - and can be stopped and started again
at any time: every phase finds its remaining work anew. Phases (`--phase` runs a subset):

1. `terminal`: every stored terminal event (`agent_hub.storage.terminal`, rule E-46: the hub refuses the kind, so
   one run removes them all), `--batch` events per transaction.
2. `browser` - only when named with `--phase browser`, never in a default run: every stored `browser.action` event,
   the platform browser's record, the same way as `terminal`. Before 2026-12-12 an entry carried a JPEG of the page
   per action; since the owner's decision of that day (ADR-085 amendment: the hub stores no pictures) an entry is text
   only (readers show the older ones without their pictures). The hub cannot tell the sealed entries apart, so the
   phase removes the text record with the pictures (rule E-66). Done on production: on 2026-12-12 it removed all
   19,155 stored `browser.action` events (1.13 GB) from the production hub; for DEV and STG no run is recorded.
   Still stored: the pictures of the checks for humans in the `verify` responses written before that day (sealed rows
   of `hub.device_response`, not cleaned, E-66) and the pictures inside the context checkpoints stored before it.

The checkpoints, outbox receipts and raw metric samples have no phase any more (rule E-66: the hub does not delete):
their retention jobs move the old rows into archives (`hub.<table>_removed`, migration
`20261210092541_removed_archives`), which keeps the live tables small for their readers but frees no space, so a
one-time run of the rules over a backlog would only move it.

It is measurable: one JSON line per phase on stdout - `{"phase", "removed", "bytes", "seconds"}` (`bytes`: the sealed
bytes removed) - framed by a `before` and an `after` line with the size of the database and of
every table (`agent_hub.storage.sizes`, the archives included), and with `--kinds` the events and sealed bytes per
event kind. Deleted rows free space inside the tables for new rows at once (autovacuum); giving the space back to the
file system is the separate step `agent-hub storage-reclaim` (`agent_hub.storage.reclaim`).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TextIO

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.storage import sizes, terminal
from agent_hub.storage.counts import Pruned

Pool = ConnectionPool[psycopg.Connection[Any]]
PHASES = ("terminal", "browser")
DEFAULT_PHASES = ("terminal",)
"""The phases of a run without `--phase`: all but `browser`."""
DEFAULT_BATCH = 2000
DEFAULT_PAUSE_MS = 50


@dataclass(frozen=True)
class Settings:
    """How gently the run removes: the batch and the pause."""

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


def _terminal(run: Run) -> Pruned:
    return terminal.prune_all(run.pool, run.now, run.settings.batch, pause=run.pause)


def _browser(run: Run) -> Pruned:
    return terminal.prune_all(run.pool, run.now, run.settings.batch, terminal.BROWSER, pause=run.pause)


STEPS: dict[str, Callable[[Run], Pruned]] = {
    "terminal": _terminal,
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
