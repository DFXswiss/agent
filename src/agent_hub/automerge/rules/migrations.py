"""The migration series of a base for auto-merge (ADR-1316 P5): copies of the reading of
`agent_runner.github.migration_numbers` (`SeriesError`, `Series`, `parse_series`, `parse_ids`, `read_series` without
its read as `series_of`, `relevant`, the decoding of a contents answer as `contents`) and of the two facts
`agent_runner.github.automerge` builds on it (`migrations_state`, `migration_files`), the device's words kept, compared
with them by `tests/platform/hub/automerge/rules/test_migrations_parity.py`.

The base declares its migration directories in `.agent/migrations.json` (`SERIES_PATH`) and the series that take IDs
in `.agent/migration-ids.json` (`IDS_PATH`); the declaration is always read from the base. A migration is a `*.sql` file
directly in a series directory.

The backbone's calls (`agent_hub.automerge.rules.__init__`), through its `read.GitHubRead` (`read_series`):

- `state(read, repo, base_ref, statuses, files)`: the fact `migrations`; a declaration that does not read raises its
  `GitHubAppError`, as the device's `migrations_state` let its `GitHubError` through.
- `files(read, repo, base_ref, paths)`: the fact `migration_files`; a read that fails is true, as the device's
  `migration_files` took it, except a `read.HOLDING` code, which is re-raised.

**The hub judges the migrations itself** (ADR-855, addendum of 2026-12-26): only a device's CI controller writes the
status `agent/migrations`, so without one a head with a migration waited for ever. `state` judges the files the head
changes against the base's tip (`judge`) with the rules of the status - `judged` says of the same files what
`migration_numbers.assess` calls not blocked, but for the tie-break with other open pull requests: the hub merges one
after the other, and the second one is judged again on the base the first one changed (`merging.executor._base_moved`).

- The controller may report the check as a check run of the platform's App instead of a status, or as both; the build
  hands `state` that run among the `statuses` (`checks.with_own_run`), so "status" below means either. An unfinished
  run beside a clearly newer green status of the App is left out (`hubfacts._counting`).
- A status that is there and not `success` decides as before: the hub's judgement never lifts it.
- A head that changes a migration passes only when the hub's judgement passes, also beside a green status, which may
  be older than the base's tip.
- A read of the judgement that fails is `missing`, which holds the head until the next build.
- What the hub cannot judge - a list of files GitHub may have cut, more than `MAX_NEW` new migrations, a directory
  GitHub does not list whole or a declaration that does not fit - keeps the word of the status, but a `success` only
  when it is the App's own (`proven`, `hubfacts._own_success`): any other account or App may post that name.

The names on the base come from the git tree of each series directory (`_listing`): GitHub's contents answer of a
directory ends at 1,000 entries without a word. Each build asks GitHub for the directory and `released.txt` of the base
itself (`FreshRead.fresh`), never taking what another build of the pass read before a merge. The requirements of a new
file (`-- requires:`) come from its blob, read once per blob (`REQUIRED`).
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from agent_hub.automerge.rules.read import FreshRead, GitHubRead, is_holding
from agent_hub.db.migration_files import FILE_RE, ID_DIGITS, STEM_RE, requirements
from agent_hub.pulls.github_app import GitHubAppError

SERIES_PATH = ".agent/migrations.json"
IDS_PATH = ".agent/migration-ids.json"
MAX_SERIES = 8
MAX_DECLARATION_BYTES = 8192
SERIES_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
DIR_RE = re.compile(r"[A-Za-z0-9._-]{1,100}(/[A-Za-z0-9._-]{1,100}){0,15}")
MIGRATIONS = "agent/migrations"
"""The commit status of the migration check (`automerge.MIGRATIONS`)."""
RELEASED_NAME = "released.txt"
"""The migrations releases shipped, in each series directory (ADR-504 sections 4 and 7)."""
SEED_RE = re.compile(r"# seed (?P<release>[1-9][0-9]{0,5})")
RELEASE_RE = re.compile(r"[1-9][0-9]{0,5}")
REQUIRES_LINE_RE = re.compile(r"--[ \t]*requires:[ \t]*\S+")
EDITS = ("removed", "modified", "changed", "renamed")
NEW_STATUSES = ("added", "copied", "renamed")
STATUSES = frozenset({*EDITS, *NEW_STATUSES, "unchanged"})
"""What GitHub says of a file of a pull request; a record of a migration without one of them is not judged (`judge`)."""
TREE_TYPES = ("blob", "tree", "commit")
"""The types of a git tree's entries; an entry of another one is not judged (`_listing`)."""
LISTED_TYPES = ("file", "dir", "symlink", "submodule")
"""The types of the entries of GitHub's contents answer of a directory; an entry of another one is not judged either."""
SYMLINK = "120000"
"""The mode of a symbolic link in a git tree: no file, as GitHub's contents answer names it."""
MAX_NEW = 500
"""More new migrations than this are not judged (`judge`): each one costs a counted read of its blob."""
MAX_LISTED = 1000
"""GitHub's contents answer of a directory holds at most this many entries."""
REQUIRED_MAX = 4096
"""The blobs `REQUIRED` holds at most, the least recently used dropped first."""
REQUIRED: OrderedDict[str, tuple[str, ...] | None] = OrderedDict()
"""The requirements of each new migration's blob (`<repo>@<blob sha>`; None for a malformed line), no other content: a
blob SHA names its content, so a later build of the same head reads no blob again."""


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


