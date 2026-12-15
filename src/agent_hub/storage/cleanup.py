"""The cleanup of what is no real data in the hub (HOT-37, ADR-111 section 1; E-46, E-66, E-67; task 01a2699c):
`agent-hub storage-cleanup`.

**A dry run by default.** Without `--apply` the command removes nothing: it prints the size of the database and of
every table (`before`) and, per class of `agent_hub.storage.classes` (all, or those named with `--class`), one line
`{"class", "table", "rows", "bytes", "reason"}` - what the class would remove now; a class that names several event
kinds (`event-contents-2026-12`) adds `"kinds": {"<kind>": [rows, bytes]}`. It runs as the hub's writer role
(the configuration of the hub process), which may read every table. A class whose table does not exist on this hub
(an archive that `20261214104832_drop_unneeded_archives` dropped before `20261214151831_restore_archives` of #1182
restored it) reports 0 rows and adds `"blocked"` with the reason,
in the dry run and in an apply. The classes are counted one by one.

**`--apply --class <name>`** (repeatable; never a default set: `--apply` without a class is refused) removes the named
classes, in the order of `classes.CLASSES`, as the database owner (`AGENT_HUB_OWNER_DATABASE`, like `agent-hub
migrate`): only the owner may lift the refuse-change trigger of a keep table for a batch (`classes.delete_batch`). It
works in small batches - each its own short transaction, with a pause of `--pause-ms` after every full batch - and can
be stopped and started again at any time: every class finds its remaining work anew, and a second run finds nothing.
One line per class `{"class", "table", "removed", "bytes", "seconds"}`, or `{"class", "table", "skipped":
"lock_timeout"}` when a batch did not get its table's lock within `--lock-timeout-ms` (the batches before it stay
removed; run it again for that class), framed by `before` and `after`.

The archive classes clean the rows already in the archives as the owner decided on 2026-12-14
(`agent_hub.storage.classes`); #1182 restored the archives; `20261214164822_narrow_archives` narrows what the hub
archives from then on (decision B, `agent_hub.storage.history.ARCHIVED_WHEN`, `NOT_ARCHIVED`).

Since the owner's decision of 2026-12-12 an entry of `browser.action` is text only; the class `browser-pictures` still
removes the stored record with the older pictures and was run as the phase `browser` on production on 2026-12-12
(19,155 events, 1.13 GB). The old option `--phase terminal|browser` names the classes `terminal` and
`browser-pictures` and is measured or applied like `--class`.

**`--measure`** prints the read-only figures of `agent_hub.storage.measure` instead (as the writer).

`--kinds` adds the events and sealed bytes per event kind to `before` and `after`. Deleted rows free space inside the
tables for new rows at once (autovacuum); giving the space back to the file system is the separate step `agent-hub
storage-reclaim` (`agent_hub.storage.reclaim`).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, TextIO

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.storage import classes, sizes
from agent_hub.storage.counts import Pruned

Pool = ConnectionPool[psycopg.Connection[Any]]
PHASES = {"terminal": "terminal", "browser": "browser-pictures"}
"""The former phases and the class each names."""
DEFAULT_BATCH = 2000
DEFAULT_PAUSE_MS = 50


@dataclass(frozen=True)
class Settings:
    """How gently the run removes: the batch, the pause and how long a batch waits for its table's lock."""

    batch: int = DEFAULT_BATCH
    pause_ms: int = DEFAULT_PAUSE_MS
    lock_timeout_ms: int = classes.DEFAULT_LOCK_TIMEOUT_MS


@dataclass
class Run:
    """One run: the pool (the writer for a dry run, the owner for an apply), the hub clock, the settings, the output and
    the pause between batches."""

    pool: Pool
    now: datetime
    settings: Settings
    out: TextIO
    sleep: Callable[[float], None] = time.sleep
    fault: Callable[[str], None] = lambda _name: None
    """A test seam inside each batch of an archive or history class (`classes.Batches.fault`)."""
    timings: dict[str, list[float]] = field(default_factory=dict)
    """Seconds each batch of a class held its table's lock."""
    sizes: dict[str, list[int]] = field(default_factory=dict)
    """Rows each batch of a class deleted (archive and history classes)."""

    def pause(self) -> None:
        if self.settings.pause_ms:
            self.sleep(self.settings.pause_ms / 1000)

    def emit(self, record: dict[str, Any]) -> None:
        print(json.dumps(record, separators=(",", ":")), file=self.out, flush=True)


def _sizes(run: Run, label: str, kinds: bool) -> None:
    with run.pool.connection() as connection:
        measured = sizes.measure(connection)
        record: dict[str, Any] = {label: {"database": measured.database, "tables": dict(measured.tables)}}
        if kinds:
            record[label]["kinds"] = {kind: list(found) for kind, found in sizes.event_kinds(connection).items()}
    run.emit(record)


def chosen(names: tuple[str, ...] | None) -> tuple[classes.Class, ...]:
    """The classes named (all for None), in the order of `classes.CLASSES`; an unknown name is a `KeyError`."""
    if names is None:
        return classes.CLASSES
    wanted = {classes.BY_NAME[name].name for name in names}
    return tuple(found for found in classes.CLASSES if found.name in wanted)


def dry_run(run: Run, names: tuple[str, ...] | None = None, *, kinds: bool = False) -> dict[str, Pruned]:
    """What each class would remove (module docstring); removes nothing."""
    _sizes(run, "before", kinds)
    found: dict[str, Pruned] = {}
    for item in chosen(names):
        with run.pool.connection() as connection:
            blocked = item.blocked(connection)
            found[item.name] = item.found(connection, run.now)
            per_kind = item.by_kind(connection)
        record: dict[str, Any] = {
            "class": item.name,
            "table": item.table,
            "rows": found[item.name].events,
            "bytes": found[item.name].bytes,
            "reason": item.reason,
        }
        if per_kind is not None:
            record["kinds"] = {kind: [counted.events, counted.bytes] for kind, counted in per_kind.items()}
        if blocked:
            record["blocked"] = blocked
        run.emit(record)
    return found


def apply(run: Run, names: tuple[str, ...], *, kinds: bool = False) -> tuple[dict[str, Pruned], int]:
    """Remove the named classes (module docstring): what each removed and how many were skipped for a lock."""
    if not names:
        raise ValueError("--apply needs at least one --class")
    _sizes(run, "before", kinds)
    done: dict[str, Pruned] = {}
    skipped = 0
    for item in chosen(names):
        batches = classes.Batches(
            batch=run.settings.batch,
            pause=run.pause,
            lock_timeout_ms=run.settings.lock_timeout_ms,
            fault=run.fault,
        )
        run.timings[item.name] = batches.timings
        run.sizes[item.name] = batches.sizes
        with run.pool.connection() as connection:
            blocked = item.blocked(connection)
        started = time.monotonic()
        try:
            done[item.name] = item.remove(run.pool, run.now, batches)
        except psycopg.errors.LockNotAvailable:
            skipped += 1
            run.emit({"class": item.name, "table": item.table, "skipped": "lock_timeout"})
            continue
        seconds = round(time.monotonic() - started, 3)
        removed = done[item.name]
        record: dict[str, Any] = {
            "class": item.name,
            "table": item.table,
            "removed": removed.events,
            "bytes": removed.bytes,
            "seconds": seconds,
        }
        if blocked:
            record["blocked"] = blocked
        run.emit(record)
    _sizes(run, "after", kinds)
    return done, skipped
