"""The section `contexts` of `GET /v1/device/state` (ADR-111, addendum "a refused checkpoint stores nothing";
extension point `<area>/device_state.py:SECTION`).

`{"api": 2, "max_object_bytes", "log_max_object_bytes"}` - the hub's limits of one checkpoint and of one log
(`AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, `AGENT_HUB_LOG_MAX_OBJECT_BYTES`). The section tells the runner that this hub
accepts `size` in `PUT /v1/device/contexts/{object}/chunks/{index}` and refuses an object declared above its limit at
the first chunk, before anything of it is stored (`agent_hub.contexts.store.put_chunk`). A runner sends `size` only to
a hub with this section: an older hub refuses the unknown field. No runner reads the two limits (`declares_size`
reads only `api`; the runner learns a limit from a refusal, `ContextEnv.object_limits`); they name what the hub applies,
and the hub decides.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import Section, StateRequest

API = 2
"""2 (ADR-072 addendum 2026-12-12): the hub also knows the restore outcome of a checkpoint without workspace - audit
`session.context_restored` with `workspace` `git` or `git_unsaved` and `unsaved` (`agent_hub.contexts.outbox`); a runner
names it so only to a hub of at least this `api` (`agent_runner.contexts.restore.knows_git_states`)."""


def provide(request: StateRequest) -> Mapping[str, Any]:
    config = request.config
    return {
        "contexts": {
            "api": API,
            "max_object_bytes": config.context_max_object_bytes,
            "log_max_object_bytes": config.log_max_object_bytes,
        }
    }


SECTION = Section(("contexts",), provide)