def contents(data: object) -> bytes:
    """The bytes of a `GET /repos/{r}/contents/{path}` answer (`migration_numbers._contents`); `ValueError` for an
    answer out of form (the device's `invalid_response`)."""
    if not isinstance(data, dict) or data.get("encoding") != "base64" or not isinstance(data.get("content"), str):
        raise ValueError("invalid_response")
    try:
        return base64.b64decode(data["content"], validate=False)
    except (binascii.Error, ValueError):
        raise ValueError("invalid_response") from None


def parse_series(raw: bytes) -> tuple[Series, ...]:
    """The series of a declaration; `SeriesError` for one that does not fit."""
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
    """`series` with `ids` set for the names `IDS_PATH` lists; `SeriesError` naming `IDS_PATH` for a file that does
    not fit."""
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


def series_of(declaration: bytes | None, ids: bytes | None) -> tuple[Series, ...]:
    """The series the base declares (`migration_numbers.read_series` with both files read: None for a file the base
    does not have), with the ID series; () without a declaration. `SeriesError` for a file that does not fit."""
    if declaration is None:
        return ()
    series = parse_series(declaration)
    return series if ids is None else parse_ids(ids, series)


def _member(series: Sequence[Series], path: str | None) -> bool:
    """Whether `path` is a `*.sql` file directly in a series directory."""
    if path is None:
        return False
    directory, _, name = path.rpartition("/")
    return name.endswith(".sql") and any(entry.dir == directory for entry in series)


def relevant(series: Sequence[Series], paths: Iterable[tuple[str, str | None]]) -> bool:
    """Whether a changed file `(path, previous path)` touches a migration directory (`migration_numbers.relevant`)."""
    return any(_member(series, path) or _member(series, previous) for path, previous in paths)


def migration_files(series: Sequence[Series] | None, paths: list[str] | None) -> bool:
    """The fact `migration_files` (`automerge.migration_files`): a changed path is a `.sql` file directly in a series
    directory the base declares; true when the file list may be cut (None) or the declaration does not fit or read
    (`series` None)."""
    if paths is None or series is None:
        return True
    return relevant(series, [(path, None) for path in paths])


def migrations_state(declared: bool, statuses: Sequence[Mapping[str, Any]]) -> str:
    """The fact `migrations` (`automerge.migrations_state`): `undeclared` for a base without series (a declaration that
    does not fit is a declaration), else the head's newest status `agent/migrations`: `missing`, `success`, `pending`
    or `failure`."""
    if not declared:
        return "undeclared"
    found = [status["state"] for status in statuses if status["context"] == MIGRATIONS]
    if not found:
        return "missing"
    return {"success": "success", "pending": "pending"}.get(found[0], "failure")


