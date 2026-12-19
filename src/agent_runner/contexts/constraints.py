"""The device's publication of its workgroups' merge constraints to the hub (ADR-1316 D-7 as amended on 2026-12-19).

The hub merges itself (ADR-1660) and applies every workgroup's merge criteria, separate duties and protected branches
to its own merges, but it cannot read them: they live in the workgroup's `settings.workgroup` events, sealed with the
workgroup key. A device assigned to the workgroup holds that key and reads the settings anyway
(`operations.settings`): every other round of the pull-request outcomes (`contexts.tasks.loop`, ten minutes; and once
right after the daemon starts) it publishes the constraints of each
of its workgroups in the clear (`PUT /v1/device/workgroups/{wg}/merge-constraints`, `round`), so every existing
workgroup is migrated without a person, and a change of the settings reaches the hub within a round also when the
person's own client did not publish it.

- A workgroup with a stored settings event (`runner.workgroup_settings`, the newest verified one) publishes its
  constraints with the event's `scope_seq` and ID; one without any publishes the defaults with `scope_seq` 0 and no
  event. A stored event that no longer opens or parses (`UNREADABLE`) publishes nothing: the hub then keeps nothing
  newer and refuses the workgroup's merges (`merge_criteria`).
- The hub decides (E-76): it accepts only exactly its newest settings event of the scope, so a device that has not
  received a newer event yet, or that refused it, is answered `409 conflict` `settings_stale` and publishes again in
  the next round. A publication the hub answered (taken or unchanged) is not sent again until the stored event changes
  (`Published`, in memory: after a restart every workgroup is sent once more and answered unchanged); a
  `constraints_mismatch` is logged once per event and not repeated - a device sets a workgroup's constraints only while
  the hub keeps none for the event and otherwise only confirms them, and other constraints of the same event dispute
  them: the hub then refuses the workgroup's merges until the next settings event.
- A transport failure ends the round; the next one tries again. No line carries a constraint or a branch name.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agent_runner.contexts.env import ContextEnv
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/workgroups/{wg}/merge-constraints"
STORED = "SELECT wg_id::text, event_id::text, scope_seq FROM runner.workgroup_settings"
STALE = "settings_stale"
MISMATCH = "constraints_mismatch"

Assignments = Callable[[], list[tuple[str, str]]]
"""`(org, wg)` of every workgroup this device is assigned to (`orgs.book.OrgBook.assignments`)."""


@dataclass
class Published:
    """What the hub answered per workgroup: the `(scope_seq, event ID)` it took or refused for good (module
    docstring)."""

    done: dict[str, tuple[int, str | None]] = field(default_factory=dict)


def body_of(settings: WorkgroupSettings, scope_seq: int, event_id: str | None) -> dict[str, Any]:
    """The publication of `settings` (the route's body, every criterion named with its default)."""
    criteria = settings.merge_criteria
    return {
        "scope_seq": scope_seq,
        "event_id": event_id,
        "merge_criteria": {
            "passed_verdicts": criteria.passed_verdicts,
            "verdict_profile": criteria.verdict_profile,
            "checks_green": criteria.checks_green,
            "github_approvals": criteria.github_approvals,
        },
        "separate_duties": settings.separate_duties,
        "protected_branches": list(settings.protected_branches),
    }


def book_assignments(env: ContextEnv) -> Assignments:
    """The device's workgroups from its verified logs."""
    from agent_runner.orgs.book import book_for  # noqa: PLC0415 - the book needs the daemon's identity

    return lambda: book_for(env.sessions.context).assignments()


async def due(env: ContextEnv, assignments: Assignments) -> dict[str, dict[str, Any]]:
    """The publication of every workgroup of the device (module docstring), by workgroup."""
    workgroups = sorted({wg for _org, wg in assignments()})
    found: dict[str, dict[str, Any]] = {}
    async with env.sessions.transaction() as conn:
        rows = await (await conn.execute(STORED)).fetchall()
        stored = {str(wg): (str(event), int(seq)) for wg, event, seq in rows}
        for wg in workgroups:
            if wg not in stored:
                found[wg] = body_of(workgroup_settings.DEFAULTS, 0, None)
                continue
            settings = await workgroup_settings.load(conn, env.sessions.storage_key, wg)
            if settings.unreadable:
                env.line(f"merge_constraints_unreadable wg={wg}")
                continue
            event, seq = stored[wg]
            found[wg] = body_of(settings, seq, event)
    return found


async def round(env: ContextEnv, published: Published, assignments: Assignments) -> int:
    """One round (module docstring); the number of publications the hub took or answered unchanged."""
    answered = 0
    for wg, body in (await due(env, assignments)).items():
        key = (int(body["scope_seq"]), body["event_id"])
        if published.done.get(wg) == key:
            continue
        try:
            await env.hub.request("PUT", TARGET.format(wg=wg), body)
        except HubTransportError as failed:
            env.line(f"merge_constraints_failed {failed.describe()}")
            return answered
        except HubRefusal as refused:
            reason = refused.detail.get("reason")
            env.line(f"merge_constraints_refused wg={wg} code={refused.code} reason={reason}")
            if reason == MISMATCH:
                published.done[wg] = key
            continue
        published.done[wg] = key
        answered += 1
    return answered
