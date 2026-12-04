"""The migration numbers of every open pull request as a commit status (HOT-54, ADR-386 section 2).

The CI controller (`controller.Controller.poll`) hands each repository's open pull requests to `MigrationGate.poll`:

1. Per base branch the declaration `.agent/migrations.json` of the base (`migration_numbers.read_series`); a base
   without it is not checked and gets no status.
2. Per head the pull request's files (`read_changes`), read once per head, and of its new files in a series the base
   names in `.agent/migration-ids.json` (ADR-504 section 6) the `-- requires:` lines (`blob`, one blob per file and
   head, kept with the head).
3. Per base and declared directory the file names on the base (`read_listing`), read on every poll while a pull request
   on that base touches a migration: the base moves under a pull request that does not (GitHub's `304` for an
   unchanged directory is not counted, `GitHubClient` cache). For a series a pull request renames a file in (the
   repair of a duplicate, ADR-504 section 7) also `released.txt` of that directory, once per poll and base.
4. The assessment (`migration_numbers.settle`: in ID series with the tie-break against the IDs the other open pull
   requests on the same base add) and the overlaps with them become the status `agent/migrations` on the head:
   `failure` "not mergeable: ..." with the number or ID to take, or `success` (also "no migration", so the context
   can be a required check of the branch; a late ID is named as information). A status is posted again only when it
   changes, for example when the base took the number meanwhile.

It runs nothing of the repository and reads only names and the headers of new ID migrations, so it covers every open
pull request - also one the controller refuses to check because no session of the platform created it. A read that
fails leaves the pull request as it was until the next poll (`ci.migrations_failed call=<read> error=<kind>`) - on a
base with an ID series every pull request of that base that adds an ID, since the unread one could share it; log
lines name numbers and codes, no repository or file.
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
    Inputs,
    Released,
    Series,
    SeriesError,
    describe,
    overlaps,
    relevant,
    renamed_in,
    requirements_of,
    settle,
    wanted,
)


class Reads(Protocol):
    async def series(self, repository: Repository, ref: str) -> tuple[Series, ...]: ...

    async def listing(self, repository: Repository, ref: str, directory: str) -> tuple[str, ...]: ...

    async def changes(self, repository: Repository, number: int) -> tuple[Change, ...]: ...

    async def blob(self, repository: Repository, sha: str) -> bytes: ...

    async def released(self, repository: Repository, ref: str, directory: str) -> Released: ...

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
    """A head the gate has read: its files and the status GitHub has."""

    sha: str
    changes: tuple[Change, ...]
    posted: tuple[str, str] | None = None
    requires: dict[str, tuple[str, ...] | None] = field(default_factory=dict)
    """The requirements of its new files in ID series that were read (path -> stems, None for a malformed line)."""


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
        declared: dict[str, tuple[Series, ...]] = {}
        for ref in sorted({pull.base_ref for pull in pulls}):
            try:
                declared[ref] = await self.reads.series(repository, ref)
            except (GitHubUnavailable, SeriesError) as error:
                self._fail("series", error)
        ready: list[tuple[Pull, Followed]] = []
        unread: set[str] = set()
        for pull in pulls:
            if not declared.get(pull.base_ref):
                continue
            followed = await self._follow(repository, pull)
            if followed is None:
                unread.add(pull.base_ref)
            else:
                ready.append((pull, followed))
        assessed = await self._assess(repository, declared, ready, unread)
        for pull, followed in ready:
            own = assessed.get(pull.number)
            if own is None:
                continue
            others = [
                (other.number, assessed[other.number])
                for other, _ in ready
                if other.number != pull.number and other.base_ref == pull.base_ref and other.number in assessed
            ]
            await self._post(repository, followed, describe(own, overlaps(own, others), pull.base_ref))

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

    async def _requires(
        self, repository: Repository, series: tuple[Series, ...], followed: Followed
    ) -> dict[str, tuple[str, ...] | None] | None:
        """The requirements of the head's new files in ID series, each blob read once per head; None when a read
        fails (the pull request waits for the next poll)."""
        for change in wanted(series, followed.changes):
            if change.path in followed.requires:
                continue
            assert change.sha is not None  # `wanted` takes only files with a blob
            try:
                followed.requires[change.path] = requirements_of(await self.reads.blob(repository, change.sha))
            except GitHubUnavailable as error:
                self._fail("blob", error)
                return None
        return followed.requires

    async def _released(
        self,
        repository: Repository,
        ref: str,
        series: tuple[Series, ...],
        followed: Followed,
        records: dict[tuple[str, str], Released | None],
    ) -> dict[str, Released] | None:
        """`released.txt` on `ref` of each series the head renames a file in, read once per poll and base
        (`records`); None when a read fails (the pull request waits for the next poll)."""
        found: dict[str, Released] = {}
        for entry in renamed_in(series, followed.changes):
            key = (ref, entry.dir)
            if key not in records:
                try:
                    records[key] = await self.reads.released(repository, ref, entry.dir)
                except GitHubUnavailable as error:
                    self._fail("released", error)
                    records[key] = None
            record = records[key]
            if record is None:
                return None
            found[entry.name] = record
        return found

    async def _assess(
        self,
        repository: Repository,
        declared: dict[str, tuple[Series, ...]],
        ready: Sequence[tuple[Pull, Followed]],
        unread: set[str],
    ) -> dict[int, Assessment]:
        """The assessments of the pull requests whose reads succeeded, per base with the tie-break among them. On a
        base with an ID series, a pull request that could not be read (`unread`: its files, the base's directory, a blob
        or `released.txt`) could share an ID with any other one, so no pull request of that base that adds an ID is
        assessed in this poll; the others do not depend on it."""
        listings: dict[tuple[str, str], tuple[str, ...] | None] = {}
        records: dict[tuple[str, str], Released | None] = {}
        groups: dict[str, dict[int, Inputs | None]] = {}
        for pull, followed in ready:
            series = declared[pull.base_ref]
            group = groups.setdefault(pull.base_ref, {})
            if not relevant(series, followed.changes):
                group[pull.number] = None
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
                    unread.add(pull.base_ref)
                    break
                base[entry.name] = names
            else:
                requires = await self._requires(repository, series, followed)
                released = (
                    None
                    if requires is None
                    else await self._released(repository, pull.base_ref, series, followed, records)
                )
                if requires is None or released is None:
                    unread.add(pull.base_ref)
                else:
                    group[pull.number] = Inputs(series, base, followed.changes, dict(requires), released)
        assessed: dict[int, Assessment] = {}
        for ref, group in groups.items():
            settled = settle(group)
            if ref in unread and any(entry.ids for entry in declared[ref]):
                settled = {number: item for number, item in settled.items() if not item.new_ids}
            assessed.update(settled)
        return assessed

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