# -- the judgement (`migration_numbers.assess`) ----------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    """One file of a pull request (`migration_numbers.Change`): its path, GitHub's status, the former path of a rename,
    its blob, whether its bytes stay and whether only its `-- requires:` lines changed."""

    path: str
    status: str
    previous: str | None = None
    sha: str | None = None
    kept: bool = False
    requirements_only: bool = False


@dataclass(frozen=True)
class Released:
    """`released.txt` of a series: the released stems with their release, and the seed's release."""

    stems: Mapping[str, int] = field(default_factory=dict)
    seed: int | None = None

    @property
    def trusted(self) -> bool:
        """A release above the seed is listed: the release script keeps the file (ADR-504 section 7)."""
        return self.seed is not None and any(release > self.seed for release in self.stems.values())


def parse_released(text: str) -> Released:
    """`released.txt`; a file without its `# seed` line or with a line that does not fit is never trusted."""
    lines = text.splitlines()
    seed = SEED_RE.fullmatch(lines[0].strip()) if lines else None
    if seed is None:
        return Released()
    stems: dict[str, int] = {}
    for line in lines[1:]:
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        stem, _, release = entry.partition(" ")
        if STEM_RE.fullmatch(stem) is None or RELEASE_RE.fullmatch(release) is None or stem in stems:
            return Released()
        stems[stem] = int(release)
    return Released(stems, int(seed["release"]))


REQUIREMENTS_ONLY = "requirements_only"
"""The key of a changed file kept without its patch (`agent_hub.automerge.hubfacts.AppRead`): what
`requirements_only` said of it while the patch was read."""


def requirements_only(item: Mapping[str, Any]) -> bool:
    """Whether every changed line of the file's `patch` is a `-- requires:` line."""
    patch = item.get("patch")
    if not isinstance(patch, str):
        return False
    changed = [line[1:] for line in patch.splitlines() if line[:1] in ("+", "-")]
    return bool(changed) and all(REQUIRES_LINE_RE.fullmatch(line.strip()) for line in changed)


def _only_requirements(item: Mapping[str, Any]) -> bool:
    return item.get(REQUIREMENTS_ONLY) is True or requirements_only(item)


def _named(value: object) -> bool:
    """Whether GitHub's answer names the part: a text that is not empty."""
    return isinstance(value, str) and value != ""


def changes_of(files: Iterable[Mapping[str, Any]]) -> list[Change]:
    """GitHub's files of a pull request (`GET .../pulls/{n}/files`) as the judgement reads them; a record without a
    path, or a renamed one without the path it had, raises, since it may be a migration."""
    found: list[Change] = []
    for item in files:
        path, status, previous, sha = (item.get(name) for name in ("filename", "status", "previous_filename", "sha"))
        if not isinstance(path, str) or not path or (status == "renamed" and not _named(previous)):
            raise GitHubAppError("invalid_answer")
        previous, sha = (value if _named(value) else None for value in (previous, sha))
        count = item.get("changes")
        kept = type(count) is int and count == 0
        found.append(Change(path, str(status), previous, sha, kept, _only_requirements(item)))
    return found


def _entry(series: Sequence[Series], path: str | None) -> tuple[Series, str] | None:
    """The series whose directory holds `path` directly as a `*.sql` file, with the file name."""
    directory, _, name = (path or "").rpartition("/")
    found = next((entry for entry in series if entry.dir == directory), None)
    return None if found is None or not name.endswith(".sql") else (found, name)


def _version(entry: Series, name: str) -> int | None:
    """The number of a file of a numbered series, the ID of one of an ID series; None for any other name."""
    match = FILE_RE.fullmatch(name)
    if match is None or (len(match["version"]) == ID_DIGITS) != entry.ids:
        return None
    return int(match["version"])


def _versions(entry: Series, names: Iterable[str]) -> list[int]:
    return [version for version in (_version(entry, name) for name in names) if version is not None]


