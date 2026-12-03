"""Migration numbers in the branch keeper (HOT-54, ADR-386 sections 1 and 3).

When the keeper (`github.keeper`) brings a moved base into a task branch, the base may have taken the number of a
migration the branch adds: two pull requests took the next free number of their branches, and the other one was merged
first. This module finds that and, where the keeper merges itself, renumbers the branch's own migrations in the merge
commit - nobody gives numbers by hand.

- **Series** (`declared`): `.agent/migrations.json` of the base tree (`migration_numbers.parse_series`), read as one
  blob (`GET /git/blobs/{sha}`, never asked again for the same content); a base without it, or with one that does not
  fit, has no series and nothing is checked.
- **Check** (`check`): the branch's own changes - merge base to head (`own_changes`) - against the file names of each
  series directory of the base tip, with `migration_numbers.assess` exactly as the status `agent/migrations` does.
- **Renames** (`Plan.renames`): in a series where a new migration of the branch is `taken`, `duplicate` or `gap`, every
  new well-named migration of the branch in that series is renumbered from the base's free number in its own order
  (version, then name), so a migration that builds on another one still runs after it. A file the base has is never
  moved; `changed` (a migration of the base was edited) and `name` (no `NNNN_<name>.sql`) are only named - they need
  the session. Nothing is renamed (`Plan.held`) while an old or new name `NNNN_<name>` also names another migration in
  any series of the head or the base, or two renames share an old or a new name: a reference to it could not be told
  apart. The notice still names the numbers those renames would take (`Plan.proposed`).
- **IDs** (ADR-504 section 6): a series named in `.agent/migration-ids.json` of the base tree (`declared_ids`) is never
  renumbered. The branch's new numbered migrations there are converted to IDs in their order, bytes unchanged
  (`scripts/new_migration.py --convert`); a new migration whose ID is used twice is restamped together with the
  branch's later new migrations of that series (`--restamp`); the IDs follow the tool's rule (`next_ids`):
  consecutive from the UTC time of the keeper's clock, or from one above every ID of the base and the branch when
  that is later. An old name with IDs that also names another migration is renamed all the same, and only the
  references to it are left to the session (`Plan.unrewritten`, named in the note); only a held numbered rename holds
  every rename, IDs too.
- **Apply** (`apply`, only for a merge the keeper commits itself): the renames on the merged tree, all at once; a
  renamed migration keeps its bytes, so its checksum stays - except the `-- requires:` lines of a restamped migration
  and of every other new migration of the branch with an ID, merged nowhere, which name the new stems as `--restamp`
  moves them (`_requirements`; a requirement on an old name left alone is named). The old names are then replaced by
  the new ones, as whole words, in the branch's own regular text files - every path whose merged entry differs from
  the base's, except every other `.sql` file of a series directory (a migration keeps its bytes); at most `TEXT_MAX`
  bytes, no NUL byte. In a file the
  base has too, only the lines the base's version does not have (compared without their line ending) are changed (a
  file whose base version is not at hand is left alone): a line of the base is never changed. A file left alone that
  still names an old name, or that is larger than `TEXT_MAX` (it is not read), is named in the note.
- **Note** (`note`): the paragraph the keeper adds to its notice and, after a renumbering, to its merge commit
  message: what was renamed, where references were updated and where they were left alone, or - when the keeper did
  not rename - which number each migration takes, and what only the session can fix. `migration_numbers.describe`
  words the status of a pull request in at most 140 characters about its first finding; a notice names every finding
  and every rename (beyond `NAMED_MAX` as "and N more"), so it has its own wording.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from agent_runner.github import gitobj, merge_base
from agent_runner.github.client import GitHubClient
from agent_runner.github.migration_numbers import (
    FILE_RE,
    IDS_PATH,
    SERIES_PATH,
    Assessment,
    Change,
    Finding,
    Series,
    SeriesError,
    assess,
    id_of,
    parse_ids,
    parse_series,
)
from agent_runner.store.migration_files import FIRST_ID

Files = dict[str, tuple[str, str]]
RENUMBERABLE = frozenset({"taken", "duplicate", "gap"})
TEXT_MAX = 2 * 1024 * 1024
NAMED_MAX = 20
HEADING = "Migration numbers:"
REQUIRES_LINE = re.compile(rb"^([ \t]*--[ \t]*requires:[ \t]*)(\S+)", re.MULTILINE)
"""A `-- requires: <stem>` line of a migration (ADR-504 section 3), to replace its stem (group 2) in the bytes of a
file; `migration_files.REQUIRES_RE` judges one decoded header line whole and has no prefix group to keep."""


@dataclass(frozen=True)
class Plan:
    assessment: Assessment
    renames: tuple[tuple[str, str], ...] = ()
    """`(old path, new path)` of the branch's own migrations to renumber, in order."""
    held: tuple[str, ...] = ()
    """Names `NNNN_<name>` that also name another migration: nothing is renamed then."""
    proposed: tuple[tuple[str, str], ...] = ()
    """The renames `held` stopped, in order: the notice still names the numbers they would take."""
    dirs: tuple[str, ...] = ()
    """The series directories: a migration there that is not renamed keeps its bytes."""
    unrewritten: tuple[str, ...] = ()
    """Old names `<version>_<name>` of migrations given an ID that also name another migration: renamed all the same
    (a new ID is never ambiguous), but references to them are left to the session (ADR-504 section 6)."""
    restamped: tuple[str, ...] = ()
    """The new paths of restamped migrations: unmerged, so their `-- requires:` lines name the new stems (`apply`)."""


