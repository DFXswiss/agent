"""Visual baseline carry of the A38 reviews (ADR-1525).

A clean Review 1 and Review 2 of an earlier head of a pull request stay valid for a later head whose only change since
that earlier head is screenshot baselines - regular PNG files under a baseline directory the shipped policy approves
for the repository (`ADOPTERS`) - when a visual review of exactly the later head approved every one of those changed
screenshots. The visual review replaces the repeated code review of such a head; it never relabels the old reviews as
reviews of the new head: they keep naming the head they reviewed, and every gate checks the evidence again at its own
read.

The functions below are the whole decision; the reads are made by a driver (`drive_sync` of `agent_cli.a38_review`, the
async driver of `agent_hub.automerge.rules.guard_reviews`), so the guard, the review rule of every merge and the hub's
auto-merge judge with the same code. `cover` is the decision as a generator: it yields the path of every GitHub GET it
needs and receives `(status, json)`; a read that failed is `(0, None)`.

The hub may not import `agent_cli`, so everything below the line `# -- verbatim --` is copied unchanged into
`agent_hub.automerge.rules.visual_copy`; `tests/platform/test_a38_visual_copy.py` requires the two texts to be equal.
"""

# -- verbatim --

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import struct
import zlib
from collections.abc import Generator, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

ADOPTERS: Mapping[str, tuple[str, ...]] = {
    "dfxswiss/app": ("e2e/screenshots/baseline",),
}
"""The pinned adopters: repository (lower case) -> the baseline directories whose PNG files a visual review may carry
(ADR-1525 section 2). Only a reviewed change of this shipped module adds one; nothing of a pull request does."""
BASELINE_SEGMENTS = frozenset({"baseline", "baselines", "__screenshots__", "__snapshots__"})
"""A directory of `ADOPTERS` names one of these segments (`roots_valid`): a production asset directory is none."""
COMPARE_CAP = 300
"""GitHub's compare lists at most 300 files: a list that long may be cut and is incomplete evidence."""
MAX_BASELINES = 100
"""More changed baselines than this are not carried (incomplete evidence): the reads per gate stay bounded."""
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_BLOB_BYTES = 5 * 1024 * 1024
"""A larger baseline is not carried: no screenshot baseline is that large, and every gate reads each blob whole. Its
blob answer (base64 with a line break every 60 characters, about 1.38 times the file, in JSON) stays under the
smallest answer a reader takes, the hub's 8 MiB (`agent_hub.pulls.github_app.MAX_BODY_BYTES`), so guard, device and
hub judge alike."""
REGULAR = "100644"
"""The only git mode a carried baseline has, at both ends: no executable bit, no symlink, no submodule."""
APP_LOGINS = frozenset({"dfx-agent[bot]"})
"""The one bot whose visual review counts: the platform's App, which posts the reviews of the pull requests it opens
(the same allowlist as the CI gate of ADR-902). Every other bot is refused, whatever its association."""
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR"})
"""The associations whose poster the permission read then checks (a member with private membership is CONTRIBUTOR)."""
WRITE_PERMISSIONS = frozenset({"admin", "maintain", "write"})
_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
"""A person's GitHub login, the only form the permission read takes."""
VISUAL_BEGIN = "<!-- A38-VISUAL-REVIEW:v1 -->"
VISUAL_END = "<!-- /A38-VISUAL-REVIEW:v1 -->"
SCHEMA = "a38-visual-review/v1"
FOREIGN_MARKERS = ("<!-- A38-REVIEW:v1 -->", "<!-- /A38-REVIEW:v1 -->", "<!-- DFX-LOCAL-CI:v1 -->")
"""A visual review is a comment of its own: one that also holds a code review or a local CI report counts as neither."""
COVERED, STALE, UNAVAILABLE = "covered", "stale", "unavailable"
"""The answers of `cover`: the earlier head's reviews still cover the head; they do not (new reviews, or a visual
review, are needed); the evidence could not be read completely (fail closed)."""
MIXED, INCOMPLETE = "mixed", "incomplete"
"""The answers of `visual_changes` that are no list of changes."""
OK, MISSING, REJECTED, MISMATCH = "", "visual review missing", "visual review rejected", "visual review incomplete"
"""The answers of `verdict`."""
HEAD_SIDE, BASE_SIDE = "head", "base"
STATUSES = frozenset({"added", "modified", "removed", "renamed"})
_SHA = re.compile(r"^[0-9a-f]{40}$")
_ROOT = re.compile(r"^[a-z0-9_][a-z0-9._-]*(/[a-z0-9_][a-z0-9._-]*)*$")
_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,199}$")
_FILE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,195}\.png$")
_FENCE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)
"""The fenced record, also with CRLF line ends (a comment posted through GitHub's web form), as `a38_review._FENCE`."""
MAX_PATH = 1024
RECORD_KEYS = frozenset({"schema", "head", "base", "result", "defects", "files"})
FILE_KEYS = frozenset({"status", "path", "sha"})


