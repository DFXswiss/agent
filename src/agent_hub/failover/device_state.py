"""The fields `failover_seconds` and `failovers` of `GET /v1/device/state` (03-api.md section 6.1, ADR-087 sections 3
and 4; ADR-027 section 4: `<area>/device_state.py:SECTION`).

- `failover_seconds`: `AGENT_HUB_DEVICE_FAILOVER_SECONDS`, after which the hub moves the sessions of a device that
  stays away (information for the runner and its operators).
- `failovers`: for every live main session of the device that the hub created as the successor of a session on a
  failed device, or as its attempt after a failure of its own that repeats an interrupted instruction (ADR-371, also
  through a chain of attempts that delivered nothing, `agent_hub.sessions.recovery`) - `session.failover_of` -, oldest
  first: `{session_id, from_session, cancelled_runs}` - `cancelled_runs` counts the test runs of the lost session the
  hub ended with `device_failed`. The runner hands the instruction `from_session` accepted over once more; when
  `from_session` is the session it continues, it does not wait for a final checkpoint of it (it will not come) and
  says in the session notice that the session continues after a device failure. Old runners ignore the fields.
  `cut: true` (ADR-631 section 6 step 4): `from_session` was a turn cut on a device short of room and continued by a
  move (`agent_hub.sessions.prompts.carry_over`); the runner reopens the row `from_session` accepted as for a failover,
  but its restore still waits for the final checkpoint, which the cut session uploads.
  Not listed: the successor of a start the hub ended `model_outdated` (ADR-641 section 2 as amended,
  `agent_hub.models.choice.replace_outdated`): no device failed, that start ran no agent and accepted no instruction
  the runner could hand over, so a failover entry would only make the runner wait for a checkpoint that cannot come and
  say the device failed. Its session row says how it continues (`model_outdated: true`). Listed again when that start
  itself continued an earlier session (the successor of a session lost with its device, `failover_of` set): its
  successor takes over the start's marks and continues the earlier session (`failover_of` = it), so it is listed with
  `from_session` = that session and its `cut`, and its row says `model_outdated: false`.
  The successor of a resting session the hub ended `runner_not_updated` (`agent_hub.failover.outdated`) is listed only
  when it repeats that session's last instruction, because work below it was open (`redeliver_event_id` of the ended
  session, ADR-4685): placed back on the same device, which was updated meanwhile, its runner hands an instruction it
  holds as accepted only to a listed session. Every other one is not listed: the session rested and nothing it accepted
  is handed over (its new prompts were withheld from that device). The move waits for the checkpoint of its last turn
  (`outdated.checkpointed`, at most `outdated.CHECKPOINT_WAIT`), the successor's `context` is that pinned checkpoint,
  and its row says `runner_not_updated: true`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.db import kept
from agent_hub.device.state import Section, StateRequest
from agent_hub.sessions.derive import DEVICE_FAILED, failover_cut_sql, model_outdated_sql, runner_not_updated_sql


def _read(request: StateRequest) -> kept.Read:
    """The successors `failovers` lists (module docstring)."""
    return kept.Read(
        "SELECT s.id, s.failover_of, s.wg_id, (SELECT count(*) FROM hub.operation o WHERE o.session_id = s.failover_of"
        " AND o.type = 'test.run' AND o.state = 'failed' AND o.error_code = %s),"
        f" {failover_cut_sql('s.failover_of')}"
        " FROM hub.session s"
        " WHERE s.device_id = %s AND s.depth = 0 AND s.failover_of IS NOT NULL AND s.state NOT IN ('stopped', 'failed')"
        f" AND NOT {model_outdated_sql('s.failover_of')} AND (NOT {runner_not_updated_sql('s.failover_of')}"
        " OR EXISTS (SELECT 1 FROM hub.session r WHERE r.id = s.failover_of AND r.redeliver_event_id IS NOT NULL))"
        " ORDER BY s.created_at, s.id",
        (DEVICE_FAILED, request.device_id),
    )


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The two fields for the device of `request` (module docstring)."""
    rows = kept.rows(request.connection, _read(request))
    return {
        "failover_seconds": request.config.device_failover_seconds,
        "failovers": [_entry(row) for row in rows if request.view.reads_wg(row[2])],
    }


def _entry(row: tuple[Any, ...]) -> dict[str, Any]:
    """One `failovers` entry; `cut: true` when `from_session` was cut on a device short of room (module docstring)."""
    found: dict[str, Any] = {"session_id": str(row[0]), "from_session": str(row[1]), "cancelled_runs": int(row[3])}
    if row[4]:
        found["cut"] = True
    return found


SECTION = Section(fields=("failover_seconds", "failovers"), provide=provide, lists=lambda r: (_read(r),))
