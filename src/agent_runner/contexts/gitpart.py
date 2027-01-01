"""A checkpoint holds no workspace: the hub stores no copies of code (rule E-67, owner decision of 2026-12-12; ADR-072
addendum 2026-12-12, ADR-111 section 1).

A context archive (ADR-072 section 2) carries the conversation - `context.json` and `transcript/...` - and, as its
second member, `git.json`: the pure reference of the session's repositories, `{"v": 2, "repos": [{"dir", "repo",
"branch", "commit", "head"}]}` (`Reference`). `commit` is the newest commit of the directory that reached a branch
(`branch`, null when the directory was checked out at a commit), `head` the newest commit made from the directory with
`github.commit` after it that no push has moved a branch to yet (null when there is none): GitHub holds that commit,
but no branch names it. No file content, no blob list. The code comes back from git: the restored session checks out
`branch` with `github.checkout` (`agent_runner.contexts.restore`).

`strip` writes the archive the guest exported again, as it is sealed and uploaded (`checkpoint`):

- without any `work/` member: a guest with the change `CONTEXT-NO-WORKSPACE` exports none; an older guest still does,
  and every one of its workspace members is left out here, so the rule holds at once for every VM, without a switch;
- without `HISTORY` (`transcript/file-history/`, everything below it): Claude Code's copies of the files its agent
  edited (ADR-072 addendum 2026-12-08), which an older guest still exports;
- with `context.json` rewritten for such an older archive (`workspace` `none`, the measured `workspace_files` and
  `workspace_bytes`, and `unsaved`), and with `git.json` v2 of the runner's references (`gittree.tips`, each made a
  `Reference` by `checkpoint._reference`) in place of whatever the guest sent at that position;
- for a guest without `CHECKPOINT-EXCLUDE`, given the hub's rule (`exclude`, `contexts.exclude` of the desired state,
  ADR-072 addendum 2026-12-12: the hub stores no pictures), with every picture of the lines of a conversation file
  (`transcript/**.jsonl`) replaced by the rule's `image_placeholder` (`agent_guest.transcript.without_pictures`) and
  the transcript's other files - tool results saved in the companion directory, todo lists - without pictures
  (`_add_companion`: a picture suffix of the rule leaves the file out, its picture objects and data URLs become the
  placeholder), as a guest with the change does at its export. The runner applies the hub's rule only; the
  checkpoint waits without it (`checkpoint`).

What a checkpoint does not hold is lost when the VM is lost, unless git holds it. `Unsaved` names it - paths and counts,
never content (`unsaved` of `context.json`, at most `UNSAVED_PATHS` paths): `changed`, the files of a repository
directory whose content is not the blob of their path in the directory's newest commit (`head`, else `commit`) or that
git does not track (untracked rebuildable directories of `REBUILDABLE` - `node_modules`, `.venv`, ... - excepted);
`deleted`, the paths of that commit the directory no longer has; `outside`, every file outside a repository directory
(notes, build output, `.env`, ...; the bundles of `github.bundle` and rebuildable directories excepted: GitHub holds the
bundles' commits and a restore names each to fetch again, `archive.Context.bundles`). A guest with the change computes
it itself from the trees the runner sends with the export (`trees`); for an older guest `strip` computes it from the
archive's workspace members before it leaves them out. A guest with `CONTEXT-TREE-MODES` also counts a changed execute
bit or file type, where the runner knows the commit's modes (`gittree`, `executable`). `strip` and an older guest do
not, so their clean workspace is no proof for the session's rest (`checkpoint`, ADR-4681 section 8).

`expand` and `Blobs` serve only checkpoints sealed before 2026-12-12 (`git.json` v1, which carried the changed files of
the workspace and named the committed ones by blob): nothing stored is changed or deleted (rule E-66), and such a
checkpoint is restored as before. No new blob is written: the device's store only ages out (`Blobs.evict`). `expand`
writes the archive's files and, for every repository, the commit's files that the archive does not hold and the
workspace had not deleted, from the device's encrypted copies (`Blobs`). A repository with a blob the device does not
hold or cannot read is not guessed: its changes are put below `restore-pending/<dir>/` (and its deleted paths into
`restore-pending/<dir>.deleted`), and the restore names the commit to check out (`Expanded.pending`).

Both functions are synchronous and read the archive more than once; the caller runs them in a worker process.
`Stripping` carries the measurement of a checkpoint: what the workspace held and what was left out.
"""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import tarfile
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, Any, BinaryIO, cast

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from agent_guest.transcript import (
    COMPANION_CLEAN_MAX,
    companion_marked,
    companion_without_pictures,
    without_pictures,
)
from agent_runner import sealfile
from agent_runner.contexts.gittree import Base
from agent_runner.crypto.kdf import hkdf
from agent_runner.github import gitobj, tarsafe

GIT_JSON = "git.json"
GIT_JSON_MAX = 32 * 1024 * 1024
CONTEXT_JSON = "context.json"
WORK = "work"
PENDING = "restore-pending"
TRANSCRIPT = "transcript"
HISTORY = "transcript/file-history"
"""The archive path of Claude Code's file history (module docstring): never stored in a checkpoint."""
BUNDLES = "bundles"
"""The workspace directory of `github.bundle` (`bundles/<owner>/<name>/git.bundle`, module docstring)."""
BUNDLE_FILE = "git.bundle"
REFERENCES_FILE = "restore-references.txt"
"""The workspace file a restore writes with every repository to check out (`unreferenced`, `restore.fit_note`):
references only, no content; never counted as unsaved (`UnsavedCount`, `agent_guest.contexts.Unsaved`)."""


