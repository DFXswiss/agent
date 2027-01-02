"""The git data of sessions that is not on GitHub yet (ADR-5951).

It lies apart from what the mirror fetches from GitHub: one bare repository per workgroup and covered repository, at
`<ROOT>/.sessions/<organization>/<workgroup>/<owner>/<name>.git`. The workgroup is the sealing scope, so nothing of one
workgroup is ever in the repository of another. Each commit of a session has one ref,
`refs/sessions/<task>/<session>/<sha>`, and the refs are never offered by name.

- **Nothing twice**: the repository borrows from the mirrored one (`objects/info/alternates`), so `git` stores no object
  that is there already, nor one another session of the workgroup stored. The mirrored repository knows nothing of it,
  so its own route cannot give an object of a session.
- **A write** (`keep`) is one pack with one commit. Everything the commit and its trees name must be in the pack, in the
  mirrored repository, or reachable from a commit this session kept before. An object that only another session of the
  workgroup stored counts as absent, so naming it gives nothing away. `git receive-pack` then checks every object
  strictly (`fsck`) and the connectivity, in a quarantine it drops with a refused pack.
- **A read** gives only commits that have a ref of the session the ticket names (`holds`).
- **Maintenance**: the mirrored repository drops what its own refs do not reach. `secure` runs before that and copies
  each such object a session still needs into the session repository; when it fails, the mirrored repository drops
  nothing. A session repository is only packed (`pack`), never pruned: the software deletes nothing of a session.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_gitmirror import pack
from agent_gitmirror.git import Done
from agent_gitmirror.store import MAINTAIN_SECONDS, READ_SECONDS, Store, create, sizes

LOG = logging.getLogger("agent_gitmirror")
AREA = ".sessions"
"""The directory of the session repositories in the data directory; no owner's name starts with a dot."""
KEEP_SECONDS = 60.0
"""The time limit of each step of a write."""
RESERVE_BYTES = 2 * 1024 * 1024 * 1024
"""The free space a write leaves for the fetches from GitHub; below it a write is refused and nothing is removed."""
NONE = "0" * 40
RECEIVE = ("-c", "receive.fsckObjects=true", "-c", "receive.unpackLimit=1000000", "-c", "receive.denyDeletes=true")
"""Strict checks, and loose objects for every pack: written one by one, an object that is there already is left out."""


