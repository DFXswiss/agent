"""The archive walks of the context checkpoints in a process of their own (HOT-40).

`archive.inspect` (the check of every checkpoint and restore), `gitpart.strip` (a checkpoint holds no workspace, ADR-072
addendum 2026-12-12) and `gitpart.expand` (a checkpoint sealed before, HOT-37) walk an archive member by member in
Python (`tarfile`), and the export request's body with the repositories' trees (`export_body`) decodes and encodes up
to 100 000 paths as JSON: seconds of CPU for a workspace with tens of thousands of files, tens of milliseconds for
the body. Run in a thread of the daemon, as before, they held the interpreter lock (GIL) the daemon's event loop needs
after every socket operation; with four checkpoints at once (`checkpoint.EXPORTS_AT_ONCE`) the loop got its turn only
every few seconds. Every task stood still meanwhile - also a transaction that held the outbox lock (reproduced: idle
in its transaction for 3.4 s while holding it; on the device 27 s), so every outbox writer of the daemon waited behind
it.

The trees a `github.checkout` or `github.commit` records (`pack_tree`, `commit_tree`) are encoded here for the same
reason.

They run in worker processes now (`spawn`: a fresh interpreter, no copy of the daemon's threads or connections). The
pool has `WORKERS` processes, is started at its first use and anew after a worker died (`BrokenProcessPool`: that
walk fails and its caller retries it as any failed checkpoint or restore). The worker gets paths, limits and plain
values and opens the files itself. The blob store of the checkpoints before 2026-12-12 (`gitpart.Blobs`, read only by
`expand`) is opened in the worker with the root, key and limit of the daemon's store; its shared file lock (`in_use`)
holds across processes, so the daemon's `evict` still removes nothing while a worker reads blobs. The archives are
scratch files sealed with the task's key (`sealfile`, ADR-776 section 2b); the worker gets the `Seal` of their
directory with its arguments and binds it for the walk.
"""

from __future__ import annotations

import asyncio
import functools
import json
import multiprocessing
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any

from agent_runner import sealfile
from agent_runner.contexts import archive, gitpart, gittree
from agent_runner.crypto.encoding import b64u_encode

WORKERS = 2

_pool: ProcessPoolExecutor | None = None


def _bind(path: Path, seal: sealfile.Seal | None) -> None:
    """Bind the scratch directory of `path` in this worker process to the seal the daemon bound it to (`sealfile`:
    the binding lives in a process's memory, so the worker gets it with its arguments, ADR-776 section 2b)."""
    if seal is not None:
        sealfile.bind(path.parent, seal)


def check_file(path: Path, limits: Any, seal: sealfile.Seal | None = None) -> archive.Context:
    """`archive.inspect` of a file (runs in the worker process)."""
    _bind(path, seal)
    try:
        with sealfile.open_read(path) as source:
            return archive.inspect(source, limits)
    finally:
        sealfile.unbind(path.parent)


def strip_file(
    source: Path,
    target: Path,
    *,
    references: Sequence[gitpart.Reference],
    trees: Mapping[str, bytes],
    limits: Any,
    count: bool = True,
    seal: sealfile.Seal | None = None,
    exclude: Mapping[str, Any] | None = None,
) -> gitpart.Stripping:
    """`gitpart.strip` (runs in the worker process); `trees` in their stored form (`gittree.encode`), decoded here;
    `exclude` the hub's rule for the archive of a guest without `CHECKPOINT-EXCLUDE`."""
    _bind(source, seal)
    try:
        plain = {directory: gittree.decode(packed) for directory, packed in trees.items()}
        return gitpart.strip(source, target, references, plain, limits, count=count, exclude=exclude)
    finally:
        sealfile.unbind(source.parent)


