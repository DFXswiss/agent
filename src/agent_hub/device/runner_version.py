"""The minimum runner version (KONZEPT E-89, ADR-1299): a device whose running runner is below the version this hub
release expects gets no work from the hub.

The owner's rule of 2026-12-15, in the owner's words: „wenn eine Maschine nicht die erwartete Mindestversion lokal am
Laufen hat, dann darf der Hub dieser Maschine keine Aufträge geben.“

**The version.** A runner version is a whole number of the release, `agent_runner.sync.ws.RUNNER_VERSION`; a release
raises it when its runner carries out something an older runner does not. `MINIMUM` is the version this hub release
expects; it is never above the runner version of its own release (a test), so a hub never expects a version the runner
of its own release does not have. Versions compare as numbers: a device meets the minimum when its running version is
at least `MINIMUM`.

**The minimum rises for VM operation only** (owner, 2026-12-21: „runner sind lim vm runner, sie lassen eine lim vm
laufen“; rule E-78, ADR-538, ADR-820). A runner device runs, stops, sizes and connects Lima VMs; a business rule - which
model Review 2 names, when a pull request may leave draft, which notices exist - is the hub's and never needs a runner
release. So the hub raises `MINIMUM` only when a device that ignores a new order of VM operation would run a VM wrong
(`work_max_cpus`, ADR-1836). `RAISES` records the reason of every runner version with its kind, and
`tests/platform/hub/device/test_runner_minimum_vm_only.py` refuses a `MINIMUM` whose reason is not of the kind `VM`
(ADR-1932). The incident that set the rule: ADR-1882 raised the
minimum to 7 for `review2_models` (a business rule the runner's GitHub gates read); the hub was released on 2026-12-21
before the runners, and from then on no new session of the DFX organization started (`device_outdated`). The minimum
went back to 6 and stays there: the preferred model takes effect because the gates are central, not through `MINIMUM`.
`agent_hub.automerge.rules.policy.GATE_WORK_MINIMUM` is 7, so the hub gives a runner below 7 or of an unknown version,
whose own Ready rule would take the base's own `review2_model`, no Ready and no merge to judge: check H3e refuses its
`github.update_pull_request` with `runner_outdated` and auto-merge hands it no `ready` order
(`policy.gates_take_decision`, ADR-1932 amendment of 2026-12-22). No runner module of this release decides Ready or a
merge: since WP-29c (ADR-1932, amendment of 2026-12-21) the pre-check of `github.merge` judges no reviews, no Review 2
model and no light checks, since WP-29a (#1938) the device makes no auto-merge attempt, and since WP-29b (#1939) the
hub decides and writes Ready. The same test also fails when a runner module reads the Review 2 model outside its
shrinking allow-list.

**What the device reports.** The runner names its version in the header `Agent-Runner-Version` of the signed upgrade
request of `GET /v1/device/ws`, next to `Agent-Features` (a header: an older hub ignores it). The hub stores it on
every connection in `hub.device.runner_version` (`record`; migration `20261215141500_device_runner_version`), so the
column always holds the runner that runs now: a runner that was downgraded loses its version again. A runner that names
no version, or none of the form (`parse`), is a runner from before this rule and is stored as unknown (NULL), which is
below every minimum (`below`). The runner only reports; the hub decides (rule E-76).

**The release commit.** Beside its version the runner names the commit of the release directory it runs from in the
header `Agent-Runner-Commit` (`COMMIT_HEADER`, 40 lower-case hex; a runner outside a release directory names none). The
hub stores it on the same connection in `hub.device.runner_commit`, NULL for none or a value out of form. It decides
nothing: a production rollout reads it to prove that a device runs the release (`agent_hub.release.rollout`, ADR-075
addendum 12), and the platform overview shows it.

**What the hub decides.** A device below the minimum is no candidate of the scheduler on any path that gives it work
(`agent_hub.scheduler.load.candidates`, `Candidate.below_minimum`, point 1a of `agent_hub.scheduler.core`): new
sessions, follow-ups, moves, the successor after a device failure, the rescheduling of waiting sessions and the
children of a `subagent.request`; a central executor below it is handed no operation (`meets_sql` in
`agent_hub.central.store.route_operation`), and a new device request to it is refused (`device_below` in
`agent_hub.requests.store.create_request`; `GET /v1/me/devices` names no purpose for it). Work that runs there is
not stopped. When no other device can take the work it waits with the reason `device_outdated` and is never placed
on the old device; it is placed as soon as a device meets the minimum. The device lists show the comparison
(`state_json`).

**Release order.** A release that raises the version releases its runners first and then its hub: an older hub
ignores the header (`docs/platform/runbooks/platform-release.md` section 1.2).

**One file per raise** (ADR-1299, amendment of 2026-12-22). The released raises 2 to 11 are frozen in `RAISES` with
their numbers. Every later raise is one file of its own in `runner_raises/` of this package and, byte for byte, of
`agent_runner` (the hub imports nothing of the runner, `tests/platform/test_import_boundaries.py`, so each package
reads its own copy, as with `vm_packages.json`): named by its decision record or pull request (`ADR-<n>.json` or
`PR-<n>.json`) and holding only its kind and reason, no number. The version of a release is the frozen version plus
the number of these files (`RELEASE_VERSION`, counted once at import): version N is the first N raises in merge order,
and since a raise is only ever added, a released number never changes its meaning, and two pull requests that each
add a file merge without a conflict and count the same in either order. A file is never removed or renamed (a revert
keeps it). `MINIMUM` stays a frozen number and points into `RAISES`: a raise of the kind `vm` that the minimum must
follow is merged as a file first; the pull request that raises `MINIMUM` then freezes it - moves it, and every file
merged before it, into `RAISES` under its number in merge order, taken from the history of develop, with the same
kind and reason - and deletes those files in the same change, so the count stays the same. The guard
`scripts/runner_raises.py` checks both on every pull request and release head of the light check
(`scripts/light_consistency.py platform`) against the merge base and develop's first-parent history.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import psycopg

from agent_hub.device import row as device_row
from agent_hub.sessions.derive import STARTUP

Connection = psycopg.Connection[Any]
HEADER = "agent-runner-version"
"""The header of the upgrade request of `GET /v1/device/ws` that names the runner's version (lower case, as Starlette
gives the headers)."""
COMMIT_HEADER = "agent-runner-commit"
"""The header of the same request that names the commit of the runner's release (module docstring)."""
VM = "vm"
"""The kind of a runner version whose runner carries out a new order of VM operation - running, stopping, sizing or
connecting a Lima VM - that an older runner would carry out wrong: the only kind `MINIMUM` may rise for."""
RULE = "rule"
"""The kind of a runner version whose runner reads a business rule or carries out work that is not VM operation: the
hub never expects it (module docstring, "The minimum rises for VM operation only")."""