Names = Mapping[str, set[str]]
"""The `*.sql` file names per series name."""


def _duplicates(entry: Series, series: Sequence[Series], names: Names) -> set[int]:
    """The versions of this series that two files have: a number in this series, an ID in any ID series."""
    others = [other for other in series if other.ids] if entry.ids else [entry]
    every = [version for other in others for version in _versions(other, names[other.name])]
    return {version for version in _versions(entry, names[entry.name]) if every.count(version) > 1}


def _repairs(entry: Series, series: Sequence[Series], names: tuple[Names, Names], *, renames: list[tuple[str, Change]],
             released: Released) -> bool:  # fmt: skip
    """Whether the renames of base migrations within a series are the repair of a duplicate of the base (ADR-504 section
    6); `names`: the files of the base and those after the pull request."""
    listed, result = names
    duplicates = _duplicates(entry, series, listed)
    numbers = sorted(_versions(entry, result[entry.name]))
    gapless = entry.ids or numbers == list(range(1, len(numbers) + 1))
    if not duplicates or _duplicates(entry, series, result) or not gapless or not released.trusted:
        return False
    for old, change in renames:
        match = FILE_RE.fullmatch(old)
        if match is None or int(match["version"]) < min(duplicates) or old.removesuffix(".sql") in released.stems:
            return False
        if not (change.kept or (entry.ids and change.requirements_only)):
            return False
    return True


def _new_fit(series: Sequence[Series], base: Names, new: Names) -> bool:
    """Whether the new files take the next numbers of a numbered series, and in an ID series an ID nothing has yet."""
    ids = [version for entry in series if entry.ids for version in _versions(entry, base[entry.name])]
    taken = set(ids)
    for entry in series:
        versions = sorted(_versions(entry, new[entry.name]))
        if len(versions) != len(new[entry.name]):
            return False  # a name that is no migration of this series
        if entry.ids:
            if len(set(versions)) != len(versions) or taken & set(versions):
                return False
            taken |= set(versions)
        else:
            free = max(_versions(entry, base[entry.name]), default=0) + 1
            if versions != list(range(free, free + len(versions))):
                return False
    return True


def _required_fit(series: Sequence[Series], result: Names, requires: Mapping[str, tuple[str, ...] | None]) -> bool:
    """Whether each requirement of a new file (path -> stems, None for a malformed line) is a smaller version of its
    series after the pull request."""
    for path, stems in requires.items():
        member = _entry(series, path)
        version = None if member is None else _version(*member)
        if member is None or version is None or stems is None:
            return False
        known = {name.removesuffix(".sql") for name in result[member[0].name] if FILE_RE.fullmatch(name)}
        if any(stem not in known or int(stem.partition("_")[0]) >= version for stem in stems):
            return False
    return True


def judged(
    series: Sequence[Series],
    base: Mapping[str, Iterable[str]],
    changes: Iterable[Change],
    *,
    released: Mapping[str, Released],
    requires: Mapping[str, tuple[str, ...] | None],
) -> bool:
    """Whether the changes leave each series of the base whole: what `migration_numbers.assess` calls not blocked,
    without the tie-break against other pull requests (module docstring)."""
    listed = {entry.name: {name for name in base.get(entry.name, ()) if name.endswith(".sql")} for entry in series}
    new: dict[str, list[str]] = {entry.name: [] for entry in series}
    renames: dict[str, list[tuple[str, Change]]] = {entry.name: [] for entry in series}
    for change in changes:
        current = _entry(series, change.path)
        old = _entry(series, change.previous) if change.status == "renamed" else current
        if change.status in EDITS and old is not None and old[1] in listed[old[0].name]:
            if change.status != "renamed" or current is None or current[0] != old[0]:
                return False  # a migration of the base is never edited
            renames[old[0].name].append((old[1], change))
        if change.status in NEW_STATUSES and current is not None:
            new[current[0].name].append(current[1])
    added = {name: set(names) for name, names in new.items()}
    if any(len(added[name]) != len(names) for name, names in new.items()):
        return False
    left = {name: names - {old for old, _change in renames[name]} for name, names in listed.items()}
    result = {name: names | added[name] for name, names in left.items()}
    repaired = all(
        _repairs(entry, series, (listed, result), renames=renames[entry.name],
                 released=released.get(entry.name, Released()))
        for entry in series
        if renames[entry.name]
    )  # fmt: skip
    return repaired and _new_fit(series, left, added) and _required_fit(series, result, requires)


