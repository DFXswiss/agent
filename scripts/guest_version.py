"""The guest's contract changes against the base of a pull request (HOT-23, ADR-491).

A guest validates the runner's answers and requests against the contracts bundled into its golden and refuses what
they do not allow (`tests/platform/guest/test_contract_version.py` explains why). So a change of those contracts gives
the guest a new version, and the runner gives the new fields only to guests that have the change
(`agent_runner.subagents.guest_features.Change`). Each such change is one file
`src/agent_guest/contract_changes/<NAME>.json`, `{"summary": "<one sentence>", "parts": [<changed parts>]}`, and the
guest version is derived from the number of these files (`agent_guest.contract_version`). Two pull requests that each
add one never write the same line, so they merge in either order without a conflict and without a step in between.

    python scripts/guest_version.py                                   # check this tree against its base
    python scripts/guest_version.py --record NAME --summary "<text>"  # write the change file of this pull request

The base is the merge base of `HEAD` with `origin/develop`; `--base REV` names another revision and checks only against
it. Without `--base` two more checks run:

- A branch that does not contain `origin/develop` and passes is also checked merged into it, against it (`git
  merge-tree`, git 2.38 or later): a part develop has made a guest contract since the branch began is none at the
  branch's merge base, and only the merge shows its change; a branch that conflicts with develop is a finding. The
  branch enters that merge as its working tree is: a commit of it built with an index of its own, which no ref names
  (`snapshot`).
- Develop's own history (`history`): the newest `HISTORY` first-parent commits of `origin/develop` since its change
  files began that touch the guest's contracts or the change files, each against its first parent - a squash merge as
  well as a merge commit. A change that reached develop without its change file (develop moved between a pull
  request's last check and its merge) then fails every check for as long as it is in that window, as the former stored
  digest failed every later tree, until a change file repairs it: `--record <NAME> --covers <commit>` names the commit
  (`covers`), and the new file moves the version.

The check (exit 1 with one line per finding) fails when

- the guest's contracts changed and no change file was added: the protection of HOT-23;
- the added change files do not list exactly the parts that changed (`--record` again);
- a file of `contract_changes/` that is on the base was changed or removed: a merged change is never rewritten;
- the guest version is not above the base's although something changed, or below it;
- the contracts or versions cannot be compared (a `$ref` to a part that does not exist, a version that is no
  `<major>.<minor>.<patch>`);
- the base's guest contracts cannot be read, the head's can, and no change file was added. Such a base is a develop
  two pull requests broke (one removed a definition the other began to use): the head repairs it, its parts cannot be
  compared with the base's, and its change file moves the version and names the commit that broke develop in
  `covers`, which develop's history reports until then.

`--record NAME` writes `NAME.json` with the changed parts that no other added change file lists (its summary stays
when `--summary` is left out of a later call, and `--covers` adds to its `covers`). Without git history to compare
with it exits 2 and says what is missing: there is no state in which the check passes without the base. A tree whose
guest contracts cannot be read exits 2 as well, with the reason.

The guest's contracts are every bundled file below `contracts/guest/` and `contracts/mcp/` and every part of another
bundled file they reference (`$ref`, followed transitively): a new definition in `common.json` that no guest contract
uses changes nothing.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from agent_guest import contract_version
from agent_runner.errors import RunnerError
from agent_runner.vm import golden

REPO_ROOT = Path(__file__).resolve().parents[1]
LEDGER = Path("src") / "agent_guest" / "contract_changes"
BASE_REF = "origin/develop"
TREE = ("images", "src/agent_guest", "contracts")
"""What `golden.load_guest_source` and `guest_contracts` read of a tree."""
ARCHIVE = (
    "images/golden.yaml",
    "images/versions.json",
    "images/provision/install.sh",
    "src/agent_guest",
    "contracts",
    *(f":(exclude,glob)contracts/**/{name}/**" for name in sorted(golden.CONTRACT_SKIP)),
    *(f":(exclude)contracts/{name}" for name in sorted(golden.CONTRACT_TOP_SKIP)),
)
"""The pathspecs of `TREE` that `base_tree` takes from git: what the golden bundles of `contracts/` and what
`golden.load_guest_source` needs of `images/`."""
WHOLE = ("guest", "mcp")
HISTORY = 30
"""How many of develop's newest commits that touch the guest's contracts `history` checks (about a week)."""
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


class Missing(Exception):
    """The base cannot be read (exit 2)."""


def refs(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "$ref" and isinstance(item, str):
                yield item
            else:
                yield from refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from refs(item)


def part(document: Any, pointer: str) -> Any:
    for raw in pointer.strip("/").split("/") if pointer.strip("/") else []:
        token = raw.replace("~1", "/").replace("~0", "~")
        document = document[int(token)] if isinstance(document, list) else document[token]
    return document


def guest_contracts(root: Path = REPO_ROOT) -> dict[str, bytes]:
    """`contracts/<file>` (a whole file below `WHOLE`) or `contracts/<file>#<pointer>` (a referenced part of another
    bundled file) -> its canonical JSON, for the tree `root`."""
    source = golden.load_guest_source(root=root)
    bundled = {path.resolve(): name for name, path in golden._bundle_members(source) if name.startswith("contracts/")}
    whole = {path for path, name in bundled.items() if name.split("/")[1] in WHOLE}
    documents: dict[Path, Any] = {}
    parts: dict[str, bytes] = {}
    todo: list[tuple[Path, str]] = [(path, "") for path in whole]
    while todo:
        path, pointer = todo.pop()
        key = bundled[path] + (f"#{pointer}" if pointer else "")
        if key in parts:
            continue
        if path not in documents:
            documents[path] = json.loads(path.read_text(encoding="utf-8"))
        value = part(documents[path], pointer)
        parts[key] = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        for ref in refs(value):
            file_part, _, target_pointer = ref.partition("#")
            target = (path.parent / file_part).resolve() if file_part else path
            if target in bundled:
                todo.append((target, "" if target in whole else target_pointer))
    return parts


# -- the base ------------------------------------------------------------------------------------------------------


FETCH = f"the check compares with the base: fetch {BASE_REF}"


def run_git(
    root: Path,
    args: Sequence[str],
    answers: Sequence[int] = (0,),
    hint: str = FETCH,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """`git -C root ARGS` (with `env` when given); `Missing` with git's message and `hint` when it cannot start or
    exits with none of `answers`."""
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False, env=env)
    except OSError as exc:
        raise Missing(f"git {args[0]}: {exc}") from None
    if done.returncode not in answers:
        detail = done.stderr.decode(errors="replace").strip()
        raise Missing(f"git {' '.join(args)} failed: {detail} ({hint})")
    return done


def git(root: Path, *args: str) -> bytes:
    """The output of `git -C root ARGS` (`run_git`)."""
    return run_git(root, args).stdout


def holds(root: Path, *args: str) -> bool:
    """Whether `git -C root ARGS` answers yes (exit 0) or no (exit 1); `Missing` for anything else."""
    return run_git(root, args, (0, 1)).returncode == 0


def merge_base(root: Path, ref: str = BASE_REF) -> str:
    return git(root, "merge-base", ref, "HEAD").decode().strip()


def history(root: Path, scratch: Path, covered: set[str]) -> list[str]:
    """The findings of develop's own newest `HISTORY` first-parent commits since its change files began that touch the
    guest's contracts or the change files, each against its first parent (module docstring); a commit `covered` names
    (the change files of the branch) or a change file of develop's tip names is repaired, so a branch that began
    before a repair passes without merging develop. The watched files are those the guest contracts of develop's tip
    reference (a commit that changed only a file older contracts referenced is not listed); each commit is compared
    with its own first parent, not with the commit listed before it, so such an unlisted commit never counts as part
    of the next one. When develop's tip cannot be read, the guest contracts of the tree `root` name the watched files:
    a branch that repairs develop; when neither can be read, that is the one finding."""
    tip = git(root, "rev-parse", "--verify", f"{BASE_REF}^{{commit}}").decode().strip()
    began = git(
        root, "log", "--first-parent", "--diff-filter=A", "--format=%H", tip, "--", f"{LEDGER.as_posix()}/base.json"
    )
    if not began.split():
        return []  # develop keeps the former rule: nothing of its history to check
    develop = base_tree(root, tip, scratch / "tip")
    covered = covered | covers(develop)  # a repair merged since this branch began counts without develop merged
    newest = read_contracts(develop)
    if isinstance(newest, str):
        own = read_contracts(root)
        if isinstance(own, str):
            return [
                f"develop {tip[:12]}: {newest} - this tree cannot be read either: if this tree inherited it from "
                "develop, repair develop first"
            ]
        newest = own
    watched = sorted({*(f"contracts/{name}" for name in WHOLE), *(key.split("#")[0] for key in newest)})
    span = f"{began.decode().split()[-1]}..{tip}"
    listed = git(root, "rev-list", "--first-parent", f"--max-count={HISTORY}", span, "--", *watched, LEDGER.as_posix())
    commits = listed.decode().split()[::-1]
    if not commits:
        return []
    parents = git(root, "rev-parse", *(f"{commit}^1" for commit in commits)).decode().split()
    trees: dict[str, Path] = {}  # a parent is mostly the commit listed before it: each tree is read once
    findings: list[str] = []
    for commit, parent in zip(commits, parents, strict=True):
        if commit in covered:
            continue
        for rev in (parent, commit):
            if rev not in trees:
                trees[rev] = base_tree(root, rev, scratch / "history" / rev)
        findings += [
            f"develop {commit[:12]}: {line} - a change that repairs it names the commit: "
            f'`python scripts/guest_version.py --record <NAME> --summary "<one sentence>" --covers {commit}`'
            for line in check(trees[parent], trees[commit])
        ]
    return findings


def covers(root: Path) -> set[str]:
    """The commits the change files of the tree `root` repair (their `covers`)."""
    found: set[str] = set()
    for data in ledger(root).values():
        found.update(read_change("", data)[1])
    return found


SNAPSHOT_ENV = {
    "GIT_AUTHOR_NAME": "guest_version",
    "GIT_AUTHOR_EMAIL": "guest_version@localhost",
    "GIT_COMMITTER_NAME": "guest_version",
    "GIT_COMMITTER_EMAIL": "guest_version@localhost",
}
"""The identity of a `snapshot` commit, which no ref names and nothing pushes."""


def snapshot(root: Path, index: Path) -> str:
    """A commit of `HEAD` with the working tree below `TREE` as it is (changed, new and removed files; `.gitignore`
    holds), built in the index file `index`: the repository's index, `HEAD` and refs stay as they are."""
    env = {**os.environ, **SNAPSHOT_ENV, "GIT_INDEX_FILE": str(index)}
    run_git(root, ("read-tree", "HEAD"), env=env)
    run_git(root, ("add", "--all", "--", *TREE), env=env)
    tree = run_git(root, ("write-tree",), env=env).stdout.decode().strip()
    message = "guest_version: the working tree"
    return run_git(root, ("commit-tree", tree, "-p", "HEAD", "-m", message), env=env).stdout.decode().strip()