@dataclass(frozen=True)
class Raise:
    """Why a runner version exists: its decision record, its kind (`VM` or `RULE`) and what an older runner misses."""

    adr: str
    kind: str
    reason: str


RAISES: dict[int, Raise] = {
    2: Raise("ADR-1316", RULE, "a runner of version 1 never carries out an auto-merge attempt the hub orders"),
    3: Raise("ADR-1417", RULE, "a runner of version 2 drops the notices of the kind coordinator"),
    4: Raise("ADR-1517", RULE, "a runner of version 3 drops the notices of the kind pull"),
    5: Raise("ADR-1490", RULE, "a runner of version 4 drops the notices of the kind supervision"),
    6: Raise("ADR-1836", VM, "a runner of version 5 ignores work_max_cpus and starts a work VM above the cap"),
    7: Raise("ADR-1882", RULE, "a runner of version 6 ignores review2_models; its GitHub gates take the base's model"),
    8: Raise(
        "ADR-1417",
        RULE,
        "a runner of version 7 ignores the turn rules of task_modes and reads a core pull request from GitHub",
    ),
    9: Raise(
        "ADR-1892",
        RULE,
        "a runner of version 8 drops an organization admin's click, consents and screen of the organization's login",
    ),
    10: Raise(
        "ADR-1316",
        RULE,
        "a runner of version 9 ignores pull, unbound and core_repos of GET /v1/device/pr-watch and reads a core pull"
        " request's state from GitHub",
    ),
    11: Raise(
        "ADR-2054",
        RULE,
        "a runner of version 10 caps the scope run by the hub's list; its texts still offer larger work VMs",
    ),
}
"""The frozen raises: the reason of every released runner version above 1 under its number (module docstring, "One file
per raise"). Versions 2 to 5 were raised before the rule; they are history, which the minimum of 6 covers anyway. A
new raise is a file of `RAISES_DIR`, never an entry here; only the pull request that raises `MINIMUM` adds entries, the
raise files it freezes; the test of the rule refuses a `MINIMUM` whose entry is not `VM`."""
FROZEN_VERSION = max(RAISES)
"""The runner version the frozen raises reach; the raise files count on from it."""
RAISES_DIR = "runner_raises"
"""The directory of the raise files in the package data of `agent_hub` (and, a byte copy, of `agent_runner`)."""
RAISE_NAME = re.compile(r"^(?:ADR|PR)-[1-9][0-9]{0,5}\.json$")
"""The name of a raise file: its decision record or its pull request."""
RAISE_KEYS = frozenset({"kind", "reason"})
"""The keys of a raise file: its kind (`VM` or `RULE`) and its reason, no number."""


