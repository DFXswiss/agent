"""Migration numbers and IDs in the branch keeper (HOT-54, ADR-386 sections 1 and 3, ADR-504 section 6).

When the keeper (`github.keeper`) brings a moved base into a task branch, the base may have taken the number of a
migration the branch adds: two pull requests took the next free number of their branches, and the other one was merged
first. In a series that takes IDs (`.agent/migration-ids.json` of the base, ADR-504), a branch opened before the switch
still adds numbered migrations, and an ID of the branch may not be unique. This module finds that and, where the keeper
merges itself, renames the branch's own migrations in the merge commit - nobody gives numbers or IDs by hand.

- **Series** (`declared`): `.agent/migrations.json` of the base tree (`migration_numbers.parse_series`) with the ID
  series of `.agent/migration-ids.json` (`migration_numbers.parse_ids`), each read as one blob (`GET /git/blobs/{sha}`,
  never asked again for the same content); a base without the declaration, or with a file that does not fit, has no
  series and nothing is checked.
- **Check** (`check`): the branch's own changes - merge base to head (`own_changes`) - against the file names of each
  series directory of the base tip, with `migration_numbers.assess` exactly as the status `agent/migrations` does; for
  ID series with the requirements of the branch's new migrations (also of a numbered one it converts) and, when one
  of them has an ID, the IDs the other open pull requests on the same base add (`rivals`, the tie-break of ADR-504
  section 1).
- **Renames in a numbered series** (`Plan.renames`): where a new migration of the branch is `taken`, `duplicate` or
  `gap`, every new well-named migration of the branch in that series is renumbered from the base's free number in its
  own order (version, then name), so a migration that builds on another one still runs after it. Nothing of a numbered
  series is renamed (`Plan.held`) while an old or new name `NNNN_<name>` also names another migration in any series of
  the head or the base, or two renames share an old or a new name: a reference to it could not be told apart. The
  notice still names the numbers those renames would take (`Plan.proposed`).
- **Renames in an ID series** (ADR-504 section 6): every new numbered migration of the branch that the base does not
  have is converted (its bytes stay, so its checksum stays), and the branch's new ID migrations move with it, after
  it, so the numbered ones still run first. Without a conversion, a new ID migration that is `duplicate` is restamped
  together with the branch's later ID migrations of the series. Both take IDs in the branch's order, from the UTC time
  of the round (`now`) or one above every ID of every series on the base, in the branch and of the other open pull
  requests that add one of the branch's IDs, whichever is larger, skipping an ID any other open pull request it read
  has - one counter over all ID series, so the IDs stay unique across them; when they would not fit 14 digits nothing
  is renamed and the findings are named. A new ID is never ambiguous, so
  these renames are never held; an old name that also names another migration (`Plan.ambiguous`) is renamed all the
  same, and only the references to it are left to the session.
- **A repair branch** (ADR-504 sections 6 and 7): a branch that renames migrations of the base next to a duplicate
  of the base (`Assessment.repairs`; `own_changes` pairs a removed and an added file of one series directory with the
  same content, or else the only pair with the same name) is renumbered, converted or restamped in no such series - the
  keeper names a new collision instead, and the session extends its repair. Such a rename that the check still finds
  is told with its repair text (`Finding.repair`: the series is not unique and gapless after it, or, while
  `released.txt` of the base (`Rivals.released`) cannot be trusted, the review decides which files are unreleased),
  never with the undo text, and the closing sentence of the note says to move only unreleased migrations and to
  rewrite the references to them, also in lines on the base. A rename in an ID series whose bytes differ only in
  `-- requires:` lines (`Rivals.rewritten`, both blobs read) is judged as the check judges it from GitHub's patch.
- A file the base has is never moved; `changed` (a migration of the base was edited), `name` for a file that is not
  `NNNN_<name>.sql` in a numbered series or neither numbered nor `<id>_<name>.sql` in an ID series, and `requires` (a
  requirement on a migration that is missing or not older) are only named - they need the session.
- **Apply** (`apply`, only for a merge the keeper commits itself): the renames on the merged tree, all at once; a
  renamed migration keeps its bytes, so its checksum stays - except that a restamped ID migration's `-- requires:` lines
  that name another renamed migration take its new name (a converted one keeps its bytes and is named in the note
  instead). The old names are then replaced by the new ones, as whole words, in the branch's own regular text files -
  every path whose merged entry differs from the base's, except every `.sql` file of a series directory (a migration
  keeps its bytes); at most `TEXT_MAX` bytes, no NUL byte. In a file the base has too, only the lines the base's version
  does not have (compared without their line ending) are changed (a file whose base version is not at hand is left
  alone): a line of the base is never changed. A file left alone that still names an old name, or that is larger than
  `TEXT_MAX` (it is not read), is named in the note.
- **Note** (`note`): the paragraph the keeper adds to its notice and, after a rename, to its merge commit message: what
  was renamed, where references were updated and where they were left alone, or - when the keeper did not rename -
  which number or ID each migration takes, and what only the session can fix; after a merge, the held renames of a
  numbered series are still named with the number to take and their order. After a rename the findings are named as
  they stand on the renamed tree (`Plan.after`): what the rename fixed is not named again, what stays is named with the
  new file name, and a suggested ID lies above the IDs the keeper just gave. `migration_numbers.describe` words the
  status of a pull request in at most 140 characters about its first finding; a notice names every finding and every
  rename (beyond `NAMED_MAX` as "and N more"), so it has its own wording.
- **Merge refusal** (`merge_refusal`, ADR-855): `github.merge` refuses a pull request whose migrations do not fit the
  current tip of its base with the same note, its renames computed from the pull request's files, cut to the length of
  an operation's message; a byte-keeping rename of a repair the review decides (`REPAIR_TEXT`) does not block there,
  while the status stays red for it.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from urllib.parse import quote

from agent_runner.github import gitobj, merge_base
from agent_runner.github.client import GitHubClient
from agent_runner.github.migration_numbers import (
    ANY_FILE_RE,
    FILE_RE,
    ID_FILE_RE,
    IDS_PATH,
    LAST_ID,
    NEW_STATUSES,
    RELEASED_NAME,
    REPAIR_TEXT,
    SERIES_PATH,
    Assessment,
    Change,
    Finding,
    Inputs,
    Released,
    Series,
    SeriesError,
    assess,
    parse_ids,
    parse_released,
    parse_series,
    read_changes,
    renamed_in,
    requirements_of,
)
from agent_runner.store.migration_files import FIRST_ID, version_text

Files = dict[str, tuple[str, str]]
RENUMBERABLE = frozenset({"taken", "duplicate", "gap"})
TEXT_MAX = 2 * 1024 * 1024
NAMED_MAX = 20
HEADING = "Migration numbers:"
OTHERS_MAX_PAGES = 10
"""Pages of 100 open pull requests a round reads at most; a base with more fails the round (it is retried)."""
REQUIRES_LINE = re.compile(rb"^([ \t]*--[ \t]*requires:[ \t]*)(\S+)", re.MULTILINE)
"""A requirement line; only those in a migration's header (its leading comment and empty lines) count, as the loader
reads them (`migration_files.requirements`)."""


@dataclass(frozen=True)
class Plan:
    assessment: Assessment
    renames: tuple[tuple[str, str], ...] = ()
    """`(old path, new path)` of the branch's own migrations to rename, in order."""
    held: tuple[str, ...] = ()
    """Names `NNNN_<name>` that also name another migration: nothing of a numbered series is renamed then."""
    proposed: tuple[tuple[str, str], ...] = ()
    """The renames `held` stopped, in order: the notice still names the numbers they would take."""
    dirs: tuple[str, ...] = ()
    """The series directories: a migration there that is not renamed keeps its bytes."""
    ambiguous: tuple[str, ...] = ()
    """Old names of renames in ID series that also name another migration: renamed, their references left alone."""
    after: tuple[Finding, ...] = ()
    """The findings that remain once the renames are applied, with the new names (the merge note)."""
    series_of: tuple[tuple[str, str], ...] = ()
    """`(directory, series name)` of each series: a finding names its series, a rename its path."""


