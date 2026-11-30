"""Only what git does not hold goes into a checkpoint (HOT-37, ADR-111 section 1).

A context archive (ADR-072 section 2) holds the whole workspace. For every repository directory whose commit the
runner knows (`agent_runner.contexts.gittree.Base`: the newest pushed commit of the directory with the blob of every
path) `reduce` writes the archive again without

- every regular file whose content is that commit's blob of its path (and that is not executable: a checkout imports
  files without the executable bit, so a changed mode is a change), and
- every file git does not track that the directory's `.gitignore` files ignore (dependencies, build output: they are
  restored by installing and building again),

and adds `git.json` as its second member: `{"v": 1, "repos": [{"dir", "repo", "commit", "branch", "files", "deleted"}]}`
- the reference (repository, branch, commit), the commit's `{path: blob}` and the paths of the commit the workspace no
longer has. What stays in the archive is exactly what git does not hold: the changed and the new files (the committed
but unpushed files too - GitHub holds those commits, but no branch names them, so the archive carries their content
like a bundle of them would), with the transcript.

`expand` is the inverse on the restoring device: the archive's files, and for every repository the commit's files
that the archive does not hold and the workspace had not deleted. Their content comes from `Blobs`: the files a
checkpoint left out are kept on the device, encrypted with a key of the runner's storage key (the plaintext rule of
ADR-072 section 3: no plaintext at rest), content-addressed by blob SHA and bounded like the checkpoint cache. A
repository whose files the device does not hold (a restore on another device) is not guessed: its changes are put
below `restore-pending/<dir>/` (and its deleted paths into `restore-pending/<dir>.deleted`), and the restore names
the commit to check out (`Expanded.pending`).

Both functions are synchronous and read the archive twice (first the decisions, then the copy); the caller runs them in
a worker thread. `Reduction` carries the measurement of a checkpoint: what the workspace held and what was stored.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import tarfile
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, BinaryIO, cast

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from agent_runner.contexts.gittree import Base
from agent_runner.crypto.kdf import hkdf
from agent_runner.github import gitobj, tarsafe

GIT_JSON = "git.json"
GIT_JSON_MAX = 32 * 1024 * 1024
CONTEXT_JSON = "context.json"
WORK = "work"
PENDING = "restore-pending"
IGNORE_FILE = ".gitignore"
IGNORE_MAX = 1024 * 1024
PIECE = 1024 * 1024
NONCE = 12
TAG = 16
BLOB_KEY_INFO = b"agent-runner\0context-blobs"
_SHA_RE = re.compile(r"[0-9a-f]{40}")


class BlobMissing(Exception):
    """A blob the store does not hold (or one that does not open)."""


def blob_key(storage_key: bytes) -> bytes:
    """The key of the blob store, derived from the runner's storage key."""
    return hkdf(storage_key, BLOB_KEY_INFO)


class Blobs:
    """Content-addressed, encrypted copies of git blobs on the runner host (module docstring).

    `<root>/<sha[:2]>/<sha>`: the content in pieces of `PIECE` bytes, each `nonce ‖ AES-256-GCM(piece)` with the AAD
    `sha ‖ size ‖ index`; written to a temporary name and renamed (0600 in 0700 directories). Reading checks the blob
    SHA of the whole content. `evict` removes the least recently used blobs while the store is over `limit`."""

    def __init__(self, root: Path, key: bytes, limit: int) -> None:
        self.root = root
        self.limit = limit
        self._aead = AESGCM(key)

    def path(self, sha: str) -> Path:
        if not _SHA_RE.fullmatch(sha):
            raise ValueError("blob sha")
        return self.root / sha[:2] / sha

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
        digest = hashlib.sha1(f"blob {size}\0".encode("ascii"), usedforsecurity=False)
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
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise

    def pieces(self, sha: str, size: int) -> Iterator[bytes]:
        """The content of a stored blob of `size` bytes in pieces; `BlobMissing` when it is missing or broken."""
        digest = hashlib.sha1(f"blob {size}\0".encode("ascii"), usedforsecurity=False)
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

    def evict(self) -> int:
        """Remove the least recently used blobs while the store is larger than `limit`; how many were removed."""
        found: list[tuple[float, int, Path]] = []
        if not self.root.is_dir():
            return 0
        for folder in self.root.iterdir():
            if not folder.is_dir():
                continue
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
        return removed


def _read(reader: IO[bytes], size: int) -> bytes:
    parts: list[bytes] = []
    if size:
        tarsafe.copy_exact(reader, size, parts.append)
    return b"".join(parts)


# --- .gitignore -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    """One pattern of a `.gitignore` in the directory `base` (relative to the repository, `""` for its root)."""

    base: str
    regex: re.Pattern[str]
    negate: bool
    dir_only: bool


