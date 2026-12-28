"""The answers of GitHub about a repository that many builds of the facts share (ADR-2939 "Requests of a build",
ADR-2032).

A build of the facts of auto-merge (`agent_hub.automerge.hubfacts`) reads the repository, the rules of its base and the
configuration files of its base and default branch. None of them belongs to one pull request, yet every build asked for
all of them. `Standing` keeps each answer across the builds of the process for as long as something says that it stands:

- **The repository and its branch rules** (`REPOSITORY_RE`: `/repos/{r}`, `/repos/{r}/rules/branches/{b}`): at most
  `STANDS_S`, and no longer once a delivery of `EVENTS` says that they changed (`said`, called by the relay of the
  stored deliveries, `agent_hub.webhooks.relay`). No row of the hub holds these answers, so a lost delivery costs at
  most the time.
- **A file or directory of a branch** (`/repos/{r}/contents/{path}?ref={branch}`): for as long as the branch has the
  tip it had when it was asked. The tip is proven by `tips`; without a proven tip nothing is kept and nothing is given,
  so the build asks GitHub as before. An answer asked within `SETTLES_S` after this process first saw the tip is not
  kept: GitHub's contents may be read from a replica that does not have the push yet.

**What proves a tip** (`tips`, one statement by the key of the repository): the newest delivered push of the listed
branch (`core_branch.pushed_sha`) and the pull reader's own read of the branch (`head_sha`) name the same commit, the
reader reads the repository without an error and its last completed reconciliation began at most `RECONCILED_S` ago, and
the hub merges nothing into the branch right now and merged nothing into it since that reconciliation began, less
`SETTLES_S`, that is not its tip: the push of a merge arrives after the merge, and until then the branch's row names the
commit before it. A repository without a webhook has no `pushed_sha`, a lost push shows
as a difference after the next reconciliation: neither has a proven tip.

A read that must see a merge the hub just made (`AppRead.fresh`, the migrations of a base) never comes from here.
No code is kept that was not kept before (E-67): these are the configuration files of a branch, which the ETag cache of
the App client keeps as well. The statement runs in the reader's job, never in a request of the Agent API (ADR-1191).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.pulls.github_app import KeptAnswers

STANDS_S = 300
"""How long the answers about a repository stand without a delivery that changes them (`hubfacts.REBUILD_S`: as often as
an unchanged pull request is built at most)."""
SETTLES_S = 10
"""How long after this process first saw a tip an answer of its branch is not kept yet (module docstring)."""
RECONCILED_S = 120
"""The most seconds since the start of the reader's last completed reconciliation (`heldchecks.RECONCILED_S`)."""
ANSWERS_MAX = 1024
ANSWERS_MAX_BYTES = 8 * 1024 * 1024
"""The answers and the characters of their JSON kept at most, the least recently used dropped first."""
BRANCHES_MAX = 1024
"""The most branches whose first sight of the tip is kept, far above the branches of the core repositories."""
EVENTS = frozenset({"repository", "repository_ruleset", "branch_protection_rule", "branch_protection_configuration"})
"""GitHub's events that say the repository or a rule of its branches changed."""
REPOSITORY_RE = re.compile(r"/repos/([^/]+/[^/]+)(?:/rules/branches/.+)?")
CONTENTS_RE = re.compile(r"/repos/([^/]+/[^/]+)/contents(?:/.*)?")
Query = tuple[tuple[str, str], ...]
Key = tuple[str, Query]
Tips = Mapping[str, str]
"""The proven tip of each listed branch of one repository, by the branch's name (`tips`)."""
Stood = frozenset[tuple[Key, str]]
"""The answers about a repository that stand at one time, each with its hash (`Standing.stood`)."""

_TIPS = (
    "WITH r AS (SELECT * FROM hub.core_repo WHERE id = %(repo)s AND reader = 'ok' AND read_error IS NULL"
    " AND reconciled_at >= %(since)s), m AS MATERIALIZED (SELECT q.base, q.merge_sha FROM r JOIN hub.merge_request q"
    " ON q.org_id = r.org_id AND q.repo = r.full_name WHERE q.state = 'running'"
    " OR (q.state = 'merged' AND q.ended_at >= r.reconciled_at - make_interval(secs => %(settles)s)))"
    " SELECT b.name, b.head_sha FROM r JOIN hub.core_branch b ON b.repo_id = r.id AND b.unlisted_at IS NULL"
    " WHERE b.head_sha IS NOT NULL AND b.pushed_sha = b.head_sha"
    " AND NOT EXISTS (SELECT 1 FROM m WHERE m.base = b.name AND m.merge_sha IS DISTINCT FROM b.head_sha)"
)


def hashed(data: Any) -> str:
    """The hash of an answer, as `Stood` names it."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def tips(connection: Any, repo_id: UUID, now: datetime) -> dict[str, str]:
    """The proven tips of the repository's listed branches (module docstring); a branch without one is left out."""
    since = now - timedelta(seconds=RECONCILED_S)
    rows = connection.execute(_TIPS, {"repo": repo_id, "since": since, "settles": SETTLES_S}).fetchall()
    return {str(name): str(sha) for name, sha in rows}