def bundle_dir(path: str) -> str | None:
    """`bundles/<owner>/<name>` of the archive path of a bundle `github.bundle` wrote, else None."""
    parts = path.split("/")
    if len(parts) == 5 and parts[:2] == [WORK, BUNDLES] and parts[4] == BUNDLE_FILE:
        return "/".join(parts[1:4])
    return None


REBUILDABLE = frozenset(
    {"node_modules", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox"}
)
"""Directory names whose content installing or running the tools builds again (left out unless git tracks below)."""
LOCK = ".lock"
PIECE = 1024 * 1024
COMPANION_OVERLAP = 16
"""The bytes of one piece kept for the next, so a picture mark across two pieces is found (`_add_companion`)."""
NONCE = 12
TAG = 16
BLOB_KEY_INFO = b"agent-runner\0context-blobs"
_SHA_RE = gitobj.OID_RE
"""A blob or commit ID of a SHA-1 or a SHA-256 repository; a blob is hashed in the format its ID has."""


class BlobMissing(Exception):
    """A blob the store does not hold (or one that does not open)."""


def blob_key(storage_key: bytes) -> bytes:
    """The key of the blob store, derived from the runner's storage key."""
    return hkdf(storage_key, BLOB_KEY_INFO)


class Blobs:
    """Content-addressed, encrypted copies of git blobs on the runner host (module docstring).

    `<root>/<sha[:2]>/<sha>`: the content in pieces of `PIECE` bytes, each `nonce ‖ AES-256-GCM(piece)` with the AAD
    `sha ‖ size ‖ index`; written to a temporary name and renamed (0600 in 0700 directories). Reading checks the blob
    SHA of the whole content. `evict` removes the least recently used blobs while the store is over `limit`, and
    nothing while a reader holds `in_use`."""

    def __init__(self, root: Path, key: bytes, limit: int) -> None:
        self.root = root
        self.limit = limit
        self.key = key  # a worker process opens the same store (`offload`, HOT-40)
        self._aead = AESGCM(key)
        self._within = False
        """The store was within `limit` when `evict` last walked it, and nothing was written since."""

    def path(self, sha: str) -> Path:
        if not _SHA_RE.fullmatch(sha):
            raise ValueError("blob sha")
        return self.root / sha[:2] / sha

    def _lock(self) -> IO[bytes]:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        return (self.root / LOCK).open("a+b")

    @contextlib.contextmanager
    def in_use(self) -> Iterator[None]:
        """The shared lock of the store: `evict` removes nothing while it is held."""
        with self._lock() as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            yield

    def has(self, sha: str) -> bool:
        """Whether the blob is stored; a stored one counts as used now (`evict`)."""
        path = self.path(sha)
        try:
            os.utime(path)
        except OSError:
            return False
        return True

    @staticmethod
    def _aad(sha: str, size: int, index: int) -> bytes:
        return f"{sha}\0{size}\0{index}".encode()

    def put(self, sha: str, reader: IO[bytes], size: int) -> None:
        """Store exactly `size` bytes of `reader` as blob `sha` (refused when the content is another blob)."""
        target = self.path(sha)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        digest = gitobj.hasher(gitobj.object_format(sha))
        digest.update(f"blob {size}\0".encode("ascii"))
        fd, temporary = tempfile.mkstemp(prefix=".blob-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as out:
                left, index = size, 0
                while True:
                    piece = _read(reader, min(PIECE, left))
                    digest.update(piece)
                    nonce = os.urandom(NONCE)
                    out.write(nonce + self._aead.encrypt(nonce, piece, self._aad(sha, size, index)))
                    left -= len(piece)
                    index += 1
                    if not left:
                        break
            if digest.hexdigest() != sha:
                raise ValueError("blob content")
            os.replace(temporary, target)
            self._within = False
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise

    def pieces(self, sha: str, size: int) -> Iterator[bytes]:
        """The content of a stored blob of `size` bytes in pieces; `BlobMissing` when it is missing or broken."""
        digest = gitobj.hasher(gitobj.object_format(sha))
        digest.update(f"blob {size}\0".encode("ascii"))
        try:
            with self.path(sha).open("rb") as source:
                left, index = size, 0
                while True:
                    want = min(PIECE, left)
                    sealed = source.read(NONCE + want + TAG)
                    if len(sealed) != NONCE + want + TAG:
                        raise BlobMissing(sha)
                    piece = self._aead.decrypt(sealed[:NONCE], sealed[NONCE:], self._aad(sha, size, index))
                    digest.update(piece)
                    yield piece
                    left -= want
                    index += 1
                    if not left:
                        break
                if source.read(1):
                    raise BlobMissing(sha)
        except (OSError, ValueError, InvalidTag) as failed:
            raise BlobMissing(sha) from failed
        if digest.hexdigest() != sha:
            raise BlobMissing(sha)

    def size(self, sha: str) -> int | None:
        """The content size of a stored blob, None when it is missing."""
        try:
            sealed = self.path(sha).stat().st_size
        except OSError:
            return None
        pieces = max(1, -(-max(0, sealed - NONCE - TAG) // (PIECE + NONCE + TAG)))
        return sealed - pieces * (NONCE + TAG)

    def verify(self, sha: str) -> bool:
        """Whether the blob is stored and reads back as its SHA; a readable one counts as used now (`evict`)."""
        size = self.size(sha)
        if size is None:
            return False
        try:
            for _piece in self.pieces(sha, size):
                pass
        except BlobMissing:
            return False
        return self.has(sha)

    def evict(self) -> int:
        """Remove the least recently used blobs while the store is larger than `limit`; how many were removed.
        Nothing is removed while a reader holds `in_use`. The daemon calls it after every round of checkpoints, and a
        walk asks the file system for every blob: once the store is within `limit` it is not walked again until a blob
        is written (no checkpoint writes one any more, module docstring)."""
        if self._within or not self.root.is_dir():
            return 0
        with self._lock() as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            return self._evict()

    def _evict(self) -> int:
        found: list[tuple[float, int, Path]] = []
        for folder in self.root.iterdir():
            if not folder.is_dir():
                continue  # the lock file
            for path in folder.iterdir():
                with contextlib.suppress(OSError):
                    status = path.stat()
                    found.append((status.st_mtime, status.st_size, path))
        total = sum(size for _time, size, _path in found)
        removed = 0
        for _time, size, path in sorted(found):
            if total <= self.limit:
                break
            with contextlib.suppress(OSError):
                path.unlink()
                total -= size
                removed += 1
        self._within = total <= self.limit
        return removed


def _read(reader: IO[bytes], size: int) -> bytes:
    parts: list[bytes] = []
    if size:
        tarsafe.copy_exact(reader, size, parts.append)
    return b"".join(parts)


# --- strip ------------------------------------------------------------------------------------------------------------

GIT_VERSION = 2
"""`git.json` v2: the pure reference (module docstring); v1 is the format of the checkpoints before 2026-12-12."""
UNSAVED_PATHS = 50
"""The most paths `unsaved` names (sorted); the counts are complete."""
UNSAVED_KEYS = frozenset({"changed", "deleted", "outside", "unread", "paths"})
WORKSPACE_NONE = "none"
"""`context.json` `workspace` of an archive without workspace members."""


@dataclass(frozen=True)
class Reference:
    """A repository directory of the workspace by reference only (module docstring)."""

    dir: str
    repo: str
    branch: str | None
    commit: str
    head: str | None = None

    def json(self) -> dict[str, Any]:
        return {"dir": self.dir, "repo": self.repo, "branch": self.branch, "commit": self.commit, "head": self.head}


@dataclass(frozen=True)
class Unsaved:
    """What of the workspace git does not hold (module docstring): counts and at most `UNSAVED_PATHS` paths."""

    changed: int = 0
    deleted: int = 0
    outside: int = 0
    paths: tuple[str, ...] = ()
    unread: int = 0
    """Entries the walk could not read: special files, files of another owner, unreadable files and directories (and,
    of an older guest, the entries its export left out): unsaved as far as anyone can tell."""

    @property
    def files(self) -> int:
        return self.changed + self.deleted + self.outside + self.unread

    def json(self) -> dict[str, Any]:
        counts = {"changed": self.changed, "deleted": self.deleted, "outside": self.outside, "unread": self.unread}
        return {**counts, "paths": list(self.paths)}


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 2**53 - 1:
        raise ValueError("count")
    return value


def parse_unsaved(value: object) -> Unsaved:
    """The checked `unsaved` of a `context.json`; `ValueError` otherwise."""
    if not isinstance(value, dict) or set(value) != UNSAVED_KEYS:
        raise ValueError("unsaved")
    paths = value["paths"]
    if not _paths(paths) or len(paths) > UNSAVED_PATHS:
        raise ValueError("unsaved")
    counts = (_count(value["changed"]), _count(value["deleted"]), _count(value["outside"]))
    return Unsaved(*counts, tuple(paths), _count(value["unread"]))


def parse_references(raw: bytes) -> tuple[Reference, ...]:
    """The repositories of a `git.json` v2 (exact keys, plain relative directories, commit IDs); `ValueError`
    otherwise."""
    data: Any = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or set(data) != {"v", "repos"} or data["v"] != GIT_VERSION:
        raise ValueError("git.json")
    if not isinstance(data["repos"], list):
        raise ValueError("git.json")
    found: list[Reference] = []
    for repo in data["repos"]:
        if not isinstance(repo, dict) or set(repo) != {"dir", "repo", "branch", "commit", "head"}:
            raise ValueError("git.json")
        directory, name, branch, commit, head = (repo[key] for key in ("dir", "repo", "branch", "commit", "head"))
        if not isinstance(directory, str) or not _paths([directory]):
            raise ValueError("git.json")
        if not isinstance(name, str) or not 0 < len(name) <= 256:
            raise ValueError("git.json")
        if branch is not None and (not isinstance(branch, str) or not 0 < len(branch) <= 256):
            raise ValueError("git.json")
        if not isinstance(commit, str) or not _SHA_RE.fullmatch(commit):
            raise ValueError("git.json")
        if head is not None and (not isinstance(head, str) or not _SHA_RE.fullmatch(head)):
            raise ValueError("git.json")
        found.append(Reference(directory, name, branch, commit, head))
    return tuple(found)


def git_version(raw: bytes) -> int:
    """The `v` of a `git.json` (1 or 2), checked with its version's rules; `ValueError` otherwise."""
    data: Any = json.loads(raw.decode("utf-8"))
    version = data.get("v") if isinstance(data, dict) else None
    if version == GIT_VERSION:
        parse_references(raw)
        return GIT_VERSION
    parse_git(raw)
    return 1


@dataclass
class Stripping:
    """What a checkpoint's workspace held (an older guest's `work/` members, file content bytes) and what `strip` left
    out; the counts of `unsaved`."""

    workspace_files: int = 0
    workspace_bytes: int = 0
    history_files: int = 0
    history_bytes: int = 0
    repos: int = 0
    unsaved: Unsaved | None = None

    def line(self) -> str:
        unsaved = "unknown" if self.unsaved is None else str(self.unsaved.files)
        return (
            f"workspace_files={self.workspace_files} workspace_bytes={self.workspace_bytes} stored_workspace_bytes=0"
            f" history_files={self.history_files} history_bytes={self.history_bytes} repos={self.repos}"
            f" unsaved={unsaved}"
        )


def _owner(path: str, directories: Iterable[str]) -> tuple[str, str] | None:
    """`(dir, rel)` of the repository directory that holds the archive path `work/<dir>/<rel>`."""
    if not path.startswith(f"{WORK}/"):
        return None
    inner = path[len(WORK) + 1 :]
    for directory in directories:
        if inner.startswith(directory + "/"):
            return directory, inner[len(directory) + 1 :]
    return None


def _rebuildable(rel: str, is_dir: bool, tracked_dirs: set[str]) -> str | None:
    """The outermost directory of `REBUILDABLE` that holds `rel` (or is it) and below which git tracks nothing."""
    parts = rel.split("/")
    for depth in range(1, len(parts) + (1 if is_dir else 0)):
        folder = "/".join(parts[:depth])
        if parts[depth - 1] in REBUILDABLE and folder not in tracked_dirs:
            return folder
    return None


def _tracked_dirs(files: Iterable[str]) -> set[str]:
    return {"/".join(path.split("/")[:depth]) for path in files for depth in range(1, path.count("/") + 1)}


class UnsavedCount:
    """`Unsaved` of a workspace walk (module docstring): `file(path, blob)` for every regular file of the workspace -
    `blob` its blob SHA in the format of the commit of the directory that holds it, None outside one -, `present(dir)`
    for every repository directory the workspace has, then `result()`."""

    def __init__(self, trees: Mapping[str, Mapping[str, str]]) -> None:
        self.trees = trees
        self.tracked = {directory: _tracked_dirs(files) for directory, files in trees.items()}
        self.seen: dict[str, set[str]] = {directory: set() for directory in trees}
        self.found: set[str] = set()
        self.changed = self.outside = self.unread = 0
        self.paths: list[str] = []

    def owner(self, path: str) -> tuple[str, str] | None:
        """`(dir, rel)` of the repository directory of the workspace path `path`, None outside one."""
        return _owner(f"{WORK}/{path}", self.trees)

    def present(self, directory: str) -> None:
        if directory in self.trees:
            self.found.add(directory)

    def file(self, path: str, blob: str | None) -> None:
        if bundle_dir(f"{WORK}/{path}") is not None or path == REFERENCES_FILE:
            return
        owned = self.owner(path)
        if owned is None:
            if any(part in REBUILDABLE for part in path.split("/")[:-1]):
                return
            self.outside += 1
            self.paths.append(path)
            return
        directory, rel = owned
        self.found.add(directory)
        files = self.trees[directory]
        self.seen[directory].add(rel)
        if blob is not None and files.get(rel) == blob:
            return
        if rel not in files and _rebuildable(rel, False, self.tracked[directory]) is not None:
            return
        self.changed += 1
        self.paths.append(path)

    def result(self) -> Unsaved:
        deleted = 0
        for directory in sorted(self.found):
            for rel in sorted(set(self.trees[directory]) - self.seen[directory]):
                deleted += 1
                self.paths.append(f"{directory}/{rel}")
        paths = tuple(sorted(self.paths)[:UNSAVED_PATHS])
        return Unsaved(self.changed, deleted, self.outside, paths, self.unread)


def unsaved_of(
    source: BinaryIO, trees: Mapping[str, Mapping[str, str]], formats: Mapping[str, str], limits: tarsafe.Limits
) -> tuple[Unsaved, int, int]:
    """`Unsaved` of an older guest's archive (its `work/` members, module docstring), with the number and the content
    bytes of its workspace files. `formats` names the object format of each directory's commit. A link counts like a
    file whose content is its target (git keeps a link that way)."""
    count = UnsavedCount(trees)
    files = size = 0
    for entry in tarsafe.entries(source, limits=limits, links="symlinks"):
        if not entry.path.startswith(f"{WORK}/"):
            continue
        path = entry.path[len(WORK) + 1 :]
        if entry.kind == "dir":
            if path in trees:
                count.present(path)
            continue
        owned = count.owner(path)
        fmt = None if owned is None else formats.get(owned[0], gitobj.SHA1)
        if entry.kind == "symlink":
            target = (entry.target or "").encode("utf-8", "surrogateescape")
            count.file(path, None if fmt is None else gitobj.blob_sha(target, fmt))
            continue
        files += 1  # a file: the kinds are a directory, a link or a file
        size += entry.size
        blob = None
        if fmt is not None:
            blob = gitobj.blob_sha_stream(cast(BinaryIO, entry.reader), entry.size, fmt=fmt)
        count.file(path, blob)
    return count.result(), files, size


def _member(entry: tarsafe.Entry, path: str | None = None) -> tarfile.TarInfo:
    info = tarfile.TarInfo(path or entry.path)
    info.mode = entry.mode
    info.mtime = 0
    if entry.kind == "dir":
        info.type = tarfile.DIRTYPE
    elif entry.kind == "symlink":
        info.type = tarfile.SYMTYPE
        info.linkname = entry.target or ""
    else:
        info.size = entry.size
    return info


def _json_member(name: str, value: Mapping[str, Any]) -> tuple[tarfile.TarInfo, bytes]:
    data = json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime = len(data), 0o600 if name == GIT_JSON else 0o644, 0
    return info, data


def kept(path: str) -> bool:
    """Whether `strip` keeps the archive member `path`: never a workspace member, never the file history, never the
    guest's `git.json` (module docstring)."""
    if path in (WORK, GIT_JSON) or path.startswith(f"{WORK}/"):
        return False
    return not (path == HISTORY or path.startswith(f"{HISTORY}/"))


def _measure(source: Path, limits: tarsafe.Limits, counts: Stripping) -> bool:
    """Count the file history of the archive into `counts`; whether it has workspace members (an older guest)."""
    workspace = False
    with sealfile.open_read(source) as first:
        for entry in tarsafe.entries(first, limits=limits, links="symlinks"):
            if entry.path == HISTORY or entry.path.startswith(f"{HISTORY}/"):
                if entry.kind == "file":
                    counts.history_files += 1
                    counts.history_bytes += entry.size
            elif entry.path == WORK or entry.path.startswith(f"{WORK}/"):
                workspace = True
    return workspace


def strip(
    source: Path,
    target: Path,
    references: Sequence[Reference],
    trees: Mapping[str, Mapping[str, str]],
    limits: tarsafe.Limits,
    *,
    count: bool = True,
    exclude: Mapping[str, Any] | None = None,
) -> Stripping:
    """Write the archive `source` without workspace and file history, with the reference of the repositories, to
    `target` (module docstring); the measurement. `trees` maps each repository directory to the `{path: blob}` of the
    commit its unsaved files are counted against (only for an archive with workspace members); `count` False: the
    guest got no trees (more than `TREE_DIRS_MAX` directories or `TREE_FILES_MAX` paths, a body over
    `TREE_REQUEST_BYTES`, or the export asked again without them after a `413 size_exceeded`; 05-runner.md section
    3.6), or a repository's tree is unknown (`gittree.Tip.known`, then also an older guest's workspace is not
    counted), so nothing was counted - `unsaved` stays unknown. `exclude` (the hub's rule, for the archive of a guest
    without `CHECKPOINT-EXCLUDE`): its conversation files are written without their pictures."""
    placeholder = None if exclude is None else str(exclude["image_placeholder"])
    counts = Stripping(repos=len(references))
    formats = {item.dir: gitobj.object_format(item.head or item.commit) for item in references}
    workspace = _measure(source, limits, counts)
    context: dict[str, Any] | None = None
    if workspace:
        with sealfile.open_read(source) as second:
            unsaved, counts.workspace_files, counts.workspace_bytes = unsaved_of(second, trees, formats, limits)
        counts.unsaved = unsaved if count else None  # a tree the runner does not know: nothing is counted
    with (
        sealfile.open_read(source) as third,
        sealfile.open_write(target) as out,
        tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as written,
    ):
        for index, entry in enumerate(tarsafe.entries(third, limits=limits, links="symlinks")):
            if index == 0:
                assert entry.reader is not None
                context = json.loads(_read(entry.reader, entry.size))
                assert isinstance(context, dict)
                if workspace or context.get("workspace") != WORKSPACE_NONE:
                    context = _without_workspace(context, counts, count=count)
                else:
                    # a guest without workspace counted it itself (`checkpoint_taken` names its counts)
                    counts.workspace_files = _count(context.get("workspace_files", 0))
                    counts.workspace_bytes = _count(context.get("workspace_bytes", 0))
                    if "unsaved" in context:
                        counts.unsaved = parse_unsaved(context["unsaved"])
                info, data = _json_member(CONTEXT_JSON, context)
                written.addfile(info, io.BytesIO(data))
                if references:
                    info, data = _json_member(GIT_JSON, {"v": GIT_VERSION, "repos": [r.json() for r in references]})
                    written.addfile(info, io.BytesIO(data))
                continue
            if not kept(entry.path):
                continue
            if entry.kind == "file" and placeholder is not None and _conversation(entry.path):
                _add_conversation(written, entry, target, placeholder)
            elif entry.kind == "file" and exclude is not None and placeholder is not None and _companion(entry.path):
                _add_companion(written, entry, target, placeholder, exclude)
            elif entry.kind == "file":
                assert entry.reader is not None
                written.addfile(_member(entry), _Exact(entry.reader, entry.size))
            else:
                written.addfile(_member(entry))
    return counts


def _conversation(path: str) -> bool:
    """A conversation file of the archive's transcript (`transcript/**.jsonl`)."""
    return path.startswith(f"{TRANSCRIPT}/") and path.endswith(".jsonl")


def _companion(path: str) -> bool:
    """One of the transcript's other files (`transcript/**`, no `.jsonl`): a tool result saved in the companion
    directory, a todo list."""
    return path.startswith(f"{TRANSCRIPT}/") and not path.endswith(".jsonl")


def _add_companion(
    written: tarfile.TarFile, entry: tarsafe.Entry, target: Path, placeholder: str, exclude: Mapping[str, Any]
) -> None:
    """The transcript's other file `entry` without pictures, as a guest with `CHECKPOINT-EXCLUDE` exports it: left out
    with a picture suffix of the hub's rule or when it names a picture above `COMPANION_CLEAN_MAX`, else with its
    pictures replaced (`agent_guest.transcript.companion_without_pictures`); staged sealed beside `target`."""
    assert entry.reader is not None
    suffixes = {str(suffix).casefold() for suffix in exclude["picture_suffixes"]}
    if os.path.splitext(entry.path)[1].casefold() in suffixes:
        return
    staged = target.with_name(target.name + ".companion")
    marked, tail = False, b""
    try:
        with sealfile.open_write(staged) as out:
            reader = _Exact(entry.reader, entry.size)
            while data := reader.read(PIECE):
                marked = marked or companion_marked(tail + data)
                tail = data[-COMPANION_OVERLAP:]
                out.write(data)
        if marked and entry.size > COMPANION_CLEAN_MAX:
            return
        info = _member(entry)
        with sealfile.open_read(staged) as back:
            if not marked:
                written.addfile(info, _Exact(back, entry.size))
                return
            cleaned = companion_without_pictures(_read(back, entry.size), placeholder)
        info.size = len(cleaned)
        written.addfile(info, io.BytesIO(cleaned))
    finally:
        staged.unlink(missing_ok=True)


def _add_conversation(written: tarfile.TarFile, entry: tarsafe.Entry, target: Path, placeholder: str) -> None:
    """The conversation member `entry` with every picture of its lines replaced by `placeholder`
    (`agent_guest.transcript.without_pictures`, the hub's rule); staged sealed beside `target` (no plaintext at
    rest)."""
    assert entry.reader is not None
    staged = target.with_name(target.name + ".conversation")
    size, carry = 0, b""
    try:
        with sealfile.open_write(staged) as out:
            reader = _Exact(entry.reader, entry.size)
            while data := reader.read(PIECE):
                *lines, carry = (carry + data).split(b"\n")
                for line in lines:
                    cleaned = without_pictures(line + b"\n", placeholder)
                    out.write(cleaned)
                    size += len(cleaned)
            out.write(carry)  # an incomplete last line as it is (the guest exports complete lines only)
            size += len(carry)
        info = _member(entry)
        info.size = size
        with sealfile.open_read(staged) as back:
            written.addfile(info, _Exact(back, size))
    finally:
        staged.unlink(missing_ok=True)


def unreferenced(source: Path, target: Path, limits: tarsafe.Limits, references: str | None = None) -> None:
    """The archive `source` without its `git.json` v2 to `target`: the reference is the runner's (the restored session
    adopts it, `gittree.adopt_references`), and a guest's stage takes only `context.json`, `transcript/` and `work/`
    (`agent_guest.contexts`). `references`: the text of `REFERENCES_FILE` - every repository to check out with its
    branch or commit and the push to make first, references only, no content -, which the guest's stage moves into
    the restored workspace like any `work/` member, so a note too long for every repository can name the file. The
    `work/` directory is always written, also without references: the guest's restore replaces the sandbox's workspace
    only when the staged context has one, and a suspended session restored under its own ID still has its old one."""
    with (
        sealfile.open_read(source) as first,
        sealfile.open_write(target) as out,
        tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as written,
    ):
        for index, entry in enumerate(tarsafe.entries(first, limits=limits, links="symlinks")):
            if index == 1 and entry.path == GIT_JSON:
                continue
            reader = _Exact(entry.reader, entry.size) if entry.kind == "file" and entry.reader is not None else None
            written.addfile(_member(entry), reader)
        folder = tarfile.TarInfo(WORK)
        folder.type, folder.mode, folder.mtime = tarfile.DIRTYPE, 0o755, 0
        written.addfile(folder)
        if references is not None:
            data = references.encode("utf-8")
            info = tarfile.TarInfo(f"{WORK}/{REFERENCES_FILE}")
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            written.addfile(info, io.BytesIO(data))


def _without_workspace(context: dict[str, Any], counts: Stripping, *, count: bool = True) -> dict[str, Any]:
    """The `context.json` of an older guest's archive as a guest with `CONTEXT-NO-WORKSPACE` writes it: `workspace`
    `none`, the measured workspace, `unsaved` when it was counted (an archive whose workspace the guest left out, too
    large, has none: unknown)."""
    if counts.unsaved is None and context.get("workspace") == "empty" and count:
        counts.unsaved = Unsaved()  # the guest found nothing in the workspace
    omitted = context.get("workspace_omitted", 0)
    if counts.unsaved is not None and isinstance(omitted, int) and not isinstance(omitted, bool) and omitted > 0:
        # entries the older guest left out (links leaving the workspace, devices, unreadable files): unsaved, unread
        counts.unsaved = replace(counts.unsaved, unread=counts.unsaved.unread + omitted)
    found = {key: value for key, value in context.items() if key not in ("workspace_omitted", "unsaved")}
    found["workspace"] = WORKSPACE_NONE
    found["workspace_files"] = counts.workspace_files
    found["workspace_bytes"] = counts.workspace_bytes
    if counts.unsaved is not None:
        found["unsaved"] = counts.unsaved.json()
    return found


class _Exact:
    def __init__(self, reader: IO[bytes], size: int) -> None:
        self._reader, self._left = reader, size

    def read(self, size: int = -1) -> bytes:
        want = self._left if size < 0 else min(size, self._left)
        data = _read(self._reader, want)
        self._left -= len(data)
        return data


# --- expand -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Pending:
    """A repository whose committed files the device does not hold: check out `commit` of `repo` into `dir`."""

    dir: str
    repo: str
    commit: str
    branch: str | None


@dataclass
class Expanded:
    """What `expand` restored: the bases now complete in the workspace, the repositories left pending and the
    rebuildable directories the checkpoint left out (workspace paths)."""

    bases: list[Base] = field(default_factory=list)
    pending: list[Pending] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    git_files: int = 0


def _paths(found: Any) -> bool:
    """A list of plain relative paths (`tarsafe.safe_path`; a path it refuses is no plain path either)."""
    if not isinstance(found, list) or not all(isinstance(path, str) for path in found):
        return False
    try:
        return all(tarsafe.safe_path(path) == path for path in found)
    except tarsafe.UnsafeArchive:
        return False


def parse_git(raw: bytes) -> list[dict[str, Any]]:
    """The repositories of a `git.json` (exact keys, plain relative paths, blob SHAs); `ValueError` otherwise."""
    data: Any = json.loads(raw.decode("utf-8"))
    if (
        not isinstance(data, dict)
        or set(data) != {"v", "repos"}
        or data["v"] != 1
        or not isinstance(data["repos"], list)
    ):
        raise ValueError("git.json")
    keys = {"dir", "repo", "commit", "branch", "files", "deleted", "dropped"}
    for repo in data["repos"]:
        if not isinstance(repo, dict) or set(repo) != keys:
            raise ValueError("git.json")
        directory, files, deleted = repo["dir"], repo["files"], repo["deleted"]
        if not isinstance(directory, str) or tarsafe.safe_path(directory) != directory or directory.startswith(PENDING):
            raise ValueError("git.json")
        if (
            not isinstance(repo["repo"], str)
            or not isinstance(repo["commit"], str)
            or not _SHA_RE.fullmatch(repo["commit"])
        ):
            raise ValueError("git.json")
        if repo["branch"] is not None and not isinstance(repo["branch"], str):
            raise ValueError("git.json")
        if not isinstance(files, dict) or not _paths(deleted) or not _paths(repo["dropped"]):
            raise ValueError("git.json")
        for path, sha in files.items():
            if tarsafe.safe_path(path) != path or tarsafe.protected(path) or not isinstance(sha, str):
                raise ValueError("git.json")
            if not _SHA_RE.fullmatch(sha):
                raise ValueError("git.json")
        if not all(path in files for path in deleted):
            raise ValueError("git.json")
    return list(data["repos"])


def read_git(source: BinaryIO, limits: tarsafe.Limits) -> list[dict[str, Any]] | None:
    """The repositories of the archive's `git.json` v1 (its second member), None for an archive without one or with
    the reference of v2 (nothing to expand)."""
    entries = tarsafe.entries(source, limits=limits, links="symlinks")
    next(entries, None)
    entry = next(entries, None)
    if entry is None or entry.path != GIT_JSON or entry.reader is None or entry.size > GIT_JSON_MAX:
        return None
    raw = _read(entry.reader, entry.size)
    return None if git_version(raw) == GIT_VERSION else parse_git(raw)


class _Writer:
    """Members of the expanded archive, every parent directory written before its first child."""

    def __init__(self, out: tarfile.TarFile) -> None:
        self.out = out
        self.dirs: set[str] = set()

    def parents(self, path: str) -> None:
        parts = path.split("/")
        for depth in range(1, len(parts)):
            folder = "/".join(parts[:depth])
            if folder not in self.dirs:
                info = tarfile.TarInfo(folder)
                info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, 0
                self.out.addfile(info)
                self.dirs.add(folder)

    def add(self, info: tarfile.TarInfo, reader: Any = None) -> None:
        if info.isdir():
            if info.name in self.dirs:
                return
            self.dirs.add(info.name)
        self.parents(info.name)
        self.out.addfile(info, reader)


def _pieces_reader(pieces: Iterator[bytes]) -> Any:
    """A reader of exactly the blob's bytes for `tarfile` (which reads exactly the member's size; `Blobs.pieces`
    yields exactly that many or raises `BlobMissing`)."""

    class _Reader:
        buffer = b""

        def read(self, size: int) -> bytes:
            while len(self.buffer) < size:
                self.buffer += next(pieces)
            data, self.buffer = self.buffer[:size], self.buffer[size:]
            return data

    return _Reader()


class _Unreadable(Exception):
    """A blob of the repository `directory` broke after its check."""

    def __init__(self, directory: str) -> None:
        super().__init__(directory)
        self.directory = directory


def expand(source: Path, target: Path, blobs: Blobs, limits: tarsafe.Limits) -> Expanded | None:
    """Write the full archive of a reduced one to `target` (module docstring); None for an archive without `git.json`
    (it is complete as it is). A repository with a blob that is missing or does not read back is left pending."""
    with sealfile.open_read(source) as first:
        repos = read_git(first, limits)
    if repos is None:
        return None
    held = _held(source, limits, [repo["dir"] for repo in repos])
    with blobs.in_use():
        waiting: set[str] = set()
        for repo in repos:
            # only the files the archive left out come from the blobs: not deleted and not held (changed) in it
            skip = set(repo["deleted"]) | held[repo["dir"]]
            if not all(blobs.verify(sha) for path, sha in repo["files"].items() if path not in skip):
                waiting.add(repo["dir"])
        while True:
            try:
                return _expand(source, target, repos, blobs, limits=limits, waiting=waiting)
            except _Unreadable as broken:  # damaged after its check: that repository waits as well
                waiting.add(broken.directory)


def _expand(
    source: Path, target: Path, repos: list[dict[str, Any]], blobs: Blobs, *, limits: tarsafe.Limits, waiting: set[str]
) -> Expanded:
    pending = [Pending(repo["dir"], repo["repo"], repo["commit"], repo["branch"]) for repo in repos]
    result = Expanded(
        pending=[item for item in pending if item.dir in waiting],
        dropped=[f"{repo['dir']}/{path}" for repo in repos for path in repo["dropped"]],
    )
    complete = {repo["dir"]: repo for repo in repos if repo["dir"] not in waiting}
    with (
        sealfile.open_read(source) as second,
        sealfile.open_write(target) as out,
        tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as written,
    ):
        writer = _Writer(written)
        present = _copy(second, writer, limits, pending=waiting, complete=set(complete))
        for directory, repo in complete.items():
            result.git_files += _committed(writer, blobs, repo, present[directory])
            result.bases.append(Base(directory, repo["repo"], repo["commit"], repo["branch"], dict(repo["files"])))
        for repo in repos:
            if repo["dir"] in waiting and repo["deleted"]:
                data = "".join(f"{path}\n" for path in repo["deleted"]).encode()
                info = tarfile.TarInfo(f"{WORK}/{PENDING}/{repo['dir']}.deleted")
                info.size, info.mode, info.mtime = len(data), 0o644, 0
                writer.add(info, io.BytesIO(data))
    return result


def _held(source: Path, limits: tarsafe.Limits, directories: Sequence[str]) -> dict[str, set[str]]:
    """The paths (in the repository) of the non-directory members the archive holds in each repository directory."""
    found: dict[str, set[str]] = {directory: set() for directory in directories}
    with sealfile.open_read(source) as handle:
        for entry in tarsafe.entries(handle, limits=limits, links="symlinks"):
            owned = None if entry.kind == "dir" else _owner(entry.path, directories)
            if owned is not None:
                found[owned[0]].add(owned[1])
    return found


def _moved(path: str, pending: set[str]) -> str:
    """The path of a member of a pending repository below `restore-pending/`, any other path as it is."""
    for directory in pending:
        prefix = f"{WORK}/{directory}"
        if path == prefix or path.startswith(prefix + "/"):
            return f"{WORK}/{PENDING}/{directory}{path[len(prefix) :]}"
    return path


def _copy(
    source: BinaryIO, writer: _Writer, limits: tarsafe.Limits, *, pending: set[str], complete: set[str]
) -> dict[str, set[str]]:
    """Copy the archive's members (without `git.json`); the paths it holds of every complete repository."""
    present: dict[str, set[str]] = {directory: set() for directory in complete}
    for index, entry in enumerate(tarsafe.entries(source, limits=limits, links="symlinks")):
        if index == 1 and entry.path == GIT_JSON:
            continue
        path = _moved(entry.path, pending)
        owned = None if entry.kind == "dir" else _owner(path, complete)
        if owned is not None:
            present[owned[0]].add(owned[1])
        reader = _Exact(entry.reader, entry.size) if entry.kind == "file" and entry.reader is not None else None
        writer.add(_member(entry, path), reader)
    return present


def _committed(writer: _Writer, blobs: Blobs, repo: Mapping[str, Any], present: set[str]) -> int:
    """Add the committed files of a repository the archive left out; how many (`_Unreadable` for a broken blob)."""
    deleted, added = set(repo["deleted"]), 0
    for rel, sha in sorted(repo["files"].items()):
        if rel in deleted or rel in present:
            continue
        size = blobs.size(sha)
        info = tarfile.TarInfo(f"{WORK}/{repo['dir']}/{rel}")
        info.size, info.mode, info.mtime = size or 0, 0o644, 0
        try:
            if size is None:
                raise BlobMissing(sha)
            writer.add(info, _pieces_reader(blobs.pieces(sha, size)))
        except BlobMissing:
            raise _Unreadable(repo["dir"]) from None
        added += 1
    return added
