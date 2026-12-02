"""Migration numbers of a pull request against its base (HOT-54, ADR-386 section 2).

The runner store and the hub load their migrations `NNNN_<name>.sql` only as the gapless series 0001, 0002, ...
(`agent_runner.store.migrate`, `agent_hub.db.migrate`): two pull requests that each take the next free number of their
branch merge without a conflict at GitHub (the files are named differently) and leave the base with one number twice -
a runner or hub of that base does not start (`migration_invalid`, #370 on 2026-12-01). This module says, before the
merge, whether a pull request would do that.

**Series.** The base branch declares its migration directories in `.agent/migrations.json` (`SERIES_PATH`):

```json
{"series": [{"name": "runner", "dir": "src/agent_runner/store/migrations"},
            {"name": "hub", "dir": "src/agent_hub/db/migrations"}]}
```

`name`: 1-32 of `[a-z0-9_-]`, starting with a letter; `dir`: a relative path without `..`, `.` or an empty segment;
both unique, at most `MAX_SERIES`. The declaration is always read from the **base**, so a pull request cannot switch off
its own check; a base without the file has no series and nothing is checked. A migration is a `*.sql` file directly in
the directory; the loaders take exactly these.

**Assessment** (`assess`) of the files a pull request changes (GitHub's `pulls/{n}/files`: the change from the merge
base to the head) against the file names of each directory on the base:

- `changed`: the pull request modifies, removes or renames a migration the base has. Its checksum is recorded in
  every database that applied it (`migration_checksum_mismatch`); a migration on the base is never edited.
- `name`: a new `*.sql` file that is not `NNNN_<name>.sql` (four digits, then 1-64 of `[a-z0-9_]`).
- The new migrations of a series, ordered by number and name, must take the numbers `free`, `free + 1`, ... where
  `free` is one above the highest number on the base. Each that does not is `taken` (the base has the number),
  `duplicate` (another new file of the pull request has it) or `gap` (a number would be skipped), with the number it
  has to take (`free`).

Any finding blocks the merge (`Assessment.blocked`). `overlaps` names the other open pull requests on the same base
whose new migrations take a number this one takes too: a hint, since only one of them can be merged first and the
other then has to take the next number.

**Reads** (`read_series`, `read_listing`, `read_changes`): `GET /repos/{r}/contents/<path>?ref=<base>` and
`GET /repos/{r}/pulls/{n}/files` with the caller's client; they go through its response cache, so an unchanged
answer is a `304` that GitHub does not count (HOT-52). A missing declaration or directory is empty, never an error.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_runner.github.client import GitHubClient, GitHubError

SERIES_PATH = ".agent/migrations.json"
CONTEXT = "agent/migrations"
"""The commit status context of the check (`agent_runner.ci.migrations`)."""
MAX_SERIES = 8
MAX_DECLARATION_BYTES = 8192
MAX_LISTED = 20
"""Findings, new migrations and overlaps a body (`body_of`) names at most each."""
MAX_FILE_PAGES = 30
"""Pages of 100 files: GitHub lists at most 3000 files of a pull request."""
FILE_RE = re.compile(r"(?P<version>[0-9]{4})_(?P<name>[a-z0-9_]{1,64})\.sql")
SERIES_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
DIR_RE = re.compile(r"[A-Za-z0-9._-]{1,100}(/[A-Za-z0-9._-]{1,100}){0,15}")
CODES = ("changed", "name", "taken", "duplicate", "gap")
DESCRIPTION_MAX = 140
FILE_MAX = 255
"""A file name in a body is cut to this length."""


class SeriesError(Exception):
    """The declaration does not fit (the JSON pointer of the first problem)."""

    def __init__(self, pointer: str) -> None:
        super().__init__(f"{SERIES_PATH} invalid at {pointer or '/'}")
        self.pointer = pointer


@dataclass(frozen=True)
class Series:
    name: str
    dir: str


@dataclass(frozen=True)
class Change:
    """One file of a pull request: its path, GitHub's status and, for a rename, the former path."""

    path: str
    status: str
    previous: str | None = None


