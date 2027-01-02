"""The bare repositories of the Git mirror, at `<ROOT>/<owner>/<name>.git`.

- **Full fetch** (`sync`): every branch, every tag and the head of every pull request, forced and pruned, so the refs
  equal the upstream's. A commit a forced update left behind stays in the object store and is served by its SHA until
  the maintenance drops it, `KEEP_DAYS` later.
- **Missing commit** (`ensure`): exactly the wanted SHA is fetched, once for all who wait for it, within
  `MISS_FETCH_SECONDS` for the request. A SHA the fetch did not bring is not asked for again for `ABSENT_SECONDS`.
- **Maintenance** (`maintain`): packs the refs, repacks with a reachability bitmap, drops unreachable objects older
  than `KEEP_DAYS` and writes the commit graph. What sessions still need is copied out first (`secure`). Reads and the
  fetch of a missing commit go on meanwhile: git never removes a pack before its replacement is in place, and what a
  new commit builds on is reachable from the refs, which no other fetch moves during the maintenance.

`schedule` runs at most one of `sync` and `maintain` per repository at a time. A lock file found by `sync` after a
failure, or at the first fetch of the process, is therefore the rest of a killed child and is removed.

Two small files in a repository hold the end of its last full fetch and of its last maintenance (`SYNCED`,
`MAINTAINED`), so both survive a restart. Without `SYNCED` the repository is not ready and nothing of it is served.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import Future
from pathlib import Path
from typing import Protocol

from agent_gitmirror.apptoken import AppTokenError
from agent_gitmirror.git import Done, Git
from agent_gitmirror.metrics import Metrics
from agent_gitmirror.settings import Settings

LOG = logging.getLogger("agent_gitmirror")
REFSPECS = (
    "+refs/heads/*:refs/heads/*",
    "+refs/tags/*:refs/tags/*",
    "+refs/pull/*/head:refs/pull/*/head",
)
FETCH = (
    "fetch",
    "--no-tags",
    "--no-recurse-submodules",
    "--no-write-fetch-head",
    "--no-auto-maintenance",
    "--no-progress",
)
SYNCED = "gitmirror-synced"
MAINTAINED = "gitmirror-maintained"
ABSENT_SECONDS = 60.0
READ_SECONDS = 30.0
"""The time limit of a look at single objects, and of creating a repository; a look for a request has no more than what
is left of `MISS_FETCH_SECONDS`."""
FETCH_SECONDS = 3600.0
"""The time limit of a full fetch, the first one of a large repository included; a stalled transfer ends far earlier
(`http.lowSpeedTime`)."""
MAINTAIN_SECONDS = 3600.0
"""The time limit of each step of the maintenance."""
COMMIT = "commit"


class Tokens(Protocol):
    """Where the token of a fetch comes from (`apptoken.AppTokens`)."""

    def token(self, repo: str, *, timeout: float) -> str: ...


class Store:
    """The covered repositories below the data directory (module docstring)."""

    def __init__(
        self,
        settings: Settings,
        git: Git,
        metrics: Metrics,
        tokens: Tokens | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.git = git
        self.metrics = metrics
        self.tokens = tokens
        self.clock = clock
        self.secure: Callable[[str], bool] = lambda _repo: True
        """Runs before a maintenance, which drops nothing when it answers False (`sessions.Sessions.secure`)."""
        self._lock = threading.Lock()
        self._flights: dict[tuple[str, str], Future[bool]] = {}
        self._absent: dict[tuple[str, str], float] = {}
        self._clean: set[str] = set()
        """The repositories whose last full fetch in this process succeeded: no lock file is left there."""

    def path(self, repo: str) -> Path:
        """The directory of `repo`, a covered name in lower case and so valid (`settings.valid_repo`)."""
        if repo not in self.settings.repos:
            raise ValueError("not a covered repository")
        owner, _, name = repo.partition("/")
        return self.settings.root / owner / f"{name}.git"

    def last_sync(self, repo: str) -> float | None:
        """When the last successful full fetch of `repo` ended; None before the first one."""
        return _moment(self.path(repo) / SYNCED)

    def last_maintenance(self, repo: str) -> float | None:
        return _moment(self.path(repo) / MAINTAINED)

    def ready(self, repo: str) -> bool:
        return self.last_sync(repo) is not None

    # reads

    def ensure(self, repo: str, wants: Sequence[str]) -> str:
        """Whether every SHA of `wants` is a commit of `repo` here: `hit`, `fetched` when one had to be fetched first,
        `miss` when one is still missing or is no commit. Everything it does shares the one bound
        `MISS_FETCH_SECONDS`: the look at the objects, the fetch and the look after the fetch each get what is left."""
        deadline = time.monotonic() + self.settings.miss_fetch_seconds
        kinds = self.kinds(repo, wants, deadline)
        if any(kind not in (None, COMMIT) for kind in kinds.values()):
            return "miss"
        missing = [sha for sha, kind in kinds.items() if kind is None]
        if not all(self._bring(repo, sha, deadline) for sha in missing):
            return "miss"
        return "fetched" if missing else "hit"

    def kinds(self, repo: str, shas: Iterable[str], deadline: float) -> dict[str, str | None]:
        """The type of each object of `shas`, None for one that is not here; `OSError` when they cannot be read before
        `deadline` (`time.monotonic`)."""
        names = list(shas)
        stdin = "".join(f"{sha}\n" for sha in names).encode("ascii")
        args = [f"--git-dir={self.path(repo)}", "cat-file", "--batch-check=%(objecttype)"]
        left = min(READ_SECONDS, deadline - time.monotonic())
        if left <= 0:
            raise OSError("objects cannot be read: time limit")
        done = self.git.run(args, timeout=left, stdin=stdin)
        lines = done.out.decode("ascii", "replace").splitlines()
        if not done.ok or len(lines) != len(names):
            raise OSError(f"objects cannot be read: {done.reason()}")
        return {sha: None if line.endswith(" missing") else line for sha, line in zip(names, lines, strict=True)}

    def _bring(self, repo: str, sha: str, deadline: float) -> bool:
        """Fetch the missing commit `sha`, once for every request that waits for it; whether it is here now."""
        key = (repo, sha)
        now = time.monotonic()
        if now >= deadline:
            return False
        with self._lock:
            self._absent = {name: until for name, until in self._absent.items() if until > now}
            if key in self._absent:
                return False
            flight = self._flights.get(key)
            mine = flight is None
            if flight is None:
                flight = self._flights[key] = Future()
        if not mine:
            try:
                return flight.result(timeout=deadline - now)
            except TimeoutError:
                return False
        found = False
        try:
            found = self._fetch_commit(repo, sha, deadline)
        finally:
            with self._lock:
                del self._flights[key]
                if not found:
                    self._absent[key] = time.monotonic() + ABSENT_SECONDS
            flight.set_result(found)
            self.metrics.synced(repo, "miss", ok=found)
        return found

    def _fetch_commit(self, repo: str, sha: str, deadline: float) -> bool:
        try:
            done = self._fetch(repo, [sha], deadline - time.monotonic())
        except AppTokenError as error:
            LOG.info("miss repo=%s sha=%s failed: %s", repo, sha, error)
            return False
        if not done.ok:
            LOG.info("miss repo=%s sha=%s failed: %s", repo, sha, done.reason())
            return False
        try:
            return self.kinds(repo, [sha], deadline)[sha] == COMMIT
        except OSError as error:  # the look after the fetch ran out of the bound too: not here in time
            LOG.info("miss repo=%s sha=%s failed: %s", repo, sha, error)
            return False

    # keeping in step

    def sync(self, repo: str, trigger: str) -> bool:
        """The full fetch of `repo` (module docstring); a failure is logged and counted, never raised."""
        path = self.path(repo)
        try:
            if repo not in self._clean or not self.ready(repo):
                self._prepare(path)
            self._clean.discard(repo)
            done = self._fetch(repo, REFSPECS, FETCH_SECONDS, "--prune")
            if done.ok:
                self._clean.add(repo)
                _write_moment(path / SYNCED, self.clock())
            else:
                LOG.warning("sync repo=%s trigger=%s failed: %s", repo, trigger, done.reason())
        except Exception as error:
            # one repository must not end the worker that also serves the others; no message can hold a secret here
            LOG.warning("sync repo=%s trigger=%s failed: %s: %s", repo, trigger, type(error).__name__, error)
            self.metrics.synced(repo, trigger, ok=False)
            return False
        self.metrics.synced(repo, trigger, ok=done.ok)
        changed = done.err.count(b" -> ")
        if done.ok and changed and trigger == "reconcile":
            LOG.warning("reconcile repo=%s found %d changed refs no signal announced", repo, changed)
        return done.ok

    def _prepare(self, path: Path) -> None:
        """Create the repository where it is absent and remove the lock files of killed children."""
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not (path / "HEAD").is_file():
            (path / SYNCED).unlink(missing_ok=True)
            create(self.git, path)
        for lock in [*path.glob("*.lock"), *(path / "refs").rglob("*.lock"), *(path / "objects/info").rglob("*.lock")]:
            lock.unlink(missing_ok=True)

    def _fetch(self, repo: str, refspecs: Sequence[str], timeout: float, *options: str) -> Done:
        deadline = time.monotonic() + timeout
        token = None if self.tokens is None else self.tokens.token(repo, timeout=timeout)
        address = f"{self.settings.upstream}/{repo}.git"
        args = [f"--git-dir={self.path(repo)}", *FETCH, *options, "--end-of-options", address, *refspecs]
        return self.git.run(args, timeout=deadline - time.monotonic(), token=token)

    def maintain(self, repo: str) -> bool:
        """The daily maintenance of `repo` (module docstring); a failure is logged, never raised."""
        path = self.path(repo)
        expiry = f"{self.settings.keep_days}.days.ago"
        steps = (
            ("pack-refs", "--all", "--prune"),
            ("repack", "-d", "-l", "-q", "--cruft", f"--cruft-expiration={expiry}", "--write-bitmap-index"),
            ("prune", f"--expire={expiry}"),
            ("commit-graph", "write", "--reachable", "--no-progress"),
        )
        try:
            if not self.secure(repo):
                LOG.warning("maintenance repo=%s skipped: the data of sessions is not secured", repo)
                return False
            for step in steps:
                done = self.git.run([f"--git-dir={path}", *step], timeout=MAINTAIN_SECONDS)
                if not done.ok:
                    LOG.warning("maintenance repo=%s step=%s failed: %s", repo, step[0], done.reason())
                    return False
            _write_moment(path / MAINTAINED, self.clock())
        except Exception as error:
            LOG.warning("maintenance repo=%s failed: %s: %s", repo, type(error).__name__, error)
            return False
        self.measure(repo)
        return True

    def measure(self, repo: str) -> None:
        """Take the size of `repo` on the disk for the metrics."""
        self.metrics.disk(repo, sum(sizes(self.path(repo))))


def create(git: Git, path: Path) -> None:
    """An empty bare repository in the directory `path`."""
    args = ["init", "--bare", "--quiet", "--template=", "--object-format=sha1", "--initial-branch=main"]
    done = git.run([*args, "--end-of-options", str(path)], timeout=READ_SECONDS)
    if not done.ok:
        raise OSError(f"the repository cannot be created: {done.reason()}")


def sizes(path: Path) -> Iterator[int]:
    """The space each file below `path` takes on the disk."""
    for directory, _names, files in os.walk(path):
        for name in files:
            try:
                yield os.lstat(os.path.join(directory, name)).st_blocks * 512
            except FileNotFoundError:
                continue  # git replaced it meanwhile


def _moment(path: Path) -> float | None:
    try:
        return float(path.read_text("ascii"))
    except (OSError, ValueError):
        return None


def _write_moment(path: Path, moment: float) -> None:
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(f"{moment:.3f}\n", "ascii")
    fresh.replace(path)
