"""The hub's decisions of this device: the one reader of the values a device used to take from its own settings
(ADR-820, rule E-76; work package WP-00 of `docs/platform/runner-logic-inventory/work-packages.md`).

The hub sends them in the field `decisions` of `GET /v1/device/state` (`agent_hub.device.decisions`): `vm_size`
`{cpus, memory_mib, disk_gib}`, `idle` `{session_s, vm_s, workvm_s, workvm_keep_stopped_s, browser_s, mac_s,
mac_lost_s}`, `queue` `{workvm_s, mac_s}`, `workvm` `{max_size,
max_size_by_person}`, `context` `{interval_s, workspace_mib, transcript_mib, wait_s}`, `log_max_mib`,
`browser` `{live_max_kbps, search_url}`, `guest_operator_root`, `default_models` `{opus, sonnet}` (the first program's
default models, decisions/CLI-355.md decision 9; `agent_runner.sessions.start.model_body`) and `model_guest_changes`
`{model_id: change}` (the guest change
a VM's golden must hold for the first program to know a model, the amendment of decision 9 of 2026-12-23; one leaf,
the whole object, `{}` when no model needs one) and `vm_held_warn_s` (from when `agent-runner doctor` names a stopped
VM that is held, `agent_runner.doctor.storage`; nothing else reads it).
The device holds no default for any of them: `require(field)` names the value of the last verified device state, by its
dotted name (`idle.session_s`), and raises `DecisionMissing`
(`decision_missing <field>`) when the hub named none - for the whole section (`decision_missing decisions`: no device
state yet, or one without the field from an older hub) or for one leaf. A value outside the form the hub's contract
names (`LEAVES`) counts as none.

`agent_runner.config.Config` serves its former settings through `require`, so their use sites read the hub's values
unchanged. The values are kept in the home (`FILE`, 0600, written atomically) and read at every start of a command or
the daemon (`load`, `agent_runner.cli.CommandContext.config`), so a restart keeps the last verified ones until the hub
answers. The reconcile step `decisions` (`agent_runner.decisions.reconcile`) takes each new device state.

Without them the device leaves running work alone - no idle stop, suspend or release is decided by a value it does not
have - and refuses new work that needs one, visibly: the use sites that read a value when the work starts raise
`DecisionMissing`, and a daemon task that needs one to start is restarted by the supervisor until it is there.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agent_guest import contract_version
from agent_runner.errors import RunnerError

FIELD = "decisions"
"""The field of the device state, and the name `DecisionMissing` gives the whole section."""
FILE = "decisions.json"
"""The file in the runner's home that keeps the decisions of the last verified device state."""
CODE = "decision_missing"
"""The code of a refusal for a value the hub has not sent (`contracts/enums/error-codes.json`, client-only)."""
SEARCH_URL_CHARS = 2048
"""The longest search URL template of the contract (`browser.search_url`)."""
UNKNOWN_SLOTS = {"vm_slots_total": 0, "vm_slots_free": 0}
"""The two former counters of the signed capacity of an enrollment, always 0: the signed bytes keep their former form
until every verifier - each runner and each open web client - knows the form without them, since one refused entry
breaks the verification of a whole log. The one place that still writes them; it goes with step 2 of
contracts/changes/VM-SLOTS.md. The hub stores neither."""
FORMER_COUNTERS = {"pool_ready": 0}
"""The former counter of ready reserve VMs in the signed capacity of an enrollment, always 0: no device holds a VM
ready, nobody reads the value, and the signed bytes keep the form every verifier and every stored log entry has
(contracts/changes/VM-SLOTS.md, "The signed enrolment"). A heartbeat names it no more."""


@dataclass(frozen=True)
class Leaf:
    """The form of one leaf: an integer within `low`..`high`, a boolean, or the search URL template."""

    kind: str
    low: int = 0
    high: int = 0


def _integer(low: int, high: int) -> Leaf:
    return Leaf("integer", low, high)


LEAVES: Mapping[str, Leaf] = {
    "vm_size.cpus": _integer(1, 16),
    "vm_size.memory_mib": _integer(1, 16_777_216),
    "vm_size.disk_gib": _integer(1, 65_536),
    "idle.session_s": _integer(60, 604_800),
    "idle.vm_s": _integer(60, 604_800),
    "idle.workvm_s": _integer(60, 604_800),
    "idle.workvm_keep_stopped_s": _integer(600, 2_592_000),
    "idle.browser_s": _integer(60, 3600),
    "idle.mac_s": _integer(60, 604_800),
    "idle.mac_lost_s": _integer(30, 86_400),
    "queue.workvm_s": _integer(0, 86_400),
    "queue.mac_s": _integer(0, 86_400),
    "workvm.max_size": _integer(1, 16),
    "workvm.max_size_by_person": Leaf("boolean"),
    "context.interval_s": _integer(30, 86_400),
    "context.workspace_mib": _integer(0, 999_999_999),
    "context.transcript_mib": _integer(1, 999_999_999),
    "context.wait_s": _integer(0, 3600),
    "log_max_mib": _integer(1, 1_000_000),
    "browser.live_max_kbps": _integer(100, 100_000),
    "browser.search_url": Leaf("search_url"),
    "guest_operator_root": Leaf("boolean"),
    "default_models.opus": Leaf("model_id"),
    "default_models.sonnet": Leaf("model_id"),
    "model_guest_changes": Leaf("model_changes"),
    "vm_held_warn_s": _integer(3600, 2_592_000),
}
"""Every leaf the device reads, with the form of the contract (`contracts/api/device-state.response.json`)."""
TOGETHER = (
    ("vm_size.cpus", "vm_size.memory_mib", "vm_size.disk_gib"),
    ("default_models.opus", "default_models.sonnet"),
)
"""Leaves that count only together: a size is its cores with their RAM and disk, never one of them alone; the first
program's default models are its Opus and its Sonnet model, never one alone (decisions/CLI-355.md decision 9)."""
READ_AT_USE = frozenset({"idle.session_s", "idle.vm_s", "vm_held_warn_s"})
"""The leaves every area reads at each use and none when it starts (`Config.session_idle_seconds`,
`Config.vm_idle_seconds`, `doctor.cli.held_after`), so a new value needs no restart (`reconcile.decisions_step`). The
hub shortens the two idle times while sessions wait for room (ADR-4588), and only for a runner that announces
`idle.live`."""
_MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
"""A model ID of the contract (`contracts/common.json#/$defs/model_id`)."""
MODEL_CHANGES_MAX = 64
"""The most models `model_guest_changes` names (the contract's `maxProperties`)."""