@dataclass(frozen=True, order=True)
class Change:
    """One changed baseline between the reviewed head and the head: its GitHub status, its path, the blob SHA GitHub's
    compare names for it and, for a rename, the earlier path."""

    status: str
    path: str
    sha: str
    previous: str = ""


def roots_valid(adopters: Mapping[str, tuple[str, ...]]) -> bool:
    """Whether every directory of `adopters` is a narrow baseline directory: lower-case segments without `.` or `..`
    at their start, one segment of `BASELINE_SEGMENTS`, and no directory inside another one of the same repository."""
    for repo, roots in adopters.items():
        if repo != repo.lower() or repo.count("/") != 1 or not roots:
            return False
        for root in roots:
            if not _ROOT.fullmatch(root) or not BASELINE_SEGMENTS & set(root.split("/")):
                return False
            if any(other != root and (other + "/").startswith(root + "/") for other in roots):
                return False
    return True


def roots_of(repo: str) -> tuple[str, ...]:
    """The approved baseline directories of `repo` (`owner/name`, any case); empty for a repository that is no
    adopter."""
    return ADOPTERS.get(repo.lower(), ()) if isinstance(repo, str) else ()


def baseline_root(roots: Sequence[str], path: object) -> str | None:
    """The approved directory `path` is a baseline PNG of, else None.

    The directory compares with case, every segment below it is plain ASCII that starts with a letter, a digit or `_`
    (no `.`, `..`, hidden or empty segment, no backslash, no space), and the file name ends with `.png` in lower case.
    """
    if not isinstance(path, str) or not path or len(path) > MAX_PATH:
        return None
    for root in roots:
        if not path.startswith(root + "/"):
            continue
        rest = path[len(root) + 1 :].split("/")
        if all(_SEGMENT.fullmatch(segment) for segment in rest[:-1]) and _FILE.fullmatch(rest[-1]):
            return root
    return None


def visual_changes(repo: str, files: object) -> tuple[Change, ...] | str:  # noqa: PLR0911, PLR0912
    """The changed baselines of a compare's file list, or `MIXED` (a file that is no carried baseline change, also an
    empty list and every list of a repository that is no adopter) or `INCOMPLETE` (a list that may be cut, is out of
    form or holds more than `MAX_BASELINES` baselines). A readable entry that is no baseline change makes the list
    `MIXED` before any other answer, so a large change of code stays a stale review, never an unreadable one."""
    roots = roots_of(repo)
    if not roots:
        return MIXED
    if not isinstance(files, list) or len(files) >= COMPARE_CAP:
        return INCOMPLETE
    if not files:
        return MIXED
    found: list[Change] = []
    incomplete = False
    for item in files:
        if not isinstance(item, Mapping):
            incomplete = True
            continue
        status, name, sha = item.get("status"), item.get("filename"), item.get("sha")
        if not isinstance(status, str) or not isinstance(name, str) or not name:
            incomplete = True
            continue
        if status not in STATUSES:
            return MIXED  # `changed` is a mode or type change, `copied` and the rest are never carried
        root = baseline_root(roots, name)
        if root is None:
            return MIXED
        previous = ""
        if status == "renamed":
            before = item.get("previous_filename")
            if not isinstance(before, str) or not before:
                incomplete = True
                continue
            if baseline_root(roots, before) != root:
                return MIXED  # a rename across the boundary of the directory
            previous = before
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            incomplete = True
            continue
        found.append(Change(status, name, sha, previous))
    paths = [change.path for change in found] + [change.previous for change in found if change.previous]
    if incomplete or len(found) > MAX_BASELINES or len(set(paths)) != len(paths):
        return INCOMPLETE
    return tuple(sorted(found))


