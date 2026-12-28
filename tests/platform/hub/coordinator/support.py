"""Test support of the coordinator suites: the workgroup's setting whether the hub leads its pull requests
(`hub.wg_hub_leads`, owner order of 2026-12-28; `agent_hub.coordinator.hubleads`)."""

from __future__ import annotations

from tests.platform.hub.tasks.support import Desk


def lead(desk: Desk, *, wg: str | None = None, enabled: bool = True) -> None:
    """The workgroup `wg` of the scene's organization (default the scene's own) leads its pull requests (`enabled`) or
    not, stored as an admin of the organization sets it."""
    desk.execute(
        "INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, %s, %s, now())"
        " ON CONFLICT (wg_id) DO UPDATE SET enabled = EXCLUDED.enabled, set_by = EXCLUDED.set_by,"
        " set_at = EXCLUDED.set_at",
        wg or desk.wg,
        desk.org,
        enabled,
        desk.scene.admin.id,
    )