@dataclass(frozen=True)
class Rivals:
    """What the check of a branch in an ID series reads besides the trees (`rivals`)."""

    requires: Mapping[str, tuple[str, ...] | None] = field(default_factory=dict)
    others: tuple[tuple[int, tuple[int, ...]], ...] = ()
    released: Mapping[str, Released] = field(default_factory=dict)
    """`released.txt` of the base for each series the branch renames a file in (a repair)."""
    rewritten: frozenset[str] = frozenset()
    """The new paths of renames in an ID series whose bytes differ only in `-- requires:` lines (both blobs read), as
    GitHub's patch shows it to the check (`Change.requirements_only`)."""


async def declared(client: GitHubClient, repo: str, base: Mapping[str, tuple[str, str]]) -> tuple[Series, ...]:
    """The series the base tree declares (module docstring); () without a declaration or with a file that does not
    fit."""
    entry = base.get(SERIES_PATH)
    if entry is None:
        return ()
    try:
        series = parse_series(await merge_base.blob(client, repo, entry[1]))
        ids = base.get(IDS_PATH)
        return series if ids is None else parse_ids(await merge_base.blob(client, repo, ids[1]), series)
    except SeriesError:
        return ()


def _renames(o: Mapping[str, tuple[str, str]], head: Mapping[str, tuple[str, str]]) -> dict[str, str]:
    """New path -> old path of the migrations the branch renamed: a removed and an added file of one directory with
    the same content, or else the only removed and the only added one with the same name after the version."""
    removed = [path for path in o if path not in head and ANY_FILE_RE.fullmatch(path.rpartition("/")[2])]
    added = [path for path in head if path not in o and ANY_FILE_RE.fullmatch(path.rpartition("/")[2])]
    pairs: dict[str, str] = {}
    for old in sorted(removed):
        same = [new for new in added if new not in pairs and new.rpartition("/")[0] == old.rpartition("/")[0]]
        exact = [new for new in same if head[new][1] == o[old][1]]
        name = old.rpartition("/")[2].partition("_")[2]
        named = [new for new in same if new.rpartition("/")[2].partition("_")[2] == name]
        if exact or len(named) == 1:
            pairs[(exact or named)[0]] = old
    return pairs