# -- the backbone's calls --------------------------------------------------------------------------------------------


def _whole(entries: object, *names: str) -> list[dict[str, str]]:
    """The entries of a directory or a tree, each with every one of `names` as a text that is not empty; an entry that
    misses one may be a migration, so it raises instead of being left out."""
    if not isinstance(entries, list):
        raise GitHubAppError("invalid_answer")
    if not all(isinstance(item, dict) and all(_named(item.get(name)) for name in names) for item in entries):
        raise GitHubAppError("invalid_answer")
    return entries


async def _listing(read: FreshRead, repo: str, ref: str, directory: str) -> set[str] | None:
    """The file names in `directory` on `ref`, from its git tree; empty when it does not exist, None when GitHub does
    not list it whole (module docstring). The directory is asked for afresh: an answer another build of the pass read
    may be older than the merge that made this pull request's judgement old (`merging.executor._base_moved`)."""
    parent, _, name = directory.rpartition("/")
    try:
        entries = await read.fresh(f"/repos/{repo}/contents{'/' if parent else ''}{parent}", {"ref": ref})
    except GitHubAppError as error:
        if error.code == "not_found":
            return set()
        raise
    listed = _whole(entries, "name", "type", "sha")
    if any(item["type"] not in LISTED_TYPES for item in listed):
        raise GitHubAppError("invalid_answer")
    found = [item for item in listed if item["name"] == name]
    if not found or found[0]["type"] != "dir":
        return None if not found and len(listed) >= MAX_LISTED else set()
    tree = await read.get(f"/repos/{repo}/git/trees/{found[0]['sha']}")
    if not isinstance(tree, dict):
        raise GitHubAppError("invalid_answer")
    files = _whole(tree.get("tree"), "path", "type", "mode")
    if tree.get("truncated") is not False:
        return None
    if any(item["type"] not in TREE_TYPES for item in files):
        raise GitHubAppError("invalid_answer")
    return {item["path"] for item in files if item["type"] == "blob" and item["mode"] != SYMLINK}


async def _released(read: FreshRead, repo: str, ref: str, directory: str) -> Released:
    """`released.txt` of a series on `ref`, asked for afresh as the directory is; a missing one is never trusted."""
    try:
        data = await read.fresh(f"/repos/{repo}/contents/{directory}/{RELEASED_NAME}", {"ref": ref})
    except GitHubAppError as error:
        if error.code == "not_found":
            return Released()
        raise
    try:
        return parse_released(contents(data).decode("utf-8"))
    except ValueError:  # no file, or no UTF-8
        raise GitHubAppError("invalid_answer") from None


async def _required(read: GitHubRead, repo: str, sha: str) -> tuple[str, ...] | None:
    """The stems the migration of a blob requires, None for a malformed line or no UTF-8; read once (`REQUIRED`)."""
    key = f"{repo.lower()}@{sha}"
    if key in REQUIRED:
        REQUIRED.move_to_end(key)
        return REQUIRED[key]
    data = await read.get(f"/repos/{repo}/git/blobs/{sha}")
    try:
        raw = contents(data)
    except ValueError:
        raise GitHubAppError("invalid_answer") from None
    if data.get("sha") != sha or data.get("size") != len(raw):
        raise GitHubAppError("invalid_answer")
    try:
        found: tuple[str, ...] | None = requirements(raw.decode("utf-8"))
    except ValueError:  # also what is no UTF-8
        found = None
    REQUIRED[key] = found
    while len(REQUIRED) > REQUIRED_MAX:
        REQUIRED.popitem(last=False)
    return found