def _directory(path: str) -> str:
    return path.rpartition("/")[0]


def tree_reads(changes: Sequence[Change]) -> list[tuple[str, str]]:
    """The directories whose git tree must be read, at the head (`HEAD_SIDE`) or at the reviewed head (`BASE_SIDE`), to
    see the mode of every changed baseline at both ends."""
    found: set[tuple[str, str]] = set()
    for change in changes:
        if change.status != "removed":
            found.add((HEAD_SIDE, _directory(change.path)))
        if change.status in {"modified", "removed"}:
            found.add((BASE_SIDE, _directory(change.path)))
        if change.status == "renamed":
            found.add((BASE_SIDE, _directory(change.previous)))
    return sorted(found)


def tree_entries(data: object) -> dict[str, tuple[str, str, str]] | None:
    """The entries of one git tree answer (`GET /repos/{repo}/git/trees/{sha}`): name -> (mode, type, sha); None for an
    answer out of form or one GitHub cut (`truncated`)."""
    if not isinstance(data, Mapping) or data.get("truncated") is not False:
        return None
    tree = data.get("tree")
    if not isinstance(tree, list):
        return None
    found: dict[str, tuple[str, str, str]] = {}
    for entry in tree:
        if not isinstance(entry, Mapping):
            return None
        name, mode, kind, sha = (entry.get(key) for key in ("path", "mode", "type", "sha"))
        if not all(isinstance(value, str) for value in (name, mode, kind, sha)):
            return None
        found[str(name)] = (str(mode), str(kind), str(sha))
    return found


Trees = Mapping[tuple[str, str], Mapping[str, tuple[str, str, str]]]


def _entry(trees: Trees, side: str, path: str) -> tuple[str, str, str] | None:
    return trees.get((side, _directory(path)), {}).get(path.rpartition("/")[2])


def _before(change: Change) -> str | None:
    """The path of the file at the reviewed head, None for an addition."""
    if change.status == "added":
        return None
    return change.previous if change.status == "renamed" else change.path


def modes_hold(changes: Sequence[Change], trees: Trees) -> bool:
    """Whether every changed baseline is a regular file (`REGULAR`, a blob) at both ends, the head's file is the blob
    GitHub's compare named, and a removed file is the blob the compare named for it."""

    def regular(side: str, path: str, sha: str | None) -> bool:
        entry = _entry(trees, side, path)
        if entry is None or entry[0] != REGULAR or entry[1] != "blob" or not _SHA.fullmatch(entry[2]):
            return False
        return sha is None or entry[2] == sha

    for change in changes:
        if change.status != "removed" and not regular(HEAD_SIDE, change.path, change.sha):
            return False
        before = _before(change)
        if before is not None and not regular(BASE_SIDE, before, change.sha if change.status == "removed" else None):
            return False
    return True


def blob_reads(changes: Sequence[Change], trees: Trees) -> list[str]:
    """Every blob whose content must be a PNG image: the head's file of every change but a removal, and the reviewed
    head's file of every change but an addition (a removed or replaced baseline was an image as well). Call it only
    after `modes_hold`."""
    found = {change.sha for change in changes if change.status != "removed"}
    for change in changes:
        before = _before(change)
        entry = None if before is None else _entry(trees, BASE_SIDE, before)
        if entry is not None:
            found.add(entry[2])
    return sorted(found)


def png_valid(raw: bytes) -> bool:
    """Whether `raw` is a whole PNG file: the signature, an `IHDR` chunk of 13 bytes first, every chunk with its CRC,
    an `IEND` chunk last and nothing after it."""
    if len(raw) < 8 + 25 + 12 or raw[:8] != PNG_MAGIC:
        return False
    at, first = 8, True
    while at + 12 <= len(raw):
        length, kind = struct.unpack(">I4s", raw[at : at + 8])
        end = at + 12 + length
        if end > len(raw):
            return False
        (crc,) = struct.unpack(">I", raw[end - 4 : end])
        if zlib.crc32(raw[at + 4 : end - 4]) != crc:
            return False
        if first and (kind != b"IHDR" or length != 13):
            return False
        first = False
        if kind == b"IEND":
            return bool(length == 0 and end == len(raw))
        at = end
    return False


