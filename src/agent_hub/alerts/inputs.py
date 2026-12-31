"""What a pass of the job `alerts.evaluate` measures the alert rules with (ADR-4754).

- **The hub's own figures** are the text the job `storage.textfile` measured last (`agent_hub.storage.textfile.LATEST`),
  so the operator's monitoring and the hub judge the same numbers, and the longest durations, which start again with each
  measurement, are taken once. Where `AGENT_HUB_TEXTFILE_DIR` is not set nobody else measures them, so the pass does
  (`measure`), into a directory it removes again. Figures older than `FRESH_SECONDS` count as none.
- **The kept values** (`hub.alert_input`): of the metrics a rule compares over time (`rules.KEPT`) every measurement is
  kept as long as the longest window that reads it, and removed then (`KEPT_MARGIN`, at most `PRUNED` rows per metric and
  pass). They are working values of the rules, not a history: the operator's monitoring holds that.
- **The devices**: the connection of each active platform device (the other end of the connection its runner reports), and
  the newest samples not older than `STALE_SECONDS` of the VMs.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_hub.alerts import rules
from agent_hub.alerts.figures import Figures, Labels, Samples, labels_of, parse
from agent_hub.monitoring.read import STALE_SECONDS
from agent_hub.storage import textfile

FRESH_SECONDS = 120.0
KEPT_MARGIN = 120
PRUNED = 5000
CONNECTED = (
    "SELECT d.id::text, coalesce(p.disconnected_at IS NULL AND p.last_heartbeat_at > %s, false)"
    " FROM hub.device d LEFT JOIN hub.device_presence p ON p.device_id = d.id"
    " WHERE d.kind = 'platform' AND d.state = 'active'"
)
DEVICES = "SELECT entity_id FROM hub.metric_latest WHERE entity_kind = 'device' AND ts >= %s"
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


def fresh(now: datetime) -> Figures | None:
    """The figures measured last, None when there are none or they are too old."""
    found = parse(textfile.LATEST.get("text", ""), rules.WANTED)
    return found if found is not None and now.timestamp() - found.at <= FRESH_SECONDS else None


def devices(connection: Any, now: datetime, online_seconds: int) -> rules.Devices:
    """What the devices reported (module docstring)."""
    connected = dict(connection.execute(CONNECTED, (now - timedelta(seconds=online_seconds),)).fetchall())
    since = now - timedelta(seconds=STALE_SECONDS)
    set_aside = {device: 0 for (device,) in connection.execute(DEVICES, (since,)).fetchall()}
    memory = {}
    for entity, vm, device, state, alarm in connection.execute(VMS, (since,)).fetchall():
        if entity == "vm" and state == "broken" and device in set_aside:
            set_aside[device] += 1
        if alarm is not None:
            memory[(device, vm, KINDS[entity])] = alarm
    return rules.Devices(connected, set_aside, memory)


def keep(connection: Any, figures: Figures) -> None:
    """Keep the values of this measurement (once per measurement) and remove those no window reads any more."""
    at = datetime.fromtimestamp(figures.at, UTC)
    rows = [
        (kept.metric, labels_key(labels), value)
        for kept in rules.KEPT
        for labels, value in kept.pick(figures.of(kept.metric)).items()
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


def read(connection: Any, now: datetime, online_seconds: int) -> rules.Inputs:
    """All a pass judges the rules with; keeps the values of a fresh measurement."""
    figures = fresh(now)
    if figures is not None:
        keep(connection, figures)
    return rules.Inputs(figures, past(connection), devices(connection, now, online_seconds))
