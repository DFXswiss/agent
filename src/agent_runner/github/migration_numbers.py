"""Migration numbers and IDs of a pull request against its base (HOT-54, ADR-386 section 2, ADR-504 section 6).

The runner store and the hub load their migrations `NNNN_<name>.sql` as the gapless series 0001, 0002, ... and
`<id>_<name>.sql` (`id` the 14-digit UTC time of creation) in version order (`agent_runner.store.migrate`,
`agent_hub.db.migrate`, the shared `migration_files`): two pull requests that each take the next free number of their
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

**Series with IDs.** A second file of the base, `.agent/migration-ids.json` (`IDS_PATH`, `{"series": ["runner",
"hub"]}`, names of declared series, each once), names the series that use IDs (ADR-504). A base without it, and every
series it does not name, keeps the numbers.

**Assessment** (`assess`) of the files a pull request changes (GitHub's `pulls/{n}/files`: the change from the merge
base to the head) against the file names of each directory on the base:

- `changed`: the pull request modifies, removes or renames a migration the base has. Its checksum is recorded in
  every database that applied it (`migration_checksum_mismatch`); a migration on the base is never edited.
- In a series with numbers: `name` for a new `*.sql` file that is not `NNNN_<name>.sql` (four digits, then 1-64 of
  `[a-z0-9_]`). The new migrations of the series, ordered by number and name, must take the numbers `free`,
  `free + 1`, ... where `free` is one above the highest number on the base. Each that does not is `taken` (the base
  has the number), `duplicate` (another new file of the pull request has it) or `gap` (a number would be skipped), with
  the number it has to take (`free`).
- In a series with IDs: `name` for a new file that is not `<id>_<name>.sql` - a new numbered file too, which
  `scripts/new_migration.py --convert` turns into an ID; `duplicate` for an ID that any series with IDs of the base
  already has, or that another new file of the pull request (in any series with IDs) took first, in version, series
  and name order; `requires` for a new migration whose header names a requirement (`-- requires: <stem>`) that is
  malformed, not in the same series on the base or in the pull request, or not smaller than its own ID (the loader's
  rule, `migration_files.check_series`). `name` and `duplicate` carry a suggested ID in `free`: consecutive IDs above
  every ID of the base and of the pull request (`Assessment.ceiling`); `changed` and `requires` carry none. There is no
  `taken` and no `gap`. A new ID below the highest ID of its series on the base is `late`: no finding, its databases
  apply it after newer migrations, and the status says so.

Any finding blocks the merge (`Assessment.blocked`). `overlaps` names the other open pull requests on the same base
whose new migrations take a number this one takes too, or an ID this one takes in any series: a hint, since only one of
them can be merged first. For IDs the tie-break of ADR-504 section 1 holds (`against`): of the open pull requests that
add the same ID, the one with the lowest number keeps it, every other one gets `duplicate` and restamps.

**Reads** (`read_series`, `read_ids`, `read_listing`, `read_changes`, `read_blob`):
`GET /repos/{r}/contents/<path>?ref=<base>`, `GET /repos/{r}/pulls/{n}/files` and `GET /repos/{r}/git/blobs/{sha}`
(the text of a new migration in a series with IDs, for `requires`) with the caller's client; they go through its
response cache, so an unchanged answer is a `304` that GitHub does not count (HOT-52), and a blob, whose content never
changes, is asked once per head (ADR-370). A missing declaration or directory is empty, never an error.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from agent_runner.github.client import MAX_BODY_BYTES, GitHubClient, GitHubError
from agent_runner.store.migration_files import FILE_RE as MIGRATION_RE
from agent_runner.store.migration_files import FIRST_ID, requirements, version_text

SERIES_PATH = ".agent/migrations.json"
IDS_PATH = ".agent/migration-ids.json"
CONTEXT = "agent/migrations"
"""The commit status context of the check (`agent_runner.ci.migrations`)."""
MAX_SERIES = 8
MAX_DECLARATION_BYTES = 8192
MAX_LISTED = 20
"""Findings, new migrations and overlaps a body (`body_of`) names at most each."""
MAX_FILE_PAGES = 30
"""Pages of 100 files: GitHub lists at most 3000 files of a pull request."""
MAX_BLOB_BYTES = 1024 * 1024
"""A new migration larger than this is not read; its requirements count as not holding (`requires`)."""
MAX_BLOB_ANSWER_BYTES = 2 * MAX_BLOB_BYTES
"""The answer of a blob read is read up to this size: the base64 content of `MAX_BLOB_BYTES` and its JSON fit."""
TOO_LARGE = b"\xff"
SHA_RE = re.compile(r"[0-9a-f]{40}")
FILE_RE = re.compile(r"(?P<version>[0-9]{4})_(?P<name>[a-z0-9_]{1,64})\.sql")
"""A numbered migration (ADR-386)."""
SERIES_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
DIR_RE = re.compile(r"[A-Za-z0-9._-]{1,100}(/[A-Za-z0-9._-]{1,100}){0,15}")
CODES = ("changed", "name", "taken", "duplicate", "gap", "requires")
DESCRIPTION_MAX = 140
FILE_MAX = 255
"""A file name in a body is cut to this length."""


class SeriesError(Exception):
    """A declaration does not fit (its path and the JSON pointer of the first problem)."""

    def __init__(self, pointer: str, path: str = SERIES_PATH) -> None:
        super().__init__(f"{path} invalid at {pointer or '/'}")
        self.pointer = pointer
        self.path = path


@dataclass(frozen=True)
class Series:
    name: str
    dir: str


@dataclass(frozen=True)
class Change:
    """One file of a pull request: its path, GitHub's status, for a rename the former path, and its blob."""

    path: str
    status: str
    previous: str | None = None
    sha: str | None = None


