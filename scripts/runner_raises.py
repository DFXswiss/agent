"""The runner raises of a tree against develop's history (KONZEPT E-89, ADR-1299 amendment of 2026-12-22), the way
`scripts/guest_version.py` checks the guest's contract changes against their base (ADR-491).

Version N of the runner is the first N raises in merge order: the frozen raises 2 to 11 in
`agent_hub.device.runner_version.RAISES`, then one raise per file of `src/agent_hub/runner_raises/` (and its byte copy
in `agent_runner`), in the order develop added the files. A released number must never change its meaning, so the
check compares the state of the tree with that order, not commit by commit:

- the merge order is every raise file develop's first-parent history added up to the merge base of the tree with
  `origin/develop` (`git log --first-parent --diff-filter=A`; a name added again counts at its last addition), then the
  raise files of the tree that the base lacks, by name;
- the tree must hold the oldest k raises of that order frozen in `RAISES` as 12, 13, ... with their kind and reason, and
  every later one as a raise file with the bytes it was added with (a raise file is never rewritten, removed or
  renamed);
- a raise file of the tree that the base lacks must not reuse a name: neither one develop ever added (also after the
  base) nor a decision record or name of `RAISES` - a name is never used twice; the one exception is a restore, the
  bytes develop last added under a name no frozen raise holds, which repairs a slip;
- the runner version must not fall below the base's.

A slip that reached develop (a removed raise file, a freeze out of order) therefore fails every check until a change
repairs the state, and the repair clears it. The check reads only what it needs: the base's `runner_version.py` and the
added bytes of each raise file the tree freezes, fetched in one batch; the order and every other raise file compare by
their blob ids. `scripts/light_consistency.py platform` runs it in the light check of every pull request and release
head, before the tests: there the checkout is shallow, so it fetches develop's history without file contents first
(`--fetch`). Without git history to compare with it exits 2 and says what is missing; a finding, and raises it cannot
read (a malformed `RAISES`, a raise file that is no JSON), exit 1.

    python scripts/runner_raises.py            # check this tree
    python scripts/runner_raises.py --fetch    # fetch origin/develop's history first (the light check)
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_hub.device import runner_version

REPO_ROOT = Path(__file__).resolve().parents[1]
BASE_REF = "origin/develop"
HUB_DIR = f"src/agent_hub/{runner_version.RAISES_DIR}"
HUB_FILE = "src/agent_hub/device/runner_version.py"
FROZEN_BASE = 11
"""The last raise frozen before the rule: raises after it are files first, frozen as 12, 13, ... in merge order."""
FETCH = (
    "git",
    "fetch",
    "--quiet",
    "--no-tags",
    "--filter=blob:none",
    "origin",
    f"+refs/heads/develop:refs/remotes/{BASE_REF}",
)
"""Develop's whole history without file contents."""

Entry = tuple[str, str, str]
"""A raise: its name (decision record or pull request), kind and reason."""


class Missing(Exception):
    """No git history to compare with."""


@dataclass(frozen=True)
class Raises:
    """The raises of one tree: its raise files by name (`ADR-1965.json`) and its frozen raises by number."""

    files: Mapping[str, Entry]
    frozen: Mapping[int, Entry]

    @property
    def version(self) -> int:
        return max(self.frozen) + len(self.files)


@dataclass(frozen=True)
class Added:
    """A raise file as develop added it: its name and the blob id of its bytes."""

    name: str
    blob: str


@dataclass(frozen=True)
class Base:
    """What the check needs of the merge base: its raise files, its version and the merge order up to it."""

    files: set[str]
    version: int
    order: list[Added]


def git(root: Path, *args: str, stdin: bytes | None = None) -> bytes:
    done = subprocess.run(["git", "-C", str(root), *args], input=stdin, capture_output=True, check=False)
    if done.returncode != 0:
        raise Missing(f"git {' '.join(args[:3])} failed: {done.stderr.decode().strip()} (fetch {BASE_REF} first)")
    return done.stdout


KINDS = {"VM": runner_version.VM, "RULE": runner_version.RULE}
"""The names `runner_version.py` writes the kinds with."""