def own_changes(o: Mapping[str, tuple[str, str]], head: Mapping[str, tuple[str, str]]) -> list[Change]:
    """The branch's changes from the merge base `o` to its head, as GitHub lists the files of a pull request; a renamed
    migration (`_renames`) is one `renamed` change, with `changes` 0 when its bytes stay."""
    pairs = _renames(o, head)
    gone = set(pairs.values())
    found: list[Change] = []
    for path in sorted(set(o) | set(head)):
        if path in pairs:
            same = head[path][1] == o[pairs[path]][1]
            found.append(Change(path, "renamed", pairs[path], head[path][1], 0 if same else None))
        elif path not in o:
            found.append(Change(path, "added", sha=head[path][1]))
        elif path not in head:
            if path not in gone:
                found.append(Change(path, "removed"))
        elif o[path] != head[path]:
            found.append(Change(path, "modified", sha=head[path][1]))
    return found


def _without_requires(data: bytes) -> bytes:
    """A migration without its `-- requires:` lines (`REQUIRES_LINE`)."""
    return b"".join(line for line in data.splitlines(keepends=True) if REQUIRES_LINE.match(line) is None)


def _marked(changes: list[Change], rewritten: frozenset[str]) -> list[Change]:
    """`changes` with `requirements_only` set for the renames `rivals` found rewritten only in `-- requires:` lines."""
    return [replace(change, requirements_only=True) if change.path in rewritten else change for change in changes]


def _names(directory: str, files: Iterable[str]) -> list[str]:
    prefix = f"{directory}/"
    return [path[len(prefix) :] for path in files if path.startswith(prefix) and "/" not in path[len(prefix) :]]


def listing(series: Iterable[Series], base: Mapping[str, tuple[str, str]]) -> dict[str, list[str]]:
    """The file names directly in each series directory of the base tree."""
    return {entry.name: _names(entry.dir, base) for entry in series}


def _stem(path: str) -> str:
    return path.rpartition("/")[2].removesuffix(".sql")


def _order(name: str) -> tuple[int, str]:
    """Version, then name, of a well-named migration (`FILE_RE`: four digits first)."""
    return (int(name[:4]), name)


def _fresh(
    entry: Series,
    o: Mapping[str, tuple[str, str]],
    head: Mapping[str, tuple[str, str]],
    base: Mapping[str, tuple[str, str]],
) -> list[str]:
    """The branch's own new files of a series: in the head, neither in the merge base nor on the base tip."""
    return [
        name for name in _names(entry.dir, head) if f"{entry.dir}/{name}" not in o and f"{entry.dir}/{name}" not in base
    ]


def stamp(now: datetime) -> int:
    """The ID of a UTC time: `YYYYMMDDHHMMSS`."""
    return int(now.astimezone(UTC).strftime("%Y%m%d%H%M%S"))