@dataclass(frozen=True)
class Finding:
    series: str
    code: str
    file: str
    free: int | None = None
    """The number the file has to take, or a suggested ID (None for `changed` and `requires`)."""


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
    """One above the highest number of each series with numbers on the base."""
    files: tuple[str, ...] = ()
    """The file names of `added`, in the same order."""
    ids: frozenset[str] = frozenset()
    """The series with IDs."""
    late: tuple[tuple[str, int, int], ...] = ()
    """(series, ID, highest ID of the series on the base) of each new ID below that highest ID."""
    ceiling: int = 0
    """The highest ID of the base and of the pull request in any series with IDs (0 without one)."""
    order: tuple[str, ...] = ()
    """The names of the declared series, in the declaration's order."""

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


def parse_ids(raw: bytes, series: Sequence[Series]) -> frozenset[str]:
    """The series with IDs of `.agent/migration-ids.json` (module docstring): names of declared series, each once.
    `SeriesError` (path `IDS_PATH`) for one that does not fit."""
    if len(raw) > MAX_DECLARATION_BYTES:
        raise SeriesError("", IDS_PATH)
    try:
        data: Any = json.loads(raw)
    except ValueError:
        raise SeriesError("", IDS_PATH) from None
    if not isinstance(data, dict) or set(data) != {"series"}:
        raise SeriesError("", IDS_PATH)
    names = data["series"]
    if not isinstance(names, list) or len(names) > MAX_SERIES:
        raise SeriesError("/series", IDS_PATH)
    declared = {entry.name for entry in series}
    for index, name in enumerate(names):
        if not isinstance(name, str) or name not in declared or names.index(name) != index:
            raise SeriesError(f"/series/{index}", IDS_PATH)
    return frozenset(names)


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


def _id_of(name: str) -> int | None:
    """The ID of a file name `<id>_<name>.sql` (the loaders' rule, `migration_files.FILE_RE`), else None."""
    match = MIGRATION_RE.fullmatch(name)
    return None if match is None or int(match["version"]) < FIRST_ID else int(match["version"])


def _ids(names: Iterable[str]) -> set[int]:
    return {version for version in map(_id_of, names) if version is not None}


def _sorted_changes(
    series: Sequence[Series], listed: Mapping[str, set[str]], changes: Iterable[Change]
) -> tuple[list[Finding], dict[str, list[Change]]]:
    """The `changed` findings and the new `*.sql` files per series."""
    findings: list[Finding] = []
    new: dict[str, list[Change]] = {entry.name: [] for entry in series}
    for change in changes:
        old = _member(series, change.previous if change.status == "renamed" else change.path)
        edits = change.status in ("removed", "modified", "changed", "renamed")
        if edits and old is not None and old[1] in listed[old[0].name]:
            findings.append(Finding(old[0].name, "changed", old[1]))
        current = _member(series, change.path)
        if change.status in ("added", "copied", "renamed") and current is not None:
            new[current[0].name].append(change)
    return findings, new


