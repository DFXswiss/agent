"""Golden images that no VM uses any more are removed (HOT-38).

Every `image build` makes the new golden `ready` and the one before `retired`; until now only `agent-runner image retire
VERSION` removed one, so a device kept every golden it had ever built (after release 37: 22 instances of six older
guest stands). `GoldenCleanup.run_pass()` (task `vm-pool`, after the switch pass, at most every `INTERVAL_S`) removes
every golden of the store that is

- `retired`, so neither the current golden (the newest `ready` one) nor `building`,
- named by no VM that is not `deleted` (pool VMs included; they only ever come from the current golden),
- found so by the pass before as well (`seen`): a clone that began just before a newer golden became ready has no row
  yet when it fills the pool, and it is done long before the next pass,

so a device keeps one golden and those its VMs still use (rule E-96, amendment of 2026-12-26). The golden before is no
way back: nothing makes a retired golden `ready` again, a way back builds the former release's golden.

Nothing at all is removed while a release runs: an image build, adoption or retire holds the store's build lock
(`golden.BUILD_LOCK`), or a row is `building`. The lock is only probed (taken and given back at once), so a build that
starts meanwhile is never refused `image_busy` because of the clean-up; such a build cannot make a removal wrong (it
retires only the golden that was current at the probe, which is kept, and it never names an older one again).

Per golden its own Lima instance is deleted first (`limactl delete -f`; a shared cache `cache-golden-*` is never
touched, only its row), then its row - only while it is still `retired` and unused, checked in the same statement -
and its build record `$AGENT_RUNNER_HOME/golden/<version>.json`. A failed deletion is logged (`vm.golden_remove_failed
{version, code}`) and keeps the row, so the next pass tries again and no instance is left without a row. Each removal
is logged `vm.golden_removed {version, lima_name}`; a pass that found a release logs `vm.golden_cleanup_skipped`.

A retired golden that is still there keeps its disk for the VMs that name it. Each pass keeps since when (`vm.outdated`,
ADR-093 addendum PR-5895); one older than the hub's `decisions.vm_held_warn_s` is reported once, `runner.alert
golden_retired_held {version, vms, since}` with the VMs that keep it (`none`: its removal fails), and by the metric
`agent_runner_device_outdated_held{kind="golden"}` as long as it lasts.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from psycopg.rows import dict_row

from agent_runner.vm import outdated
from agent_runner.vm.golden import BUILD_LOCK
from agent_runner.vm.guest_stand import newest_first
from agent_runner.vm.lima import SHARED_PREFIX, LimaError
from agent_runner.vm.pool import format_time

if TYPE_CHECKING:
    from agent_runner.vm.pool import VmEnv

INTERVAL_S = 600.0
_ROWS = (
    "SELECT g.version, g.lima_name, g.state, g.built_at, EXISTS (SELECT 1 FROM runner.vm v"
    " WHERE v.golden_version = g.version AND v.state <> 'deleted') AS used FROM runner.golden g"
)
_DELETE = (
    "DELETE FROM runner.golden g WHERE g.version = %s AND g.state = 'retired' AND NOT EXISTS (SELECT 1 FROM runner.vm v"
    " WHERE v.golden_version = g.version AND v.state <> 'deleted')"
)

_KEPT = (
    "SELECT g.version, coalesce((SELECT string_agg(v.id, ',' ORDER BY v.id) FROM runner.vm v"
    " WHERE v.golden_version = g.version AND v.state <> 'deleted'), 'none') FROM runner.golden g"
    " WHERE g.state = 'retired'"
)
"""The retired goldens that are still there, each with the VMs that keep it."""


@dataclass
class GoldenCleanup:
    """The clean-up of one VM manager's environment (module docstring)."""

    env: VmEnv
    records: Path | None = None
    """The directory of the build records (`$AGENT_RUNNER_HOME/golden`); None: none are removed."""
    next_at: float | None = None
    seen: frozenset[str] = frozenset()
    """The versions the pass before found unused (module docstring)."""

    async def run_pass(self, *, now: bool = False) -> list[str]:
        """Remove the unused goldens when `INTERVAL_S` passed since the last pass (or `now`); returns their versions."""
        env = self.env
        clock = env.clock()
        if not now and self.next_at is not None and clock < self.next_at:
            return []
        self.next_at = clock + INTERVAL_S
        found = await self.unused()
        if found is None:
            env.log("vm.golden_cleanup_skipped", {"reason": "release"})
            return []
        seen, self.seen = self.seen, frozenset(version for version, _name in found)
        removed: list[str] = []
        for version, name in found:
            if version not in seen:
                continue
            if env.stopping():
                break
            if await self._remove(version, name):
                removed.append(version)
        await self._watch()
        return removed

    async def _watch(self) -> None:
        """Keep since when each retired golden is still there and report one older than the bound (module docstring)."""
        env = self.env
        async with env.db.connection() as conn:
            kept = {str(version): str(vms) for version, vms in await (await conn.execute(_KEPT)).fetchall()}
        now = env.now()
        await outdated.keep(env.db, outdated.GOLDEN, list(kept))
        await outdated.seen(env.db, outdated.GOLDEN, list(kept), now)
        for version, vms in sorted(kept.items()):
            since = await outdated.overdue(env.db, outdated.GOLDEN, version, now)
            if since is not None and await outdated.alert_due(env.db, outdated.GOLDEN, version, now):
                env.log("alert golden_retired_held", {"version": version, "vms": vms, "since": format_time(since)})

    async def unused(self) -> list[tuple[str, str]] | None:
        """`(version, lima_name)` of the goldens to remove, newest first; None while a release runs."""
        async with self.env.db.connection() as conn:
            cursor = await conn.execute("SELECT pg_try_advisory_lock(%s)", (BUILD_LOCK,))
            locked = await cursor.fetchone()
            if locked is None or not locked[0]:
                return None
            await conn.execute("SELECT pg_advisory_unlock(%s)", (BUILD_LOCK,))
            rows = await (await conn.cursor(row_factory=dict_row).execute(_ROWS)).fetchall()
        if any(row["state"] == "building" for row in rows):
            return None
        return [
            (str(row["version"]), str(row["lima_name"]))
            for row in newest_first(rows)
            if row["state"] == "retired" and not row["used"]
        ]

    async def _remove(self, version: str, name: str) -> bool:
        env = self.env
        try:
            if env.lima.owns(name) and not name.startswith(SHARED_PREFIX):
                await env.destroy(name)
        except LimaError as exc:
            env.log("vm.golden_remove_failed", {"version": version, "code": exc.code})
            return False
        async with env.db.connection() as conn:
            await conn.execute(_DELETE, (version,))
        if self.records is not None:
            with contextlib.suppress(OSError):
                (self.records / f"{version}.json").unlink(missing_ok=True)
        env.log("vm.golden_removed", {"version": version, "lima_name": name})
        return True
