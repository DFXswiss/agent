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

Any finding blocks the merge (`Assessment.blocked`): `github.merge` assesses the pull request against the current tip
of its base in its pre-check and again right before it merges, and refuses with `merge_refusal` (ADR-855), whether or
not any CI runs. `overlaps` names the other open pull requests on the same base
whose new migrations take a number this one takes too: a hint, since only one of them can be merged first and the
other then has to take the next number.

**Series with IDs** (ADR-504 section 6). A second file of the base, `.agent/migration-ids.json` (`IDS_PATH`,
`{"series": ["runner", "hub"]}`, names of declared series, each once), names the series whose new migrations take an
ID: `<id>_<name>.sql` with `id` the 14-digit UTC time of its creation (`Series.ids`). A base without the file, and
every series it does not name, keeps the numbers above. For a series it names the findings are:

- `changed`: as above.
- `name`: a new file that is not `<id>_<name>.sql`, also a new numbered file (`scripts/new_migration.py --convert`).
- `duplicate`: an ID that any ID series of the base already has, that another new file of the pull request in any ID
  series has (the first in series and name order keeps it), or that an open pull request with a lower number adds too
  (`others`, the tie-break of ADR-504 section 1; a merged one is on the base).
- `requires`: a `-- requires: <stem>` line of a new file (`requires`, read from its content) names a stem that is not
  in the same series on the base or among the pull request's new files with a valid name, or whose version is not
  smaller; a malformed requirement line is a `requires` finding too.

`taken` and `gap` do not exist there. For `name` and `duplicate`, `free` is a suggested ID: consecutive from one above
every ID of the base, of the pull request and of the other open pull requests that add one of its IDs - none (null)
while no ID exists anywhere yet, since only the time of creation makes a first ID, or when it would not fit 14 digits.
A new ID below the highest ID of its series on the base is late: no finding, only information (`Assessment.late`,
"applies after <id> on existing databases"). `overlaps` matches IDs across all ID series, numbers within their series.

