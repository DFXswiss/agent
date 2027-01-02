"""The result files of a run in a disposable VM (ADR-2488; docs/platform/spec/13-work-vm.md section 12.2c).

A `test.run` names files and folders of `/workspace` (`files`). After its command, before its VM goes, they are taken
out of the VM and kept for a while; a later run of the same task names the run (`files_from`) and finds them in its own
VM. So the parts of a split suite run apart and one last run combines their coverage. This module knows nothing of
`TestRuns`: a CI check can take and keep files the same way.

**Policy** (`of`). The hub names the limits and the time in the device state (`test_run_files`,
`agent_hub.sessions.run_files`) while its switch is on: files and bytes of one run, bytes of one task and of
all tasks on this device, seconds until they go. The runner has none of its own (rule E-76): without the field no run
takes files, a value in another form is `PolicyMissing` and the run is refused visibly.

**Out of the VM** (`collect`). `workvm-job collect` packs exactly the named paths (also git-ignored ones, never through
a link). The VM's root is the session, so its answer is untrusted: `build` checks the pack (`sync.read_pack`), refuses a
file nobody asked for, counts again and hashes every file itself.

**The archive of a run** (`build`). A tar in the form of a workspace export (`sync.write_export`): `run.json` - the
run's state and exit code, what was asked, every file with size and SHA-256, everything that is missing, and why nothing
was taken (`REASONS`) - and the files below `files/`. A run that asked for files always gets one, also when none was
there: a later run then sees that a part is absent. All or nothing: beyond a limit no file is taken, never a part of
them. What is left out counts as a file for the limit, and the list itself has one (`LIST_BYTES`): an untrusted VM never
decides how much this daemon holds.

**Kept** (`Kept`). One sealed file per run in `<runner home>/run-files` (next to `tmp`, which a daemon start empties),
sealed with the task's key and named by the task, so the task's wipe removes it and no copy opens afterwards
(`taskwipe`, `sealfile`); the row in `runner.test_run_files` holds sizes and times, no path. It stays on the device of
the run's session; the hub gets no copy, also no sealed one (owner decision of 2026-12-12). `sweep` removes what is past
its time.

**Into a later run** (`merge`). The archives are put into the exported workspace before it goes to the VM, below
`FOLDER`: `<run>/<path>` for every file and `runs.json` for every named run, also one that is not here (`present`
false). So a run on another device gets them on the path of the workspace itself. The folder is the platform's: what the
workspace holds there is left out, so an old copy never passes for a result.

**Into the workspace** (`pack_below`, ADR-4574). `workvm_sync` `from_run` (`workvm.runfiles`) brings the files below one
folder back to the paths they had in the run.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from agent_runner import bulkio, sealfile
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.identity import ensure_private_dir
from agent_runner.workvm import jobs, sync

FIELD = "test_run_files"
"""The field of the device state that names the hub's policy (`agent_hub.sessions.run_files`)."""
KEYS = ("max_files", "max_bytes", "task_bytes", "device_bytes", "keep_seconds")
"""The keys of that policy, each a positive integer."""
FOLDER = ".test-runs"
"""The folder of `/workspace` that holds the files of earlier runs."""
RUNS_FILE = "runs.json"
RUN_FILE = "run.json"
FILES = "files/"
DIRECTORY = "run-files"
LIMIT = "limit"
TASK_LIMIT = "task_limit"
NOT_COLLECTED = "not_collected"
NOT_KEPT = "not_kept"
REASONS = (LIMIT, TASK_LIMIT, NOT_COLLECTED, NOT_KEPT)
"""Why no file of a run is kept: more than the hub's limits of one run; more than the hub gives the task; the files
could not be taken out of the VM (the command never ran, was cancelled, the VM did not answer or its life was over);
this device could not store them or holds its most already."""
COLLECT_SECONDS = 600.0
"""How long the VM may take to hand the files over (a transfer, as the workspace mirror's); a lifetime cuts it."""
ENTRY_BYTES = 16 * 1024
"""What a file may cost in the pack beside its content (tar headers, its path in the manifest)."""
LISTED = 100
LISTED_BYTES = 16 * 1024
"""A result lists at most this many entries and bytes of paths per list; the counts and `run.json` are complete."""
LIST_BYTES = 2 * 1024 * 1024
"""The most the names of an archive may take in `run.json`: a later run reads up to 32 of them at once."""
ROW_BYTES = 256
"""What a file may take in `run.json` beside its name."""
PATH_MAX = 4000
"""The longest path taken: below `FOLDER` it is still a path the workspace mirror accepts (`sync.MAX_PATH`)."""
PLAIN_MODE = "100644"
MISSING = (
    "decision_missing test_run_files: the platform's limits of result files are unreadable on this device, so no test"
    " run with files or files_from starts now. Try again in a minute; when it stays, tell the person."
)
NOT_OFFERED = "The platform does not offer result files of test runs here yet: run without files and files_from."
OLD_HELPER = (
    "The test VM runs a work image from before result files (ADR-2488); the command did not run. Run it again once the"
    " device has built the current work image, or without files."
)
_NAME_RE = re.compile(r"^[0-9a-f-]{36}\.(tr-[0-9a-f]{12})\.tar$")