async def rivals(
    client: GitHubClient,
    repo: str,
    series: Sequence[Series],
    *,
    o: Mapping[str, tuple[str, str]],
    head: Mapping[str, tuple[str, str]],
    base: Mapping[str, tuple[str, str]],
    base_ref: str,
    number: int,
) -> Rivals:
    """For a branch with new migrations in an ID series: their requirements (one blob each, also of a numbered one the
    keeper converts) and, when one of them has an ID, the IDs the other open pull requests on `base_ref` add (all of
    them, page by page, and their files, through the response cache; an answer that does not fit, or more than
    `OTHERS_MAX_PAGES` pages, fails the round instead of renaming on a partial list); for a branch that renames a
    migration within its series: `released.txt` of the base in that series (one blob, a repair) and, in an ID series,
    both blobs of a rename whose bytes changed (`Rivals.rewritten`). Nothing is read otherwise."""
    released: dict[str, Released] = {}
    rewritten: set[str] = set()
    changes = own_changes(o, head)
    for entry in renamed_in(series, changes):
        record = base.get(f"{entry.dir}/{RELEASED_NAME}")
        released[entry.name] = (
            Released() if record is None else parse_released(await merge_base.blob(client, repo, record[1]))
        )
        for change in changes:
            inside = change.path.rpartition("/")[0] == entry.dir
            if entry.ids and inside and change.status == "renamed" and change.changes is None and change.previous:
                before = await merge_base.blob(client, repo, o[change.previous][1])
                after = await merge_base.blob(client, repo, head[change.path][1])
                if _without_requires(before) == _without_requires(after):
                    rewritten.add(change.path)
    repair = Rivals(released=released, rewritten=frozenset(rewritten))
    own = [
        f"{entry.dir}/{name}"
        for entry in series
        if entry.ids
        for name in _fresh(entry, o, head, base)
        if ANY_FILE_RE.fullmatch(name)
    ]
    if not own:
        return repair
    requires = {path: requirements_of(await merge_base.blob(client, repo, head[path][1])) for path in own}
    if not any(_id_name(path) for path in own):
        return replace(repair, requires=requires)
    listed = await client.items(
        f"/repos/{repo}/pulls?state=open&base={quote(base_ref, safe='')}", max_pages=OTHERS_MAX_PAGES
    )
    numbers = sorted(
        {
            item["number"]
            for item in listed
            if isinstance(item, dict) and isinstance(item.get("number"), int) and item["number"] != number
        }
    )
    dirs = {entry.dir for entry in series if entry.ids}
    others: list[tuple[int, tuple[int, ...]]] = []
    for other in numbers:
        found = []
        for change in await read_changes(client, repo, other):
            directory, _, name = change.path.rpartition("/")
            match = ID_FILE_RE.fullmatch(name)
            if change.status in NEW_STATUSES and directory in dirs and match is not None:
                found.append(int(match["version"]))
        if found:
            others.append((other, tuple(found)))
    return replace(repair, requires=requires, others=tuple(others))


def _numbered_renames(
    series: Sequence[Series],
    o: Mapping[str, tuple[str, str]],
    head: Mapping[str, tuple[str, str]],
    base: Mapping[str, tuple[str, str]],
    assessment: Assessment,
) -> list[tuple[str, str]]:
    renames: list[tuple[str, str]] = []
    for entry in series:
        if not entry.ids and entry.name not in assessment.repairs:
            renames.extend(_renumbered(entry, _fresh(entry, o, head, base), assessment))
    return renames


def _renumbered(entry: Series, fresh: Iterable[str], assessment: Assessment) -> list[tuple[str, str]]:
    """The renames of the branch's new migrations `fresh` of a numbered series: all of them from the free number in
    their order, once one is `taken`, `duplicate` or `gap` (module docstring)."""
    new = sorted((name for name in fresh if FILE_RE.fullmatch(name)), key=_order)
    due = {item.file for item in assessment.findings if item.series == entry.name and item.code in RENUMBERABLE}
    if not due & set(new):
        return []
    free = assessment.free[entry.name]
    renames: list[tuple[str, str]] = []
    for index, name in enumerate(new):
        target = f"{free + index:04d}{name[4:]}"
        if target != name:
            renames.append((f"{entry.dir}/{name}", f"{entry.dir}/{target}"))
    return renames