async def judge(
    read: FreshRead, repo: str, base_ref: str, series: Sequence[Series], files: Collection[Mapping[str, Any]]
) -> bool | None:
    """Whether the migrations among the changed `files` fit the tip of the base (`judged`); None when the head changes
    none or the hub cannot judge them (module docstring)."""
    changes = changes_of(files)
    if not relevant(series, [(change.path, change.previous) for change in changes]):
        return None
    if any(change.status not in STATUSES and relevant(series, [(change.path, change.previous)]) for change in changes):
        raise GitHubAppError("invalid_answer")
    base: dict[str, set[str]] = {}
    for entry in series:
        names = await _listing(read, repo, base_ref, entry.dir)
        if names is None:
            return None
        base[entry.name] = names
    released: dict[str, Released] = {}
    for change in changes:
        old, current = _entry(series, change.previous), _entry(series, change.path)
        if change.status == "renamed" and old and current and old[0] == current[0] and old[0].name not in released:
            released[old[0].name] = await _released(read, repo, base_ref, old[0].dir)
    if not judged(series, base, changes, released=released, requires={}):
        return False
    wanted = {
        change.path: change.sha
        for change, member in ((change, _entry(series, change.path)) for change in changes)
        if change.status in NEW_STATUSES and member is not None and member[0].ids
    }
    if len(wanted) > MAX_NEW:
        return None
    requires: dict[str, tuple[str, ...] | None] = {}
    for path, sha in wanted.items():
        if sha is None:
            raise GitHubAppError("invalid_answer")
        requires[path] = await _required(read, repo, sha)
    return judged(series, base, changes, released=released, requires=requires)


async def read_series(read: GitHubRead, repo: str, ref: str) -> tuple[Series, ...]:
    """The series the base `ref` declares, with the ID series (`migration_numbers.read_series`); () without a
    declaration, `SeriesError` for a file that does not fit, `GitHubAppError` for one that does not read."""
    declaration = await read.file(repo, SERIES_PATH, ref)
    if declaration is None:
        return ()
    series = parse_series(declaration.encode("utf-8"))
    ids = await read.file(repo, IDS_PATH, ref)
    return series if ids is None else parse_ids(ids.encode("utf-8"), series)


async def state(
    read: FreshRead,
    repo: str,
    base_ref: str,
    statuses: list[dict[str, Any]],
    files: Collection[Mapping[str, Any]] | None,
    *,
    proven: Callable[[], Awaitable[bool]] | None = None,
) -> str:
    """The fact `migrations` of the head's `statuses` and its changed `files` (None: a list that may be cut), judged by
    the hub itself (module docstring). `proven` says whether the green status is the App's own; it is asked only where
    that status alone would pass a migration."""
    try:
        series = await read_series(read, repo, base_ref)
    except SeriesError:
        return await _kept(migrations_state(True, statuses), proven)  # one that does not fit is a declaration
    word = migrations_state(bool(series), statuses)
    if word not in ("missing", "success"):
        return word
    if files is None:
        return await _kept(word, proven)
    try:
        fits = await judge(read, repo, base_ref, series, files)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return "missing"
    if fits is None:
        touched = relevant(series, [(change.path, change.previous) for change in changes_of(files)])
        return await _kept(word, proven) if touched else word
    return "success" if fits else "failure"


async def _kept(word: str, proven: Callable[[], Awaitable[bool]] | None) -> str:
    """The word of the status where the hub cannot judge a migration: a `success` not `proven` is `missing`."""
    return word if word != "success" or proven is None or await proven() else "missing"


async def files(read: GitHubRead, repo: str, base_ref: str, paths: list[str] | None) -> bool:
    """The fact `migration_files` of the changed `paths` (module docstring; `automerge.migration_files`)."""
    if paths is None:
        return True
    try:
        series: tuple[Series, ...] | None = await read_series(read, repo, base_ref)
    except SeriesError:
        series = None
    except GitHubAppError as error:
        if is_holding(error):
            raise
        series = None
    return migration_files(series, paths)