class Standing:
    """The kept answers of the process (module docstring), each under its path and query with what it stands on: the
    time it was asked, or the tip of its branch. Every method takes one lock and is called on any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._answers = KeptAnswers()
        self._first: dict[tuple[str, str], tuple[str, datetime]] = {}
        """The tip of each branch and when this process first saw it."""
        self._changes = 0
        """The changes said so far: an answer asked before one is not kept after it (`begin`)."""

    def begin(self) -> int:
        """The number an answer asked now is kept under (`keep`)."""
        with self._lock:
            return self._changes

    def ground(self, path: str, query: Query, proven: Tips, now: datetime) -> str | None:
        """What an answer of `path` and `query` stands on now: `""` for the repository and its rules, the proven tip for
        a file or directory of a branch, None for a read nothing stands for."""
        if REPOSITORY_RE.fullmatch(path) is not None:
            return ""
        match = CONTENTS_RE.fullmatch(path)
        if match is None or len(query) != 1 or query[0][0] != "ref":
            return None
        tip = proven.get(query[0][1])
        if tip is None:
            return None
        branch = (match.group(1).lower(), query[0][1])
        with self._lock:
            if self._first.get(branch, ("", now))[0] != tip:
                if len(self._first) >= BRANCHES_MAX:
                    self._first.clear()
                self._first[branch] = (tip, now)
        return tip

    def get(self, key: Key, ground: str, now: datetime) -> tuple[Any, str] | None:
        """The kept answer and its `Link` while it stands, else None. The answer is the kept one: copy it."""
        with self._lock:
            kept = self._answers.get(key)
            if kept is None:
                return None
            stood, (data, asked), link = kept
            if stood != ground or (not ground and now - asked >= timedelta(seconds=STANDS_S)):
                self._answers.drop(key)
                return None
            self._answers.move_to_end(key)
            return data, link

    def keep(self, key: Key, ground: str, answer: tuple[Any, str], *, asked: datetime, begun: int) -> None:
        """Keep the `answer` asked at `asked`, unless a change was said since (`begun`) or its tip is too new."""
        data, link = answer
        branch = None
        match = CONTENTS_RE.fullmatch(key[0].partition(":")[2])
        if ground and match is not None:
            branch = (match.group(1).lower(), key[1][0][1])
        size = len(json.dumps(data, separators=(",", ":"), default=str))
        with self._lock:
            if begun != self._changes:
                return
            if branch is not None:
                tip, seen = self._first.get(branch, ("", asked))
                if tip != ground or asked - seen < timedelta(seconds=SETTLES_S):
                    return
            self._answers.keep(key, (ground, (data, asked), link), size, ANSWERS_MAX, ANSWERS_MAX_BYTES)

    def forget(self, repo: str | None = None) -> None:
        """A delivery of `EVENTS` said that `repo` or a rule of it changed (None: which one is not said): the answers
        that stand on the time alone are asked again."""
        with self._lock:
            self._changes += 1
            for key in list(self._answers):
                match = REPOSITORY_RE.fullmatch(key[0].partition(":")[2])
                if match is not None and (repo is None or match.group(1).lower() == repo.lower()):
                    self._answers.drop(key)

    def stood(self, repo: str, base: str, now: datetime) -> Stood:
        """The answers about the repository and the rules of its branch `base` that stand now, each hashed: equal
        while no build would read another one (`agent_hub.automerge.unchanged`). Empty when none stands."""
        paths = (f"/repos/{repo}", f"/repos/{repo}/rules/branches/{base}")
        with self._lock:
            return frozenset(
                (key, hashed(kept[1][0]))
                for key, kept in self._answers.items()
                if key[0].partition(":")[2] in paths and now - kept[1][1] < timedelta(seconds=STANDS_S)
            )

    def settled(self, repo: str, branch: str, tip: str, now: datetime) -> bool:
        """Whether this process first saw `tip` as the branch's at least `SETTLES_S` ago."""
        with self._lock:
            kept, seen = self._first.get((repo.lower(), branch), ("", now))
        return kept == tip and now - seen >= timedelta(seconds=SETTLES_S)

    def clear(self) -> None:
        """Forget everything (a test)."""
        with self._lock:
            self._answers.clear()
            self._first.clear()


def whole(stood: Stood, repo: str, base: str) -> bool:
    """Whether `stood` holds both an answer about the repository and one about the rules of its branch `base`: a change
    said during a build drops the answers it read before, and the ones it read after say nothing of those."""
    paths = {key[0].partition(":")[2] for key, _hash in stood}
    return paths == {f"/repos/{repo}", f"/repos/{repo}/rules/branches/{base}"}


STANDING = Standing()
"""The set of the hub process, which the pull reader and the job `pulls.ready` share."""


def said(event: str, body: bytes) -> None:
    """A stored delivery arrived: one of `EVENTS` makes the answers about its repository asked again, or those about
    every repository when it names none (a ruleset of the organization) or does not read."""
    if event not in EVENTS:
        return
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        payload = None
    repository = payload.get("repository") if isinstance(payload, dict) else None
    name = repository.get("full_name") if isinstance(repository, dict) else None
    STANDING.forget(name if isinstance(name, str) else None)
