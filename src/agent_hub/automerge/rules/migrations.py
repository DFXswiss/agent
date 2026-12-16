"""The migration series of a base for auto-merge (ADR-1316 P5): copies of the reading of
`agent_runner.github.migration_numbers` (`SeriesError`, `Series`, `parse_series`, `parse_ids`, `read_series` without
its read as `series_of`, `relevant`, the decoding of a contents answer as `contents`) and of the two facts
`agent_runner.github.automerge` builds on it (`migrations_state`, `migration_files`), the device's words kept, compared
with them by `tests/platform/hub/automerge/rules/test_migrations_parity.py`.

The base declares its migration directories in `.agent/migrations.json` (`SERIES_PATH`) and the series that take IDs
in `.agent/migration-ids.json` (`IDS_PATH`); the declaration is always read from the base. A migration is a `*.sql` file
directly in a series directory.

The backbone's calls (`agent_hub.automerge.rules.__init__`), through its `read.GitHubRead` (`read_series`):

- `state(read, repo, base_ref, statuses)`: the fact `migrations`; a read that fails raises its `GitHubAppError`, as the
  device's `migrations_state` let its `GitHubError` through.
- `files(read, repo, base_ref, paths)`: the fact `migration_files`; a read that fails is true, as the device's
  `migration_files` took it, except a `read.HOLDING` code, which is re-raised.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from agent_hub.automerge.rules.read import GitHubRead, is_holding
from agent_hub.pulls.github_app import GitHubAppError

SERIES_PATH = ".agent/migrations.json"
IDS_PATH = ".agent/migration-ids.json"
MAX_SERIES = 8
MAX_DECLARATION_BYTES = 8192
SERIES_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
DIR_RE = re.compile(r"[A-Za-z0-9._-]{1,100}(/[A-Za-z0-9._-]{1,100}){0,15}")
MIGRATIONS = "agent/migrations"
"""The commit status of the migration check (`automerge.MIGRATIONS`)."""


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


# -- the backbone's calls --------------------------------------------------------------------------------------------


async def read_series(read: GitHubRead, repo: str, ref: str) -> tuple[Series, ...]:
    """The series the base `ref` declares, with the ID series (`migration_numbers.read_series`); () without a
    declaration, `SeriesError` for a file that does not fit, `GitHubAppError` for one that does not read."""
    declaration = await read.file(repo, SERIES_PATH, ref)
    if declaration is None:
        return ()
    series = parse_series(declaration.encode("utf-8"))
    ids = await read.file(repo, IDS_PATH, ref)
    return series if ids is None else parse_ids(ids.encode("utf-8"), series)


async def state(read: GitHubRead, repo: str, base_ref: str, statuses: list[dict[str, Any]]) -> str:
    """The fact `migrations` of the head's `statuses` (module docstring; `automerge.migrations_state`)."""
    try:
        declared = bool(await read_series(read, repo, base_ref))
    except SeriesError:
        declared = True  # a declaration that does not fit is a declaration: its status decides
    return migrations_state(declared, statuses)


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