class Refused(Exception):
    """The write is not taken; `code` is `pack_invalid`, `incomplete` or `no_space`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Scope:
    """The namespace of one session in one repository, as a verified ticket names it."""

    org: str
    wg: str
    task: str
    session: str
    repo: str

    @classmethod
    def of(cls, payload: Mapping[str, Any]) -> Scope:
        return cls(*(str(payload[name]) for name in ("org", "wg", "task", "session", "repo")))

    @property
    def refs(self) -> str:
        return f"refs/sessions/{self.task}/{self.session}/"


class Sessions:
    """The session repositories beside the mirrored ones of `store` (module docstring)."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.git = store.git
        self.root = store.settings.root / AREA
        store.secure = self.secure
        self._lock = threading.Lock()

    def path(self, scope: Scope) -> Path:
        """The repository of the scope's workgroup; `ValueError` for a repository that is not covered."""
        self.store.path(scope.repo)
        return self.root / scope.org / scope.wg / f"{scope.repo}.git"

    def missing(self, scope: Scope, shas: Sequence[str]) -> list[str]:
        """Those of `shas` the mirrored repository does not hold, in their order."""
        kinds = self.store.kinds(scope.repo, shas, time.monotonic() + READ_SECONDS)
        return [sha for sha in shas if kinds[sha] is None]

    def holds(self, scope: Scope, shas: Iterable[str]) -> bool:
        """Whether each of `shas` is a commit this session kept."""
        path = self.path(scope)
        return (path / "HEAD").is_file() and set(shas) <= self._kept(path, scope)

    def keep(self, scope: Scope, data: bytes) -> str:
        """Store the pack `data` of one commit in the namespace of `scope`; the commit's SHA. `Refused` when it is not
        taken, `OSError` when it could not be stored. A commit that is kept already is left as it is."""
        try:
            found = pack.read(data)
        except pack.PackInvalid as error:
            LOG.info("session write repo=%s refused: %s", scope.repo, error)
            raise Refused("pack_invalid") from None
        if shutil.disk_usage(self.store.settings.root).free < RESERVE_BYTES + len(data):
            raise Refused("no_space")
        path = self._prepared(scope)
        if found.commit in self._kept(path, scope):
            return found.commit
        self._complete(path, scope, found)
        ref = scope.refs + found.commit
        line = f"{NONE} {found.commit} {ref}\0report-status".encode("ascii")
        body = b"%04x%b0000%b" % (len(line) + 4, line, data)
        args = [*RECEIVE, "receive-pack", "--stateless-rpc", str(path)]
        done = self.git.run(args, timeout=KEEP_SECONDS, stdin=body)
        if not done.ok or f"ok {ref}".encode("ascii") not in done.out:
            if b"unpack ok" in done.out:  # the pack was fine: another request set the ref, or git could not write it
                raise OSError("the ref of a session's commit cannot be written")
            LOG.info("session write repo=%s refused: %s", scope.repo, done.reason())
            raise Refused("pack_invalid")
        try:
            self._secure(path, scope.repo, [found.commit])
        except BaseException:
            # the maintenance dropped an object meanwhile: the commit is not confirmed, so its ref must not stay
            self._run(path, ["update-ref", "-d", ref, found.commit], KEEP_SECONDS)
            raise
        return found.commit

    def _complete(self, path: Path, scope: Scope, found: pack.Pack) -> None:
        """`Refused` unless everything the pack names is in it or may be taken as there (module docstring)."""
        wanted = {**found.named, **dict.fromkeys(found.parents, pack.COMMIT)}
        if any(found.held.get(sha, kind) != kind for sha, kind in wanted.items()):
            raise Refused("pack_invalid")
        open_ = {sha: kind for sha, kind in wanted.items() if sha not in found.held}
        here = self.store.kinds(scope.repo, open_, time.monotonic() + READ_SECONDS)
        rest = {sha: kind for sha, kind in open_.items() if here[sha] != kind}
        if rest:
            own = self._reached(path, [f"--glob={scope.refs}*"])
            rest = {sha: kind for sha, kind in rest.items() if sha not in own}
        parents = [sha for sha, kind in rest.items() if kind == pack.COMMIT]
        # a parent that is on GitHub and not here yet is fetched as for a read; nothing else can be fetched by its ID
        if len(parents) != len(rest) or (parents and self.store.ensure(scope.repo, parents) == "miss"):
            raise Refused("incomplete")

    # keeping what sessions need

    def secure(self, repo: str) -> bool:
        """Copy what the sessions of `repo` need and the refs of the mirrored repository do not reach into the session
        repositories; whether it succeeded for each of them. Runs before the mirrored repository drops anything."""
        good = True
        for path in self._paths(repo):
            try:
                self._secure(path, repo, ["--all"])
            except Exception as error:
                LOG.warning("session data repo=%s cannot be secured: %s: %s", repo, type(error).__name__, error)
                good = False
        return good

    def pack(self, repo: str) -> None:
        """Pack the refs and the loose objects of the session repositories of `repo`; a failure is logged."""
        for path in self._paths(repo):
            try:
                self._run(path, ["pack-refs", "--all"], MAINTAIN_SECONDS)
                self._run(path, ["repack", "-d", "-l", "-q"], MAINTAIN_SECONDS)
            except Exception as error:
                LOG.warning("session data repo=%s cannot be packed: %s: %s", repo, type(error).__name__, error)

    def measure(self) -> None:
        """Take the size of every workgroup's session data for the metrics."""
        for wg in sorted(self.root.glob("*/*")):
            self.store.metrics.session_disk(wg.parent.name, wg.name, sum(sizes(wg)))

    def _secure(self, path: Path, repo: str, tips: Sequence[str]) -> None:
        """Have every object `tips` reach and the mirrored refs do not in the session repository itself; `OSError`
        when one is nowhere."""
        rest = self._foreign(path, self._reached(path, tips))
        if not rest:
            return
        here = self.store.kinds(repo, rest, time.monotonic() + READ_SECONDS)
        if None in here.values():
            raise OSError("an object of a session is missing")
        names = "".join(f"{sha}\n" for sha in rest).encode("ascii")
        self._run(path, ["pack-objects", "-q", str(path / "objects/pack/pack")], MAINTAIN_SECONDS, names)

    def _foreign(self, path: Path, shas: Iterable[str]) -> list[str]:
        """Those of `shas` the session repository does not hold itself, sorted."""
        rest = {sha for sha in shas if not (path / "objects" / sha[:2] / sha[2:]).is_file()}
        for index in (path / "objects/pack").glob("*.idx") if rest else ():
            done = self._run(path, ["show-index"], READ_SECONDS, index.read_bytes())
            rest -= {line.split()[1] for line in done.out.decode("ascii").splitlines()}
        return sorted(rest)

    def _reached(self, path: Path, tips: Sequence[str]) -> set[str]:
        """Every object `tips` reach in the session repository that no ref of the mirrored repository reaches. It may
        name one of those too, never leave out another."""
        done = self._run(path, ["rev-list", "--objects", *tips, "--not", "--alternate-refs"], MAINTAIN_SECONDS)
        return {line[:40].decode("ascii") for line in done.out.splitlines()}

    def _kept(self, path: Path, scope: Scope) -> set[str]:
        done = self._run(path, ["for-each-ref", "--format=%(objectname)", scope.refs], READ_SECONDS)
        return set(done.out.decode("ascii").split())

    def _run(self, path: Path, args: Sequence[str], timeout: float, stdin: bytes = b"") -> Done:
        done = self.git.run([f"--git-dir={path}", *args], timeout=timeout, stdin=stdin)
        if not done.ok:
            raise OSError(f"session data: {args[0]} failed: {done.reason()}")
        return done

    def _prepared(self, scope: Scope) -> Path:
        """The repository of `scope`, created where it is absent. It borrows by a relative path, so the data directory
        may be mounted elsewhere."""
        path, mirrored = self.path(scope), self.store.path(scope.repo)
        borrowed = path / "objects/info/alternates"
        with self._lock:
            if not borrowed.is_file():
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
                create(self.git, path)
                fresh = borrowed.with_name("alternates.new")
                fresh.write_text(os.path.relpath(mirrored / "objects", path / "objects") + "\n", "utf-8")
                fresh.replace(borrowed)
        return path

    def _paths(self, repo: str) -> Iterator[Path]:
        for path in sorted(self.root.glob(f"*/*/{repo}.git")):
            if (path / "objects/info/alternates").is_file():
                yield path
