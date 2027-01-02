"""What a pass of the job `alerts.evaluate` measures the alert rules with (ADR-4754).

- **The hub's own figures** are the text the job `storage.textfile` measured last (`agent_hub.storage.textfile.LATEST`),
  so the operator's monitoring and the hub judge the same numbers, and the longest durations, which start again with
  each measurement, are taken once. Where `AGENT_HUB_TEXTFILE_DIR` is not set nobody else measures them, so the pass
  does (`measure`), into a directory it removes again. Figures older than `FRESH_SECONDS` count as none.
- **The mirror process's counters** (ADR-4716): what it counts of `rules.SPLIT` stands in the file it writes beside the
  hub's (`MIRROR_FILE`), each series with the label `process="mirror"`. While that process runs the lane jobs and its
  file is missing or old, these counters are `incomplete`, and a rule about one has no data. After its end the file
  stands still and adds no growth.
- **The kept values** (`hub.alert_input`): of the metrics a rule compares over time (`rules.KEPT`) every measurement is
  kept as long as the longest window that reads it, and removed then (`KEPT_MARGIN`, at most `PRUNED` rows per metric
  and pass). They are working values of the rules, not a history: the operator's monitoring holds that.
- **The devices**: the connection of each active platform device (the other end of the connection its runner reports),
  and the newest samples not older than `STALE_SECONDS` of the devices (the remains of ended test runs, rule E-112)
  and of the VMs. The connections alone (`presences`) are the input of the job `alerts.connections` as well, which
  begins with the event of their change.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_hub.alerts import rules
from agent_hub.alerts.figures import Figures, Labels, Samples, labels_of, parse
from agent_hub.monitoring.read import STALE_SECONDS
from agent_hub.storage import textfile

FRESH_SECONDS = 120.0
MIRROR_FILE = "agent_hub_mirror.prom"
"""`agent_hub.mirror.server.FILE_NAME`, whose module starts a process of its own and is not imported here."""
MIRROR_TIMESTAMP = "agent_hub_mirror_textfile_timestamp_seconds"
MIRROR_RUNS = labels_of({"holder": "mirror"})
KEPT_MARGIN = 120
PRUNED = 5000
PRESENCES = (
    "SELECT d.id::text, coalesce(e.received_at, d.enrolled_at),"
    " CASE WHEN d.state <> 'active' THEN coalesce(d.retired_at, d.updated_at) END,"
    " p.connected_at, p.last_heartbeat_at, p.disconnected_at"
    " FROM hub.device d LEFT JOIN hub.platform_entry e ON e.seq = d.certified_seq"
    " LEFT JOIN hub.device_presence p ON p.device_id = d.id WHERE d.kind = 'platform'"
)
DEVICES = (
    "SELECT l.entity_id, m.run_remains FROM hub.metric_latest l LEFT JOIN hub.metric_sample m"
    " ON m.entity_kind = l.entity_kind AND m.entity_id = l.entity_id AND m.ts = l.ts"
    " WHERE l.entity_kind = 'device' AND l.ts >= %s"
)
"""The devices with a fresh newest sample and the remains of ended test runs it names (NULL: not measured)."""
VMS = (
    "SELECT l.entity_kind, l.entity_id, l.device_id::text, l.state, cardinality(m.mem_alarms) > 0"
    " FROM hub.metric_latest l JOIN hub.metric_sample m"
    " ON m.entity_kind = l.entity_kind AND m.entity_id = l.entity_id AND m.ts = l.ts"
    " WHERE l.entity_kind = ANY('{vm,workvm}') AND l.ts >= %s"
)
KINDS = {"vm": "agent", "workvm": "work"}
"""The label `kind` of the runner's memory metric per kind of entity."""
KEEP = (
    "INSERT INTO hub.alert_input (metric, at, labels, value)"
    " SELECT m, %s, l::jsonb, v FROM unnest(%s::text[], %s::text[], %s::float8[]) AS k (m, l, v)"
    " ON CONFLICT (metric, at, labels) DO NOTHING"
)
PRUNE = (
    "DELETE FROM hub.alert_input WHERE ctid = ANY(ARRAY(SELECT ctid FROM hub.alert_input"
    " WHERE metric = %s AND at < %s LIMIT %s))"
)
PAST = "SELECT labels, extract(epoch FROM at)::float8, value FROM hub.alert_input WHERE metric = %s ORDER BY at"