class PolicyMissing(Exception):
    """The device state names the policy in a form the runner cannot apply (rule E-76, ADR-820 sections 4 and 5)."""


class Full(Exception):
    """The files of the run would exceed what the hub gives one task (`Policy.task_bytes`, the reason `task_limit`) or
    this device (`Policy.device_bytes`, `not_kept`)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Policy:
    """The hub's limits of result files (module docstring)."""

    max_files: int
    max_bytes: int
    task_bytes: int
    device_bytes: int
    keep_seconds: int


def of(desired: Mapping[str, Any] | None) -> Policy | None:
    """The policy the device state names; None while it names none (the switch off, an older hub, no state yet);
    `PolicyMissing` for anything but an object of exactly `KEYS`, each a positive integer."""
    found = (desired or {}).get(FIELD)
    if found is None:
        return None
    if not isinstance(found, Mapping) or set(found) != set(KEYS):
        raise PolicyMissing("no object of " + ", ".join(KEYS))
    values = [found[key] for key in KEYS]
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in values):
        raise PolicyMissing("a value is no positive integer")
    return Policy(*values)


@dataclass(frozen=True)
class Ask:
    """The files and folders a run hands over, with the hub's limits of one run."""

    paths: tuple[str, ...]
    max_files: int
    max_bytes: int

    def wire(self) -> dict[str, object]:
        """The form of the order of a placed run (`runplace.seal.check_order`)."""
        return {"paths": list(self.paths), "max_files": self.max_files, "max_bytes": self.max_bytes}


def ask_of(value: Mapping[str, Any] | None) -> Ask | None:
    """`Ask.wire` read back."""
    return None if value is None else Ask(tuple(value["paths"]), int(value["max_files"]), int(value["max_bytes"]))


def clean(paths: Sequence[str]) -> tuple[str, ...]:
    """The paths a run names, without a trailing slash, each once; `ValueError` naming one that is no path inside
    `/workspace` (absolute, an empty, `.` or `..` segment, a control character, inside `.git`)."""
    found: dict[str, None] = {}
    for path in paths:
        plain = path.removesuffix("/")
        if not sync.valid_path(plain) or sync.is_git(plain):
            raise ValueError(path)
        found[plain] = None
    return tuple(found)


def _covers(asked: str, path: str) -> bool:
    return path == asked or path.startswith(asked + "/")


# -- out of the VM ---------------------------------------------------------------------------------------------------


async def collect(shell: jobs.Shell, ask: Ask, packed: Path) -> str | None:
    """Pack the files in the VM and bring the pack to `packed`; None, or the reason (`REASONS`) why there is none."""
    result = await shell(
        jobs.collect_argv(ask.max_files, ask.max_bytes),
        stdin=json.dumps(list(ask.paths)).encode("utf-8"),
        timeout=COLLECT_SECONDS,
        limit=ask.max_bytes + (ask.max_files + 64) * ENTRY_BYTES,
        out=packed,
    )
    if result.returncode == jobs.PACK_TOO_LARGE or result.truncated:
        return LIMIT
    return None if result.returncode == 0 else NOT_COLLECTED


def _hold(ask: Ask, files: Collection[str], size: int, left_out: Collection[str]) -> None:
    """Hold what a VM or another device handed over to what the run asked for and the hub's limits (`RunnerError`):
    `files` with `size` bytes together, and the entries that were left out."""
    if len(files) + len(left_out) > ask.max_files or size > ask.max_bytes:  # first: it bounds the comparisons below
        raise RunnerError(sync.TOO_LARGE, "size_exceeded")
    if any(not any(_covers(asked, path) for asked in ask.paths) for path in files):
        raise RunnerError(sync.INVALID, "path_invalid")
    if sum(len(json.dumps(path)) for path in (*files, *left_out)) > LIST_BYTES:
        raise RunnerError(sync.TOO_LARGE, "size_exceeded")