def _id_renames(
    series: Sequence[Series],
    *,
    o: Mapping[str, tuple[str, str]],
    head: Mapping[str, tuple[str, str]],
    base: Mapping[str, tuple[str, str]],
    assessment: Assessment,
    others: Iterable[tuple[int, Iterable[int]]],
    now: int,
) -> list[tuple[str, str]]:
    """The conversions and restamps of the ID series (module docstring), in series order and the branch's order; none
    when the IDs they need would not fit 14 digits (the findings are named instead)."""
    every = {
        int(match["version"])
        for entry in series
        for name in _names(entry.dir, set(head) | set(base))
        if (match := ID_FILE_RE.fullmatch(name)) is not None
    }
    mine = set(assessment.new_ids)
    sharing = {version for _number, ids in others if set(ids) & mine for version in ids}
    seen = {version for _number, ids in others for version in ids}
    first = max(now, max([*every, *sharing, FIRST_ID - 1]) + 1)
    # an ID another open pull request has is skipped, but an unrelated one never moves the start (a far-future ID
    # typed by hand would otherwise pull every new ID along)
    counter = (candidate for candidate in itertools.count(first) if candidate not in seen)
    renames: list[tuple[str, str]] = []
    last = first - 1
    for entry in series:
        if not entry.ids or entry.name in assessment.repairs:
            continue
        fresh = _fresh(entry, o, head, base)
        numbered = sorted((name for name in fresh if FILE_RE.fullmatch(name)), key=_order)
        with_id = sorted(name for name in fresh if ID_FILE_RE.fullmatch(name))
        due = [
            int(item.file[:14])
            for item in assessment.findings
            if item.series == entry.name and item.code == "duplicate" and item.file in with_id
        ]
        if numbered:
            moving = numbered + with_id
        elif due:
            moving = [name for name in with_id if int(name[:14]) >= min(due)]
        else:
            moving = []
        for name in moving:
            match = ANY_FILE_RE.fullmatch(name)
            assert match is not None  # `FILE_RE` or `ID_FILE_RE` above
            last = next(counter)
            target = f"{version_text(last)}_{match['name']}.sql"
            renames.append((f"{entry.dir}/{name}", f"{entry.dir}/{target}"))
    return renames if last <= LAST_ID else []


def check(
    series: tuple[Series, ...],
    o: Mapping[str, tuple[str, str]],
    head: Mapping[str, tuple[str, str]],
    base: Mapping[str, tuple[str, str]],
    *,
    found: Rivals | None = None,
    number: int | None = None,
    now: datetime | None = None,
) -> Plan:
    """The findings of the branch against the base tip and the renames that fix what they can (module docstring).
    `found`: the requirements and the other pull requests' IDs (`rivals`), `number` the branch's pull request, `now`
    the time of the round (the first ID of a conversion or restamp)."""
    extra = found or Rivals()
    assessment = assess(
        series,
        listing(series, base),
        _marked(own_changes(o, head), extra.rewritten),
        requires=extra.requires,
        number=number,
        others=extra.others,
        released=extra.released,
    )
    numbered = _numbered_renames(series, o, head, base, assessment)
    with_ids = _id_renames(
        series,
        o=o,
        head=head,
        base=base,
        assessment=assessment,
        others=extra.others,
        now=0 if now is None else stamp(now),
    )
    moved = {old for old, _ in numbered + with_ids}
    others: set[str] = set()
    for entry in series:
        for name in _names(entry.dir, set(head) | set(base)):
            if name.endswith(".sql") and f"{entry.dir}/{name}" not in moved:
                others.add(_stem(name))
    olds = [_stem(old) for old, _ in numbered]
    news = [_stem(new) for _, new in numbered]
    twice = {stem for stem in olds if olds.count(stem) > 1} | {stem for stem in news if news.count(stem) > 1}
    id_olds = [_stem(old) for old, _ in with_ids]
    all_olds = olds + id_olds
    ambiguous = sorted({stem for stem in id_olds if stem in others or all_olds.count(stem) > 1})
    held = sorted(((set(olds) | set(news)) & (others | set(id_olds))) | twice)
    dirs = tuple(entry.dir for entry in series)
    renames = with_ids if held else numbered + with_ids
    after = _after(series, (o, head, base), renames, ambiguous=set(ambiguous), extra=extra, number=number)
    series_of = tuple((entry.dir, entry.name) for entry in series)
    if held:
        return Plan(assessment, tuple(with_ids), tuple(held), tuple(numbered), dirs, tuple(ambiguous), after, series_of)
    return Plan(assessment, tuple(renames), dirs=dirs, ambiguous=tuple(ambiguous), after=after, series_of=series_of)