@dataclass(frozen=True)
class Finding:
    series: str
    code: str
    file: str
    free: int | None = None
    """The number the file has to take (None for `changed`)."""


@dataclass(frozen=True)
class Overlap:
    number: int
    series: str
    version: int


@dataclass(frozen=True)
class Assessment:
    findings: tuple[Finding, ...] = ()
    added: tuple[tuple[str, int], ...] = ()
    """The new migrations of the pull request: (series, number), in order."""
    free: Mapping[str, int] = field(default_factory=dict)
    """One above the highest number of each series on the base."""

    @property
    def blocked(self) -> bool:
        return bool(self.findings)

    @property
    def touches(self) -> bool:
        """The pull request adds or changes a migration."""
        return bool(self.findings or self.added)


def parse_series(raw: bytes) -> tuple[Series, ...]:
    """The series of a declaration (module docstring); `SeriesError` for one that does not fit."""
    if len(raw) > MAX_DECLARATION_BYTES:
        raise SeriesError("")
    try:
        data: Any = json.loads(raw)
    except ValueError:
        raise SeriesError("") from None
    if not isinstance(data, dict) or set(data) != {"series"}:
        raise SeriesError("")
    entries = data["series"]
    if not isinstance(entries, list) or not 0 < len(entries) <= MAX_SERIES:
        raise SeriesError("/series")
    found: list[Series] = []
    for index, entry in enumerate(entries):
        pointer = f"/series/{index}"
        if not isinstance(entry, dict) or set(entry) != {"name", "dir"}:
            raise SeriesError(pointer)
        name, directory = entry["name"], entry["dir"]
        if not isinstance(name, str) or SERIES_NAME_RE.fullmatch(name) is None:
            raise SeriesError(f"{pointer}/name")
        if (
            not isinstance(directory, str)
            or DIR_RE.fullmatch(directory) is None
            or any(part in (".", "..") for part in directory.split("/"))
        ):
            raise SeriesError(f"{pointer}/dir")
        if any(other.name == name for other in found):
            raise SeriesError(f"{pointer}/name")
        if any(other.dir == directory for other in found):
            raise SeriesError(f"{pointer}/dir")
        found.append(Series(name, directory))
    return tuple(found)


def _split(path: str) -> tuple[str, str]:
    directory, _, name = path.rpartition("/")
    return directory, name


def _member(series: Sequence[Series], path: str | None) -> tuple[Series, str] | None:
    """The series whose directory holds `path` directly as a `*.sql` file, with the file name."""
    if path is None:
        return None
    directory, name = _split(path)
    if not name.endswith(".sql"):
        return None
    found = next((entry for entry in series if entry.dir == directory), None)
    return None if found is None else (found, name)


def relevant(series: Sequence[Series], changes: Iterable[Change]) -> bool:
    """Whether any change touches a migration directory."""
    return any(_member(series, change.path) or _member(series, change.previous) for change in changes)


def _versions(names: Iterable[str]) -> dict[int, str]:
    found: dict[int, str] = {}
    for name in sorted(names):
        match = FILE_RE.fullmatch(name)
        if match is not None:
            found.setdefault(int(match["version"]), name)
    return found


def _sorted_changes(
    series: Sequence[Series], listed: Mapping[str, set[str]], changes: Iterable[Change]
) -> tuple[list[Finding], dict[str, list[str]]]:
    """The `changed` findings and the new `*.sql` file names per series."""
    findings: list[Finding] = []
    new: dict[str, list[str]] = {entry.name: [] for entry in series}
    for change in changes:
        old = _member(series, change.previous if change.status == "renamed" else change.path)
        edits = change.status in ("removed", "modified", "changed", "renamed")
        if edits and old is not None and old[1] in listed[old[0].name]:
            findings.append(Finding(old[0].name, "changed", old[1]))
        current = _member(series, change.path)
        if change.status in ("added", "copied", "renamed") and current is not None:
            new[current[0].name].append(current[1])
    return findings, new


