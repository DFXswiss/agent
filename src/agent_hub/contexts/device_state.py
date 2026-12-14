"""The section `contexts` of `GET /v1/device/state` (ADR-111, addendum "a refused checkpoint stores nothing"; ADR-072
addendum 2026-12-12; extension point `<area>/device_state.py:SECTION`).

`{"api": 2, "max_object_bytes", "log_max_object_bytes", "exclude"}`:

- the hub's limits of one checkpoint and of one log (`AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`,
  `AGENT_HUB_LOG_MAX_OBJECT_BYTES`). The section tells the runner that this hub accepts `size` in `PUT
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
  wherever the agent put them: what the export of handed-over files leaves out (`agent_guest.files`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import Section, StateRequest

API = 3
"""2 (ADR-072 addendum 2026-12-12): the hub also knows the restore outcome of a checkpoint without workspace - audit
`session.context_restored` with `workspace` `git` or `git_unsaved` and `unsaved` (`agent_hub.contexts.outbox`); a runner
names it so only to a hub of at least this `api` (`agent_runner.contexts.restore.knows_git_states`).
3 (ADR-111 addendum 2026-12-14, contracts/changes/CHECKPOINT-CONVERSATION.md): the commit of a checkpoint takes the
optional `conversation_id`; a runner sends it only to a hub of at least this `api` (an older hub refuses the unknown
field, `agent_runner.contexts.checkpoint.knows_conversations`)."""
EXCLUDE: Mapping[str, Any] = {
    "screenshot_dirs": [".browser/screenshots", ".workvm/screenshots"],
    "download_dir": ".browser/downloads",
    "picture_suffixes": [
        ".apng",
        ".avif",
        ".bmp",
        ".gif",
        ".heic",
        ".heif",
        ".ico",
        ".jpeg",
        ".jpg",
        ".png",
        ".svg",
        ".tif",
        ".tiff",
        ".webp",
    ],
    "screenshot_tools": ["browser_screenshot", "workvm_browse"],
    "image_placeholder": "[image not stored: the hub stores no pictures]",
}
"""The rule of what an export into the hub's storage leaves out (module docstring)."""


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