def _checked(packed: Path, ask: Ask) -> tuple[dict[str, tuple[int, str, int]], list[str]]:
    """The files of a pack and what is missing; `RunnerError` for a pack that breaks the form or the limits."""
    pack = sync.read_pack(packed)
    long = [path for path in pack.files if len(path) > PATH_MAX]
    files = {path: found for path, found in pack.files.items() if path not in long}
    absent = [asked for asked in ask.paths if not any(_covers(asked, path) for path in files)]
    left_out = sorted({*(path.removesuffix("/") for path in pack.left_out), *long} - set(absent))
    _hold(ask, pack.files, sum(size for size, _sha, _at in pack.files.values()), set(left_out) - set(long))
    return files, absent + left_out


def build(
    out: Path, ask: Ask, *, state: str, exit_code: int | None, packed: Path | None = None, reason: str | None = None
) -> None:
    """Write the archive of a run (module docstring) from its checked pack; with `reason`, or when the pack is refused,
    it holds no file and everything asked is missing. File work: call it in the bulk-file pool."""
    files: dict[str, tuple[int, str, int]] = {}
    missing = list(ask.paths)
    if reason is None:
        assert packed is not None
        try:
            files, missing = _checked(packed, ask)
        except (RunnerError, CryptoError, OSError) as error:
            reason = LIMIT if isinstance(error, RunnerError) and error.code == sync.TOO_LARGE else NOT_COLLECTED
    listed = [{"path": path, "bytes": size, "sha256": sha} for path, (size, sha, _at) in sorted(files.items())]
    run = {
        "state": state,
        "exit_code": exit_code,
        "reason": reason,
        "asked": list(ask.paths),
        "files": listed,
        "missing": missing,
    }
    pieces = [sync.piece(RUN_FILE, json.dumps(run, sort_keys=True).encode("utf-8"), mode=PLAIN_MODE)]
    for path, (size, sha, offset) in sorted(files.items()):
        assert packed is not None
        pieces.append(sync.Piece(FILES + path, sync.FileEntry(size, sha, PLAIN_MODE), packed, offset))
    sync.write_export(out, pieces)


def read(archive: Path) -> dict[str, Any]:
    """The `run.json` of an archive, whose every member is checked (`RunnerError` for one that breaks the form)."""
    export = sync.read_export(archive)
    entry = export.manifest.get(RUN_FILE)
    if entry is None or entry.size > 2 * LIST_BYTES + len(export.manifest) * ROW_BYTES:
        raise RunnerError(sync.INVALID, "manifest_invalid")
    try:
        run = json.loads(sync.read_files(archive, [RUN_FILE], entry.size)[RUN_FILE])
        listed = {FILES + str(item["path"]): (item["bytes"], item["sha256"]) for item in run["files"]}
        whole = isinstance(run["missing"], list) and run["reason"] in (None, *REASONS)
        kept = {key: run[key] for key in ("state", "exit_code", "reason", "asked", "missing")}
    except (ValueError, KeyError, TypeError):
        raise RunnerError(sync.INVALID, "manifest_invalid") from None
    held = {path: (item.size, item.sha256) for path, item in export.manifest.items() if path != RUN_FILE}
    if listed != held or not whole:
        raise RunnerError(sync.INVALID, "manifest_invalid")
    # only the keys `build` writes, the list anew from the checked members: a repeated entry or a further key of another
    # device goes no further
    files = [{"path": path.removeprefix(FILES), "bytes": size, "sha256": sha} for path, (size, sha) in held.items()]
    return {**kept, "files": files}


def archive_bytes(ask: Ask) -> int:
    """The most an archive of the files `ask` names takes: their bytes, every entry's place in the tar and its lists
    of names. What another device offers beyond it is not taken (`runplace.source`)."""
    return ask.max_bytes + (ask.max_files + 64) * ENTRY_BYTES + 2 * LIST_BYTES


def _verify(run: Mapping[str, Any], ask: Ask) -> None:
    """Hold an archive, which another device may have made, to what this run asked for and the hub's limits, as the
    device that made it did (`_hold`)."""
    if run.get("asked") != list(ask.paths) or not all(isinstance(path, str) for path in run["missing"]):
        raise RunnerError(sync.INVALID, "manifest_invalid")
    size = sum(int(item["bytes"]) for item in run["files"])
    _hold(ask, [str(item["path"]) for item in run["files"]], size, set(run["missing"]) - set(ask.paths))


