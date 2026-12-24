"""`agent a38 visual-record`: the visual review evidence of a head that only changed screenshot baselines (ADR-1525).

The visual reviewer runs it in a clone that holds the reviewed head and the head. It reads the changed files from git
alone (no build, no test, no network), refuses a range the gates would not carry (`a38_visual.visual_changes`, the
modes of `a38_visual.modes_hold` and the PNG check of `a38_visual.png_valid`), writes the images of both heads into a
directory for the reviewer to look at, and writes the comment text with `a38_visual.record_body` once the reviewer
gives the result. The gates read every fact again from GitHub; this command decides nothing.

With the result it also prints `visual` (`verdict_visual`): the `outcome` and the parameter `visual` of the
`review.verdict` that records the visual review (docs/platform/pull-request-records.md, "The visual review as a
record"). The reviewing session gives that verdict; while the hub's answer names `decides` (switches `records_decide`
and `pull_records_visual_review`) the record alone counts and the comment text is not posted.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import a38_visual

STATUS = {"A": "added", "M": "modified", "D": "removed", "R": "renamed"}
ZERO = "0" * 40


class RangeRefused(Exception):
    """The range holds something the gates do not carry; the message names it."""


def _git(repo: Path, *args: str) -> bytes:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    if done.returncode != 0:
        raise RangeRefused(f"git {' '.join(args[:2])} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def entries_of(raw: bytes) -> list[dict[str, Any]]:
    """The entries of `git diff-tree -r -M --raw -z` in the form of GitHub's compare (`status`, `filename`, `sha`,
    `previous_filename`), with the git modes of both ends (`modes`). A status the gates never carry is kept as the
    status GitHub names for it (`changed` for a type change, `copied`), so `visual_changes` refuses it."""
    parts = raw.split(b"\0")
    found: list[dict[str, Any]] = []
    at = 0
    while at < len(parts) and parts[at]:
        meta = parts[at].decode().lstrip(":").split(" ")
        old_mode, new_mode, old_sha, new_sha, letter = meta[0], meta[1], meta[2], meta[3], meta[4]
        kind = letter[0]
        if kind in {"R", "C"}:
            before, after = parts[at + 1].decode(), parts[at + 2].decode()
            at += 3
        else:
            before = after = parts[at + 1].decode()
            at += 2
        status = STATUS.get(kind, "copied" if kind == "C" else "changed")
        entry: dict[str, Any] = {
            "status": status,
            "filename": after,
            "sha": old_sha if status == "removed" else new_sha,
            "modes": (old_mode, new_mode),
            "before_sha": old_sha,
        }
        if kind in {"R", "C"}:
            entry["previous_filename"] = before
        found.append(entry)
    return found


def commit_of(repo: Path, name: str) -> str:
    """The full commit SHA `name` (a SHA, short or long, a branch or `HEAD`) resolves to in `repo`: the record names
    only full lower-case SHAs, the only form the gates read; `RangeRefused` for a name that is no commit."""
    return _git(repo, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}").decode().strip()


def changes_of(
    repo: Path, repository: str, reviewed: str, head: str
) -> tuple[list[a38_visual.Change], list[dict[str, Any]]]:
    """The changed baselines of `reviewed..head`, checked as the gates check them; `RangeRefused` otherwise."""
    _git(repo, "merge-base", "--is-ancestor", reviewed, head)  # fails (refused) unless the head contains it
    entries = entries_of(_git(repo, "diff-tree", "-r", "-M", "--raw", "-z", reviewed, head))
    changes = a38_visual.visual_changes(
        repository, [{k: v for k, v in e.items() if k not in {"modes", "before_sha"}} for e in entries]
    )
    if changes == a38_visual.MIXED:
        raise RangeRefused(
            "the range changes more than approved screenshot baselines (or the repository is no adopter): both code"
            " reviews are needed again"
        )
    if not isinstance(changes, tuple):
        raise RangeRefused("the range is too large or out of form for a visual review")
    for entry in entries:
        old_mode, new_mode = entry["modes"]
        if entry["status"] != "removed" and new_mode != a38_visual.REGULAR:
            raise RangeRefused(f"{entry['filename']} is no regular file at the head (mode {new_mode})")
        if entry["status"] != "added" and old_mode != a38_visual.REGULAR:
            raise RangeRefused(
                f"{entry.get('previous_filename', entry['filename'])} was no regular file (mode {old_mode})"
            )
        for sha in {entry["sha"], entry["before_sha"]} - {ZERO}:
            raw = _git(repo, "cat-file", "blob", sha)
            if len(raw) > a38_visual.MAX_BLOB_BYTES:
                raise RangeRefused(f"{entry['filename']}: blob {sha} is larger than {a38_visual.MAX_BLOB_BYTES} bytes")
            if not a38_visual.png_valid(raw):
                raise RangeRefused(f"{entry['filename']}: blob {sha} is no whole PNG file")
    return list(changes), entries


def _refuse_collisions(names: list[str]) -> None:
    """`RangeRefused` when two image names would be one file on a file system that ignores case (macOS), or one
    image would have to be a directory of another (`x.png` beside `x.head.png/y.png`)."""
    folded: dict[str, str] = {}
    for name in names:
        other = folded.setdefault(name.casefold(), name)
        if other != name:
            raise RangeRefused(f"the images {other} and {name} would be one file where case does not count")
    for name in names:
        parts = name.casefold().split("/")
        for depth in range(1, len(parts)):
            if (above := folded.get("/".join(parts[:depth]))) is not None:
                raise RangeRefused(f"the image {name} would lie below the image {above}")


def export_images(repo: Path, entries: list[dict[str, Any]], directory: Path) -> list[str]:
    """Write the image of each changed baseline at both heads under its own path in `directory`
    (`<path without .png>.reviewed.png`, `<path without .png>.head.png`): the paths are unique and checked by
    `changes_of` (no `..`, no hidden or empty segment), and the two endings never meet.
    Before it writes anything it refuses (`RangeRefused`) names that would still meet where case does not count or
    where one image would be a directory of another, so no image replaces another."""
    planned: list[tuple[str, str]] = []
    for entry in entries:
        stem = entry["filename"].removesuffix(".png")
        for side, sha in (
            ("reviewed", entry["before_sha"]),
            ("head", ZERO if entry["status"] == "removed" else entry["sha"]),
        ):
            if sha != ZERO:
                planned.append((f"{stem}.{side}.png", sha))
    _refuse_collisions([name for name, _sha in planned])
    written: list[str] = []
    for name, sha in planned:
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_git(repo, "cat-file", "blob", sha))
        written.append(str(target))
    return written


def verdict_visual(reviewed: str, changes: list[a38_visual.Change], *, approved: bool, defects: int) -> dict[str, Any]:
    """The parameters `outcome` and `visual` of the `review.verdict` that records this visual review
    (`contracts/ops/objects.json#/$defs/visual_review`, docs/platform/pull-request-records.md, "The visual review as a
    record"): `passed` for an approval without a defect, `rejected` with at least one, and the changed baselines as the
    comment lists them."""
    files = []
    for change in sorted(changes):
        entry: dict[str, str] = {"status": change.status, "path": change.path, "sha": change.sha}
        if change.status == "renamed":
            entry["previous"] = change.previous
        files.append(entry)
    return {
        "outcome": "passed" if approved else "rejected",
        "visual": {"base_sha": reviewed, "defects": 0 if approved else max(defects, 1), "files": files},
    }


def _cmd(args: argparse.Namespace) -> int:
    repo = Path(args.repo)
    try:
        reviewed, head = commit_of(repo, args.reviewed), commit_of(repo, args.head)
        changes, entries = changes_of(repo, args.repository, reviewed, head)
        images = export_images(repo, entries, Path(args.images)) if args.images else []
    except RangeRefused as refused:
        sys.stderr.write(f"visual-record: {refused}\n")
        return 2
    visual = None
    if args.result is not None:
        approved = args.result == "approved"
        defects = 0 if approved else max(args.defects, 1)
        body = a38_visual.record_body(head, reviewed, changes, approved=approved, defects=defects)
        Path(args.output).write_text(body, encoding="utf-8")
        visual = verdict_visual(reviewed, changes, approved=approved, defects=defects)
    json.dump(
        {
            "reviewed": reviewed,
            "head": head,
            "changes": [change.__dict__ for change in changes],
            "images": images,
            "record": args.output if args.result is not None else None,
            "visual": visual,
        },
        sys.stdout,
        indent=2,
        sort_keys=True,
    )
    sys.stdout.write("\n")
    return 0


def add_visual_parser(sub: Any) -> None:
    parser = sub.add_parser(
        "visual-record",
        help="Check a baseline-only range, export its images and write the visual review comment (ADR-1525)",
    )
    parser.add_argument("--repo", required=True, help="Path to a clone that holds both heads")
    parser.add_argument("--repository", required=True, help="owner/name of the pull request's repository")
    parser.add_argument("--reviewed", required=True, help="The head the clean Review 1 and Review 2 name")
    parser.add_argument("--head", required=True, help="The current head of the pull request")
    parser.add_argument("--images", help="Write the images of both heads into this directory")
    parser.add_argument("--result", choices=("approved", "rejected"), help="The reviewer's result, after looking")
    parser.add_argument("--defects", type=int, default=0, help="The number of defects of a rejected review")
    parser.add_argument("--output", default="visual-review.md", help="Where to write the comment text")
    parser.set_defaults(func=_cmd)