def _after(
    series: tuple[Series, ...],
    trees: tuple[Mapping[str, tuple[str, str]], Mapping[str, tuple[str, str]], Mapping[str, tuple[str, str]]],
    renames: Sequence[tuple[str, str]],
    *,
    ambiguous: set[str],
    extra: Rivals,
    number: int | None,
) -> tuple[Finding, ...]:
    """The findings of the branch once `renames` are applied to its head (`trees`: merge base, head, base tip): a
    restamped migration's requirements on renamed migrations take their new names (as `apply` rewrites them), a
    converted one keeps its bytes, and a suggested ID lies above the IDs the renames gave."""
    if not renames:
        return ()
    o, head, base = trees
    moved = dict(renames)
    stems = {_stem(old): _stem(new) for old, new in renames if _stem(old) not in ambiguous}
    requires: dict[str, tuple[str, ...] | None] = {}
    for path, found in extra.requires.items():
        restamped = found is not None and path in moved and _id_name(path)
        requires[moved.get(path, path)] = tuple(stems.get(stem, stem) for stem in found or ()) if restamped else found
    renamed = {moved.get(path, path): entry for path, entry in head.items()}
    again = assess(
        series,
        listing(series, base),
        _marked(own_changes(o, renamed), extra.rewritten),
        requires=requires,
        number=number,
        others=extra.others,
        released=extra.released,
    )
    return again.findings


def _bare(line: bytes) -> bytes:
    return line.rstrip(b"\r\n")


def _header_end(data: bytes) -> int:
    """The end of a migration's header: its leading lines that are empty or comments."""
    end = 0
    for line in data.splitlines(keepends=True):
        stripped = line.strip()
        if stripped and not stripped.startswith(b"--"):
            break
        end += len(line)
    return end


def _requirements(
    moving: Sequence[tuple[str, str]], out: Files, stems: Mapping[bytes, bytes], store: merge_base.Store
) -> list[str]:
    """Rewrite the `-- requires:` lines of restamped ID migrations that name a renamed one (module docstring); the
    new paths of converted migrations that do are returned: they keep their bytes."""
    left: list[str] = []
    for old, new in moving:
        mode, sha = out[new]
        if sha not in store.known or not stems:
            continue
        data = store.read(sha)
        end = _header_end(data)
        header = REQUIRES_LINE.sub(lambda found: found.group(1) + stems.get(found.group(2), found.group(2)), data[:end])
        changed = header + data[end:]
        if changed == data:
            continue
        if ID_FILE_RE.fullmatch(old.rpartition("/")[2]) is None:
            left.append(new)
            continue
        out[new] = (mode, store.put(changed))
    return left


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
    skip = set(plan.ambiguous)
    rewritten = [(old, new) for old, new in moving if _stem(old) not in skip]
    stems = {_stem(old).encode(): _stem(new).encode() for old, new in rewritten}
    distinct = len(stems) == len({_stem(new) for _, new in rewritten}) == len(rewritten)
    if not moving or not distinct or len(set(targets)) != len(targets) or staying & set(targets):
        return out, [], [], []
    entries = {old: out.pop(old) for old, _ in moving}
    for old, new in moving:
        out[new] = entries[old]
    left = _requirements(moving, out, stems, store)
    if not stems:
        return out, [], moving, left
    words = re.compile(rb"(?<![A-Za-z0-9_])(" + b"|".join(re.escape(stem) for stem in stems) + rb")(?![A-Za-z0-9_])")
    edited: list[str] = []
    renamed = set(targets)
    for path, (mode, sha) in sorted(out.items()):
        if path in renamed or base.get(path) == (mode, sha) or mode not in gitobj.REGULAR_MODES:
            continue
        if sha not in store.known:
            continue
        if store.size(sha) > TEXT_MAX:  # not read: named, it may name an old name
            left.append(path)
            continue
        data = store.read(sha)
        migration = path.endswith(".sql") and path.rpartition("/")[0] in plan.dirs
        unknown = path in base and base[path][1] not in store.known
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
    return out, edited, moving, sorted(set(left))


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