# -- the result of the operation -------------------------------------------------------------------------------------


def _bounded(items: Sequence[Any]) -> list[Any]:
    """The first items of a list, at most `LISTED` and `LISTED_BYTES`."""
    found, size = [], 0
    for item in items[:LISTED]:
        size += len(json.dumps(item))
        if size > LISTED_BYTES:
            break
        found.append(item)
    return found


def body(run: Mapping[str, Any], kept_until: datetime | None) -> dict[str, Any]:
    """The `files` of a run's result (`contracts/ops/objects.json#/$defs/test_run_files`)."""
    return {
        "count": len(run["files"]),
        "bytes": sum(int(item["bytes"]) for item in run["files"]),
        "entries": _bounded(run["files"]),
        "missing": _bounded(run["missing"]),
        "missing_count": len(run["missing"]),
        "reason": run["reason"],
        "kept_until": None if kept_until is None else format_time(kept_until),
    }


def nothing(ask: Ask, reason: str) -> dict[str, Any]:
    """The `files` of a run that kept nothing, not even its archive."""
    return body({"files": [], "missing": list(ask.paths), "reason": reason}, None)


# -- into a later run ------------------------------------------------------------------------------------------------


def _given(listed: Mapping[str, Any]) -> dict[str, Any]:
    """The item of `files_from` for a run as `RUNS_FILE` lists it."""
    present = bool(listed["present"])
    return {
        "run_id": str(listed["run_id"]),
        "present": present,
        "count": len(listed["files"]) if present else 0,
        "missing_count": len(listed["missing"]) if present else 0,
        "reason": listed["reason"] if present else None,
    }


def merged(export: Path, runs: Sequence[str]) -> list[dict[str, Any]] | None:
    """What `merge` answered when it wrote the export for `runs`, read back from its list; None for an export without
    the list of exactly these runs. File work."""
    path = f"{FOLDER}/{RUNS_FILE}"
    data = sync.read_files(export, [path], sync.MAX_BYTES).get(path)
    try:
        given = [] if data is None else [_given(listed) for listed in json.loads(data)["runs"]]
    except (KeyError, TypeError, ValueError):
        return None
    return given if [item["run_id"] for item in given] == list(runs) else None


def merge(export: Path, runs: Sequence[tuple[str, Path | None]], out: Path) -> list[dict[str, Any]]:
    """Write the workspace export `export` with the archives of `runs` below `FOLDER` to `out` (module docstring); the
    `files_from` of the result, one item per named run. An archive that breaks the form counts as not present.
    `RunnerError` (`sync.TOO_LARGE`) when the whole is more than a workspace may hold. File work."""
    workspace, offsets = sync.scan_export(export)
    modes = all(entry.mode is not None for entry in workspace.manifest.values())
    mode = PLAIN_MODE if modes else None  # every file of an export names its mode, or none does
    pieces = [
        sync.Piece(path, entry, export, offsets[path])
        for path, entry in workspace.manifest.items()
        if not _covers(FOLDER, path)
    ]
    listing, given = [], []
    for run_id, archive in runs:
        run = None
        if archive is not None:
            with contextlib.suppress(RunnerError, CryptoError, OSError):
                run = read(archive)
        if run is None or archive is None:
            listing.append({"run_id": run_id, "present": False})
            given.append(_given(listing[-1]))
            continue
        held, at = sync.scan_export(archive)
        for path, entry in held.manifest.items():
            if path != RUN_FILE:
                target = f"{FOLDER}/{run_id}/{path.removeprefix(FILES)}"
                pieces.append(sync.Piece(target, sync.FileEntry(entry.size, entry.sha256, mode), archive, at[path]))
        listing.append({**run, "run_id": run_id, "present": True})
        given.append(_given(listing[-1]))
    runs_file = json.dumps({"runs": listing}, sort_keys=True, indent=1).encode("utf-8")
    pieces.append(sync.piece(f"{FOLDER}/{RUNS_FILE}", runs_file, mode=mode))
    sync.write_export(out, pieces, skipped=workspace.skipped, excluded=workspace.excluded)
    return given