async def declared(client: GitHubClient, repo: str, base: Mapping[str, tuple[str, str]]) -> tuple[Series, ...]:
    """The series the base tree declares (module docstring); () without a declaration or with one that does not fit."""
    entry = base.get(SERIES_PATH)
    if entry is None:
        return ()
    try:
        return parse_series(await merge_base.blob(client, repo, entry[1]))
    except SeriesError:
        return ()


async def declared_ids(
    client: GitHubClient, repo: str, base: Mapping[str, tuple[str, str]], series: tuple[Series, ...]
) -> frozenset[str]:
    """The series with IDs the base tree names in `.agent/migration-ids.json` (ADR-504 section 6); none without the
    file, without series or with a file that does not fit (the keeper then renumbers as before)."""
    entry = base.get(IDS_PATH)
    if entry is None or not series:
        return frozenset()
    try:
        return parse_ids(await merge_base.blob(client, repo, entry[1]), series)
    except SeriesError:
        return frozenset()


def own_changes(o: Mapping[str, tuple[str, str]], head: Mapping[str, tuple[str, str]]) -> list[Change]:
    """The branch's changes from the merge base `o` to its head, as GitHub lists the files of a pull request."""
    found: list[Change] = []
    for path in sorted(set(o) | set(head)):
        if path not in o:
            found.append(Change(path, "added"))
        elif path not in head:
            found.append(Change(path, "removed"))
        elif o[path] != head[path]:
            found.append(Change(path, "modified"))
    return found


def _names(directory: str, files: Iterable[str]) -> list[str]:
    prefix = f"{directory}/"
    return [path[len(prefix) :] for path in files if path.startswith(prefix) and "/" not in path[len(prefix) :]]


def listing(series: Iterable[Series], base: Mapping[str, tuple[str, str]]) -> dict[str, list[str]]:
    """The file names directly in each series directory of the base tree."""
    return {entry.name: _names(entry.dir, base) for entry in series}


def _stem(path: str) -> str:
    return path.rpartition("/")[2].removesuffix(".sql")


def _order(name: str) -> tuple[int, str]:
    """Version, then name, of a well-named migration (a number or an ID before the first `_`)."""
    return (int(name.partition("_")[0]), name)


def _fresh(entry: Series, o: Mapping[str, tuple[str, str]], head: Iterable[str], base: Iterable[str]) -> list[str]:
    """The branch's own new `*.sql` files of a series: in the head, neither at the merge base nor on the base tip."""
    gone = set(o) | set(base)
    return [name for name in _names(entry.dir, head) if name.endswith(".sql") and f"{entry.dir}/{name}" not in gone]


def _given_ids(
    series: tuple[Series, ...],
    o: Mapping[str, tuple[str, str]],
    head: Mapping[str, tuple[str, str]],
    base: Mapping[str, tuple[str, str]],
    assessment: Assessment,
    *,
    stamp: int,
) -> tuple[list[tuple[str, str]], list[str]]:
    """ADR-504 section 6, in each series with IDs: the branch's new numbered migrations converted to IDs in their order
    (`scripts/new_migration.py --convert`: the bytes stay), and a new migration whose ID is used twice restamped
    together with the branch's later new migrations of the series (`--restamp`). The IDs follow the rule of the tool
    (`next_ids`): consecutive from the UTC time `stamp` (`YYYYMMDDHHMMSS`), or from one above every ID of the base and
    of the branch (`Assessment.ceiling`) when that is later, so they are unique across the series. The renames, and
    the new paths of the restamps (their `-- requires:` lines move with them in `apply`)."""
    following = max(assessment.ceiling, stamp - 1, FIRST_ID - 1)
    renames: list[tuple[str, str]] = []
    restamped: list[str] = []
    for entry in series:
        if entry.name not in assessment.ids:
            continue
        fresh = _fresh(entry, o, head, base)
        for name in sorted((name for name in fresh if FILE_RE.fullmatch(name)), key=_order):
            following += 1
            renames.append((f"{entry.dir}/{name}", f"{entry.dir}/{following}{name[4:]}"))
        twice = [
            _order(item.file)[0]
            for item in assessment.findings
            if item.series == entry.name and item.code == "duplicate"
        ]
        if not twice:
            continue
        for name in sorted((name for name in fresh if _is_id(name)), key=_order):
            if _order(name)[0] >= min(twice):
                following += 1
                target = f"{entry.dir}/{following}_{name.partition('_')[2]}"
                renames.append((f"{entry.dir}/{name}", target))
                restamped.append(target)
    return renames, restamped