def _id_name(path: str) -> bool:
    return ID_FILE_RE.fullmatch(path.rpartition("/")[2]) is not None


def _reason(item: Finding, base_ref: str, ids: bool) -> str:
    if item.code == "changed" and item.repair:
        return item.repair
    if item.code == "changed":
        return f"it is on {base_ref} already and must not change - undo the change and add a new migration instead"
    if item.code == "requires":
        return (
            "a -- requires: line names a migration that is not in this series or not older - fix the line, or give this"
            " migration a new ID with scripts/new_migration.py --restamp"
        )
    if ids and item.code == "name" and FILE_RE.fullmatch(item.file) is None:
        return (
            "the name is not <id>_<name>.sql: name a new migration of this series with scripts/new_migration.py, or"
            " <UTC timestamp>_<name>.sql"
        )
    if ids:
        return {
            "name": "the name is not <id>_<name>.sql: a new migration of this series takes an ID"
            " (scripts/new_migration.py --convert)",
            "duplicate": f"its ID is not unique ({base_ref}, this branch or an open pull request with a lower number"
            " has it)",
        }[item.code]
    return {
        "taken": f"{item.file[:4]} is taken on {base_ref}",
        "duplicate": f"{item.file[:4]} is used twice in this branch",
        "gap": f"{item.file[:4]} leaves a gap after the last number on {base_ref}",
        "name": "the name is not NNNN_<name>.sql",
    }[item.code]


def _key(path: str, series_of: Mapping[str, str]) -> tuple[str, str]:
    """`(series, file name)` of a path, as a finding names its file."""
    directory, _, name = path.rpartition("/")
    return (series_of.get(directory, ""), name)


def _finding(item: Finding, base_ref: str, targets: Mapping[tuple[str, str], str], held: set[str], ids: bool) -> str:
    target = targets.get((item.series, item.file))
    reason = _reason(item, base_ref, ids)
    if target is not None and not ids and _held(item.file, target, held):
        return f"{item.series} {item.file}: {reason}; give it the number {target[:4]} {ANOTHER_NAME}"
    if target is not None:
        return f"{item.series} {item.file}: {reason}; rename it to {target}"
    if item.free is not None:
        kind = "ID" if ids else "number"
        return f"{item.series} {item.file}: {reason}; give it the {kind} {version_text(item.free)}"
    return f"{item.series} {item.file}: {reason}"


def _done(renamed: list[tuple[str, str]], base_ref: str) -> list[str]:
    numbered = [f"{old} -> {new}" for old, new in renamed if not _id_name(new)]
    with_ids = [f"{old} -> {new}" for old, new in renamed if _id_name(new)]
    parts: list[str] = []
    if numbered:
        parts.append(
            f"{base_ref} took the numbers of new migrations of this branch, so the platform renumbered them in the"
            f" merge commit, in their order: {_named(numbered)}."
        )
    if with_ids:
        parts.append(
            f"New migrations of this branch in a series that takes IDs on {base_ref} (ADR-504) had a number or an ID"
            f" that is not unique, so the platform gave them new IDs in the merge commit, in their order:"
            f" {_named(with_ids)}."
        )
    return parts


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
    renames `done` says what the keeper renamed and which of the branch's own files still name an old name (`left`),
    and names the held renames of a numbered series with their numbers and order; otherwise each finding is named with
    the number or ID to take, in the branch's order also while a rename is held."""
    findings = plan.assessment.findings
    if not findings:
        return ""
    renamed = list(done) if merged else []
    wanted = plan.proposed if renamed else (plan.renames + plan.proposed)
    held = set(plan.held)
    series_of = dict(plan.series_of)
    targets = {_key(old, series_of): new.rpartition("/")[2] for old, new in wanted}
    parts = [HEADING]
    if renamed:
        parts.extend(_done(renamed, base_ref))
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
        if plan.ambiguous:
            parts.append(
                f"References to {_named(list(plan.ambiguous))} were left alone because each also names another"
                " migration; update a reference by hand where it means this branch's migration."
            )
        rest = list(plan.after)
        if rest:
            parts.append("Still to fix:")
    else:
        rest = list(findings)
        parts.append(f"the new migrations of this branch do not fit {base_ref}:")
    named = {(item.series, item.file) for item in findings}
    order = [_pair(old, new, held) for old, new in wanted if _key(old, series_of) not in named]
    if order:
        parts.append(f"to keep their order, rename also {_named(order)};")
    if plan.held and merged:
        what = "nothing of a numbered series" if plan.assessment.ids else "nothing"
        parts.append(
            f"the platform renamed {what} because {_named(list(plan.held))} also names another migration, so a"
            " reference to it could not be told apart:"
        )
    elif plan.held:
        parts.append(f"{_named(list(plan.held))} also names another migration, so check every reference to it:")
    if rest:
        ids = plan.assessment.ids
        items = [_finding(item, base_ref, targets, held, item.series in ids) for item in rest]
        more = f"; and {len(items) - NAMED_MAX} more" if len(items) > NAMED_MAX else ""
        parts.append("; ".join(items[:NAMED_MAX]) + more + ".")
        parts.append(_closing(plan, base_ref))
    return " ".join(parts)


