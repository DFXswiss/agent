"""The section `local_sessions` of `GET /v1/device/state` (03-api.md section 6.1, ADR-114 section 6, ADR-027 section 4).

Every local session placed on the device that has not ended, in a workgroup the device still reads, oldest first, as
`{session_id, task_id, org_id, wg_id, state, owner_id}`; the runner adopts each once its tmux session exists on the Mac
(05-runner.md section 18). Local sessions are never part of `sessions`, so a runner without this package never starts a
VM for one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import Section, StateRequest


def provide(request: StateRequest) -> Mapping[str, Any]:
    rows = request.connection.execute(
        "SELECT id, task_id, org_id, wg_id, state, owner_id FROM hub.session"
        " WHERE device_id = %s AND local_session AND state NOT IN ('stopped', 'failed') ORDER BY created_at, id",
        (request.device_id,),
    ).fetchall()
    return {
        "local_sessions": [
            {
                "session_id": str(row[0]),
                "task_id": str(row[1]),
                "org_id": str(row[2]),
                "wg_id": str(row[3]),
                "state": row[4],
                "owner_id": str(row[5]),
            }
            for row in rows
            if request.view.reads_wg(row[3])
        ]
    }


SECTION = Section(fields=("local_sessions",), provide=provide)