def _is_id(name: str) -> bool:
    return id_of(name) is not None


def check(
    series: tuple[Series, ...],
    o: Mapping[str, tuple[str, str]],
    head: Mapping[str, tuple[str, str]],
    base: Mapping[str, tuple[str, str]],
    *,
    ids: frozenset[str] = frozenset(),
    wall: float = 0.0,
) -> Plan:
    """The findings of the branch against the base tip and the renames that fix what they can (module docstring);
    `ids` names the series with IDs (`declared_ids`), `wall` is the time in seconds since the epoch the IDs start
    from (`GitHubClient.wall`)."""
    assessment = assess(series, listing(series, base), own_changes(o, head), ids=ids)
    stamp = int(datetime.fromtimestamp(wall, UTC).strftime("%Y%m%d%H%M%S")) if wall > 0 else 0
    renames: list[tuple[str, str]] = []
    for entry in series:
        if entry.name in ids:
            continue
        own = [name for name in _names(entry.dir, head) if FILE_RE.fullmatch(name)]
        fresh = [name for name in own if f"{entry.dir}/{name}" not in o and f"{entry.dir}/{name}" not in base]
        new = sorted(fresh, key=_order)
        due = {item.file for item in assessment.findings if item.series == entry.name and item.code in RENUMBERABLE}
        if not due & set(new):
            continue
        free = assessment.free[entry.name]
        for index, name in enumerate(new):
            target = f"{free + index:04d}{name[4:]}"
            if target != name:
                renames.append((f"{entry.dir}/{name}", f"{entry.dir}/{target}"))
    given, restamped = _given_ids(series, o, head, base, assessment, stamp=stamp)
    moved = {old for old, _ in renames + given}
    others: set[str] = set()
    for entry in series:
        for name in _names(entry.dir, set(head) | set(base)):
            if name.endswith(".sql") and f"{entry.dir}/{name}" not in moved:
                others.add(_stem(name))
    olds = [_stem(old) for old, _ in renames]
    news = [_stem(new) for _, new in renames]
    twice = {stem for stem in olds if olds.count(stem) > 1} | {stem for stem in news if news.count(stem) > 1}
    held = sorted(((set(olds) | set(news)) & others) | twice)
    given_olds = [_stem(old) for old, _ in given]
    unrewritten = sorted({stem for stem in given_olds if stem in others or given_olds.count(stem) > 1})
    dirs = tuple(entry.dir for entry in series)
    if held:  # nothing is renamed, also no ID is given: the notice names every rename it would make
        return Plan(assessment, (), tuple(held), tuple(renames + given), dirs, tuple(unrewritten), tuple(restamped))
    return Plan(
        assessment, tuple(renames + given), dirs=dirs, unrewritten=tuple(unrewritten), restamped=tuple(restamped)
    )


def _bare(line: bytes) -> bytes:
    return line.rstrip(b"\r\n")


def _requirements(data: bytes, stems: Mapping[bytes, bytes], olds: set[bytes]) -> tuple[bytes, bool]:
    """A new migration of the branch with an ID, merged nowhere: its `-- requires:` lines name the new stems, as
    `--restamp` moves them; and whether a requirement still names an old name (one whose references are left alone)."""
    changed = REQUIRES_LINE.sub(lambda found: found[1] + stems.get(found[2], found[2]), data)
    return changed, any(found[2] in olds for found in REQUIRES_LINE.finditer(changed))