def assess(series: Sequence[Series], base: Mapping[str, Iterable[str]], changes: Iterable[Change]) -> Assessment:
    """The findings of a pull request's changes against the base's file names per series (module docstring)."""
    added: list[tuple[str, int]] = []
    free: dict[str, int] = {}
    listed = {entry.name: {name for name in base.get(entry.name, ()) if name.endswith(".sql")} for entry in series}
    findings, new = _sorted_changes(series, listed, changes)
    for entry in series:
        on_base = _versions(listed[entry.name])
        next_free = max(on_base, default=0) + 1
        free[entry.name] = next_free
        good: list[tuple[int, str]] = []
        for name in sorted(new[entry.name]):
            match = FILE_RE.fullmatch(name)
            if match is None:
                findings.append(Finding(entry.name, "name", name, None))
            else:
                good.append((int(match["version"]), name))
        good.sort()
        added.extend((entry.name, version) for version, _name in good)
        bad = [finding for finding in findings if finding.series == entry.name and finding.code == "name"]
        slots = range(next_free, next_free + len(good) + len(bad))
        kept: dict[int, str] = {}
        for version, name in good:
            if version in slots and version not in kept and name not in listed[entry.name]:
                kept[version] = name
        left = iter([slot for slot in slots if slot not in kept])
        numbers = [version for version, _name in good]
        for version, name in good:
            if kept.get(version) == name:
                continue
            code = "taken" if version in on_base else "duplicate" if numbers.count(version) > 1 else "gap"
            findings.append(Finding(entry.name, code, name, next(left)))
        for finding in bad:
            findings[findings.index(finding)] = Finding(entry.name, "name", finding.file, next(left))
    order = {code: index for index, code in enumerate(CODES)}
    findings.sort(key=lambda item: ([entry.name for entry in series].index(item.series), order[item.code], item.file))
    return Assessment(tuple(findings), tuple(added), free)


def overlaps(own: Assessment, others: Iterable[tuple[int, Assessment]]) -> tuple[Overlap, ...]:
    """The other pull requests (number, assessment) whose new migrations take a number `own` takes too."""
    mine = set(own.added)
    found = {
        Overlap(number, series, version)
        for number, other in others
        for series, version in other.added
        if (series, version) in mine
    }
    return tuple(sorted(found, key=lambda item: (item.number, item.series, item.version)))


def _clip(text: str) -> str:
    return text if len(text) <= DESCRIPTION_MAX else text[: DESCRIPTION_MAX - 3] + "..."


def describe(assessment: Assessment, found: Sequence[Overlap], base_ref: str) -> tuple[str, str]:
    """The commit status `(state, description)` of an assessment: `failure` when it blocks, else `success`."""
    if assessment.blocked:
        first = assessment.findings[0]
        reason = {
            "changed": f"changes {first.file}, already on {base_ref}",
            "name": f"{first.file} is not NNNN_<name>.sql",
            "taken": f"{first.file[:4]} is taken on {base_ref}",
            "duplicate": f"{first.file[:4]} is used twice",
            "gap": f"{first.file[:4]} leaves a gap",
        }[first.code]
        use = "" if first.free is None else f", use {first.free:04d}"
        more = "" if len(assessment.findings) == 1 else f" (+{len(assessment.findings) - 1} more)"
        return "failure", _clip(f"not mergeable: {first.series} {reason}{use}{more}")
    if not assessment.added:
        return "success", "no migration"
    taken = ", ".join(f"{series} {version:04d}" for series, version in assessment.added)
    if not found:
        return "success", _clip(f"{taken} free on {base_ref}")
    others = ", ".join(sorted({f"#{item.number}" for item in found}, key=lambda text: int(text[1:])))
    return "success", _clip(f"{taken} free; also taken by {others}: whoever merges second renumbers")