def _entry(value: ast.expr) -> Entry:
    if not isinstance(value, ast.Call) or len(value.args) != 3 or value.keywords:
        raise ValueError("RAISES holds Raise(<adr>, <kind>, <reason>) only")
    adr, kind, reason = value.args
    kind_text = KINDS[kind.id] if isinstance(kind, ast.Name) and kind.id in KINDS else ast.literal_eval(kind)
    return (str(ast.literal_eval(adr)), str(kind_text), str(ast.literal_eval(reason)))


def frozen_of(source: str) -> dict[int, Entry]:
    """The frozen raises of the source of `runner_version.py`: every `<number>: Raise(<adr>, <kind>, <reason>)` of
    `RAISES`, the kind written as `VM`, `RULE` or its string."""
    for node in ast.parse(source).body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "RAISES":
            if not isinstance(node.value, ast.Dict):
                break
            found: dict[int, Entry] = {}
            for key, item in zip(node.value.keys, node.value.values, strict=True):
                if not isinstance(key, ast.Constant) or not isinstance(key.value, int):
                    raise ValueError("RAISES is keyed by whole numbers only")
                found[key.value] = _entry(item)
            return found
    raise ValueError("runner_version.py holds no RAISES of numbered Raise(...) entries")


def entry_of(name: str, data: str) -> Entry:
    found = json.loads(data)
    return (name.removesuffix(".json"), str(found.get("kind")), str(found.get("reason")))


def raises_here(root: Path) -> Raises:
    """The raises of the working tree `root`."""
    directory = root / HUB_DIR
    names = [name for name in runner_version.raise_files(directory) if runner_version.RAISE_NAME.fullmatch(name)]
    files = {name: entry_of(name, (directory / name).read_text(encoding="utf-8")) for name in names}
    return Raises(files, frozen_of((root / HUB_FILE).read_text(encoding="utf-8")))


def blobs_here(root: Path, names: Sequence[str]) -> dict[str, str]:
    """The blob ids of the raise files `names` of the working tree, in one local `git hash-object`."""
    if not names:
        return {}
    found = git(root, "hash-object", *(f"{HUB_DIR}/{name}" for name in names)).decode().split()
    return dict(zip(names, found, strict=True))


def merge_order(root: Path, ref: str) -> list[Added]:
    """The raise files develop's first-parent history added up to `ref`, oldest first, each at its last addition.
    Trees only: `--raw` names the blob ids, and `--no-renames` keeps git from reading blobs to detect a rename."""
    listed = git(
        root,
        "log",
        "--first-parent",
        "--diff-merges=first-parent",
        "--diff-filter=A",
        "--no-renames",
        "--reverse",
        "--raw",
        "--no-abbrev",
        "--format=",
        ref,
        "--",
        HUB_DIR,
    ).decode()
    order: dict[str, Added] = {}
    for meta, path in (line.split("\t", 1) for line in listed.splitlines() if line):
        name = path.rsplit("/", 1)[-1]
        if runner_version.RAISE_NAME.fullmatch(name):
            order.pop(name, None)  # a name added again counts at its last addition
            order[name] = Added(name, meta.split()[3])
    return list(order.values())


def base_files(root: Path, base: str) -> set[str]:
    """The raise file names of the commit `base`, from its tree alone (no blob, no message on stderr)."""
    names = {
        path.rsplit("/", 1)[-1] for path in git(root, "ls-tree", "--name-only", base, f"{HUB_DIR}/").decode().split()
    }
    return {name for name in names if runner_version.RAISE_NAME.fullmatch(name)}


def read_blobs(root: Path, blobs: Sequence[str]) -> dict[str, str]:
    """The contents of `blobs`: in a partial clone fetched in one batch first, then read in one `cat-file --batch`, so
    no blob is fetched on its own."""
    wanted = list(dict.fromkeys(blobs))
    promisor = subprocess.run(
        ["git", "-C", str(root), "config", "--get", "remote.origin.promisor"], capture_output=True, check=False
    )
    if promisor.stdout.strip() == b"true":
        # name no commit this clone has, as git's own fetch of a missing blob does: the server takes the files of such
        # a commit for present and leaves out the blob asked for
        negotiation = ("-c", "fetch.negotiationAlgorithm=noop")
        git(root, *negotiation, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "origin", *wanted)
    data = git(root, "cat-file", "--batch", stdin=("\n".join(wanted) + "\n").encode())
    found: dict[str, str] = {}
    while data:
        header, data = data.split(b"\n", 1)
        oid, _kind, size = header.decode().split()
        found[oid] = data[: int(size)].decode("utf-8")
        data = data[int(size) + 1 :]
    return found