def apply(
    plan: Plan, result: Files, base: Mapping[str, tuple[str, str]], store: merge_base.Store
) -> tuple[Files, list[str], list[tuple[str, str]], list[str]]:
    """The merged tree with the renames and the updated references, the paths whose text changed, the renames done
    and the branch's own paths that still name an old name because they were left alone (module docstring). The
    contents of `result` and of the base versions of the changed paths that should be looked at must be in `store`."""
    out = dict(result)
    moving = [(old, new) for old, new in plan.renames if old in out]
    staying = set(out) - {old for old, _ in moving}
    targets = [new for _, new in moving]
    rewritten = [(_stem(old), _stem(new)) for old, new in moving if _stem(old) not in plan.unrewritten]
    stems = {old.encode(): new.encode() for old, new in rewritten}
    distinct = len(stems) == len(rewritten) and len({_stem(new) for new in targets}) == len(moving)
    if not moving or not distinct or len(set(targets)) != len(targets) or staying & set(targets):
        return out, [], [], []
    entries = {old: out.pop(old) for old, _ in moving}
    for old, new in moving:
        out[new] = entries[old]
    if not stems:
        return out, [], moving, []
    words = re.compile(rb"(?<![A-Za-z0-9_])(" + b"|".join(re.escape(stem) for stem in stems) + rb")(?![A-Za-z0-9_])")
    edited: list[str] = []
    left: list[str] = []
    renamed = set(targets) - set(plan.restamped)
    olds = {_stem(old).encode() for old, _ in moving}
    for path, (mode, sha) in sorted(out.items()):
        unread = sha not in store.known
        if path in renamed or base.get(path) == (mode, sha) or mode not in gitobj.REGULAR_MODES or unread:
            continue
        if store.size(sha) > TEXT_MAX:  # not read: named, it may name an old name
            left.append(path)
            continue
        data = store.read(sha)
        migration = path.endswith(".sql") and path.rpartition("/")[0] in plan.dirs
        unknown = path in base and base[path][1] not in store.known
        if migration and path not in base and _is_id(path.rpartition("/")[2]):
            changed, still = _requirements(data, stems, olds)
            if changed != data:
                out[path] = (mode, store.put(changed))
                edited.append(path)
            left.extend([path] if still else [])
            continue
        if migration or unknown or b"\x00" in data:
            if words.search(data):
                left.append(path)
            continue
        keep = {_bare(line) for line in store.read(base[path][1]).splitlines()} if path in base else set()
        lines = data.splitlines(keepends=True)
        changed = b"".join(
            line if _bare(line) in keep else words.sub(lambda found: stems[found.group(1)], line) for line in lines
        )
        if changed != data:
            out[path] = (mode, store.put(changed))
            edited.append(path)
        if any(_bare(line) in keep and words.search(line) for line in lines):
            left.append(path)
    return out, edited, moving, left


def base_versions(plan: Plan, result: Files, base: Mapping[str, tuple[str, str]]) -> set[str]:
    """The base's contents `apply` compares lines with: of every regular path the merge changed and the base has."""
    if not plan.renames:
        return set()
    return {
        base[path][1]
        for path, entry in result.items()
        if path in base and base[path] != entry and base[path][0] in gitobj.REGULAR_MODES
    }


def _named(items: list[str]) -> str:
    more = f" and {len(items) - NAMED_MAX} more" if len(items) > NAMED_MAX else ""
    return ", ".join(items[:NAMED_MAX]) + more


ANOTHER_NAME = "and a name no other migration has"


def _held(old: str, new: str, held: set[str]) -> bool:
    return _stem(old) in held or _stem(new) in held


def _pair(old: str, new: str, held: set[str]) -> str:
    if _held(old, new, held):
        return f"{old} -> the number {new.rpartition('/')[2][:4]} {ANOTHER_NAME}"
    return f"{old} -> {new}"


ID_REASONS = {
    "name": "the name is not <id>_<name>.sql; create it with scripts/new_migration.py",
    "numbered": "it has no ID; convert it with scripts/new_migration.py --convert",
    "duplicate": (
        "its ID is used on {base} or by another new migration; restamp it with scripts/new_migration.py --restamp"
    ),
    "requires": "a -- requires: line is malformed, names no migration of the series or a newer one",
}
"""The reasons of the findings in a series with IDs (ADR-504 section 6), with the tool's command; the note gives no ID
of its own, so it never names one the keeper's renames take."""