def is_png(data: object, sha: str) -> bool | None:
    """Whether a blob answer (`GET /repos/{repo}/git/blobs/{sha}`) is that blob, of its stated size and at most
    `MAX_BLOB_BYTES`, and a whole PNG file (`png_valid`); None for an answer out of form."""
    if not isinstance(data, Mapping) or data.get("sha") != sha or data.get("encoding") != "base64":
        return None
    content, size = data.get("content"), data.get("size")
    if not isinstance(content, str) or type(size) is not int or size < 0:
        return None
    if size > MAX_BLOB_BYTES:
        return False
    try:
        raw = base64.b64decode("".join(content.split()), validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(raw) != size:
        return None
    return png_valid(raw)


def poster_check(comment: Mapping[str, Any]) -> str | None:
    """How the poster of a visual review is trusted: `""` for the platform's App (`APP_LOGINS`), the login whose
    write permission must still be read for a person with a trusted association, None for every other poster (another
    bot, an association like `NONE` or `FIRST_TIME_CONTRIBUTOR`, a login out of form)."""
    user = comment.get("user")
    if not isinstance(user, Mapping):
        return None
    login, kind = user.get("login"), user.get("type")
    if not isinstance(login, str):
        return None
    if kind == "Bot":
        return "" if login in APP_LOGINS else None
    association = comment.get("author_association")
    if not isinstance(association, str) or association not in TRUSTED_ASSOCIATIONS or not _LOGIN.fullmatch(login):
        return None
    return login


def may_write(data: object, login: str, user_id: object) -> bool | None:
    """Whether a permission answer (`GET /repos/{repo}/collaborators/{login}/permission`) gives the poster write
    access: the rules of the guard's `a38_guard.collaborator_has_write` - `permission` `write`, `maintain` or `admin`,
    and the answer's `user` is exactly the poster (its integer `id`, the type `User` and the `login`). None for an
    answer out of form, which the gates take as unreadable (fail closed) where the guard's waiver takes it as no."""
    if not isinstance(data, Mapping) or not isinstance(data.get("permission"), str):
        return None
    user = data.get("user")
    if not isinstance(user, Mapping):
        return None
    if type(user_id) is not int or user.get("id") != user_id or type(user.get("id")) is not int:
        return False
    if user.get("type") != "User" or user.get("login") != login:
        return False
    return data["permission"] in WRITE_PERMISSIONS


def _stamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found.astimezone(UTC) if found.tzinfo is not None else None


def _file_of(entry: object) -> Change | None:
    if not isinstance(entry, Mapping):
        return None
    status = entry.get("status")
    keys = FILE_KEYS | ({"previous"} if status == "renamed" else set())
    if set(entry) != keys:
        return None
    path, sha, previous = entry.get("path"), entry.get("sha"), entry.get("previous", "")
    if (
        not isinstance(status, str)
        or status not in STATUSES
        or not isinstance(path, str)
        or not isinstance(previous, str)
    ):
        return None
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        return None
    return Change(str(status), path, sha, previous)


def parse_record(body: object) -> dict[str, Any] | None:  # noqa: PLR0911
    """The record of a visual review comment, or None when the comment is none: exactly one `VISUAL_BEGIN` before
    exactly one `VISUAL_END`, no code review or local CI marker, exactly one fenced JSON object between them with
    exactly `RECORD_KEYS` (`schema` `SCHEMA`, full lower-case `head` and `base`, `result` `approved` or `rejected`, an
    integer `defects` of at least 0 and the list `files`, each entry exactly `status`, `path`, `sha` and, for a
    rename, `previous`)."""
    if not isinstance(body, str) or body.count(VISUAL_BEGIN) != 1 or body.count(VISUAL_END) != 1:
        return None
    if any(marker in body for marker in FOREIGN_MARKERS):
        return None
    start, end = body.index(VISUAL_BEGIN), body.index(VISUAL_END)
    if end < start:
        return None
    blocks = _FENCE.findall(body[start:end])
    if len(blocks) != 1:
        return None
    try:
        record = json.loads(blocks[0])
    except ValueError:
        return None
    if not isinstance(record, dict) or set(record) != RECORD_KEYS or record["schema"] != SCHEMA:
        return None
    head, base, defects, files = record["head"], record["base"], record["defects"], record["files"]
    if not isinstance(head, str) or not _SHA.fullmatch(head) or not isinstance(base, str) or not _SHA.fullmatch(base):
        return None
    result = record["result"]
    if not isinstance(result, str) or result not in {"approved", "rejected"} or type(defects) is not int or defects < 0:
        return None
    if not isinstance(files, list) or any(_file_of(entry) is None for entry in files):
        return None
    return record


def verdict(
    comments: Sequence[Mapping[str, Any]],
    *,
    author_id: int,
    guard_user_id: int,
    head: str,
    base: str,
    committed_at: str,
    changes: Sequence[Change],
) -> tuple[str, Mapping[str, Any] | None]:
    """The visual review of `head` against the reviewed head `base`: `OK`, `MISSING`, `REJECTED` or `MISMATCH`, with
    the comment that decided (None for `MISSING`).

    Only comments of the pull request's author count (the A38 guard's poster of every review), never the guard's own
    user, and only one created after the head's commit time: a comment written before the head existed cannot have
    seen it. Of the records that name exactly `head` and `base`, the newest decides, so a later rejection withdraws an
    earlier approval. It is `OK` only with `result` `approved`, `defects` 0 and exactly the changed baselines - every
    addition, modification, removal and rename with the blob SHA GitHub's compare names - each once. Whether its
    poster may approve is `cover`'s question (`poster_check`).
    """
    since = _stamp(committed_at)
    if since is None or author_id == guard_user_id:
        return MISSING, None
    newest: tuple[datetime, int, dict[str, Any], Mapping[str, Any]] | None = None
    for comment in comments:
        user = comment.get("user") if isinstance(comment, Mapping) else None
        if not isinstance(user, Mapping) or type(user.get("id")) is not int or user.get("id") != author_id:
            continue
        created = _stamp(comment.get("created_at"))
        record = parse_record(comment.get("body"))
        if created is None or created <= since or record is None:
            continue
        if record["head"] != head or record["base"] != base:
            continue
        ident = comment.get("id")
        key = (created, ident if type(ident) is int else 0, record, comment)
        if newest is None or key[:2] > newest[:2]:
            newest = key
    if newest is None:
        return MISSING, None
    record, chosen = newest[2], newest[3]
    if record["result"] != "approved" or record["defects"] != 0:
        return REJECTED, chosen
    named = [_file_of(entry) for entry in record["files"]]
    if len(set(named)) != len(named) or set(named) != set(changes):
        return MISMATCH, chosen
    return OK, chosen


def files_digest(changes: Sequence[Change]) -> str:
    """The SHA-256 (hex) of the changed baselines in their order: one line `<status> TAB <sha> TAB <path>` each, for a
    rename with `TAB <previous>`, joined by line breaks (a baseline path holds neither). A visual review record names
    it in clear beside the count, so the hub keeps the paths sealed and a reader still compares exactly the changed
    baselines (docs/platform/pull-request-records.md, the kind `visual_review`)."""
    lines = []
    for change in sorted(changes):
        line = f"{change.status}\t{change.sha}\t{change.path}"
        lines.append(line + (f"\t{change.previous}" if change.previous else ""))
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


@dataclass(frozen=True)
class Recorded:
    """The clear half of one visual review record of the hub (`hub.pull_record` of the kind `visual_review`): the head
    and the reviewed head it names, its result, its defects, the number and digest of its baselines (`files_digest`),
    when the hub stored it and its ID."""

    head: str
    base: str
    result: str
    defects: int
    files: int
    digest: str
    at: datetime
    ident: str


def recorded_verdict(
    records: Sequence[Recorded], *, head: str, base: str, committed_at: str, changes: Sequence[Change]
) -> str:
    """`verdict` on the hub's visual review records instead of the comments (switch `records_decide`): only a record
    stored after the head's commit time counts, and of those that name exactly `head` and `base` the newest decides,
    so a later rejection withdraws an earlier approval. It is `OK` only with `result` `approved`, `defects` 0 and
    exactly the changed baselines (their number and `files_digest`). The hub admitted its giver as a reviewing session
    of the pull request, so no poster is read."""
    since = _stamp(committed_at)
    if since is None:
        return MISSING
    newest: Recorded | None = None
    for record in records:
        if record.head != head or record.base != base or record.at.tzinfo is None or record.at <= since:
            continue
        if newest is None or (record.at, record.ident) > (newest.at, newest.ident):
            newest = record
    if newest is None:
        return MISSING
    if newest.result != "approved" or newest.defects != 0:
        return REJECTED
    if newest.files != len(changes) or newest.digest != files_digest(changes):
        return MISMATCH
    return OK


def record_body(head: str, base: str, changes: Sequence[Change], *, approved: bool, defects: int = 0) -> str:
    """The text of a visual review comment for `changes` (the form `parse_record` reads): one visible sentence, the
    record inside `<details>`."""
    files = []
    for change in sorted(changes):
        entry: dict[str, str] = {"status": change.status, "path": change.path, "sha": change.sha}
        if change.status == "renamed":
            entry["previous"] = change.previous
        files.append(entry)
    record = {
        "schema": SCHEMA,
        "head": head,
        "base": base,
        "result": "approved" if approved else "rejected",
        "defects": defects,
        "files": files,
    }
    word = "approved" if approved else "rejected"
    return (
        f"Visual review of {len(files)} changed screenshot baselines at {head[:12]}: {word}.\n\n"
        f"{VISUAL_BEGIN}\n<details>\n<summary>Visual review record</summary>\n\n"
        f"```json\n{json.dumps(record, separators=(',', ':'), sort_keys=True)}\n```\n\n</details>\n{VISUAL_END}\n"
    )


def _committed_at(data: object) -> str | None:
    commit = data.get("commit") if isinstance(data, Mapping) else None
    committer = commit.get("committer") if isinstance(commit, Mapping) else None
    date = committer.get("date") if isinstance(committer, Mapping) else None
    return date if isinstance(date, str) and _stamp(date) is not None else None


def _tree(
    repo: str, commit: str, directory: str
) -> Generator[str, tuple[int, Any], dict[str, tuple[str, str, str]] | None]:
    """The entries of `directory` at `commit`, walked from the commit's root tree one segment at a time."""
    status, data = yield f"/repos/{repo}/git/trees/{commit}"
    entries = tree_entries(data) if status == 200 else None
    for segment in directory.split("/"):
        if entries is None:
            return None
        found = entries.get(segment)
        if found is None or found[1] != "tree" or not _SHA.fullmatch(found[2]):
            return None
        status, data = yield f"/repos/{repo}/git/trees/{found[2]}"
        entries = tree_entries(data) if status == 200 else None
    return entries


def _poster(repo: str, comment: Mapping[str, Any]) -> Generator[str, tuple[int, Any], str]:
    """Whether the poster of the deciding visual review may approve: the platform's App, or a person with write
    access to the repository, read from GitHub (`may_write`); a pull request author without it never authorizes
    their own baselines."""
    login = poster_check(comment)
    if login is None:
        return STALE
    if login == "":
        return COVERED
    status, data = yield f"/repos/{repo}/collaborators/{login}/permission"
    if status == 404:
        return STALE  # no collaborator of the repository
    allowed = may_write(data, login, comment["user"].get("id")) if status == 200 else None  # a mapping: poster_check
    if allowed is None:
        return UNAVAILABLE
    return COVERED if allowed else STALE


def _begin(
    repo: str, reviewed: str, head: str, files: object
) -> Generator[str, tuple[int, Any], tuple[tuple[Change, ...], str] | str]:
    """The changed baselines and the head's commit time, or the answer of `cover` when there are none: a file list
    that is no baseline change costs no read, and the head's commit time is the only read before the reviews are
    judged."""
    changes = visual_changes(repo, files)
    if changes == MIXED:
        return STALE
    if not isinstance(changes, tuple):
        return UNAVAILABLE
    if not _SHA.fullmatch(reviewed) or not _SHA.fullmatch(head) or repo.count("/") != 1:
        return UNAVAILABLE
    status, data = yield f"/repos/{repo}/commits/{head}"
    committed_at = _committed_at(data) if status == 200 else None
    if committed_at is None:
        return UNAVAILABLE
    return changes, committed_at


def cover(
    repo: str,
    reviewed: str,
    head: str,
    files: object,
    comments: Sequence[Mapping[str, Any]],
    *,
    author_id: int,
    guard_user_id: int,
    verdicts: MutableMapping[str, bool] | None = None,
) -> Generator[str, tuple[int, Any], str]:
    """`verdicts`, when given, holds the PNG verdict of blobs read before (`<repo>@<blob sha>`, no content), so a
    caller that judges the same head again reads no blob twice; the caller bounds it.

    Whether the reviews of `reviewed` still cover `head`, whose compare `reviewed...head` listed `files` (complete,
    `head` a descendant of `reviewed`): `COVERED`, `STALE` or `UNAVAILABLE` (module docstring). A file list that is no
    baseline change costs no read, and the only read before the comments are judged is the head's commit time, so a
    pull request without a visual review costs one read. The poster of the deciding visual review must be trusted
    (`_poster`), every changed baseline a regular file at both ends (`modes_hold`) and every blob before and after a
    whole PNG (`blob_reads`, `is_png`)."""
    begun = yield from _begin(repo, reviewed, head, files)
    if isinstance(begun, str):
        return begun
    changes, committed_at = begun
    found, chosen = verdict(
        comments,
        author_id=author_id,
        guard_user_id=guard_user_id,
        head=head,
        base=reviewed,
        committed_at=committed_at,
        changes=changes,
    )
    if found != OK or chosen is None:
        return STALE
    trusted = yield from _poster(repo, chosen)
    if trusted != COVERED:
        return trusted
    return (yield from _evidence(repo, reviewed, head, changes, verdicts))


def cover_recorded(
    repo: str,
    reviewed: str,
    head: str,
    files: object,
    records: Sequence[Recorded],
    *,
    verdicts: MutableMapping[str, bool] | None = None,
) -> Generator[str, tuple[int, Any], str]:
    """`cover` with the hub's visual review records in place of the comments (switch `records_decide`,
    docs/platform/pull-request-records.md, the kind `visual_review`): the newest record of exactly `head` and
    `reviewed` decides (`recorded_verdict`), and the modes and blobs are judged as `cover` judges them."""
    begun = yield from _begin(repo, reviewed, head, files)
    if isinstance(begun, str):
        return begun
    changes, committed_at = begun
    if recorded_verdict(records, head=head, base=reviewed, committed_at=committed_at, changes=changes) != OK:
        return STALE
    return (yield from _evidence(repo, reviewed, head, changes, verdicts))


def _evidence(
    repo: str,
    reviewed: str,
    head: str,
    changes: Sequence[Change],
    verdicts: MutableMapping[str, bool] | None,
) -> Generator[str, tuple[int, Any], str]:
    """Every changed baseline a regular file at both ends (`modes_hold`) and every blob before and after a whole PNG
    (`blob_reads`, `is_png`): `COVERED`, `STALE` or `UNAVAILABLE`."""
    trees: dict[tuple[str, str], Mapping[str, tuple[str, str, str]]] = {}
    for side, directory in tree_reads(changes):
        entries = yield from _tree(repo, head if side == HEAD_SIDE else reviewed, directory)
        if entries is None:
            return UNAVAILABLE
        trees[(side, directory)] = entries
    if not modes_hold(changes, trees):
        return STALE
    for sha in blob_reads(changes, trees):
        key = f"{repo.lower()}@{sha}"
        png = verdicts.get(key) if verdicts is not None else None
        if png is None:
            status, data = yield f"/repos/{repo}/git/blobs/{sha}"
            png = is_png(data, sha) if status == 200 else None
            if png is not None and verdicts is not None:
                verdicts[key] = png  # a blob SHA names its content: its verdict never changes
        if png is None:
            return UNAVAILABLE
        if not png:
            return STALE
    return COVERED