class DecisionMissing(RunnerError):
    """The hub has not sent the decision `field` (or `decisions` for the whole section): the work that needs it is
    refused, never done with a value of the device's own."""

    def __init__(self, field: str) -> None:
        super().__init__(CODE, field)
        self.field = field


def _fits(leaf: Leaf, value: object) -> bool:
    if leaf.kind == "boolean":
        return type(value) is bool
    if leaf.kind == "integer":
        return type(value) is int and leaf.low <= value <= leaf.high
    if leaf.kind == "model_id":
        return isinstance(value, str) and _MODEL_ID_RE.fullmatch(value) is not None
    if leaf.kind == "model_changes":
        return (
            isinstance(value, Mapping)
            and len(value) <= MODEL_CHANGES_MAX
            and all(
                isinstance(model, str)
                and _MODEL_ID_RE.fullmatch(model) is not None
                and isinstance(change, str)
                and contract_version.NAME_RE.fullmatch(change) is not None
                for model, change in value.items()
            )
        )
    return isinstance(value, str) and search_url(value)


def search_url(value: str) -> bool:
    """Empty (automated search off) or an http(s) URL template with a host and the placeholder `{q}`."""
    if value == "":
        return True
    try:
        parts = urlsplit(value.replace("{q}", "q"))
        host, port = parts.hostname, parts.port
    except ValueError:
        return False
    return (
        "{q}" in value
        and parts.scheme in ("http", "https")
        and bool(host)
        and port != 0
        and parts.username is None
        and parts.password is None
        and len(value) <= SEARCH_URL_CHARS
        and all(char.isprintable() and not char.isspace() for char in value)
    )


def parse(section: object) -> dict[str, object] | None:
    """The leaves of a device state's `decisions` that have their form, by dotted name; None when `section` is no
    object (no section at all). Unknown fields (of later work packages) and leaves outside their form are left out."""
    if not isinstance(section, Mapping):
        return None
    found: dict[str, object] = {}
    for name, leaf in LEAVES.items():
        group, _, key = name.partition(".")
        value = section.get(group)
        if key:
            value = value.get(key) if isinstance(value, Mapping) else None
        if value is not None and _fits(leaf, value):
            found[name] = value
    for names in TOGETHER:
        if not all(name in found for name in names):
            for name in names:
                found.pop(name, None)
    return found


_lock = threading.Lock()
_held: dict[str, dict[str, object] | None] = {FIELD: None}


def install(values: Mapping[str, object] | None) -> None:
    """Hold `values` (the leaves `parse` returned; None: no decisions) for `require`."""
    with _lock:
        _held[FIELD] = None if values is None else dict(values)


def current() -> dict[str, object] | None:
    """The leaves held now (a copy); None without decisions."""
    found = _held[FIELD]
    return None if found is None else dict(found)


def require(field: str) -> Any:
    """The hub's value of `field` (`idle.session_s`); `DecisionMissing` when the hub named none (module docstring)."""
    found = _held[FIELD]
    if found is None:
        raise DecisionMissing(FIELD)
    if field not in found:
        if field not in LEAVES:
            raise KeyError(field)
        raise DecisionMissing(field)
    return found[field]


def read(home: Path) -> dict[str, object] | None:
    """The leaves kept in the home; None when there are none or they cannot be read (never a crash at a start)."""
    try:
        document = json.loads((home / FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(document, Mapping):
        return None
    found = {name: value for name, value in document.items() if name in LEAVES and _fits(LEAVES[name], value)}
    return parse(_nested(found))


def _nested(leaves: Mapping[str, object]) -> dict[str, object]:
    """The section form of dotted leaves (`{"idle": {"session_s": 1}}`), for `parse`."""
    out: dict[str, Any] = {}
    for name, value in leaves.items():
        group, _, key = name.partition(".")
        if key:
            out.setdefault(group, {})[key] = value
        else:
            out[group] = value
    return out


def write(home: Path, values: Mapping[str, object] | None) -> None:
    """Keep `values` in the home (0600, a new file moved over the old one); None removes the file."""
    if values is None:
        (home / FILE).unlink(missing_ok=True)
        return
    temporary = home / f".{FILE}.{secrets.token_hex(8)}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as out:
            out.write(json.dumps(dict(values), sort_keys=True) + "\n")
        os.replace(temporary, home / FILE)
    finally:
        temporary.unlink(missing_ok=True)


def load(home: Path) -> dict[str, object] | None:
    """Hold the leaves kept in the home (`read`, `install`) and return what is held then. Without a readable file the
    process keeps what it holds - nothing at its start; the reconcile step drops the values itself when a device state
    names none."""
    found = read(home)
    if found is not None:
        install(found)
    return current()