def merged(root: Path, scratch: Path) -> list[str]:
    """The findings of `HEAD` merged into `BASE_REF` now, against `BASE_REF`: what develop gets from the merge. A branch
    behind develop is checked against its merge base only, where a part develop has made a guest contract since is
    none yet; the merge shows it. A branch that conflicts with develop is a finding of its own. The branch is taken as
    the working tree is (`snapshot`), like the check against the merge base."""
    # merge-tree also exits 1 for a revision it cannot read: both sides are resolved first, so 1 means a conflict
    tip = git(root, "rev-parse", "--verify", f"{BASE_REF}^{{commit}}").decode().strip()
    head = snapshot(root, scratch / "index")
    done = run_git(
        root, ("merge-tree", "--write-tree", tip, head), (0, 1), "git merge-tree --write-tree needs git 2.38"
    )
    if done.returncode == 1:
        return [f"HEAD conflicts with {BASE_REF}: merge {BASE_REF} into the branch, then check again"]
    tree = done.stdout.decode().split()[0]
    develop = base_tree(root, tip, scratch / "develop")
    result = base_tree(root, tree, scratch / "merged")
    return [f"merged into {BASE_REF}: {line}" for line in check(develop, result)]


def base_tree(root: Path, rev: str, target: Path) -> Path:
    """The files of `ARCHIVE` at `rev` below `target` (regular files only, as `golden._bundle_members` takes them)."""
    data = git(root, "archive", "--format=tar", rev, "--", *ARCHIVE)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive.getmembers():
            name = PurePosixPath(member.name)
            if not member.isfile() or name.is_absolute() or ".." in name.parts:
                continue
            path = target.joinpath(*name.parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            extracted = archive.extractfile(member)
            assert extracted is not None  # a regular member always has content
            path.write_bytes(extracted.read())
    return target


# -- the check -----------------------------------------------------------------------------------------------------


def ledger(root: Path) -> dict[str, bytes]:
    """The files of `contract_changes/` of the tree `root` by name (none for a tree of the former rule)."""
    directory = root / LEDGER
    if not directory.is_dir():
        return {}
    return {path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()}


def changed_parts(old: Mapping[str, bytes], new: Mapping[str, bytes]) -> list[str]:
    """The guest contract parts whose canonical JSON differs between two `guest_contracts` (added and removed ones
    too)."""
    return sorted(key for key in old.keys() | new.keys() if old.get(key) != new.get(key))


def unreadable(exc: Exception) -> str:
    """The finding of a tree whose guest version or contracts cannot be read: a `RunnerError` of
    `golden.load_guest_source`, or a contract that is no JSON, a `$ref` to a part that does not exist, a version that
    is no `<n>.<n>.<n>`."""
    if isinstance(exc, RunnerError):
        return f"the guest version cannot be read ({exc.code}) from {LEDGER.as_posix()} or __init__.py"
    return f"the guest contracts or versions cannot be compared: {type(exc).__name__}: {exc}"


def read_contracts(root: Path) -> dict[str, bytes] | str:
    """`guest_contracts(root)`, or the finding why they cannot be read (`unreadable`)."""
    try:
        return guest_contracts(root)
    except (LookupError, TypeError, ValueError, RunnerError) as exc:
        return unreadable(exc)


def read_change(name: str, data: bytes) -> tuple[list[str], list[str], list[str]]:
    """The parts a change file lists, the commits it repairs (`covers`, optional) and the findings of its form."""
    try:
        document = json.loads(data)
    except ValueError:
        return [], [], [f"{name}.json: no JSON"]
    if not isinstance(document, dict) or not {"summary", "parts"} <= set(document) <= {"summary", "parts", "covers"}:
        return [], [], [f'{name}.json: not {{"summary": "<one sentence>", "parts": [...], "covers": [...]?}}']
    summary, parts, repaired = document["summary"], document["parts"], document.get("covers", [])
    problems = []
    if not isinstance(summary, str) or not summary.strip():
        problems.append(f"{name}.json: the summary is no sentence")
    if not isinstance(repaired, list) or not all(
        isinstance(item, str) and COMMIT_RE.fullmatch(item) for item in repaired
    ):
        problems.append(f"{name}.json: covers is no list of commits (40 hex digits)")
        repaired = []
    elif repaired != sorted(set(repaired)):
        problems.append(f"{name}.json: covers are not sorted and unique")
    if not isinstance(parts, list) or not all(isinstance(item, str) for item in parts):
        return [], repaired, [*problems, f"{name}.json: parts is no list of contract parts"]
    if parts != sorted(set(parts)):
        problems.append(f"{name}.json: parts are not sorted and unique")
    return parts, repaired, problems


def added_changes(base_root: Path, head_root: Path) -> dict[str, bytes]:
    """The change files of the head that the base does not have, by change name."""
    old = ledger(base_root)
    names = contract_version.changes(head_root / LEDGER)
    return {name: (head_root / LEDGER / f"{name}.json").read_bytes() for name in names if f"{name}.json" not in old}


def check(base_root: Path, head_root: Path) -> list[str]:
    """The findings of the head against the base (module docstring); empty when it passes."""
    old_files, new_files = ledger(base_root), ledger(head_root)
    touched = sorted(name for name, data in old_files.items() if new_files.get(name) != data)
    if touched:
        return [
            f"{', '.join(touched)}: a file of {LEDGER.as_posix()} that is on the base is never changed or removed; "
            "add a new change instead"
        ]
    try:
        added = added_changes(base_root, head_root)
        base_version = golden.load_guest_source(root=base_root).guest_version
        head_version = golden.load_guest_source(root=head_root).guest_version
    except (OSError, ValueError) as exc:
        return [f"{LEDGER.as_posix()}: {exc}"]
    except RunnerError as exc:
        return [unreadable(exc)]
    findings: list[str] = []
    listed: set[str] = set()
    for name, data in sorted(added.items()):
        parts, _, problems = read_change(name, data)
        findings.extend(problems)
        listed.update(parts)
    try:
        old_number, new_number = numbers(base_version), numbers(head_version)
    except ValueError as exc:  # a version that is no `<n>.<n>.<n>`
        return [*findings, unreadable(exc)]
    new = read_contracts(head_root)
    if isinstance(new, str):
        return [*findings, new]
    old = read_contracts(base_root)
    # a base that cannot be read and a head that can: the head repairs it; its parts cannot be compared, so only its
    # change file is asked for (develop's history asks it to name the commit that broke develop)
    changed = [f"the base cannot be read: {old}"] if isinstance(old, str) else changed_parts(old, new)
    if changed and not added:
        findings.append(
            f"The contracts the guest validates against changed ({', '.join(changed)}) but no change file was added, "
            "so the guest version stays and a guest of an older golden refuses what its contracts do not allow "
            "(HOT-23): "
            'run `python scripts/guest_version.py --record <NAME> --summary "<one sentence>"` (NAME: the ticket of '
            "the change) and give the new fields only to guests with it (agent_runner.subagents.guest_features."
            'Change("<NAME>")).'
        )
    elif added and not isinstance(old, str) and set(changed) != listed:
        findings.append(
            f"The added change files ({', '.join(sorted(added))}) list {sorted(listed)} but the changed parts are "
            f"{changed}: run `python scripts/guest_version.py --record <NAME>` again."
        )
    if new_number < old_number or (added and new_number == old_number):
        findings.append(f"the guest version {head_version} is not above the base's {base_version}")
    return findings


def numbers(version: str) -> tuple[int, ...]:
    return tuple(int(item) for item in version.split("."))


def record(base_root: Path, head_root: Path, name: str, summary: str | None, repaired: Sequence[str] = ()) -> Path:
    """Write the change file `name` of the head (module docstring), with the commits `repaired` added to its `covers`;
    `ValueError` for a name the head cannot take or a commit that is no 40-hex name."""
    wrong = [commit for commit in repaired if not COMMIT_RE.fullmatch(commit)]
    if wrong:
        raise ValueError(f"--covers {wrong[0]}: a commit is named by its 40 hex digits")
    if not contract_version.NAME_RE.fullmatch(name):
        raise ValueError(f"{name}: a change name matches {contract_version.NAME_RE.pattern}")
    if f"{name}.json" in ledger(base_root):
        raise ValueError(f"{name} is on the base already: a merged change is never rewritten, choose a new name")
    path = head_root / LEDGER / f"{name}.json"
    others = {key: data for key, data in added_changes(base_root, head_root).items() if key != name}
    earlier = path.read_bytes() if path.is_file() else None
    if summary is None:
        if earlier is None:
            raise ValueError(f"{name}.json is new: --summary is required")
        try:
            document = json.loads(earlier)
        except ValueError:
            document = None
        summary = document.get("summary") if isinstance(document, dict) else None
        if not isinstance(summary, str):
            raise ValueError(f"{name}.json has no summary: give --summary")
    kept = [] if earlier is None else read_change(name, earlier)[1]
    covered = {item for data in others.values() for item in read_change("", data)[0]}
    new = read_contracts(head_root)
    if isinstance(new, str):
        raise ValueError(f"this tree: {new}")
    old = read_contracts(base_root)  # a base that cannot be read: this tree repairs it, no parts to compare (`check`)
    parts = [] if isinstance(old, str) else [key for key in changed_parts(old, new) if key not in covered]
    document = {"summary": summary, "parts": parts}
    if kept or repaired:
        document["covers"] = sorted({*kept, *repaired})
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: Sequence[str] | None = None, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", help=f"the base revision (default: the merge base of HEAD with {BASE_REF})")
    parser.add_argument("--record", metavar="NAME", help="write the change file NAME.json of this pull request")
    parser.add_argument("--summary", help="one sentence: what the change gives the guest (with --record)")
    parser.add_argument(
        "--covers", action="append", default=[], metavar="COMMIT", help="a commit of develop this change repairs"
    )
    args = parser.parse_args(argv)
    if (args.summary is not None or args.covers) and args.record is None:
        parser.error("--summary and --covers need --record")
    try:
        with tempfile.TemporaryDirectory() as scratch:
            base_root = base_tree(root, args.base or merge_base(root), Path(scratch) / "base")
            if args.record is not None:
                written = record(base_root, root, args.record, args.summary, args.covers)
                print(f"wrote {written.relative_to(root).as_posix()}")
            findings = check(base_root, root)
            if args.base is None:
                if not findings and not holds(root, "merge-base", "--is-ancestor", BASE_REF, "HEAD"):
                    findings = merged(root, Path(scratch))
                findings += history(root, Path(scratch), covers(root))
    except (Missing, OSError, ValueError) as exc:
        print(f"guest_version: {exc}")
        return 2
    for line in findings:
        print(line)
    if findings:
        return 1
    print(f"agent_guest {golden.load_guest_source(root=root).guest_version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