def _closing(plan: Plan, base_ref: str) -> str:
    """The closing sentence of a notice that names a finding to fix; on a repair branch the one of ADR-504 section 7."""
    if plan.assessment.repairs:
        return (
            f"This branch repairs a duplicate on {base_ref}: move only unreleased migrations of the series from the"
            " duplicate on, keep the dependency order, and rewrite the references to them, also in lines on"
            f" {base_ref}."
        )
    return (
        "Rename only this branch's own new migrations and the references to them in this branch's own files; never"
        f" change a migration or a reference to a migration or an ADR that is on {base_ref}."
    )


MERGE_STEPS = (
    "Bring the base in with github.merge_base, make these changes there, commit with merge: true, push, and merge the"
    " new head."
)
MESSAGE_MAX = 1024
"""The longest error message of an operation answer (`operations.extensions.message_text`: printable ASCII)."""


def _ascii(text: str) -> str:
    """`text` with every character that is not printable ASCII replaced by `?`."""
    return "".join(char if " " <= char <= "~" else "?" for char in text)


def merge_refusal(found: Inputs, assessment: Assessment, base_ref: str) -> str | None:
    """The message `github.merge` refuses with (ADR-855) when the pull request's migrations (`found`: what
    `migration_numbers.Reader.inputs` read, `assessment` its assessment against the current tip of `base_ref`) do not
    fit the base; None when nothing blocks. It is the keeper's `note` - each finding with its own fix, the renames of a
    numbered series from the free number in the branch's own order (`_renumbered`, here from the pull request's new
    files instead of the trees), the closing sentence of a branch or of a repair - between a first sentence and the
    way to make the change (`MERGE_STEPS`), cut to `MESSAGE_MAX` printable ASCII characters.

    A rename of a repair whose `released.txt` cannot be trusted yet (`REPAIR_TEXT`: "the review decides which files
    are unreleased", ADR-504 section 7) does not block when it keeps the file's bytes (in an ID series: changes only
    its `-- requires:` lines) - which files are unreleased is the review's decision there. The status
    `agent/migrations` stays red for it; the merge, which a person or a session asks for after the review, does not
    refuse it. A rename that also changes the migration blocks."""
    moved = {
        (entry.name, change.previous.rpartition("/")[2])
        for entry in found.series
        for change in found.changes
        if change.status == "renamed"
        and change.previous is not None
        and change.previous.rpartition("/")[0] == entry.dir
        and (change.changes == 0 or (entry.ids and change.requirements_only))
    }
    blocking = tuple(
        item for item in assessment.findings if item.repair != REPAIR_TEXT or (item.series, item.file) not in moved
    )
    if not blocking:
        return None
    judged = replace(assessment, findings=blocking)
    renames: list[tuple[str, str]] = []
    for entry in found.series:
        if entry.ids or entry.name in judged.repairs:
            continue
        on_base = set(found.base.get(entry.name, ()))
        fresh = [
            name
            for change in found.changes
            if change.status in NEW_STATUSES
            for directory, _, name in [change.path.rpartition("/")]
            if directory == entry.dir and name not in on_base
        ]
        renames.extend(_renumbered(entry, fresh, judged))
    plan = Plan(judged, tuple(renames), series_of=tuple((entry.dir, entry.name) for entry in found.series))
    first = f"This merge would break the migration series of {base_ref}. "
    last = f" {MERGE_STEPS}"
    text = note(plan, base_ref, merged=False)
    room = MESSAGE_MAX - len(first) - len(last)
    if len(text) > room:
        text = text[: room - 3] + "..."
    return _ascii(first + text + last)