def new_files(head: Raises, base_names: set[str], order: Sequence[Added], here: Mapping[str, str]) -> list[Added]:
    """The raise files of the tree that the base lacks and the merge order does not know, by name: they come last."""
    known = {added.name for added in order}
    return [Added(name, here[name]) for name in sorted(head.files) if name not in base_names and name not in known]


def frozen_numbers(head: Raises) -> list[int]:
    return sorted(number for number in head.frozen if number > FROZEN_BASE)


def check(
    base: Base, head: Raises, here: Mapping[str, str], develop: Mapping[str, str], read: Mapping[str, str]
) -> list[str]:
    """The findings of the tree `head` (module docstring). `here` holds the blob ids of its raise files, `develop` the
    names develop ever added with the blob of their last addition, `read` the contents of the blobs of the raises the
    tree freezes."""
    findings: list[str] = []
    names = {entry[0] for entry in head.frozen.values()}
    for name in sorted(name for name in head.files if name not in base.files):
        frozen = name.removesuffix(".json") in names
        # a restore: the bytes develop last added under the name, which no frozen raise holds, repair a slip
        if frozen or develop.get(name, here[name]) != here[name]:
            findings.append(f"{name} reuses a raise name: a name is never used twice, take PR-<n>.json")
    order = [*base.order, *new_files(head, base.files, base.order, here)]
    numbers = frozen_numbers(head)
    if numbers != list(range(FROZEN_BASE + 1, FROZEN_BASE + 1 + len(numbers))):
        findings.append(f"the frozen raises {numbers} do not continue {FROZEN_BASE} without a gap")
    for added, number in zip(order, numbers, strict=False):
        if head.frozen[number] != entry_of(added.name, read[added.blob]):
            findings.append(f"the frozen raise {number} must be {added.name} with its kind and reason (merge order)")
        elif added.name in head.files:
            findings.append(f"{added.name} is frozen as {number} and still a raise file")
    if len(numbers) > len(order):
        findings.append(f"the frozen raises {numbers[len(order) :]} have no raise file in merge order")
    for added in order[len(numbers) :]:
        if added.name not in head.files:
            findings.append(f"{added.name} was removed or renamed without being frozen in merge order")
        elif here[added.name] != added.blob:
            findings.append(f"{added.name} was rewritten: a merged raise file is never changed")
    if head.version < base.version:
        findings.append(f"the runner version fell from {base.version} to {head.version}")
    return findings


def run_check(root: Path) -> list[str]:
    """`check` of the working tree `root` against its merge base with `origin/develop`."""
    base = git(root, "merge-base", BASE_REF, "HEAD").decode().strip()
    head = raises_here(root)
    order = merge_order(root, base)
    files = base_files(root, base)
    here = blobs_here(root, sorted(head.files))
    new = new_files(head, files, order, here)
    frozen = [added.blob for added in order[: len(frozen_numbers(head))]]
    source = git(root, "rev-parse", f"{base}:{HUB_FILE}").decode().strip()
    read = read_blobs(root, [source, *frozen])
    # a raise file new in this tree is in no commit yet: its bytes are the working tree's
    read.update({added.blob: (root / HUB_DIR / added.name).read_text(encoding="utf-8") for added in new})
    version = max(frozen_of(read[source])) + len(files)
    develop = {added.name: added.blob for added in merge_order(root, BASE_REF)}
    return check(Base(files, version, order), head, here, develop, read)


def main(argv: Sequence[str] | None = None, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fetch", action="store_true", help=f"fetch the history of {BASE_REF} first")
    args = parser.parse_args(argv)
    try:
        if args.fetch:
            fetch = list(FETCH)
            if git(root, "rev-parse", "--is-shallow-repository").decode().strip() == "true":
                fetch.insert(2, "--unshallow")
            git(root, *fetch[1:])
        findings = run_check(root)
    except Missing as exc:
        print(f"runner_raises: {exc}")
        return 2
    except (OSError, ValueError) as exc:  # a malformed RAISES, a raise file that is no JSON, an unreadable blob
        print(f"runner_raises: the raises cannot be read: {type(exc).__name__}: {exc}")
        return 1
    for line in findings:
        print(line)
    if findings:
        return 1
    print(f"runner version {raises_here(root).version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