def export_body_of(
    trees: Sequence[tuple[str, bytes, str]],
    *,
    workspace_max_bytes: int,
    transcript_max_bytes: int,
    dirs_max: int,
    files_max: int,
    exclude: Mapping[str, Any] | None = None,
    executable: Mapping[str, bytes] | None = None,
    bits: bool = False,
) -> bytes | None:
    """The JSON body of the guest's export request with the `trees` (`(dir, stored tree, object format)` each, decoded
    here) and, for a guest with `CHECKPOINT-EXCLUDE`, the hub's rule `exclude` (ADR-072 addendum 2026-12-12) - built
    once, here, and sent as these bytes; None when the trees are above the request's limits (`dirs_max` directories,
    `files_max` paths in all). `executable` (a guest with `CONTEXT-TREE-MODES`): per directory whose modes are known its
    executable files in their stored form (`gittree.encode_executable`). With `bits` (a guest with `CONTEXT-MODE-BITS`)
    they go as one bit per path of the tree (`gittree.mode_bits`) and not by name, which repeats each path. Runs in the
    worker process: decoding and encoding up to 100 000 paths holds the interpreter lock for tens of milliseconds
    (module docstring)."""
    if len(trees) > dirs_max:
        return None
    found: list[dict[str, Any]] = []
    paths = 0
    for directory, packed, object_format in trees:
        files = gittree.decode(packed)
        paths += len(files)
        if paths > files_max:
            return None
        tree: dict[str, Any] = {"dir": directory, "files": files, "format": object_format}
        if executable is not None and directory in executable:
            named = gittree.decode(executable[directory])
            if bits:
                tree["executable_bits"] = b64u_encode(gittree.mode_bits(files, named))
            else:
                tree["executable"] = list(named)
        found.append(tree)
    body: dict[str, Any] = {
        "workspace_max_bytes": workspace_max_bytes,
        "transcript_max_bytes": transcript_max_bytes,
        "trees": found,
    }
    if exclude is not None:
        body["exclude"] = dict(exclude)
    return json.dumps(body, separators=(",", ":")).encode("utf-8")


def pack_tree_of(files: Mapping[str, str], executable: Iterable[str] | None) -> gittree.Packed:
    """A tree and its executable paths in their stored form (runs in the worker process)."""
    return gittree.encode(files), gittree.encode_executable(executable)


def commit_tree_of(
    files: bytes | Mapping[str, str],
    executable: bytes | Iterable[str] | None,
    entries: Sequence[Mapping[str, Any]],
    *,
    modes: bool,
) -> gittree.Packed:
    """`gittree.applied` on a tree given in its stored form or as GitHub lists it (runs in the worker process)."""
    tree = gittree.decode(files) if isinstance(files, bytes) else files
    named = gittree.decode(executable) if isinstance(executable, bytes) else executable
    return pack_tree_of(*gittree.applied(tree, named, entries, modes=modes))


def unreferenced_file(
    source: Path, target: Path, *, limits: Any, references: str | None = None, seal: sealfile.Seal | None = None
) -> None:
    """`gitpart.unreferenced` (runs in the worker process)."""
    _bind(source, seal)
    try:
        gitpart.unreferenced(source, target, limits, references)
    finally:
        sealfile.unbind(source.parent)


def expand_file(
    source: Path, target: Path, *, root: Path, key: bytes, limit: int, limits: Any, seal: sealfile.Seal | None = None
) -> gitpart.Expanded | None:
    """`gitpart.expand` with the daemon's blob store (runs in the worker process)."""
    _bind(source, seal)
    try:
        return gitpart.expand(source, target, gitpart.Blobs(root, key, limit), limits)
    finally:
        sealfile.unbind(source.parent)


def pool() -> ProcessPoolExecutor:
    global _pool  # noqa: PLW0603 - one pool per daemon process
    if _pool is None:
        _pool = ProcessPoolExecutor(max_workers=WORKERS, mp_context=multiprocessing.get_context("spawn"))
    return _pool


def shutdown() -> None:
    """End the worker processes (the daemon's stop, `contexts/shutdown.py`); the next walk starts them again."""
    global _pool
    found, _pool = _pool, None
    if found is not None:
        found.shutdown(wait=True, cancel_futures=True)


async def _run[T](work: Callable[..., T], *args: Any, **keywords: Any) -> T:
    global _pool  # noqa: PLW0603
    try:
        return await asyncio.get_running_loop().run_in_executor(pool(), functools.partial(work, *args, **keywords))
    except BrokenProcessPool:
        _pool = None
        raise