def _finding(item: Finding, base_ref: str, targets: Mapping[str, str], held: set[str], ids: frozenset[str]) -> str:
    target = targets.get(item.file)
    reason = {
        "taken": f"{item.file[:4]} is taken on {base_ref}",
        "duplicate": f"{item.file[:4]} is used twice in this branch",
        "gap": f"{item.file[:4]} leaves a gap after the last number on {base_ref}",
        "name": "the name is not NNNN_<name>.sql",
        "changed": f"it is on {base_ref} already and must not change - undo the change and add a new migration instead",
        "requires": ID_REASONS["requires"],
    }[item.code]
    if item.series in ids and item.code in ID_REASONS:
        numbered = item.code == "name" and FILE_RE.fullmatch(item.file) is not None
        reason = ID_REASONS["numbered" if numbered else item.code].format(base=base_ref)
    if target is not None and _held(item.file, target, held):
        return f"{item.series} {item.file}: {reason}; give it the number {target[:4]} {ANOTHER_NAME}"
    if target is not None:
        return f"{item.series} {item.file}: {reason}; rename it to {target}"
    if item.series in ids:
        return f"{item.series} {item.file}: {reason}"
    if item.free is not None:
        return f"{item.series} {item.file}: {reason}; give it the number {item.free:04d}"
    return f"{item.series} {item.file}: {reason}"


def _done(renamed: list[tuple[str, str]], base_ref: str) -> str:
    """The sentences about the renames the keeper made in its merge commit: numbers the base took, and IDs given in a
    series with IDs, each for its own renames."""
    numbers = [f"{old} -> {new}" for old, new in renamed if not _is_id(new.rpartition("/")[2])]
    ids = [f"{old} -> {new}" for old, new in renamed if _is_id(new.rpartition("/")[2])]
    parts = []
    if numbers:
        parts.append(
            f"{base_ref} took the numbers of new migrations of this branch, so the platform renumbered them in the"
            f" merge commit, in their order: {_named(numbers)}."
        )
    if ids:
        parts.append(
            f"{'The' if numbers else 'the'} new migrations of this branch need IDs that no other migration has"
            f" (ADR-504), so the platform gave them IDs in the merge commit, in their order: {_named(ids)}."
        )
    return " ".join(parts)


def note(
    plan: Plan,
    base_ref: str,
    *,
    merged: bool,
    edited: Iterable[str] = (),
    done: Iterable[tuple[str, str]] = (),
    left: Iterable[str] = (),
) -> str:
    """The paragraph of the notice (module docstring); "" when the branch's migrations fit the base. `merged` with the
    renames `done` says what the keeper renamed and which of the branch's own files still name an old name (`left`);
    otherwise each finding is named with the number to take, in the branch's order also while a rename is held."""
    findings = plan.assessment.findings
    if not findings:
        return ""
    renamed = list(done) if merged else []
    wanted = () if renamed else (plan.renames or plan.proposed)
    held = set(plan.held)
    targets = {old.rpartition("/")[2]: new.rpartition("/")[2] for old, new in wanted}
    parts = [HEADING]
    if renamed:
        parts.append(_done(renamed, base_ref))
        if plan.unrewritten:
            parts.append(
                f"References to {_named(list(plan.unrewritten))} were left alone because that name also names another"
                " migration; update each reference by hand where it means this branch's migration."
            )
        changed = sorted(edited)
        if changed:
            parts.append(f"References to the old names were updated in the branch's own files: {_named(changed)}.")
        kept = sorted(left)
        if kept:
            parts.append(
                f"These files of the branch were left alone and may still name an old name (a line {base_ref} has too,"
                f" a migration, not text, larger than 2 MiB, or its version on {base_ref} was not read):"
                f" {_named(kept)}; update a reference there by hand where it means this branch's migration."
            )
        moved = {old.rpartition("/")[2] for old, _ in renamed}
        rest = [item for item in findings if item.file not in moved]
        if rest:
            parts.append("Still to fix:")
    else:
        rest = list(findings)
        parts.append(f"the new migrations of this branch do not fit {base_ref}:")
        named = {item.file for item in findings}
        order = [_pair(old, new, held) for old, new in wanted if old.rpartition("/")[2] not in named]
        if order:
            parts.append(f"to keep their order, rename also {_named(order)};")
    if plan.held and merged:
        parts.append(
            f"the platform renamed nothing because {_named(list(plan.held))} also names another migration, so a"
            " reference to it could not be told apart:"
        )
    elif plan.held:
        parts.append(f"{_named(list(plan.held))} also names another migration, so check every reference to it:")
    if rest:
        items = [_finding(item, base_ref, targets, held, plan.assessment.ids) for item in rest]
        more = f"; and {len(items) - NAMED_MAX} more" if len(items) > NAMED_MAX else ""
        parts.append("; ".join(items[:NAMED_MAX]) + more + ".")
        parts.append(
            "Rename only this branch's own new migrations and the references to them in this branch's own files; never"
            f" change a migration or a reference to a migration or an ADR that is on {base_ref}."
        )
    return " ".join(parts)