**Repair of a duplicate on the base** (ADR-504 sections 6 and 7). When the base holds two migrations with the same
version - a number twice in one series, or an ID twice in its ID series - a pull request may rename the migrations no
release shipped. `released.txt` in each series directory (`RELEASED_NAME`, `parse_released`) lists the released stems,
`<stem> <release>` per line, after a first line `# seed <release>`. A rename of a base migration within its series
(`renamed`; GitHub's `changes` 0 when the bytes stay) next to such a duplicate is a repair (`Assessment.repairs`):

- the series after the repair (the base without the moved files, with the pull request's new files) must hold every
  version once (an ID also in no other ID series) and, numbered, `1`, `2`, ... without a gap; otherwise every rename
  of the series stays `changed` with "repair of a duplicate: the series is not unique and gapless after it"
  (`REPAIR_RESULT_TEXT`), so a repair that leaves the duplicate or opens a gap never passes;
- a file `released.txt` lists (also while only the seed is listed), or one with a smaller version than the duplicate,
  is never moved: its rename stays `changed` with the undo text;
- while no release above the seed is listed, the file cannot be trusted: the rename stays `changed`, with the text
  "repair of a duplicate: the review decides which files are unreleased" (`REPAIR_TEXT`) instead of the undo text;
- once it can be trusted, the rename gives no finding when its bytes stay or, in an ID series, when only its
  `-- requires:` lines changed (`Change.requirements_only`: the restamp rewrites the references to moved files); any
  other change of the bytes stays `changed`;
- the numbers and IDs of the pull request are judged against the base without the files it moves, so a repair may give
  its files numbers the moved files had.

`Finding.repair` holds the repair text of such a `changed` finding; the status and the keeper's notice name it
instead of the undo text.

A rename without a duplicate on the base stays `changed`, as before.

**Reads** (`read_series`, `read_listing`, `read_changes`, `read_requires`, `read_released`):
`GET /repos/{r}/contents/<path>?ref=<base>` (also `<dir>/released.txt` of a series the pull request renames a file in),
`GET /repos/{r}/pulls/{n}/files` and, for the new files of an ID series, `GET /repos/{r}/git/blobs/{sha}`
(`merge_base.blob`, which checks the content against its SHA) with the caller's client; they go through its response
cache, so an unchanged answer is a `304` that GitHub does not count (HOT-52), and a blob, whose content never changes,
is read once per content (ADR-370). A missing declaration or directory is empty, a missing `released.txt` is
`Released()`, never an error.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from agent_runner.github import merge_base
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.store.migration_files import FIRST_ID, STEM_RE, requirements, version_text

LAST_ID = 99_999_999_999_999
"""The largest ID: 14 digits."""

SERIES_PATH = ".agent/migrations.json"
IDS_PATH = ".agent/migration-ids.json"
"""The series of the base whose new migrations take an ID (ADR-504 section 6)."""
RELEASED_NAME = "released.txt"
"""The migrations releases shipped, in each series directory (ADR-504 sections 4 and 7)."""
SEED_RE = re.compile(r"# seed (?P<release>[1-9][0-9]{0,5})")
RELEASE_RE = re.compile(r"[1-9][0-9]{0,5}")
REPAIR_TEXT = "repair of a duplicate: the review decides which files are unreleased"
"""The `changed` finding of a repair while `released.txt` cannot be trusted (ADR-504 section 7)."""
REQUIRES_LINE_RE = re.compile(r"--[ \t]*requires:[ \t]*\S+")
"""A `-- requires:` line, stripped (`migration_files.requirements` reads them)."""
REPAIR_RESULT_TEXT = "repair of a duplicate: the series is not unique and gapless after it"
"""The `changed` finding of a repair that leaves a version twice or a gap in its series (ADR-504 section 6)."""
CONTEXT = "agent/migrations"
"""The commit status context of the check (`agent_runner.ci.migrations`)."""
MAX_SERIES = 8
MAX_DECLARATION_BYTES = 8192
MAX_LISTED = 20
"""Findings, new migrations and overlaps a body (`body_of`) names at most each."""
MAX_FILE_PAGES = 30
"""Pages of 100 files: GitHub lists at most 3000 files of a pull request."""
FILE_RE = re.compile(r"(?P<version>[0-9]{4})_(?P<name>[a-z0-9_]{1,64})\.sql")
ID_FILE_RE = re.compile(r"(?P<version>[1-9][0-9]{13})_(?P<name>[a-z0-9_]{1,64})\.sql")
"""A migration of an ID series: the 14-digit UTC time of its creation, then the name (ADR-504 section 1)."""
ANY_FILE_RE = re.compile(r"(?P<version>[0-9]{4}|[1-9][0-9]{13})_(?P<name>[a-z0-9_]{1,64})\.sql")
SERIES_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
DIR_RE = re.compile(r"[A-Za-z0-9._-]{1,100}(/[A-Za-z0-9._-]{1,100}){0,15}")
CODES = ("changed", "name", "taken", "duplicate", "gap", "requires")
NEW_STATUSES = ("added", "copied", "renamed")
DESCRIPTION_MAX = 140
FILE_MAX = 255
"""A file name in a body is cut to this length."""


class SeriesError(Exception):
    """A declaration does not fit (the JSON pointer of the first problem); `path` names the file."""

    def __init__(self, pointer: str, path: str = SERIES_PATH) -> None:
        super().__init__(f"{path} invalid at {pointer or '/'}")
        self.pointer = pointer
        self.path = path


@dataclass(frozen=True)
class Series:
    name: str
    dir: str
    ids: bool = False
    """New migrations of the series take an ID (`IDS_PATH`), not the next number."""


@dataclass(frozen=True)
class Change:
    """One file of a pull request: its path, GitHub's status, for a rename the former path, and its blob."""

    path: str
    status: str
    previous: str | None = None
    sha: str | None = None
    changes: int | None = None
    """GitHub's count of changed lines: 0 for a rename that keeps the bytes."""
    requirements_only: bool = False
    """A rename whose changed lines are all `-- requires:` lines (GitHub's `patch`; the keeper compares the blobs):
    the restamp of an ID repair may rewrite them (ADR-504 section 6)."""


@dataclass(frozen=True)
class Finding:
    series: str
    code: str
    file: str
    free: int | None = None
    """The number the file has to take, in an ID series a suggested ID (None for `changed` and `requires`, and in an ID
    series also while no ID exists yet or none fits 14 digits)."""
    repair: str | None = None
    """The repair text of a `changed` rename next to a duplicate on the base (`REPAIR_TEXT`, `REPAIR_RESULT_TEXT`;
    module docstring)."""


@dataclass(frozen=True)
class Overlap:
    number: int
    series: str
    version: int


@dataclass(frozen=True)
class Assessment:
    findings: tuple[Finding, ...] = ()
    added: tuple[tuple[str, int], ...] = ()
    """The new migrations of the pull request: (series, number or ID), in order."""
    free: Mapping[str, int] = field(default_factory=dict)
    """One above the highest number of each numbered series on the base; for an ID series one above every ID the
    suggestions start from (the findings carry no suggestion when none is usable)."""
    late: tuple[tuple[str, int, int], ...] = ()
    """New IDs below the highest ID of their series on the base: (series, ID, that highest ID)."""
    ids: frozenset[str] = frozenset()
    """The series that take IDs."""
    repairs: frozenset[str] = frozenset()
    """The series in which the pull request repairs a duplicate of the base (module docstring)."""

    @property
    def blocked(self) -> bool:
        return bool(self.findings)

    @property
    def touches(self) -> bool:
        """The pull request adds or changes a migration."""
        return bool(self.findings or self.added)

    @property
    def new_ids(self) -> tuple[int, ...]:
        """The IDs of the new migrations in ID series (the tie-break with other pull requests)."""
        return tuple(version for series, version in self.added if series in self.ids)


@dataclass(frozen=True)
class Inputs:
    """What an assessment of one pull request reads: the base's series and file names, the pull request's files and
    the requirements of its new files in ID series (path -> stems, None for a malformed requirement line)."""

    series: tuple[Series, ...]
    base: Mapping[str, Sequence[str]]
    changes: tuple[Change, ...]
    requires: Mapping[str, tuple[str, ...] | None] = field(default_factory=dict)
    released: Mapping[str, Released] = field(default_factory=dict)


@dataclass(frozen=True)
class Released:
    """`released.txt` of a series: the released stems with their release, and the seed's release."""

    stems: Mapping[str, int] = field(default_factory=dict)
    seed: int | None = None

    @property
    def trusted(self) -> bool:
        """A release above the seed is listed: the release script keeps the file (ADR-504 section 7)."""
        return self.seed is not None and any(release > self.seed for release in self.stems.values())


def parse_released(raw: bytes) -> Released:
    """`released.txt` (module docstring); a file that is not UTF-8, has no `# seed` first line or a line that does not
    fit is `Released()`, which is never trusted."""
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return Released()
    seed = SEED_RE.fullmatch(lines[0].strip()) if lines else None
    if seed is None:
        return Released()
    stems: dict[str, int] = {}
    for line in lines[1:]:
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        stem, _, release = text.partition(" ")
        if STEM_RE.fullmatch(stem) is None or RELEASE_RE.fullmatch(release) is None or stem in stems:
            return Released()
        stems[stem] = int(release)
    return Released(stems, int(seed["release"]))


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


def parse_ids(raw: bytes, series: Sequence[Series]) -> tuple[Series, ...]:
    """`series` with `ids` set for the names `IDS_PATH` lists (module docstring); `SeriesError` naming `IDS_PATH` for a
    file that does not fit: not `{"series": [...]}`, no name, a name twice or one that is not declared."""
    if len(raw) > MAX_DECLARATION_BYTES:
        raise SeriesError("", IDS_PATH)
    try:
        data: Any = json.loads(raw)
    except ValueError:
        raise SeriesError("", IDS_PATH) from None
    if not isinstance(data, dict) or set(data) != {"series"}:
        raise SeriesError("", IDS_PATH)
    names = data["series"]
    if not isinstance(names, list) or not 0 < len(names) <= MAX_SERIES:
        raise SeriesError("/series", IDS_PATH)
    declared = {entry.name for entry in series}
    for index, name in enumerate(names):
        if not isinstance(name, str) or name not in declared or names.index(name) != index:
            raise SeriesError(f"/series/{index}", IDS_PATH)
    return tuple(replace(entry, ids=entry.name in names) for entry in series)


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


def _id_versions(names: Iterable[str]) -> set[int]:
    return {int(match["version"]) for match in map(ID_FILE_RE.fullmatch, names) if match is not None}


Rename = tuple[str, str, bool, bool]
"""A base migration renamed within its series: old name, new name, whether its bytes stay, whether only `-- requires:`
lines changed."""


def _sorted_changes(
    series: Sequence[Series], listed: Mapping[str, set[str]], changes: Iterable[Change]
) -> tuple[list[Finding], dict[str, list[str]], dict[str, list[Rename]]]:
    """The `changed` findings, the new `*.sql` file names per series and the renames of base migrations within their
    series (judged by `_repairs`)."""
    findings: list[Finding] = []
    new: dict[str, list[str]] = {entry.name: [] for entry in series}
    renames: dict[str, list[Rename]] = {entry.name: [] for entry in series}
    for change in changes:
        old = _member(series, change.previous if change.status == "renamed" else change.path)
        current = _member(series, change.path)
        edits = change.status in ("removed", "modified", "changed", "renamed")
        if edits and old is not None and old[1] in listed[old[0].name]:
            if change.status == "renamed" and current is not None and current[0] == old[0]:
                renames[old[0].name].append((old[1], current[1], change.changes == 0, change.requirements_only))
            else:
                findings.append(Finding(old[0].name, "changed", old[1]))
        if change.status in NEW_STATUSES and current is not None:
            new[current[0].name].append(current[1])
    return findings, new, renames


def renamed_in(series: Sequence[Series], changes: Iterable[Change]) -> list[Series]:
    """The series in which a change renames a file within the series directory (whose `released.txt` a repair needs)."""
    found: list[Series] = []
    for change in changes:
        old, current = _member(series, change.previous), _member(series, change.path)
        same = change.status == "renamed" and old is not None and current is not None and old[0] == current[0]
        if same and old is not None and old[0] not in found:
            found.append(old[0])
    return found


def _duplicates(entry: Series, series: Sequence[Series], listed: Mapping[str, set[str]]) -> set[int]:
    """The versions of this series that two migrations have: a number twice in this series, or an ID twice in the ID
    series (in this one or in two of them) of which one file is in this one. Files are counted, not versions."""
    if not entry.ids:
        numbers = [int(match["version"]) for match in map(FILE_RE.fullmatch, listed[entry.name]) if match is not None]
        return {number for number in numbers if numbers.count(number) > 1}
    counts: dict[int, int] = {}
    for other in series:
        if other.ids:
            for match in map(ID_FILE_RE.fullmatch, listed[other.name]):
                if match is not None:
                    counts[int(match["version"])] = counts.get(int(match["version"]), 0) + 1
    return {version for version in _id_versions(listed[entry.name]) if counts[version] > 1}


def _clean(entry: Series, series: Sequence[Series], result: Mapping[str, set[str]]) -> bool:
    """The series after a repair holds every version once (an ID also in no other ID series) and, numbered, `1`, `2`,
    ... without a gap."""
    if _duplicates(entry, series, result):
        return False
    if entry.ids:
        return True
    numbers = sorted(int(match["version"]) for match in map(FILE_RE.fullmatch, result[entry.name]) if match is not None)
    return numbers == list(range(1, len(numbers) + 1))


def _repairs(
    series: Sequence[Series],
    listed: Mapping[str, set[str]],
    changed: tuple[Mapping[str, list[Rename]], Mapping[str, list[str]]],
    released: Mapping[str, Released],
) -> tuple[list[Finding], dict[str, set[str]]]:
    """The findings of the renames of base migrations and the files a repair moves, per series (module docstring);
    `changed`: the renames and the new file names of the pull request."""
    renames, new = changed
    findings: list[Finding] = []
    duplicates = {entry.name: _duplicates(entry, series, listed) for entry in series}
    moved: dict[str, set[str]] = {
        entry.name: {item[0] for item in renames[entry.name]} if duplicates[entry.name] else set() for entry in series
    }
    result = {
        entry.name: (listed[entry.name] - moved[entry.name])
        | {name for name in new[entry.name] if name.endswith(".sql")}
        for entry in series
    }
    for entry in series:
        record = released.get(entry.name, Released())
        clean = _clean(entry, series, result)
        first = min(duplicates[entry.name], default=0)
        for old, _new, kept, rewritten in renames[entry.name]:
            match = ANY_FILE_RE.fullmatch(old)
            if not duplicates[entry.name]:
                findings.append(Finding(entry.name, "changed", old))
            elif not clean:
                findings.append(Finding(entry.name, "changed", old, repair=REPAIR_RESULT_TEXT))
            elif old.removesuffix(".sql") in record.stems or match is None or int(match["version"]) < first:
                findings.append(Finding(entry.name, "changed", old))  # released, or before the duplicate
            elif not record.trusted:
                findings.append(Finding(entry.name, "changed", old, repair=REPAIR_TEXT))
            elif not (kept or (entry.ids and rewritten)):
                findings.append(Finding(entry.name, "changed", old))
    return findings, moved


def _numbered(
    entry: Series, listed: set[str], names: list[str], findings: list[Finding]
) -> tuple[list[tuple[str, int]], int]:
    """The findings of the new files of a numbered series (appended to `findings`), its added migrations and `free`."""
    on_base = _versions(listed)
    next_free = max(on_base, default=0) + 1
    good: list[tuple[int, str]] = []
    bad: list[Finding] = []
    for name in sorted(names):
        match = FILE_RE.fullmatch(name)
        if match is None:
            bad.append(Finding(entry.name, "name", name, None))
        else:
            good.append((int(match["version"]), name))
    good.sort()
    slots = range(next_free, next_free + len(good) + len(bad))
    kept: dict[int, str] = {}
    for version, name in good:
        if version in slots and version not in kept and name not in listed:
            kept[version] = name
    left = iter([slot for slot in slots if slot not in kept])
    numbers = [version for version, _name in good]
    for version, name in good:
        if kept.get(version) == name:
            continue
        code = "taken" if version in on_base else "duplicate" if numbers.count(version) > 1 else "gap"
        findings.append(Finding(entry.name, code, name, next(left)))
    findings.extend(Finding(entry.name, "name", finding.file, next(left)) for finding in bad)
    return [(entry.name, version) for version, _name in good], next_free


def _stem_version(stem: str) -> int:
    return int(stem.partition("_")[0])


def _with_ids(
    entries: Sequence[Series],
    listed: Mapping[str, set[str]],
    new: Mapping[str, list[str]],
    requires: Mapping[str, tuple[str, ...] | None],
    *,
    lower: set[int],
    sharing: Iterable[int],
) -> tuple[list[Finding], list[tuple[str, int]], list[tuple[str, int, int]], int]:
    """The findings of the new files of the ID series (module docstring), their added migrations, the late ones and the
    first suggested ID. `lower`: the IDs open pull requests with a lower number add; `sharing`: every ID of the open
    pull requests that add one of this pull request's IDs."""
    on_base = {entry.name: _id_versions(listed[entry.name]) for entry in entries}
    base_ids = set().union(*on_base.values())
    good: list[tuple[Series, int, str]] = []
    bad: list[tuple[Series, str]] = []
    for entry in entries:
        for name in sorted(new[entry.name]):
            match = ID_FILE_RE.fullmatch(name)
            if match is None:
                bad.append((entry, name))
            else:
                good.append((entry, int(match["version"]), name))
    top = max([*base_ids, *(version for _entry, version, _name in good), *sharing, FIRST_ID - 1])
    count = len(good) + len(bad)
    # no ID anywhere yet (the switch), or none left below 14 digits: no suggestion, the tool takes the time
    usable = top >= FIRST_ID and top + count <= LAST_ID
    suggested: Iterator[int | None] = iter(range(top + 1, top + 1 + count) if usable else [None] * count)
    findings: list[Finding] = []
    added: list[tuple[str, int]] = []
    late: list[tuple[str, int, int]] = []
    seen: set[int] = set()
    known = {
        entry.name: {name.removesuffix(".sql") for name in listed[entry.name] if ANY_FILE_RE.fullmatch(name)}
        | {name.removesuffix(".sql") for owner, _version, name in good if owner is entry}
        for entry in entries
    }
    for entry, version, name in good:
        added.append((entry.name, version))
        if version in base_ids or version in seen or version in lower:
            findings.append(Finding(entry.name, "duplicate", name, next(suggested)))
        else:
            highest = max(on_base[entry.name], default=0)
            if version < highest:
                late.append((entry.name, version, highest))
        seen.add(version)
        stems = requires.get(f"{entry.dir}/{name}", ())
        if stems is None or any(stem not in known[entry.name] or _stem_version(stem) >= version for stem in stems):
            findings.append(Finding(entry.name, "requires", name, None))
    findings.extend(Finding(entry.name, "name", name, next(suggested)) for entry, name in bad)
    return findings, added, late, top + 1


def assess(
    series: Sequence[Series],
    base: Mapping[str, Iterable[str]],
    changes: Iterable[Change],
    *,
    requires: Mapping[str, tuple[str, ...] | None] | None = None,
    number: int | None = None,
    others: Iterable[tuple[int, Iterable[int]]] = (),
    released: Mapping[str, Released] | None = None,
) -> Assessment:
    """The findings of a pull request's changes against the base's file names per series (module docstring).

    `requires`: the requirements of the new files of ID series (path -> stems, None for a malformed line; a file it
    does not name requires nothing). `number` and `others` (the other open pull requests on the same base with the IDs
    they add) give the tie-break of ADR-504 section 1. `released`: `released.txt` of the series, for a repair."""
    every = {entry.name: {name for name in base.get(entry.name, ()) if name.endswith(".sql")} for entry in series}
    findings, new, renames = _sorted_changes(series, every, changes)
    found, moved = _repairs(series, every, (renames, new), released or {})
    findings.extend(found)
    listed = {name: names - moved[name] for name, names in every.items()}
    added: dict[str, list[tuple[str, int]]] = {}
    free: dict[str, int] = {}
    for entry in series:
        if not entry.ids:
            added[entry.name], free[entry.name] = _numbered(entry, listed[entry.name], new[entry.name], findings)
    with_ids = [entry for entry in series if entry.ids]
    late: list[tuple[str, int, int]] = []
    if with_ids:
        mine = {version for entry in with_ids for version in _id_versions(new[entry.name])}
        rivals = [(other, set(ids)) for other, ids in others if other != number]
        lower = {version for other, ids in rivals if number is not None and other < number for version in ids}
        sharing = [version for _other, ids in rivals if ids & mine for version in ids]
        found, own, late, first = _with_ids(with_ids, listed, new, requires or {}, lower=lower, sharing=sharing)
        findings.extend(found)
        for entry in with_ids:
            added[entry.name] = [item for item in own if item[0] == entry.name]
            free[entry.name] = first
    order = {code: index for index, code in enumerate(CODES)}
    names = [entry.name for entry in series]
    findings.sort(key=lambda item: (names.index(item.series), order[item.code], item.file))
    return Assessment(
        tuple(findings),
        tuple(item for entry in series for item in added[entry.name]),
        free,
        tuple(late),
        frozenset(entry.name for entry in with_ids),
        frozenset(name for name, files in moved.items() if files),
    )


def settle(pulls: Mapping[int, Inputs | None]) -> dict[int, Assessment]:
    """The assessments of the open pull requests on one base (number -> inputs, None for one that touches no
    migration directory), each with the tie-break against the IDs the others add."""
    first = {
        number: Assessment()
        if found is None
        else assess(found.series, found.base, found.changes, requires=found.requires, released=found.released)
        for number, found in pulls.items()
    }
    settled: dict[int, Assessment] = {}
    for number, found in pulls.items():
        if found is None or not first[number].new_ids:
            settled[number] = first[number]
            continue
        others = [(other, item.new_ids) for other, item in first.items() if other != number and item.new_ids]
        settled[number] = assess(
            found.series,
            found.base,
            found.changes,
            requires=found.requires,
            number=number,
            others=others,
            released=found.released,
        )
    return settled


def overlaps(own: Assessment, others: Iterable[tuple[int, Assessment]]) -> tuple[Overlap, ...]:
    """The other pull requests (number, assessment) whose new migrations take a number of `own` in the same series,
    or an ID `own` takes in any ID series."""
    mine = set(own.added)
    mine_ids = set(own.new_ids)
    found: set[Overlap] = set()
    for number, other in others:
        for series, version in other.added:
            same = version in mine_ids if series in other.ids else (series, version) in mine
            if same:
                found.add(Overlap(number, series, version))
    return tuple(sorted(found, key=lambda item: (item.number, item.series, item.version)))


def _clip(text: str) -> str:
    return text if len(text) <= DESCRIPTION_MAX else text[: DESCRIPTION_MAX - 3] + "..."


def _reason(first: Finding, base_ref: str, ids: bool) -> str:
    if first.code == "changed":
        return (
            f"renames {first.file}: {first.repair}" if first.repair else f"changes {first.file}, already on {base_ref}"
        )
    if first.code == "name":
        return (
            f"{first.file} is not <id>_<name>.sql (scripts/new_migration.py)"
            if ids
            else f"{first.file} is not NNNN_<name>.sql"
        )
    if first.code == "duplicate":
        return f"ID {first.file[:14]} is not unique" if ids else f"{first.file[:4]} is used twice"
    if first.code == "requires":
        return f"{first.file} requires a migration that is missing or not older"
    return {
        "taken": f"{first.file[:4]} is taken on {base_ref}",
        "gap": f"{first.file[:4]} leaves a gap",
    }[first.code]


def describe(assessment: Assessment, found: Sequence[Overlap], base_ref: str) -> tuple[str, str]:
    """The commit status `(state, description)` of an assessment: `failure` when it blocks, else `success`."""
    if assessment.blocked:
        first = assessment.findings[0]
        reason = _reason(first, base_ref, first.series in assessment.ids)
        use = "" if first.free is None else f", use {version_text(first.free)}"
        more = "" if len(assessment.findings) == 1 else f" (+{len(assessment.findings) - 1} more)"
        return "failure", _clip(f"not mergeable: {first.series} {reason}{use}{more}")
    if not assessment.added:
        return "success", "no migration"
    taken = ", ".join(f"{series} {version_text(version)}" for series, version in assessment.added)
    late = ""
    if assessment.late:
        late = f"; applies after {version_text(max(item[2] for item in assessment.late))} on existing databases"
    if not found:
        return "success", _clip(f"{taken} free on {base_ref}{late}")
    others = ", ".join(sorted({f"#{item.number}" for item in found}, key=lambda text: int(text[1:])))
    if any(item.version >= FIRST_ID for item in found):
        return "success", _clip(f"{taken} free; also added by {others}: the lowest number keeps it{late}")
    return "success", _clip(f"{taken} free; also taken by {others}: whoever merges second renumbers")


MERGE_LISTED = 3
"""Findings the refusal of `github.merge` (`merge_refusal`) names at most."""
MERGE_MESSAGE_MAX = 1024
"""The longest error message an operation answer carries (`operations.extensions.message_text`)."""
MERGE_FIX = (
    "Bring the base in with github.merge_base, rename only the branch's own new migrations to the next free numbers"
    " (and the references to them), commit with merge: true, push, and merge the new head."
)


def _ascii(text: str) -> str:
    """`text` with every character that is not printable ASCII replaced by `?` (an answer's message is ASCII)."""
    return "".join(char if " " <= char <= "~" else "?" for char in text)


def _merge_finding(item: Finding, base_ref: str, ids: bool) -> str:
    reason = f"{item.series} {_reason(item, base_ref, ids)}"
    if item.free is None:
        return reason
    free = version_text(item.free)
    match = ANY_FILE_RE.fullmatch(item.file)
    if match is None:
        return f"{reason}; the next free {'ID' if ids else 'number'} is {free}"
    return f"{reason}; rename {item.file} to {free}_{match['name']}.sql"


def merge_refusal(assessment: Assessment, base_ref: str) -> str | None:
    """The message `github.merge` refuses with when merging the pull request into the current `base_ref` would leave
    a migration version twice, a gap or another finding of `assess` (ADR-855); None when nothing blocks. It names at
    most `MERGE_LISTED` findings with the number or ID to take, and the way to fix them; printable ASCII of at most
    `MERGE_MESSAGE_MAX` characters."""
    if not assessment.blocked:
        return None
    listed = assessment.findings[:MERGE_LISTED]
    parts = "; ".join(_merge_finding(item, base_ref, item.series in assessment.ids) for item in listed)
    rest = len(assessment.findings) - len(listed)
    more = f" (+{rest} more)" if rest else ""
    head = f"This merge would break the migration series of {base_ref}: "
    tail = f"{more}. {MERGE_FIX}"
    room = MERGE_MESSAGE_MAX - len(head) - len(tail)
    named = parts if len(parts) <= room else parts[: room - 3] + "..."
    return _ascii(head + named + tail)


def body_of(assessment: Assessment, found: Sequence[Overlap]) -> dict[str, Any]:
    """The `migrations` object of a pull request's state (`contracts/requests/objects.json` `migration_check`): a late
    new migration names the highest ID of its series on the base it applies after (`late`)."""
    after = {(series, version): highest for series, version, highest in assessment.late}

    def added(series: str, version: int) -> dict[str, Any]:
        item: dict[str, Any] = {"series": series, "version": version}
        if (series, version) in after:
            item["late"] = after[(series, version)]
        return item

    return {
        "blocked": assessment.blocked,
        "findings": [
            {"series": item.series, "code": item.code, "file": item.file[:FILE_MAX], "free": item.free}
            for item in assessment.findings[:MAX_LISTED]
        ],
        "added": [added(series, version) for series, version in assessment.added[:MAX_LISTED]],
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


async def _file(client: GitHubClient, repo: str, ref: str, path: str) -> bytes | None:
    try:
        answer = await client.request("GET", f"/repos/{repo}/contents/{path}", params={"ref": ref})
    except GitHubError as error:
        if error.kind == "not_found":
            return None
        raise
    return _contents(answer.data)


async def read_series(client: GitHubClient, repo: str, ref: str) -> tuple[Series, ...]:
    """The series the base `ref` declares, with the ID series of `IDS_PATH`; () without a declaration. `SeriesError`
    for a declaration or an `IDS_PATH` that does not fit."""
    raw = await _file(client, repo, ref, SERIES_PATH)
    if raw is None:
        return ()
    series = parse_series(raw)
    ids = await _file(client, repo, ref, IDS_PATH)
    return series if ids is None else parse_ids(ids, series)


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
    path, status, previous, sha = (
        item.get("filename"),
        item.get("status"),
        item.get("previous_filename"),
        item.get("sha"),
    )
    if not isinstance(path, str) or not isinstance(status, str):
        return None
    count, patch = item.get("changes"), item.get("patch")
    return Change(
        path,
        status,
        previous if isinstance(previous, str) else None,
        sha if isinstance(sha, str) else None,
        count if isinstance(count, int) and not isinstance(count, bool) else None,
        isinstance(patch, str) and requirements_only(patch),
    )


def requirements_only(patch: str) -> bool:
    """Whether every changed line of a patch (GitHub's `patch` of a file) is a `-- requires:` line."""
    changed = [line[1:] for line in patch.splitlines() if line[:1] in ("+", "-")]
    return bool(changed) and all(REQUIRES_LINE_RE.fullmatch(line.strip()) for line in changed)


async def read_changes(client: GitHubClient, repo: str, number: int) -> tuple[Change, ...]:
    """The files of the pull request (GitHub's `pulls/{n}/files`, at most 3000)."""
    items = await client.items(f"/repos/{repo}/pulls/{number}/files", max_pages=MAX_FILE_PAGES)
    return tuple(change for change in (_change(item) for item in items) if change is not None)


async def read_released(client: GitHubClient, repo: str, ref: str, directory: str) -> Released:
    """`released.txt` of a series directory on `ref`; `Released()` (never trusted) when it is missing."""
    raw = await _file(client, repo, ref, f"{directory}/{RELEASED_NAME}")
    return Released() if raw is None else parse_released(raw)


def requirements_of(raw: bytes) -> tuple[str, ...] | None:
    """The stems a migration's header requires; None when it is not UTF-8 or a requirement line is malformed."""
    try:
        return requirements(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def wanted(series: Sequence[Series], changes: Iterable[Change]) -> list[Change]:
    """The new files with an ID name in ID series, whose requirements an assessment reads (`read_requires`)."""
    found: list[Change] = []
    for change in changes:
        member = _member(series, change.path)
        if (
            change.status in NEW_STATUSES
            and change.sha is not None
            and member is not None
            and member[0].ids
            and ID_FILE_RE.fullmatch(member[1]) is not None
        ):
            found.append(change)
    return found


async def read_requires(
    client: GitHubClient, repo: str, series: Sequence[Series], changes: Iterable[Change]
) -> dict[str, tuple[str, ...] | None]:
    """The requirements of the new files of ID series (`wanted`), one blob each."""
    found: dict[str, tuple[str, ...] | None] = {}
    for change in wanted(series, changes):
        assert change.sha is not None  # `wanted` takes only files with a blob
        found[change.path] = requirements_of(await merge_base.blob(client, repo, change.sha))
    return found


@dataclass
class Reader:
    """The inputs of the assessments of several pull requests with one client (`inputs`; the caller assesses them with
    `settle`): each base's declaration, directories and needed `released.txt` files are read once."""

    client: GitHubClient
    declared: dict[tuple[str, str], tuple[Series, ...]] = field(default_factory=dict)
    listed: dict[tuple[str, str, str], tuple[str, ...]] = field(default_factory=dict)
    records: dict[tuple[str, str, str], Released] = field(default_factory=dict)

    async def inputs(self, repo: str, number: int, base_ref: str) -> Inputs | Literal[False] | None:
        """What the assessment of one pull request reads: False when the base declares no series, None when the pull
        request touches no migration directory (the base's directories are then not read), else its `Inputs`."""
        key = (repo.lower(), base_ref)
        if key not in self.declared:
            self.declared[key] = await read_series(self.client, repo, base_ref)
        series = self.declared[key]
        if not series:
            return False
        changes = await read_changes(self.client, repo, number)
        if not relevant(series, changes):
            return None
        base: dict[str, tuple[str, ...]] = {}
        for entry in series:
            where = (*key, entry.dir)
            if where not in self.listed:
                self.listed[where] = await read_listing(self.client, repo, base_ref, entry.dir)
            base[entry.name] = self.listed[where]
        requires = await read_requires(self.client, repo, series, changes)
        released: dict[str, Released] = {}
        for entry in renamed_in(series, changes):
            where = (*key, entry.dir)
            if where not in self.records:
                self.records[where] = await read_released(self.client, repo, base_ref, entry.dir)
            released[entry.name] = self.records[where]
        return Inputs(series, base, changes, requires, released)
