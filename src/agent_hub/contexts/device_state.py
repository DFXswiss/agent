"""The section `contexts` of `GET /v1/device/state` (ADR-111, addendum "a refused checkpoint stores nothing"; ADR-072
addendum 2026-12-12; extension point `<area>/device_state.py:SECTION`).

`{"api": 5, "max_object_bytes", "log_max_object_bytes", "exclude"}`:

- the hub's limit of one checkpoint (`AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`); `log_max_object_bytes`
  (`AGENT_HUB_LOG_MAX_OBJECT_BYTES`) stays in the section for older runners and bounds nothing, because the hub
  stores no log since 2026-12-12 (ADR-080 addendum). The section tells the runner that this hub accepts `size` in `PUT
  /v1/device/contexts/{object}/chunks/{index}` and refuses an object declared above its limit at the first chunk, before
  anything of it is stored (`agent_hub.contexts.store.put_chunk`). A runner sends `size` only to a hub with this
  section: an older hub refuses the unknown field. No runner reads the two limits (`declares_size` reads only `api`;
  the runner learns a limit from a refusal, `ContextEnv.object_limits`); they name what the hub applies, and the hub
  decides.
- `exclude` (`EXCLUDE`, `contracts/guest/objects.json#/$defs/context_exclude`): what an export into the hub's storage
  leaves out, because the hub stores no pictures (owner decision of 2026-12-12, ADR-072 addendum of that day). The
  checkpoint is sealed under the workgroup key, so the hub cannot check it; it decides the rule, the runner passes it on
  with every export order (`agent_runner.contexts.checkpoint`, no export without it: `decision_missing
  contexts.exclude`), and the guest applies it (`agent_guest.contexts.Exclude`) - for a guest without it the runner
  (`agent_runner.contexts.gitpart.strip`). A checkpoint holds no workspace (the same day's addendum: the hub stores no
  copies of code), so in a checkpoint the rule reaches the conversation: every picture of it becomes the text
  `image_placeholder`. The rule also names the default folders of the screenshot tools, the download folder of the
  platform browser with the picture suffixes whose files there stay out, and the tools whose written files stay out
  wherever the agent put them: what an export of workspace files into the hub's storage leaves out
  (`agent_guest.files`), which no runner orders since the ADR-631 addendum of 2026-12-12 (no run is handed over).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.contexts.exclude import EXCLUDE
from agent_hub.device.state import Section, StateRequest

__all__ = ["API", "EXCLUDE", "SECTION", "provide"]
"""`EXCLUDE` stays a name of this module (mypy's strict mode exports only what `__all__` names)."""

API = 5
"""5 (ADR-5806 step 4): the hub takes the final archive of a subagent's session through the routes of a checkpoint and
the outbox audit `session.archive` (`agent_hub.contexts.archives`); a runner exports a subagent that ended only for a
hub of at least this `api` (`agent_runner.contexts.final_archive.ARCHIVE_API`), since an older hub refuses the chunks
of a subagent's session.
4 (ADR-4681 section 8): that audit also takes `attaches`, and the hub holds the task of a main session open from the
moment its device joins a terminal tunnel (`agent_hub.terminal.routes`); to an older hub a runner never says that git
holds a session's files (`agent_runner.contexts.rest.BOUND_API`). 3 (ADR-4681 section 8): the hub also takes the outbox
audit `session.rest` (`agent_hub.contexts.outbox`); a runner sends it only to a hub of at least this `api`
(`agent_runner.contexts.rest.takes`). 2 (ADR-072 addendum 2026-12-12): the hub also knows the restore outcome of a
checkpoint without workspace - audit `session.context_restored` with `workspace` `git` or `git_unsaved` and `unsaved`
(`agent_hub.contexts.outbox`); a runner names it so only to a hub of at least that `api`
(`agent_runner.contexts.restore.knows_git_states`). The rule `EXCLUDE` is `agent_hub.contexts.exclude.EXCLUDE`, a module
that imports nothing, so the guest's tests read it without the hub's database stack."""


def provide(request: StateRequest) -> Mapping[str, Any]:
    config = request.config
    return {
        "contexts": {
            "api": API,
            "max_object_bytes": config.context_max_object_bytes,
            "log_max_object_bytes": config.log_max_object_bytes,
            "exclude": {key: list(value) if isinstance(value, list) else value for key, value in EXCLUDE.items()},
        }
    }


SECTION = Section(("contexts",), provide)