# -- into the workspace ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Below:
    """What a run kept below one folder (`pack_below`)."""

    count: int
    missing: list[str]
    """What is missing below the folder, or a missing folder that holds it."""
    reason: str | None
    is_file: bool
    """The path is itself a kept file and no folder."""

    def answer(self) -> dict[str, Any]:
        """The fields of the tool's answer: the first missing paths (`_bounded`) and the count of all."""
        return {"missing": _bounded(self.missing), "missing_count": len(self.missing)}


def pack_below(archive: Path, root: str, out: Path) -> Below:
    """Write the files an archive holds below the folder `root`, relative to it, as a pack (`sync.write_pack`) to `out`;
    nothing is written when there is none. `RunnerError` for an archive that breaks the form. File work."""
    run = read(archive)
    held, at = sync.scan_export(archive)
    head = f"{FILES}{root}/"
    pieces = [
        sync.Piece(path.removeprefix(head), entry, archive, at[path])
        for path, entry in held.manifest.items()
        if path.startswith(head)
    ]
    if pieces:
        sync.write_pack(out, pieces)
    missing = [str(path) for path in run["missing"] if _covers(root, str(path)) or _covers(str(path), root)]
    return Below(len(pieces), missing, run["reason"], FILES + root in held.manifest)


# -- kept on the device ----------------------------------------------------------------------------------------------


def directory(tmp_dir: Path) -> Path:
    """`<runner home>/run-files`: next to `tmp`, not emptied at a daemon start."""
    return Path(tmp_dir).parent / DIRECTORY


def run_of(name: str) -> str | None:
    """The run a kept archive belongs to; None for a file of another kind."""
    found = _NAME_RE.fullmatch(name)
    return None if found is None else found.group(1)


def _copy(source: Path, target: Path, *, opened: sealfile.Seal | None = None, sealed: str | None = None) -> None:
    """Copy a sealed file: read with `opened` (else the seal of its directory), written with the key of the task
    `sealed` (else the seal of its directory)."""
    reader = sealfile.open_read(source) if opened is None else sealfile.open_read(source, opened)
    with reader:
        writer = (
            sealfile.open_write(target) if sealed is None else sealfile.open_write(target, sealfile.task_seal(sealed))
        )
        with writer:
            while chunk := reader.read(sync.CHUNK):
                writer.write(chunk)


