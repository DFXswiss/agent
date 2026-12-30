"""`workvm_sync` with direction `from_run`: the kept result files of a test run into the workspace of a session of its
task (ADR-4574; docs/platform/spec/13-work-vm.md sections 3 and 12.2c).

The files lie on this device already (`resultfiles.Kept`, ADR-2488), so no VM is used and none starts. `Kept.take`
decides whether the run is one of the session's task and still kept. The files below the named folder go back to the
paths they had in the run, by the same merge and the same guest import as the files of a work VM (`from_vm`): `.git` and
protected names never arrive, no link is created, the limits of the import hold, a file keeps the mode of the workspace
file at its path and is not executable without one. Unlike `from_vm` a file Git ignores arrives, because the run named
it, and a workspace file the run does not have stays: `deleted` counts only one that lies where the run has a folder, or
the reverse.

As with `from_vm` the import replaces the whole folder with the merged one, and the merge knows only what the guest
exported. So what an export leaves out is gone from the folder afterwards, and neither `deleted` nor `skipped` counts
it: links, special files, entries the guest cannot read, `.git`, protected names, names that are no valid path and empty
folders. A change the session makes in the folder between the export and the import is lost as well.

The content is data: nothing here reads or runs it. What is missing below the folder is in the answer; a run whose files
are not here, and a folder without files, are the tool error `not_found` with the reason. A call that takes longer than
the session waits for it is answered `timeout` by the guest: it goes on, but its answer with `missing` does not arrive.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_runner import bulkio
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import resources, resultfiles, sync
from agent_runner.workvm.manager import CallFailed, Deps, export_for_merge, import_directory

TOOL = "workvm_sync"
DIRECTION = "from_run"
NEEDS = (
    "from_run needs run_id, a test.run of this task that named files, and path, a folder of the workspace that holds"
    " them."
)
ONLY = "run_id goes with direction from_run only."
PATH = "path must be a folder inside the workspace: relative, without an empty, . or .. segment and outside .git."
TOO_LARGE = "The folder would be larger than the platform accepts (512 MiB, 100000 entries)."


def asked(tool: str, arguments: Mapping[str, Any]) -> bool:
    """Whether a call is for this module: it names the direction or a run."""
    return tool == TOOL and (arguments.get("direction") == DIRECTION or "run_id" in arguments)


def _checked(arguments: Mapping[str, Any]) -> tuple[str, str]:
    """The run and the folder of a call; `CallFailed` `params_invalid` for a call that does not name both rightly."""
    if arguments.get("direction") != DIRECTION:
        raise CallFailed("params_invalid", ONLY)
    run_id, path = arguments.get("run_id"), arguments.get("path")
    if run_id is None or path is None:
        raise CallFailed("params_invalid", NEEDS)
    try:
        (root,) = resultfiles.clean([str(path)])
    except ValueError:
        raise CallFailed("params_invalid", PATH) from None
    return str(run_id), root


def _absent(run_id: str) -> CallFailed:
    return CallFailed(
        "not_found",
        f"No result files of {run_id} are kept here for this task: the run named no files, their time is over"
        " (kept_until of its result), it belongs to another task, or its session ran on another device."
        " Run it again with files.",
    )


def _nothing(run_id: str, root: str, below: resultfiles.Below) -> CallFailed:
    """Why no file of the run lies below the folder."""
    if below.reason is not None:
        why = f"none of its files was kept ({below.reason})."
    elif below.is_file:
        why = "that is a file: name the folder that holds it."
    elif below.missing:
        why = f"the run found nothing there ({len(below.missing)} missing)."
    else:
        why = "the files of its result name the paths it kept."
    message = f"{run_id} kept no file below the folder you named: {why} Folder: {root}"
    return CallFailed("not_found", resources.printable(message))


async def bring(
    deps: Deps, files: resultfiles.Kept, env: Any, session: LocalSession, arguments: Mapping[str, Any]
) -> dict[str, Any]:
    """The result of the call (`mcp/objects.json#/$defs/output_workvm_sync`); `CallFailed` for a tool error."""
    run_id, root = _checked(arguments)
    async with bulkio.scratch_dir(deps.scratch, session.task_id) as scratch:
        names = ("run.tar", "pack.tar", "ws.tar", "merged.tar")
        archive, packed, workspace, merged = (Path(scratch) / name for name in names)
        if await files.take(session.task_id, run_id, archive) is None:
            raise _absent(run_id)
        try:
            below = await bulkio.run(resultfiles.pack_below, archive, root, packed)
        except (RunnerError, CryptoError, OSError) as error:  # damaged: absent, as for a later run (`merge`)
            deps.log(f"runner.workvm run_files_unreadable run_id={run_id} error={type(error).__name__}")
            raise _absent(run_id) from None
        if not below.count:
            raise _nothing(run_id, root, below)
        await export_for_merge(env, session, root, workspace)
        try:
            outcome = await bulkio.run(sync.merge_from_vm, workspace, packed, None, merged)
        except RunnerError as error:
            if error.code != sync.TOO_LARGE:
                raise
            raise CallFailed("unavailable", TOO_LARGE) from None
        await import_directory(env, session, root, merged)
    deps.log(f"runner.workvm run_files run_id={run_id} files={outcome.files} bytes={outcome.bytes}")
    return {
        "direction": DIRECTION,
        "path": root,
        "files": outcome.files,
        "bytes": outcome.bytes,
        "deleted": outcome.deleted,
        "skipped": outcome.skipped,
        **below.answer(),
    }