def raise_files(directory: Path | None = None) -> list[str]:
    """The names of the raise files in `directory` (default: `RAISES_DIR` of this package), sorted; none while the
    directory is missing (a release without a raise file ships none)."""
    found = Path(str(resources.files("agent_hub").joinpath(RAISES_DIR))) if directory is None else directory
    if not found.is_dir():
        return []
    return sorted(entry.name for entry in found.iterdir() if entry.name.endswith(".json"))


def read_raise(path: Path) -> Raise:
    """The raise of one file: its name (without `.json`) as the decision record, its kind and reason; `ValueError` for
    a name, key, kind or reason out of form."""
    if RAISE_NAME.fullmatch(path.name) is None:
        raise ValueError(f"{path.name}: not ADR-<n>.json or PR-<n>.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != RAISE_KEYS:
        raise ValueError(f"{path.name}: the keys must be exactly kind and reason")
    kind, reason = data["kind"], data["reason"]
    if kind not in (VM, RULE):
        raise ValueError(f"{path.name}: kind {kind!r} is not vm or rule")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 400:
        raise ValueError(f"{path.name}: the reason must be one sentence of 1 to 400 characters")
    return Raise(path.name.removesuffix(".json"), kind, reason)


def version_of(files: list[str]) -> int:
    """The runner version of a release whose raise files are `files`: the frozen version plus one per file, whatever
    their order (module docstring, "One file per raise")."""
    return FROZEN_VERSION + len(files)


RELEASE_VERSION = version_of(raise_files())
"""The runner version of this release as the hub's package counts it, equal to `agent_runner.sync.ws.RUNNER_VERSION`
of the same release (a test); counted once at import, so no request reads a file."""
MINIMUM = 6
"""The runner version this hub release expects (module docstring): at most `agent_runner.sync.ws.RUNNER_VERSION` of the
same release, a number of the frozen `RAISES` (never a raise file, which has no number yet), and only ever raised for a
reason of the kind `VM` (`RAISES`). 6 since ADR-1836: a runner of version 5
ignores `work_max_cpus` of the device state and would start an ordinary work VM above the cap. ADR-1882 had raised it
to 7 for `review2_models`, a business rule; withdrawn on 2026-12-21 (module docstring)."""
DECISIONS_VERSION = 19
"""The first runner version that takes the hub's `decisions`: the number of the raise `runner_raises/ADR-820.json`
(ADR-820 WP-00, kind `vm`) in merge order - the frozen 11, then develop's raise files ADR-2020, ADR-1914, PR-2143,
ADR-1776, PR-1979, ADR-1939 and PR-2098 as 12 to 18, then this one (module docstring, "One file per raise"); a raise
file that reaches develop before it moves it on by one, and the merge of develop that brings that file raises this
number with it (`tests/platform/hub/device/test_runner_minimum_vm_only.py`). While `MINIMUM` is below it, the hub
refuses a decision of one device whose runner is older and a platform or kind default other than the former runner
default (`agent_hub.device.decisions`, `409 decision_ignored`), and the migrations' defaults stay the former runner
defaults (the same test); the pull request that raises `MINIMUM` to it freezes the raise files up to it into `RAISES`
once every device runs it."""
KEPT_DISK_VERSION = 182
"""The first runner version that takes part in the work VMs the hub places on another device
(`agent_hub.workplace.store`) and names the scope of its work starts (`agent_hub.capacity.starts.Request.scope`): the
number of the raise `runner_raises/PR-4367.json` in merge order - the frozen 11, then the 170 raise files of develop
(the last of them `PR-4362.json` as 180 and `PR-4378.json` as 181), then this one
(`tests/platform/hub/device/test_runner_minimum_vm_only.py`). A raise file that reaches develop
before it moves it on by one, and the merge of develop that brings that file raises this number with it. An older
runner names no scope, so the hub cannot tell its test VM from an ordinary work VM (`starts._exempt` judges its start
as before); as a source it does not hold a waiting start to the cap again before it takes a placement, and as a target
it holds no ordinary placed VM to the cap and samples a placed test VM as a work VM. One below 179
(`runner_raises/PR-4329.json`) takes a placed VM above one core for a session's ordinary work VM and refuses it
`vm_size_invalid` while the one-core rule is on, also the test VM of a `test.run`; one below 141
(`runner_raises/PR-3683.json`) may also delete the disk of a stopped VM the hub still keeps. `MINIMUM` stays below it:
such a runner gets all other work, only no placed work VM (`keeps_disks`), and its sessions start their work VMs on
their own device as with the switch `work_vm_anywhere` off."""
EARLY_STOP_VERSION = 31
"""The first runner version that hands its guests the early-stop rule and reports the turns it finds
(`agent_hub.earlystop`): the number of the raise `runner_raises/ADR-2194.json` in merge order (module docstring, "One
file per raise"; `tests/platform/test_runner_raises_guard.py` compares the two). From an older or unknown runner the
absence of a report says nothing about the end of a turn (`reports_early_stops_sql`, ADR-4681 section 7). It gives and
withholds no work, so `MINIMUM` stays below it."""
VERSION_MAX = 2**31 - 1
"""The largest version: an `integer` column of PostgreSQL."""
BELOW_MINIMUM_VERSION = "below_minimum_version"
"""The state of a device whose running runner is below `MINIMUM`, and the point it fails on in the placement log."""
MEETS = "ok"
"""The state of a device whose running runner meets `MINIMUM`."""
_VERSION_RE = re.compile(r"[1-9][0-9]{0,9}")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Reported:
    """What a runner reported on its connection: its version, None for a runner that named none (older than this
    rule), and the commit of its release, None for a runner that named none."""

    version: int | None
    commit: str | None = None


def parse_commit(value: str | None) -> str | None:
    """The release commit of the header value: 40 lower-case hex characters; None for anything else."""
    return value if value is not None and _COMMIT_RE.fullmatch(value) is not None else None


def parse(value: str | None) -> int | None:
    """The version of the header value: a whole number from 1 to `VERSION_MAX` without sign, spaces or leading zeros;
    None for anything else, which counts as a runner from before this rule."""
    if value is None or _VERSION_RE.fullmatch(value) is None:
        return None
    found = int(value)
    return found if found <= VERSION_MAX else None


def below(version: int | None) -> bool:
    """The running version is below `MINIMUM`; an unknown version (None) always is."""
    return version is None or version < MINIMUM


def meets_sql(alias: str) -> str:
    """SQL over a device `alias` of `hub.device`: its running runner meets `MINIMUM` (NULL, unknown, does not)."""
    return f"COALESCE({alias}.runner_version >= {MINIMUM:d}, false)"


def keeps_disks(version: int | None) -> bool:
    """The running version takes part in placed work VMs (`KEPT_DISK_VERSION`); an unknown one (None) never does."""
    return version is not None and version >= KEPT_DISK_VERSION


def keeps_disks_sql(alias: str) -> str:
    """`keeps_disks` as SQL over a device `alias` of `hub.device` (NULL, unknown, does not)."""
    return f"COALESCE({alias}.runner_version >= {KEPT_DISK_VERSION:d}, false)"


def reports_early_stops_sql(alias: str) -> str:
    """SQL over a device `alias` of `hub.device`: its running runner reports the turns that stopped early
    (`EARLY_STOP_VERSION`; NULL, unknown, does not)."""
    return f"COALESCE({alias}.runner_version >= {EARLY_STOP_VERSION:d}, false)"


def withheld(below: bool, state: str) -> bool:
    """A device holds no new instruction for a session in `state` (a prompt, an instruction of `subagent.instruct`):
    its runner is below the minimum (`below`) and the session has started - a start handed before keeps its first
    instruction (`agent_hub.failover.outdated`)."""
    return below and state not in STARTUP


def device_below(connection: Connection, device_id: object) -> bool:
    """The stored runner of the device is below `MINIMUM` or unknown; an unknown device counts as below. From the row
    `agent_hub.device.row` keeps, when kept: `meets_sql` is `COALESCE(runner_version >= MINIMUM, false)`."""
    kept = device_row.kept_for(device_id)
    if kept is not None:
        return kept.runner_version is None or kept.runner_version < MINIMUM
    row = connection.execute(f"SELECT {meets_sql('d')} FROM hub.device d WHERE d.id = %s", (device_id,)).fetchone()
    return row is None or not row[0]


def record(connection: Connection, device_id: object, reported: Reported, now: datetime | None = None) -> None:
    """Store the version the device's runner reported on this connection (also None: an older runner replaced a newer
    one) and the commit of its release (likewise), and since when it is below `MINIMUM` (`runner_below_since`, migration
    `20261221172355_device_runner_below_since`): the hub time `now` of the first connection judged below, kept across
    reconnects while the runner stays below - also after an update to another version still below -, cleared once it
    meets the minimum (`agent_hub.failover.outdated.GRACE` counts from it). The live channel always names `now`; a
    caller without a clock (the test doubles, which report the minimum) may leave it out. No write when nothing
    changed."""
    below_since = (now or datetime.now(UTC)) if below(reported.version) else None
    connection.execute(
        "UPDATE hub.device SET runner_version = %s, runner_commit = %s,"
        " runner_below_since = CASE WHEN %s::timestamptz IS NULL THEN NULL"
        " ELSE COALESCE(runner_below_since, %s::timestamptz) END"
        " WHERE id = %s AND (runner_version IS DISTINCT FROM %s OR runner_commit IS DISTINCT FROM %s"
        " OR (runner_below_since IS NULL) IS DISTINCT FROM (%s::timestamptz IS NULL))",
        (
            reported.version,
            reported.commit,
            below_since,
            below_since,
            device_id,
            reported.version,
            reported.commit,
            below_since,
        ),
    )


def state_json(version: int | None) -> dict[str, Any]:
    """`runner_version` of a device row of the API (`contracts/common.json#/$defs/device_runner_version`): the state
    (`ok` or `below_minimum_version`), the running version (null: the runner named none) and the expected one."""
    return {"state": BELOW_MINIMUM_VERSION if below(version) else MEETS, "running": version, "expected": MINIMUM}