def _glob(pattern: str) -> str:
    out, index = [], 0
    while index < len(pattern):
        char = pattern[index]
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
            continue
        if pattern.startswith("/**", index) and index + 3 == len(pattern):
            out.append("/.*")
            index += 3
            continue
        if pattern.startswith("**", index):
            out.append(".*")
            index += 2
            continue
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            end = pattern.find("]", index + 2)
            if end < 0:
                out.append(re.escape(char))
            else:
                body = pattern[index + 1 : end].replace("\\", "\\\\")
                out.append("[" + ("^" + body[1:] if body.startswith("!") else body) + "]")
                index = end
        elif char == "\\" and index + 1 < len(pattern):
            index += 1
            out.append(re.escape(pattern[index]))
        else:
            out.append(re.escape(char))
        index += 1
    return "".join(out)


def parse_ignore(text: str, base: str) -> list[Rule]:
    """The rules of one `.gitignore` (gitignore(5): comments, `!`, a trailing `/` for directories, a leading or inner
    `/` anchors the pattern at the file's directory, `*`, `?`, `[...]` and `**`)."""
    rules: list[Rule] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if not line.endswith("\\ "):
            line = line.rstrip(" ")
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        if negate or line.startswith("\\"):
            line = line[1:]
        dir_only = line.endswith("/")
        line = line.rstrip("/")
        if not line:
            continue
        anchored = "/" in line
        body = _glob(line.lstrip("/"))
        regex = re.compile(f"^{body}$" if anchored else f"^(?:.*/)?{body}$")
        rules.append(Rule(base, regex, negate, dir_only))
    return rules


def _match(rules: Sequence[Rule], path: str, is_dir: bool) -> bool | None:
    """True/False when a rule decides (the last one that matches), None when none matches."""
    decided: bool | None = None
    for rule in rules:
        if rule.base:
            if not path.startswith(rule.base + "/"):
                continue
            relative = path[len(rule.base) + 1 :]
        else:
            relative = path
        if rule.dir_only and not is_dir:
            continue
        if rule.regex.match(relative):
            decided = not rule.negate
    return decided


def ignored(rules: Sequence[Rule], path: str, *, is_dir: bool = False) -> bool:
    """Whether git ignores the untracked `path`: a parent directory or the entry itself is ignored (a file below an
    ignored directory cannot be taken back by a later `!`)."""
    parts = path.split("/")
    for depth in range(1, len(parts)):
        if _match(rules, "/".join(parts[:depth]), True):
            return True
    return bool(_match(rules, path, is_dir))


def _ordered(found: Mapping[str, str]) -> list[Rule]:
    """The rules of every `.gitignore` of a repository, the outer files first (inner ones decide last)."""
    rules: list[Rule] = []
    for path in sorted(found, key=lambda item: (item.count("/"), item)):
        base = path.rpartition("/")[0]
        rules += parse_ignore(found[path], base)
    return rules


# --- reduce -----------------------------------------------------------------------------------------------------------


@dataclass
class Reduction:
    """What a checkpoint's workspace held and what the archive keeps of it (bytes of file content)."""

    workspace_files: int = 0
    workspace_bytes: int = 0
    stored_files: int = 0
    stored_bytes: int = 0
    git_files: int = 0
    git_bytes: int = 0
    ignored_files: int = 0
    ignored_bytes: int = 0
    repos: int = 0

    def line(self) -> str:
        return (
            f"workspace_bytes={self.workspace_bytes} stored_bytes={self.stored_bytes} git_files={self.git_files}"
            f" git_bytes={self.git_bytes} ignored_files={self.ignored_files} ignored_bytes={self.ignored_bytes}"
            f" repos={self.repos}"
        )


@dataclass
class _Plan:
    git: dict[str, str] = field(default_factory=dict)
    """Archive path -> blob of the files git holds."""
    drop: set[str] = field(default_factory=set)
    """Archive paths of ignored untracked files and directories."""
    repos: list[dict[str, Any]] = field(default_factory=list)


def _owner(path: str, directories: Iterable[str]) -> tuple[str, str] | None:
    """`(dir, rel)` of the repository directory that holds the archive path `work/<dir>/<rel>`."""
    if not path.startswith(f"{WORK}/"):
        return None
    inner = path[len(WORK) + 1 :]
    for directory in directories:
        if inner.startswith(directory + "/"):
            return directory, inner[len(directory) + 1 :]
    return None