def _numbered(
    entry: Series, listed: set[str], names: list[str], findings: list[Finding]
) -> tuple[list[tuple[int, str]], int]:
    """ADR-386: the findings of a series with numbers, its good new files and its next free number."""
    on_base = _versions(listed)
    next_free = max(on_base, default=0) + 1
    good: list[tuple[int, str]] = []
    bad: list[str] = []
    for name in sorted(names):
        match = FILE_RE.fullmatch(name)
        if match is None:
            bad.append(name)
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
    findings.extend(Finding(entry.name, "name", name, next(left)) for name in bad)
    return good, next_free


def _requires_holds(text: bytes | None, version: int, stems: Collection[str]) -> bool:
    """The requirements of a new migration hold: well-formed, each in `stems` (its series on the base and in the pull
    request) and smaller than `version`. A file that was not read (`None`) is not judged."""
    if text is None:
        return True
    try:
        wanted = requirements(text.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    for stem in wanted:
        match = MIGRATION_RE.fullmatch(f"{stem}.sql")
        if stem not in stems or match is None or int(match["version"]) >= version:
            return False
    return True


def suggest(findings: Iterable[Finding], ids: Collection[str], ceiling: int) -> tuple[Finding, ...]:
    """`findings` with consecutive suggested IDs above `ceiling` in `free` of each `name` and `duplicate` of a series
    with IDs, in their order."""
    out: list[Finding] = []
    following = max(ceiling, FIRST_ID - 1)
    for item in findings:
        if item.series in ids and item.code in ("name", "duplicate"):
            following += 1
            out.append(replace(item, free=following))
        else:
            out.append(item)
    return tuple(out)


def _sort(names: Sequence[str], findings: Iterable[Finding]) -> list[Finding]:
    """By the series' order of the declaration, the code's order of `CODES` and the file name."""
    codes = {code: index for index, code in enumerate(CODES)}
    return sorted(findings, key=lambda item: (names.index(item.series), codes[item.code], item.file))


def assess(
    series: Sequence[Series],
    base: Mapping[str, Iterable[str]],
    changes: Iterable[Change],
    *,
    ids: Collection[str] = frozenset(),
    texts: Mapping[str, bytes] | None = None,
) -> Assessment:
    """The findings of a pull request's changes against the base's file names per series (module docstring). `ids`
    names the series with IDs; `texts` holds the content of new migrations by path (`requires` is judged for the files
    it holds)."""
    texts = texts or {}
    order = tuple(entry.name for entry in series)
    listed = {entry.name: {name for name in base.get(entry.name, ()) if name.endswith(".sql")} for entry in series}
    findings, new = _sorted_changes(series, listed, changes)
    added: list[tuple[str, int, str]] = []
    free: dict[str, int] = {}
    for entry in series:
        if entry.name not in ids:
            names = [_split(change.path)[1] for change in new[entry.name]]
            good, free[entry.name] = _numbered(entry, listed[entry.name], names, findings)
            added.extend((entry.name, version, name) for version, name in good)
    with_ids = [entry for entry in series if entry.name in ids]
    seen: set[int] = set().union(*(_ids(listed[entry.name]) for entry in with_ids))
    candidates: list[tuple[int, int, str, Change]] = []
    for index, entry in enumerate(with_ids):
        for change in new[entry.name]:
            name = _split(change.path)[1]
            ident = _id_of(name)
            if ident is None:
                findings.append(Finding(entry.name, "name", name))
            else:
                candidates.append((ident, index, name, change))
    ceiling = max([*seen, *(item[0] for item in candidates)], default=0)
    late: list[tuple[str, int, int]] = []
    for version, index, name, change in sorted(candidates, key=lambda item: item[:3]):
        entry = with_ids[index]
        if version in seen:
            findings.append(Finding(entry.name, "duplicate", name))
            continue
        seen.add(version)
        added.append((entry.name, version, name))
        highest = max(_ids(listed[entry.name]), default=0)
        if version < highest:
            late.append((entry.name, version, highest))
        own = {_split(other.path)[1] for other in new[entry.name]}
        stems = {item.removesuffix(".sql") for item in listed[entry.name] | own}
        if not _requires_holds(texts.get(change.path), version, stems):
            findings.append(Finding(entry.name, "requires", name))
    added.sort(key=lambda item: (order.index(item[0]), item[1], item[2]))
    return Assessment(
        findings=suggest(_sort(order, findings), ids, ceiling),
        added=tuple((name, version) for name, version, _file in added),
        free=free,
        files=tuple(file for _name, _version, file in added),
        ids=frozenset(ids),
        late=tuple(late),
        ceiling=ceiling,
        order=order,
    )


def against(number: int, own: Assessment, others: Iterable[tuple[int, Assessment]]) -> Assessment:
    """`own` (of pull request `number`) with the tie-break of ADR-504 section 1: a new ID that an open pull request
    with a lower number also adds, in any series, is `duplicate`; the suggested IDs then rise above every ID of the
    other pull requests too. Without IDs `own` is returned as it is."""
    if not own.ids:
        return own
    others = list(others)
    lower = {version for other_number, other in others if other_number < number for _s, version in other.added}
    kept: list[tuple[str, int]] = []
    files: list[str] = []
    found = list(own.findings)
    for (series, version), name in zip(own.added, own.files, strict=True):
        if series in own.ids and version >= FIRST_ID and version in lower:
            found.append(Finding(series, "duplicate", name))
        else:
            kept.append((series, version))
            files.append(name)
    if len(found) == len(own.findings):
        return own
    shared = [version for _n, other in others for _s, version in other.added if version >= FIRST_ID]
    ceiling = max([own.ceiling, *shared])
    return replace(
        own,
        findings=suggest(_sort(own.order, found), own.ids, ceiling),
        added=tuple(kept),
        files=tuple(files),
        late=tuple(item for item in own.late if (item[0], item[1]) in set(kept)),
        ceiling=ceiling,
    )


def overlaps(own: Assessment, others: Iterable[tuple[int, Assessment]]) -> tuple[Overlap, ...]:
    """The other pull requests (number, assessment) whose new migrations take a number `own` takes too in the same
    series, or an ID `own` takes in any series."""
    mine = set(own.added)
    mine_ids = {version for _series, version in own.added if version >= FIRST_ID}
    found = {
        Overlap(number, series, version)
        for number, other in others
        for series, version in other.added
        if (series, version) in mine or version in mine_ids
    }
    return tuple(sorted(found, key=lambda item: (item.number, item.series, item.version)))


def _clip(text: str) -> str:
    return text if len(text) <= DESCRIPTION_MAX else text[: DESCRIPTION_MAX - 3] + "..."


def _reason(assessment: Assessment, first: Finding, base_ref: str) -> str:
    version = first.file.split("_", 1)[0]
    if first.code == "name" and first.series in assessment.ids:
        if FILE_RE.fullmatch(first.file):
            return f"{first.file} has no ID, run scripts/new_migration.py --convert"
        return f"{first.file} is not <id>_<name>.sql"
    return {
        "changed": f"changes {first.file}, already on {base_ref}",
        "name": f"{first.file} is not NNNN_<name>.sql",
        "taken": f"{version} is taken on {base_ref}",
        "duplicate": f"{version} is used twice",
        "gap": f"{version} leaves a gap",
        "requires": f"a requirement of {first.file} does not hold",
    }[first.code]


def describe(assessment: Assessment, found: Sequence[Overlap], base_ref: str) -> tuple[str, str]:
    """The commit status `(state, description)` of an assessment: `failure` when it blocks, else `success`."""
    if assessment.blocked:
        first = assessment.findings[0]
        use = "" if first.free is None else f", use {version_text(first.free)}"
        more = "" if len(assessment.findings) == 1 else f" (+{len(assessment.findings) - 1} more)"
        return "failure", _clip(f"not mergeable: {first.series} {_reason(assessment, first, base_ref)}{use}{more}")
    if not assessment.added:
        return "success", "no migration"
    taken = ", ".join(f"{series} {version_text(version)}" for series, version in assessment.added)
    late = ""
    if assessment.late:
        late = f"; applies after {version_text(max(item[2] for item in assessment.late))} on existing databases"
    if not found:
        return "success", _clip(f"{taken} free on {base_ref}{late}")
    others = ", ".join(sorted({f"#{item.number}" for item in found}, key=lambda text: int(text[1:])))
    if all(item.version >= FIRST_ID for item in found):
        return "success", _clip(f"{taken} free; {others} adds the same ID and restamps{late}")
    return "success", _clip(f"{taken} free; also taken by {others}: whoever merges second renumbers{late}")


def body_of(assessment: Assessment, found: Sequence[Overlap]) -> dict[str, Any]:
    """The `migrations` object of a pull request's state (`contracts/requests/objects.json` `migration_check`)."""
    late = {(series, version) for series, version, _highest in assessment.late}
    return {
        "blocked": assessment.blocked,
        "findings": [
            {"series": item.series, "code": item.code, "file": item.file[:FILE_MAX], "free": item.free}
            for item in assessment.findings[:MAX_LISTED]
        ],
        "added": [
            {"series": series, "version": version, **({"late": True} if (series, version) in late else {})}
            for series, version in assessment.added[:MAX_LISTED]
        ],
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
    """The series the base `ref` declares; () without a declaration. `SeriesError` for one that does not fit."""
    raw = await _file(client, repo, ref, SERIES_PATH)
    return () if raw is None else parse_series(raw)


async def read_ids(client: GitHubClient, repo: str, ref: str, series: Sequence[Series]) -> frozenset[str]:
    """The series with IDs the base `ref` names; empty without `.agent/migration-ids.json`. `SeriesError` for one that
    does not fit."""
    raw = await _file(client, repo, ref, IDS_PATH)
    return frozenset() if raw is None else parse_ids(raw, series)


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
    path, status, previous, sha = (item.get(key) for key in ("filename", "status", "previous_filename", "sha"))
    if not isinstance(path, str) or not isinstance(status, str):
        return None
    return Change(
        path,
        status,
        previous if isinstance(previous, str) else None,
        sha if isinstance(sha, str) and SHA_RE.fullmatch(sha) else None,
    )


async def read_changes(client: GitHubClient, repo: str, number: int) -> tuple[Change, ...]:
    """The files of the pull request (GitHub's `pulls/{n}/files`, at most 3000)."""
    items = await client.items(f"/repos/{repo}/pulls/{number}/files", max_pages=MAX_FILE_PAGES)
    return tuple(change for change in (_change(item) for item in items) if change is not None)


class _TooLarge(Exception):
    """The answer of a blob read passed `MAX_BLOB_ANSWER_BYTES`."""


async def read_blob(client: GitHubClient, repo: str, sha: str) -> bytes:
    """The content of the blob `sha` (`GET /git/blobs/{sha}`, streamed: the answer is read only up to
    `MAX_BLOB_ANSWER_BYTES`, so a migration of any size gives an answer, never a read that fails on every poll). A blob
    above `MAX_BLOB_BYTES` is not decoded: its stand-in `TOO_LARGE` is no UTF-8, so its requirements count as not
    holding (`requires`)."""
    chunks = bytearray()

    def write(chunk: bytes) -> None:
        chunks.extend(chunk)
        if len(chunks) > MAX_BLOB_ANSWER_BYTES:
            raise _TooLarge

    try:
        await client.download(f"/repos/{repo}/git/blobs/{sha}", write, max_bytes=MAX_BODY_BYTES)
    except _TooLarge:
        return TOO_LARGE
    try:
        data: Any = json.loads(bytes(chunks))
    except ValueError:
        raise GitHubError("invalid_response") from None
    if isinstance(data, dict) and isinstance(data.get("size"), int) and data["size"] > MAX_BLOB_BYTES:
        return TOO_LARGE
    return _contents(data)


def to_read(series: Sequence[Series], ids: Collection[str], changes: Iterable[Change]) -> tuple[Change, ...]:
    """The new migrations of a series with IDs whose text `assess` needs (`requires`): with an ID name and a blob."""
    found: list[Change] = []
    for change in changes:
        member = _member(series, change.path)
        if (
            change.status in ("added", "copied", "renamed")
            and change.sha is not None
            and member is not None
            and member[0].name in ids
            and _id_of(member[1]) is not None
        ):
            found.append(change)
    return tuple(found)


@dataclass
class Reader:
    """Assessments of several pull requests with one client: each base's declarations and directories are read once."""

    client: GitHubClient
    declared: dict[tuple[str, str], tuple[Series, ...]] = field(default_factory=dict)
    with_ids: dict[tuple[str, str], frozenset[str]] = field(default_factory=dict)
    listed: dict[tuple[str, str, str], tuple[str, ...]] = field(default_factory=dict)

    async def check(self, repo: str, number: int, base_ref: str) -> Assessment | None:
        """The assessment of one pull request against its base; None when the base declares no series. The base's
        directories, and the texts of new migrations with IDs, are read only when the pull request touches one."""
        key = (repo.lower(), base_ref)
        if key not in self.declared:
            series = await read_series(self.client, repo, base_ref)
            self.with_ids[key] = await read_ids(self.client, repo, base_ref, series) if series else frozenset()
            self.declared[key] = series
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
        ids = self.with_ids[key]
        texts = {}
        for change in to_read(series, ids, changes):
            assert change.sha is not None
            texts[change.path] = await read_blob(self.client, repo, change.sha)
        return assess(series, base, changes, ids=ids, texts=texts)