async def _run_again[T](work: Callable[..., T], *args: Any, **keywords: Any) -> T:
    """`_run` with a second try in a new pool: the checkout or commit this records already happened, so nobody makes
    it again for a worker that died."""
    try:
        return await _run(work, *args, **keywords)
    except BrokenProcessPool:
        return await _run(work, *args, **keywords)


async def pack_tree(files: Mapping[str, str], executable: Iterable[str] | None) -> gittree.Packed:
    """`pack_tree_of` in a worker process."""
    return await _run_again(pack_tree_of, dict(files), None if executable is None else frozenset(executable))


ENTRY_KEYS = ("path", "sha", "type", "mode")
"""What `gittree.applied` reads of a commit's entry; the rest stays here."""


async def commit_tree(
    files: bytes | Mapping[str, str],
    executable: bytes | Iterable[str] | None,
    entries: Iterable[Mapping[str, Any]],
    *,
    modes: bool,
) -> gittree.Packed:
    """`commit_tree_of` in a worker process."""
    made = [{key: entry[key] for key in ENTRY_KEYS if key in entry} for entry in entries]
    tree = files if isinstance(files, bytes) else dict(files)
    named = executable if executable is None or isinstance(executable, bytes) else frozenset(executable)
    return await _run_again(commit_tree_of, tree, named, made, modes=modes)


async def inspect(path: Path, limits: Any, *, seal: sealfile.Seal | None = None) -> archive.Context:
    """The checked context of the archive at `path` (module docstring); `seal` the seal of its directory."""
    return await _run(check_file, path, limits, seal)


async def strip(
    source: Path,
    target: Path,
    references: Sequence[gitpart.Reference],
    trees: Mapping[str, bytes],
    limits: Any,
    *,
    count: bool = True,
    seal: sealfile.Seal | None = None,
    exclude: Mapping[str, Any] | None = None,
) -> gitpart.Stripping:
    """`gitpart.strip` in a worker process (module docstring); `trees` in their stored form (`gittree.encode`: bytes,
    which the daemon hands over without walking them); `seal` the seal of the directory of both files; `exclude` the
    hub's rule for the archive of a guest without `CHECKPOINT-EXCLUDE` (ADR-072 addendum 2026-12-12)."""
    rule = None if exclude is None else dict(exclude)
    return await _run(
        strip_file, source, target, references=list(references), trees=dict(trees), limits=limits, count=count,
        seal=seal, exclude=rule,
    )  # fmt: skip


async def export_body(
    trees: Sequence[tuple[str, bytes, str]],
    *,
    workspace_max_bytes: int,
    transcript_max_bytes: int,
    dirs_max: int,
    files_max: int,
    exclude: Mapping[str, Any] | None = None,
    executable: Mapping[str, bytes] | None = None,
    bits: bool = False,
) -> bytes | None:
    """`export_body_of` in a worker process: the export request's body as bytes (with the hub's rule `exclude` and the
    `executable` files of the trees when given, as `bits` or by name), None above the request's limits."""
    rule = None if exclude is None else dict(exclude)
    modes = None if executable is None else dict(executable)
    return await _run(
        export_body_of, list(trees), workspace_max_bytes=workspace_max_bytes,
        transcript_max_bytes=transcript_max_bytes, dirs_max=dirs_max, files_max=files_max, exclude=rule,
        executable=modes, bits=bits,
    )  # fmt: skip


async def unreferenced(
    source: Path, target: Path, limits: Any, *, references: str | None = None, seal: sealfile.Seal | None = None
) -> None:
    """`gitpart.unreferenced` in a worker process (module docstring); `seal` the seal of the directory of both files,
    `references` the text of `gitpart.REFERENCES_FILE` (None: no such file)."""
    await _run(unreferenced_file, source, target, limits=limits, references=references, seal=seal)


async def expand(
    source: Path, target: Path, blobs: gitpart.Blobs, limits: Any, *, seal: sealfile.Seal | None = None
) -> gitpart.Expanded | None:
    """`gitpart.expand` in a worker process (module docstring); `seal` the seal of the directory of both files."""
    return await _run(
        expand_file, source, target, root=blobs.root, key=blobs.key, limit=blobs.limit, limits=limits, seal=seal
    )