@dataclass
class _Scan:
    """What the first pass found in one repository directory."""

    present: bool = False
    seen: set[str] = field(default_factory=set)
    untracked: list[tuple[str, str, bool, int]] = field(default_factory=list)
    """`(archive path, path in the repository, is a directory, size)` of the entries git does not track."""
    ignores: dict[str, str] = field(default_factory=dict)
    """`.gitignore` path -> its text."""


def _blob(entry: tarsafe.Entry, rel: str, scan: _Scan) -> str:
    """The blob SHA of a file entry (a `.gitignore` is kept for the rules as well)."""
    assert entry.reader is not None
    if rel.rpartition("/")[2] == IGNORE_FILE and entry.size <= IGNORE_MAX:
        data = _read(entry.reader, entry.size)
        scan.ignores[rel] = data.decode("utf-8", "replace")
        return gitobj.blob_sha(data)
    return gitobj.blob_sha_stream(cast(BinaryIO, entry.reader), entry.size)


def _scan(
    entry: tarsafe.Entry, bases: Mapping[str, Base], scans: dict[str, _Scan], plan: _Plan, counts: Reduction
) -> None:
    """One member of the first pass."""
    if entry.path.startswith(f"{WORK}/") and entry.kind == "file":
        counts.workspace_files += 1
        counts.workspace_bytes += entry.size
    owned = _owner(entry.path, bases)
    if owned is None:
        for directory, scan in scans.items():
            scan.present = scan.present or entry.path == f"{WORK}/{directory}"
        return
    directory, rel = owned
    base, scan = bases[directory], scans[directory]
    scan.present = True
    if entry.kind == "dir":
        scan.untracked.append((entry.path, rel, True, 0))
    elif entry.kind == "file":
        scan.seen.add(rel)
        blob = _blob(entry, rel, scan)
        if base.files.get(rel) == blob and not entry.mode & 0o111:
            plan.git[entry.path] = blob
            counts.git_files += 1
            counts.git_bytes += entry.size
        elif rel not in base.files:
            scan.untracked.append((entry.path, rel, False, entry.size))


def _decide(base: Base, scan: _Scan, plan: _Plan, counts: Reduction) -> dict[str, Any]:
    """Drop the ignored untracked entries of one repository; its `git.json` entry."""
    rules = _ordered(scan.ignores)
    tracked_dirs = {"/".join(path.split("/")[:depth]) for path in base.files for depth in range(1, path.count("/") + 1)}
    for path, rel, is_dir, size in scan.untracked:
        if is_dir and rel in tracked_dirs:
            continue  # a directory with tracked files stays, whatever ignores it
        if ignored(rules, rel, is_dir=is_dir):
            plan.drop.add(path)
            counts.ignored_files += 0 if is_dir else 1
            counts.ignored_bytes += size
    return {
        "dir": base.dir,
        "repo": base.repo,
        "commit": base.commit,
        "branch": base.branch,
        "files": dict(sorted(base.files.items())),
        "deleted": sorted(set(base.files) - scan.seen),
    }


def _plan(source: BinaryIO, bases: Mapping[str, Base], limits: tarsafe.Limits, counts: Reduction) -> _Plan:
    plan = _Plan()
    scans = {directory: _Scan() for directory in bases}
    for entry in tarsafe.entries(source, limits=limits, links="symlinks"):
        _scan(entry, bases, scans, plan, counts)
    plan.repos = [_decide(bases[directory], scan, plan, counts) for directory, scan in scans.items() if scan.present]
    counts.repos = len(plan.repos)
    return plan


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


def _git_member(repos: list[dict[str, Any]]) -> tuple[tarfile.TarInfo, bytes]:
    data = json.dumps({"v": 1, "repos": repos}, separators=(",", ":"), sort_keys=True).encode()
    info = tarfile.TarInfo(GIT_JSON)
    info.size, info.mode, info.mtime = len(data), 0o600, 0
    return info, data


