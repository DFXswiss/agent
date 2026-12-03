"""The migration numbers of every open pull request as a commit status (HOT-54, ADR-386 section 2).

The CI controller (`controller.Controller.poll`) hands each repository's open pull requests to `MigrationGate.poll`:

1. Per base branch the declaration `.agent/migrations.json` of the base (`migration_numbers.read_series`); a base
   without it is not checked and gets no status. With it, the series with IDs `.agent/migration-ids.json` of the base
   (`read_ids`, ADR-504 section 6; none without the file).
2. Per head the pull request's files (`read_changes`), read once per head, and the text of each new migration with an
   ID in a series with IDs (`read_blob`, for `requires`), read once per head and file.
3. Per base and declared directory the file names on the base (`read_listing`), read on every poll while a pull request
   on that base touches a migration: the base moves under a pull request that does not (GitHub's `304` for an
   unchanged directory is not counted, `GitHubClient` cache).
4. The assessment (`migration_numbers.assess`, with the tie-break of IDs among the open pull requests on the same base,
   `against`) and the overlaps with those pull requests become the status `agent/migrations` on the head: `failure`
   "not mergeable: ..." with the number or ID to take, or `success` (also "no migration", so the context can be a
   required check of the branch). A status is posted again only when it changes, for example when the base took the
   number meanwhile.

It runs nothing of the repository and reads only names and the texts of new migrations with IDs, so it covers every
open pull request - also one the controller refuses to check because no session of the platform created it. A read
that fails leaves the pull request as it was until the next poll (`ci.migrations_failed call=<read> error=<kind>`); on a
base with IDs it leaves every pull request of that base as it was, because the tie-break needs all of them (a pull
request left out could turn the one that shares its ID green). Log lines name numbers and codes, no repository or file.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from agent_runner.ci.github import GitHubUnavailable, Pull
from agent_runner.ci.repos import Repository
from agent_runner.github.migration_numbers import (
    CONTEXT,
    Assessment,
    Change,
    Series,
    SeriesError,
    against,
    assess,
    describe,
    overlaps,
    relevant,
    to_read,
)


class Reads(Protocol):
    async def series(self, repository: Repository, ref: str) -> tuple[Series, ...]: ...

    async def ids(self, repository: Repository, ref: str, series: tuple[Series, ...]) -> frozenset[str]: ...

    async def listing(self, repository: Repository, ref: str, directory: str) -> tuple[str, ...]: ...

    async def changes(self, repository: Repository, number: int) -> tuple[Change, ...]: ...

    async def blob(self, repository: Repository, sha: str) -> bytes: ...

    async def status(
        self,
        repository: Repository,
        sha: str,
        *,
        state: str,
        context: str,
        description: str,
        target_url: str | None = None,
    ) -> None: ...


@dataclass
class Followed:
    """A head the gate has read: its files, the texts of its new migrations with IDs by path and the status GitHub
    has."""

    sha: str
    changes: tuple[Change, ...]
    posted: tuple[str, str] | None = None
    texts: dict[str, bytes] = field(default_factory=dict)


@dataclass
class MigrationGate:
    reads: Reads
    log: Callable[[str], None]
    failed: Callable[[str], None] = lambda _call: None
    """Counts a failed read or status by call (the controller's `agent_ci_github_errors_total`)."""
    heads: dict[tuple[str, int], Followed] = field(default_factory=dict)

    def _fail(self, call: str, error: GitHubUnavailable | SeriesError) -> None:
        kind = error.kind if isinstance(error, GitHubUnavailable) else "declaration_invalid"
        self.failed(f"migrations_{call}")
        self.log(f"ci.migrations_failed call={call} error={kind}")

    async def poll(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """Module docstring steps 1-4 for the open pull requests of one repository."""
        numbers = {pull.number for pull in pulls}
        for key in [key for key in self.heads if key[0] == repository.key and key[1] not in numbers]:
            del self.heads[key]
        declared: dict[str, tuple[tuple[Series, ...], frozenset[str]]] = {}
        for ref in sorted({pull.base_ref for pull in pulls}):
            call = "series"
            try:
                series = await self.reads.series(repository, ref)
                call = "ids"
                declared[ref] = (series, await self.reads.ids(repository, ref, series) if series else frozenset())
            except (GitHubUnavailable, SeriesError) as error:
                self._fail(call, error)
        ready: list[tuple[Pull, Followed]] = []
        short: set[str] = set()
        for pull in pulls:
            if not declared.get(pull.base_ref, ((), frozenset()))[0]:
                continue
            followed = await self._follow(repository, pull)
            if followed is None:
                short.add(pull.base_ref)
            else:
                ready.append((pull, followed))
        assessed = await self._assess(repository, declared, ready, short)
        for pull, followed in ready:
            own = assessed.get(pull.number)
            if own is None or (declared[pull.base_ref][1] and pull.base_ref in short):
                continue  # the tie-break of IDs needs every pull request of the base
            others = [
                (other.number, assessed[other.number])
                for other, _ in ready
                if other.number != pull.number and other.base_ref == pull.base_ref and other.number in assessed
            ]
            judged = against(pull.number, own, others)
            await self._post(repository, followed, describe(judged, overlaps(own, others), pull.base_ref))

    async def _follow(self, repository: Repository, pull: Pull) -> Followed | None:
        key = (repository.key, pull.number)
        followed = self.heads.get(key)
        if followed is not None and followed.sha == pull.head_sha:
            return followed
        try:
            changes = await self.reads.changes(repository, pull.number)
        except GitHubUnavailable as error:
            self._fail("changes", error)
            return None
        self.heads[key] = Followed(pull.head_sha, changes)
        return self.heads[key]

    async def _assess(
        self,
        repository: Repository,
        declared: dict[str, tuple[tuple[Series, ...], frozenset[str]]],
        ready: Sequence[tuple[Pull, Followed]],
        short: set[str],
    ) -> dict[int, Assessment]:
        """The assessments of `ready`; a base whose texts could not all be read is added to `short`."""
        listings: dict[tuple[str, str], tuple[str, ...] | None] = {}
        assessed: dict[int, Assessment] = {}
        for pull, followed in ready:
            series, ids = declared[pull.base_ref]
            if not relevant(series, followed.changes):
                assessed[pull.number] = Assessment()
                continue
            if not await self._texts(repository, followed, to_read(series, ids, followed.changes)):
                short.add(pull.base_ref)
                continue
            base: dict[str, tuple[str, ...]] = {}
            for entry in series:
                key = (pull.base_ref, entry.dir)
                if key not in listings:
                    try:
                        listings[key] = await self.reads.listing(repository, pull.base_ref, entry.dir)
                    except GitHubUnavailable as error:
                        self._fail("listing", error)
                        listings[key] = None
                names = listings[key]
                if names is None:
                    break
                base[entry.name] = names
            else:
                assessed[pull.number] = assess(series, base, followed.changes, ids=ids, texts=followed.texts)
        return assessed

    async def _texts(self, repository: Repository, followed: Followed, wanted: Sequence[Change]) -> bool:
        """Reads the texts of `wanted` the head does not have yet; False when a read fails."""
        for change in wanted:
            if change.path in followed.texts or change.sha is None:
                continue
            try:
                followed.texts[change.path] = await self.reads.blob(repository, change.sha)
            except GitHubUnavailable as error:
                self._fail("blob", error)
                return False
        return True

    async def _post(self, repository: Repository, followed: Followed, want: tuple[str, str]) -> None:
        if followed.posted == want:
            return
        state, description = want
        try:
            await self.reads.status(repository, followed.sha, state=state, context=CONTEXT, description=description)
        except GitHubUnavailable as error:
            self._fail("status", error)
            return
        followed.posted = want
        self.log(f"ci.migrations_status sha={followed.sha[:12]} state={state}")