def labels_key(labels: Labels) -> str:
    """The labels as one canonical JSON object, the key of a series in the process."""
    return json.dumps(dict(labels), separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def measure(context: Any, connection: Any, now: datetime) -> None:
    """Measure the figures here, where the job `storage.textfile` writes no file (module docstring)."""
    from agent_hub.deliveryledger import ledger  # noqa: PLC0415 - as in `agent_hub.storage.jobs`

    config = context.config
    with tempfile.TemporaryDirectory() as directory:
        textfile.write(
            connection,
            Path(directory),
            now.timestamp(),
            config.data_volume_dir,
            hooks=ledger.current_hooks(config),
            expected=ledger.expected_hooks(config),
        )


def fresh(now: datetime, directory: Path | None) -> Figures | None:
    """The figures measured last with the mirror process's from `directory`, None when there are none or they are too
    old."""
    found = parse(textfile.LATEST.get("text", ""), rules.WANTED)
    if found is None or now.timestamp() - found.at > FRESH_SECONDS:
        return None
    return with_mirror(found, mirror_text(directory), now)


def mirror_text(directory: Path | None) -> str:
    """The file of the mirror process, empty without one."""
    if directory is None:
        return ""
    try:
        return (directory / MIRROR_FILE).read_text(encoding="utf-8")
    except OSError:
        return ""


def with_mirror(own: Figures, text: str, now: datetime) -> Figures:
    """The hub's figures with the counters `rules.SPLIT` of the mirror process's `text` (module docstring)."""
    found = parse(text, rules.SPLIT, MIRROR_TIMESTAMP)
    current = found is not None and now.timestamp() - found.at <= FRESH_SECONDS
    if not current and own.of(rules.MIRROR_DUTY).get(MIRROR_RUNS) == 1:
        return replace(own, incomplete=rules.SPLIT)
    if found is None:
        return own
    joined = {metric: {**own.of(metric), **series} for metric, series in found.series.items()}
    return replace(own, series={**own.series, **joined})


def clock(connection: Any) -> datetime:
    """The time of a pass: PostgreSQL's at this moment, not at the begin of the transaction, which may have waited for a
    lock. Every hub process shares it."""
    now = connection.execute("SELECT pg_catalog.clock_timestamp()").fetchone()
    assert now is not None  # one row, always
    found: datetime = now[0]
    return found


@dataclass(frozen=True)
class Presence:
    """What the hub holds of the connection of a platform device: when it was certified last, when it left (None: it is
    active), and the begin, the last heartbeat and the end of its newest connection (None before the first; the end also
    while nobody ended it)."""

    certified_at: datetime
    left_at: datetime | None
    connected_at: datetime | None
    heard_at: datetime | None
    ended_at: datetime | None

    def stands(self, now: datetime, window: timedelta) -> bool:
        """Whether the device is connected."""
        return self.heard_at is not None and self.ended_at is None and self.heard_at + window > now

    def lost_at(self, window: timedelta) -> datetime:
        """Since when a device that is not connected is lost: the end of its connection or, when that is earlier, the
        moment its last heartbeat was too old; never before its certification. `stream.presence_expire` ends a silent
        connection later and changes nothing of it."""
        if self.heard_at is None:
            return self.certified_at
        silent = self.heard_at + window
        return max(self.certified_at, silent if self.ended_at is None else min(silent, self.ended_at))

    def loss_told_at(self, window: timedelta) -> datetime | None:
        """When the event of that loss was: the end of the connection, or the certification of a device that had none.
        None for a silent connection nobody ended yet: its end is the event."""
        if self.ended_at is not None:
            return max(self.certified_at, self.ended_at)
        lost = self.lost_at(window)
        return lost if lost == self.certified_at else None


def presences(connection: Any) -> dict[str, Presence]:
    """The connection of each platform device, also of those that left, in one statement: a pass takes all it says about
    connections from this one read, so a change committed meanwhile is either in all of it or in nothing."""
    return {device: Presence(*times) for device, *times in connection.execute(PRESENCES).fetchall()}


def connections(found: Mapping[str, Presence], now: datetime, window: timedelta) -> dict[str, datetime | None]:
    """Each active one of these devices with since when it is lost, None while it is connected."""
    return {
        device: None if presence.stands(now, window) else presence.lost_at(window)
        for device, presence in found.items()
        if presence.left_at is None
    }


def devices(connection: Any, now: datetime, connected: Mapping[str, datetime | None]) -> rules.Devices:
    """What the devices reported, with their connections as `connected` has them."""
    since = now - timedelta(seconds=STALE_SECONDS)
    reported = dict(connection.execute(DEVICES, (since,)).fetchall())
    set_aside = dict.fromkeys(reported, 0)
    run_remains = {device: count for device, count in reported.items() if count is not None}
    memory = {}
    for entity, vm, device, state, alarm in connection.execute(VMS, (since,)).fetchall():
        if entity == "vm" and state == "broken" and device in set_aside:
            set_aside[device] += 1
        if alarm is not None:
            memory[(device, vm, KINDS[entity])] = alarm
    return rules.Devices(connected, set_aside, memory, run_remains)


def keep(connection: Any, figures: Figures) -> None:
    """Keep the values of this measurement (once per measurement) and remove those no window reads any more."""
    at = datetime.fromtimestamp(figures.at, UTC)
    rows = [
        (kept.metric, labels_key(labels), value)
        for kept in rules.KEPT
        for labels, value in kept.values(figures).items()
    ]
    if rows:
        connection.execute(KEEP, (at, [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]))
    for kept in rules.KEPT:
        connection.execute(PRUNE, (kept.metric, at - timedelta(seconds=kept.seconds + KEPT_MARGIN), PRUNED))


def past(connection: Any) -> Mapping[str, Mapping[Labels, Samples]]:
    """The kept values per metric and series, oldest first."""
    found: dict[str, dict[Labels, list[tuple[float, float]]]] = {}
    for kept in rules.KEPT:
        series = found.setdefault(kept.metric, {})
        for labels, at, value in connection.execute(PAST, (kept.metric,)).fetchall():
            series.setdefault(labels_of(labels), []).append((at, value))
    return found


def read(connection: Any, now: datetime, config: Any, connected: Mapping[str, datetime | None]) -> rules.Inputs:
    """All a pass judges the rules with, the connections of the devices as it read them before; keeps the values of a
    fresh measurement."""
    figures = fresh(now, config.textfile_dir)
    if figures is not None:
        keep(connection, figures)
    return rules.Inputs(figures, past(connection), devices(connection, now, connected))