def reduce(source: Path, target: Path, bases: Sequence[Base], blobs: Blobs, limits: tarsafe.Limits) -> Reduction:
    """Write the archive `source` without what git holds to `target` (module docstring); the measurement."""
    by_dir = {base.dir: base for base in bases}
    counts = Reduction()
    with source.open("rb") as first:
        plan = _plan(first, by_dir, limits, counts)
    with (
        source.open("rb") as second,
        target.open("wb") as out,
        tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as written,
    ):
        for index, entry in enumerate(tarsafe.entries(second, limits=limits, links="symlinks")):
            if index == 1 and plan.repos:
                info, data = _git_member(plan.repos)
                written.addfile(info, io.BytesIO(data))
            blob = plan.git.get(entry.path)
            if blob is not None:
                assert entry.reader is not None
                if not blobs.has(blob):
                    blobs.put(blob, entry.reader, entry.size)
                continue
            if entry.path in plan.drop:
                continue
            if entry.kind == "file" and entry.path.startswith(f"{WORK}/"):
                counts.stored_files += 1
                counts.stored_bytes += entry.size
            if entry.kind == "file":
                assert entry.reader is not None
                written.addfile(_member(entry), _Exact(entry.reader, entry.size))
            else:
                written.addfile(_member(entry))
    return counts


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
    """What `expand` restored: the bases now complete in the workspace, the repositories left pending."""

    bases: list[Base] = field(default_factory=list)
    pending: list[Pending] = field(default_factory=list)
    git_files: int = 0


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
    keys = {"dir", "repo", "commit", "branch", "files", "deleted"}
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
        if not isinstance(files, dict) or not isinstance(deleted, list):
            raise ValueError("git.json")
        for path, sha in files.items():
            if tarsafe.safe_path(path) != path or tarsafe.protected(path) or not isinstance(sha, str):
                raise ValueError("git.json")
            if not _SHA_RE.fullmatch(sha):
                raise ValueError("git.json")
        if not all(isinstance(path, str) and path in files for path in deleted):
            raise ValueError("git.json")
    return list(data["repos"])


def read_git(source: BinaryIO, limits: tarsafe.Limits) -> list[dict[str, Any]] | None:
    """The repositories of the archive's `git.json` (its second member), None for an archive without one."""
    for index, entry in enumerate(tarsafe.entries(source, limits=limits, links="symlinks")):
        if index == 1:
            if entry.path != GIT_JSON or entry.reader is None or entry.size > GIT_JSON_MAX:
                return None
            return parse_git(_read(entry.reader, entry.size))
        if index > 1:
            break
    return None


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
    class _Reader:
        buffer = b""

        def read(self, size: int = -1) -> bytes:
            while size < 0 or len(self.buffer) < size:
                piece = next(pieces, None)
                if piece is None:
                    break
                self.buffer += piece
            data, self.buffer = (self.buffer, b"") if size < 0 else (self.buffer[:size], self.buffer[size:])
            return data

    return _Reader()


def expand(source: Path, target: Path, blobs: Blobs, limits: tarsafe.Limits) -> Expanded | None:
    """Write the full archive of a reduced one to `target` (module docstring); None for an archive without `git.json`
    (it is complete as it is)."""
    with source.open("rb") as first:
        repos = read_git(first, limits)
    if repos is None:
        return None
    result = Expanded()
    complete: dict[str, dict[str, Any]] = {}
    held = _held(source, limits, [repo["dir"] for repo in repos])
    for repo in repos:
        # only the files the archive left out come from the blobs: not deleted and not held (changed) in it
        skip = set(repo["deleted"]) | held[repo["dir"]]
        sizes = [blobs.size(sha) for path, sha in repo["files"].items() if path not in skip]
        if all(size is not None for size in sizes):
            complete[repo["dir"]] = repo
        else:
            result.pending.append(Pending(repo["dir"], repo["repo"], repo["commit"], repo["branch"]))
    pending = {item.dir for item in result.pending}
    with (
        source.open("rb") as second,
        target.open("wb") as out,
        tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as written,
    ):
        writer = _Writer(written)
        present = _copy(second, writer, limits, pending=pending, complete=set(complete))
        for directory, repo in complete.items():
            result.git_files += _committed(writer, blobs, repo, present[directory])
            result.bases.append(Base(directory, repo["repo"], repo["commit"], repo["branch"], dict(repo["files"])))
        for repo in repos:
            if repo["dir"] in pending and repo["deleted"]:
                data = "".join(f"{path}\n" for path in repo["deleted"]).encode()
                info = tarfile.TarInfo(f"{WORK}/{PENDING}/{repo['dir']}.deleted")
                info.size, info.mode, info.mtime = len(data), 0o644, 0
                writer.add(info, io.BytesIO(data))
    return result


def _held(source: Path, limits: tarsafe.Limits, directories: Sequence[str]) -> dict[str, set[str]]:
    """The paths (in the repository) of the non-directory members the archive holds in each repository directory."""
    found: dict[str, set[str]] = {directory: set() for directory in directories}
    with source.open("rb") as handle:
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
    """Add the committed files of a repository the archive left out; how many."""
    deleted, added = set(repo["deleted"]), 0
    for rel, sha in sorted(repo["files"].items()):
        if rel in deleted or rel in present:
            continue
        size = blobs.size(sha)
        assert size is not None  # checked before: every blob of a complete repository is stored
        info = tarfile.TarInfo(f"{WORK}/{repo['dir']}/{rel}")
        info.size, info.mode, info.mtime = size, 0o644, 0
        writer.add(info, _pieces_reader(blobs.pieces(sha, size)))
        added += 1
    return added