def body_of(assessment: Assessment, found: Sequence[Overlap]) -> dict[str, Any]:
    """The `migrations` object of a pull request's state (`contracts/requests/objects.json` `migration_check`)."""
    return {
        "blocked": assessment.blocked,
        "findings": [
            {"series": item.series, "code": item.code, "file": item.file[:FILE_MAX], "free": item.free}
            for item in assessment.findings[:MAX_LISTED]
        ],
        "added": [{"series": series, "version": version} for series, version in assessment.added[:MAX_LISTED]],
        "overlaps": [
            {"number": item.number, "series": item.series, "version": item.version} for item in found[:MAX_LISTED]
        ],
    }


# -- reads at GitHub -------------------------------------------------------------------------------------------------


def _contents(data: object) -> bytes:
    if not isinstance(data, dict) or data.get("encoding") != "base64" or not isinstance(data.get("content"), str):
        raise GitHubError("invalid_response")
    try:
        return base64.b64decode(data["content"], validate=False)
    except (binascii.Error, ValueError):
        raise GitHubError("invalid_response") from None


async def read_series(client: GitHubClient, repo: str, ref: str) -> tuple[Series, ...]:
    """The series the base `ref` declares; () without a declaration. `SeriesError` for one that does not fit."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/contents/{SERIES_PATH}", params={"ref": ref})
    except GitHubError as error:
        if error.kind == "not_found":
            return ()
        raise
    return parse_series(_contents(answer.data))


async def read_listing(client: GitHubClient, repo: str, ref: str, directory: str) -> tuple[str, ...]:
    """The file names in `directory` on `ref`; () when it does not exist."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/contents/{directory}", params={"ref": ref})
    except GitHubError as error:
        if error.kind == "not_found":
            return ()
        raise
    if not isinstance(answer.data, list):
        raise GitHubError("invalid_response", status=answer.status)
    names: list[str] = []
    for item in answer.data:
        if isinstance(item, dict) and item.get("type") == "file" and isinstance(item.get("name"), str):
            names.append(item["name"])
    return tuple(names)


def _change(item: object) -> Change | None:
    if not isinstance(item, dict):
        return None
    path, status, previous = item.get("filename"), item.get("status"), item.get("previous_filename")
    if not isinstance(path, str) or not isinstance(status, str):
        return None
    return Change(path, status, previous if isinstance(previous, str) else None)


async def read_changes(client: GitHubClient, repo: str, number: int) -> tuple[Change, ...]:
    """The files of the pull request (GitHub's `pulls/{n}/files`, at most 3000)."""
    items = await client.items(f"/repos/{repo}/pulls/{number}/files", max_pages=MAX_FILE_PAGES)
    return tuple(change for change in (_change(item) for item in items) if change is not None)


@dataclass
class Reader:
    """Assessments of several pull requests with one client: each base's declaration and directories are read once."""

    client: GitHubClient
    declared: dict[tuple[str, str], tuple[Series, ...]] = field(default_factory=dict)
    listed: dict[tuple[str, str, str], tuple[str, ...]] = field(default_factory=dict)

    async def check(self, repo: str, number: int, base_ref: str) -> Assessment | None:
        """The assessment of one pull request against its base; None when the base declares no series. The base's
        directories are read only when the pull request touches one."""
        key = (repo.lower(), base_ref)
        if key not in self.declared:
            self.declared[key] = await read_series(self.client, repo, base_ref)
        series = self.declared[key]
        if not series:
            return None
        changes = await read_changes(self.client, repo, number)
        if not relevant(series, changes):
            return Assessment()
        base: dict[str, tuple[str, ...]] = {}
        for entry in series:
            where = (*key, entry.dir)
            if where not in self.listed:
                self.listed[where] = await read_listing(self.client, repo, base_ref, entry.dir)
            base[entry.name] = self.listed[where]
        return assess(series, base, changes)