@dataclass
class Kept:
    """The archives of the runs of this device's sessions (module docstring)."""

    directory: Path
    db: Any
    now: Callable[[], datetime]
    log: Callable[[str], None]
    policy: Callable[[], Policy | None]
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    """One archive is stored or swept at a time, so the sum of a task holds and no half-written file is swept."""

    def path(self, task_id: str, run_id: str) -> Path:
        return self.directory / f"{task_id}.{run_id}.tar"

    async def keep(
        self, archive: Path, ask: Ask, policy: Policy, *, task_id: str, run_id: str, state: str, exit_code: int | None
    ) -> dict[str, Any]:
        """Keep the archive of a run and answer the `files` of its result. Never raises: a run whose archive is absent
        or broken, holds what the run did not ask for, does not fit into its task or cannot be stored is told with its
        reason (`REASONS`). An archive this device keeps of the run already is the answer and stays as it is
        (`_kept_before`)."""

        async def empty(reason: str) -> dict[str, Any]:
            await bulkio.run(build, archive, ask, state=state, exit_code=exit_code, reason=reason)
            return await bulkio.run(read, archive)

        try:
            before = await self._kept_before(archive.with_name(f"{run_id}.kept"), task_id, run_id)
            if before is not None:
                return before
            try:
                run = await bulkio.run(read, archive)
                await bulkio.run(_verify, run, ask)
            except (RunnerError, CryptoError, OSError):
                run = await empty(NOT_COLLECTED)
            try:
                until = await self._store(archive, policy, task_id, run_id)
            except Full as full:
                run = await empty(full.reason)
                until = await self._store(archive, policy, task_id, run_id, always=True)
        except Exception as error:  # the disk or the store: the run's outcome stands, its files are gone
            self.log(f"runner.testrun files_not_kept run_id={run_id} error={type(error).__name__}")
            return nothing(ask, NOT_KEPT)
        found = body(run, until)
        self.log(
            f"runner.testrun files_kept run_id={run_id} files={found['count']} bytes={found['bytes']}"
            f" missing={found['missing_count']} reason={found['reason']}"
        )
        return found

    async def _kept_before(self, out: Path, task_id: str, run_id: str) -> dict[str, Any] | None:
        """The `files` of a run whose archive a runner kept that was cut off before the run's result was; None without
        one. A second archive of the run would replace that one, and its row fails, so it is never stored. One that
        cannot be read raises, and stays."""
        async with self.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT kept_until FROM runner.test_run_files WHERE run_id = %s AND task_id = %s", (run_id, task_id)
            )
            row = await cursor.fetchone()
        if row is None:
            return None
        await bulkio.run(self._open, task_id, run_id, out)
        return body(await bulkio.run(read, out), row[0])

    async def _store(
        self, archive: Path, policy: Policy, task_id: str, run_id: str, *, always: bool = False
    ) -> datetime:
        """Store the archive and its row; `Full` when the task's archives would exceed `task_bytes` or the device's
        `device_bytes`, where the parts that wait for the device of their session count too (`_parts_bytes`; `always`:
        an archive without files, which only says so)."""
        size = await bulkio.run(sealfile.plain_size, archive)
        target = self.path(task_id, run_id)
        async with self.lock:
            now = self.now()
            until = now + timedelta(seconds=policy.keep_seconds)
            async with self.db.connection() as conn:
                cursor = await conn.execute(
                    "SELECT coalesce(sum(bytes) FILTER (WHERE task_id = %s), 0)::bigint,"
                    " coalesce(sum(bytes), 0)::bigint FROM runner.test_run_files",
                    (task_id,),
                )
                of_task, of_device = await cursor.fetchone()
            if of_task + size > policy.task_bytes and not always:
                raise Full(TASK_LIMIT)
            waiting = await bulkio.run(_parts_bytes, self.directory)
            if of_device + waiting + size > policy.device_bytes and not always:
                raise Full(NOT_KEPT)
            try:
                await bulkio.run(ensure_private_dir, self.directory)
                await bulkio.run(_copy, archive, target, sealed=task_id)
                async with self.db.connection() as conn:
                    await conn.execute(
                        "INSERT INTO runner.test_run_files (run_id, task_id, bytes, kept_at, kept_until)"
                        " VALUES (%s, %s, %s, %s, %s)",
                        (run_id, task_id, size, now, until),
                    )
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(target)
                raise
        return until

    async def take(self, task_id: str, run_id: str, out: Path) -> Path | None:
        """The archive of an earlier run of the same task, copied to `out`; None when this device keeps none: the run is
        unknown here, another task's, named no files, past its time, or ran in a session on another device."""
        async with self.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT 1 FROM runner.test_run_files WHERE run_id = %s AND task_id = %s AND kept_until > %s",
                (run_id, task_id, self.now()),
            )
            known = await cursor.fetchone() is not None
        if not known:
            return None
        try:
            await bulkio.run(self._open, task_id, run_id, out)
        except (CryptoError, OSError) as error:  # swept or wiped meanwhile, or damaged: absent, and said so
            self.log(f"runner.testrun files_unreadable run_id={run_id} error={type(error).__name__}")
            return None
        return out

    def _open(self, task_id: str, run_id: str, out: Path) -> None:
        _copy(self.path(task_id, run_id), out, opened=sealfile.task_seal(task_id))

    async def sweep(self) -> int:
        """Remove every archive past its time, and every file without a row (a store that a restart cut); how many
        files went."""
        async with self.lock:
            async with self.db.connection() as conn:
                await conn.execute("DELETE FROM runner.test_run_files WHERE kept_until <= %s", (self.now(),))
                cursor = await conn.execute("SELECT run_id FROM runner.test_run_files")
                kept = frozenset(str(row[0]) for row in await cursor.fetchall())
            gone = await bulkio.run(_remove_others, self.directory, kept)
        if gone:
            self.log(f"runner.testrun files_swept files={gone}")
        return gone


def _parts_bytes(root: Path) -> int:
    """The bytes of the parts placed runs keep below `root` until their source took them (`runplace.target`)."""
    size = 0
    for path in root.glob("*.parts"):
        with contextlib.suppress(FileNotFoundError):  # taken meanwhile
            size += path.stat().st_size
    return size


def _remove_others(root: Path, kept: frozenset[str]) -> int:
    """Remove the archives below `root` whose run is not in `kept`; how many. The parts a placed run offers
    (`runplace.target`) are not archives and stay."""
    try:
        names = os.listdir(root)
    except FileNotFoundError:
        return 0
    gone = [name for name in names if (found := _NAME_RE.fullmatch(name)) and found.group(1) not in kept]
    for name in gone:
        with contextlib.suppress(FileNotFoundError):  # the task's wipe was faster
            os.unlink(root / name)
    return len(gone)
