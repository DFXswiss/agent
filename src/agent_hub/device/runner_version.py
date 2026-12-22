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
went back to 6 and stays there: the preferred model takes effect once the gates are central, not through `MINIMUM` -
once `agent_hub.automerge.rules.policy.GATE_WORK_MINIMUM` rises to 7, the hub gives a runner of version 6, which takes
the base's own `review2_model`, no Ready and no merge to judge (`policy.gates_take_decision`, ADR-1932 amendment of
2026-12-22). Since WP-29c (ADR-1932, amendment of 2026-12-21) the pre-check of `github.merge` on a runner of this
release judges no reviews, no Review 2 model and no light checks, and since WP-29a (#1938) the device makes no
auto-merge attempt; only the Ready rule still judges them, until #1939 (WP-29b). The same test also fails when a runner
module reads the Review 2 model outside its shrinking allow-list.

**What the device reports.** The runner names its version in the header `Agent-Runner-Version` of the signed upgrade
request of `GET /v1/device/ws`, next to `Agent-Features` (a header: an older hub ignores it). The hub stores it on
every connection in `hub.device.runner_version` (`record`; migration `20261215141500_device_runner_version`), so the
column always holds the runner that runs now: a runner that was downgraded loses its version again. A runner that names
no version, or none of the form (`parse`), is a runner from before this rule and is stored as unknown (NULL), which is
below every minimum (`below`). The runner only reports; the hub decides (rule E-76).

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
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg

from agent_hub.sessions.derive import STARTUP

Connection = psycopg.Connection[Any]
HEADER = "agent-runner-version"
"""The header of the upgrade request of `GET /v1/device/ws` that names the runner's version (lower case, as Starlette
gives the headers)."""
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
    12: Raise("ADR-1939", RULE, "a runner of version 11 decides and writes Ready itself and names no ready_target"),
}
"""The reason of every runner version above 1 (module docstring). Versions 2 to 5 were raised before the rule; they are
history, which the minimum of 6 covers anyway. A new runner version adds its entry here; the test of the rule refuses a
`MINIMUM` whose entry is not `VM`."""
RESERVED: dict[int, str] = {}
"""Runner versions open pull requests hold below `agent_runner.sync.ws.RUNNER_VERSION` (none since develop released 11
for ADR-2054: #1939 takes 12, and an open raise such as #1970 takes the next free number above the highest released
one when it merges): never a version released on develop, never the minimum, and never a
version beside its `RAISES` entry. A reservation may stay when a later version merges first (the orchestrator's
decision of 2026-12-22, ADR-1939 section 5): the pull request that holds it brings its `RAISES` entry when it merges,
and the next merge of develop removes its entry here (`tests/platform/hub/device/test_runner_minimum_vm_only.py` fails
while a reserved version has a `RAISES` entry). `MINIMUM` never rises for a reserved version, so no device is judged
by it."""
MINIMUM = 6
"""The runner version this hub release expects (module docstring): at most `agent_runner.sync.ws.RUNNER_VERSION` of the
same release, and only ever raised for a reason of the kind `VM` (`RAISES`). 6 since ADR-1836: a runner of version 5
ignores `work_max_cpus` of the device state and would start an ordinary work VM above the cap. ADR-1882 had raised it
to 7 for `review2_models`, a business rule; withdrawn on 2026-12-21 (module docstring)."""
VERSION_MAX = 2**31 - 1
"""The largest version: an `integer` column of PostgreSQL."""
BELOW_MINIMUM_VERSION = "below_minimum_version"
"""The state of a device whose running runner is below `MINIMUM`, and the point it fails on in the placement log."""
MEETS = "ok"
"""The state of a device whose running runner meets `MINIMUM`."""
_VERSION_RE = re.compile(r"[1-9][0-9]{0,9}")


@dataclass(frozen=True)
class Reported:
    """What a runner reported on its connection: its version, None for a runner that named none (older than this
    rule)."""

    version: int | None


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


def withheld(below: bool, state: str) -> bool:
    """A device holds no new instruction for a session in `state` (a prompt, an instruction of `subagent.instruct`):
    its runner is below the minimum (`below`) and the session has started - a start handed before keeps its first
    instruction (`agent_hub.failover.outdated`)."""
    return below and state not in STARTUP


def device_below(connection: Connection, device_id: object) -> bool:
    """The stored runner of the device is below `MINIMUM` or unknown; an unknown device counts as below."""
    row = connection.execute(f"SELECT {meets_sql('d')} FROM hub.device d WHERE d.id = %s", (device_id,)).fetchone()
    return row is None or not row[0]


def record(connection: Connection, device_id: object, reported: Reported, now: datetime | None = None) -> None:
    """Store the version the device's runner reported on this connection (also None: an older runner replaced a newer
    one), and since when it is below `MINIMUM` (`runner_below_since`, migration
    `20261221172355_device_runner_below_since`): the hub time `now` of the first connection judged below, kept across
    reconnects while the runner stays below - also after an update to another version still below -, cleared once it
    meets the minimum (`agent_hub.failover.outdated.GRACE` counts from it). The live channel always names `now`; a
    caller without a clock (the test doubles, which report the minimum) may leave it out. No write when nothing
    changed."""
    below_since = (now or datetime.now(UTC)) if below(reported.version) else None
    connection.execute(
        "UPDATE hub.device SET runner_version = %s,"
        " runner_below_since = CASE WHEN %s::timestamptz IS NULL THEN NULL"
        " ELSE COALESCE(runner_below_since, %s::timestamptz) END"
        " WHERE id = %s AND (runner_version IS DISTINCT FROM %s"
        " OR (runner_below_since IS NULL) IS DISTINCT FROM (%s::timestamptz IS NULL))",
        (reported.version, below_since, below_since, device_id, reported.version, below_since),
    )


def state_json(version: int | None) -> dict[str, Any]:
    """`runner_version` of a device row of the API (`contracts/common.json#/$defs/device_runner_version`): the state
    (`ok` or `below_minimum_version`), the running version (null: the runner named none) and the expected one."""
    return {"state": BELOW_MINIMUM_VERSION if below(version) else MEETS, "running": version, "expected": MINIMUM}
