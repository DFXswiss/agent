"""The runner raises against the base of a change and against develop's own history (KONZEPT E-89, ADR-1299 amendment
of 2026-12-22), the way `scripts/guest_version.py` checks the guest's contract changes (ADR-491).

Version N of the runner is the first N raises in merge order: the frozen raises 2 to `FROZEN_VERSION` in
`agent_hub.device.runner_version.RAISES`, then one file per raise in `src/agent_hub/runner_raises/` (and its byte copy
in `agent_runner`). A released number must never change its meaning, so the check (exit 1 with one line per finding)
fails when, from a base to a head,

- a raise file of the base disappears without being frozen under its name with the same kind and reason, or a raise file
  of the base is rewritten;
- the runner version falls;
- a frozen raise of the base changes, or the raises a change freezes do not take the numbers `FROZEN_VERSION + 1`, ...
  in the order their files were added to develop (`git log --first-parent --diff-filter=A`): they must be exactly the
  oldest raise files of the base, so every raise file merged before the last newly frozen one is frozen too.

It compares the working tree with its merge base with `origin/develop`, and every first-parent commit of develop since
the raise files began with its first parent, so what slipped into develop fails every later check until it is repaired.
`scripts/light_consistency.py platform` runs it in the light check of every pull request head, the release heads
included, before the tests: there the checkout is shallow, so it fetches develop's history without file contents
first (`fetch`). Without git history to compare with it exits 2 and says what is missing.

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
README = f"{HUB_DIR}/README.md"
"""The file whose addition began the rule on develop: its history is checked from there."""
FETCH = (
    "git",
    "fetch",
    "--quiet",
    "--no-tags",
    "--filter=blob:none",
    "origin",
    f"+refs/heads/develop:refs/remotes/{BASE_REF}",
)
"""Develop's whole history without file contents (a blob is read when it is needed)."""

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


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise Missing(f"git {' '.join(args)} failed: {done.stderr.strip()} (fetch {BASE_REF} first)")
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


def raises_at(root: Path, commit: str) -> Raises:
    """The raises of `commit`."""
    files: dict[str, Entry] = {}
    if subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{commit}:{HUB_DIR}"], check=False).returncode == 0:
        for name in git(root, "ls-tree", "--name-only", f"{commit}:{HUB_DIR}").split():
            if runner_version.RAISE_NAME.fullmatch(name):
                files[name] = entry_of(name, git(root, "show", f"{commit}:{HUB_DIR}/{name}"))
    return Raises(files, frozen_of(git(root, "show", f"{commit}:{HUB_FILE}")))


def raises_here(root: Path) -> Raises:
    """The raises of the working tree `root`."""
    directory = root / HUB_DIR
    names = runner_version.raise_files(directory) if directory.is_dir() else []
    files = {
        name: entry_of(name, (directory / name).read_text(encoding="utf-8"))
        for name in names
        if runner_version.RAISE_NAME.fullmatch(name)
    }
    return Raises(files, frozen_of((root / HUB_FILE).read_text(encoding="utf-8")))


def merge_order(root: Path, ref: str = BASE_REF) -> list[str]:
    """The raise files in the order develop's first-parent history added them, oldest first."""
    listed = git(
        root,
        "log",
        "--first-parent",
        "--diff-merges=first-parent",
        "--diff-filter=A",
        "--reverse",
        "--format=",
        "--name-only",
        ref,
        "--",
        HUB_DIR,
    )
    names = [line.rsplit("/", 1)[-1] for line in listed.splitlines() if line.strip()]
    return list(dict.fromkeys(name for name in names if runner_version.RAISE_NAME.fullmatch(name)))


def check(base: Raises, head: Raises, order: Sequence[str]) -> list[str]:
    """The findings of `head` against `base` (module docstring); `order` is the merge order of the raise files."""
    findings: list[str] = []
    top = max(base.frozen)
    for number, entry in sorted(base.frozen.items()):
        if head.frozen.get(number) != entry:
            findings.append(f"the frozen raise {number} ({entry[0]}) changed or was removed")
    added = sorted(number for number in head.frozen if number > top)
    if added != list(range(top + 1, top + 1 + len(added))):
        findings.append(f"the newly frozen raises {added} do not continue {top} without a gap")
    rank = {name: index for index, name in enumerate(order)}
    oldest = sorted(base.files, key=lambda name: (rank.get(name, len(rank)), name))
    expected = [base.files[name] for name in oldest[: len(added)]]
    frozen_now = [head.frozen[number] for number in added]
    if frozen_now != expected:
        findings.append(
            f"the raises frozen as {added} must be the oldest raise files of the base in merge order with their kind"
            f" and reason: {[entry[0] for entry in expected]}"
        )
    frozen_names = {entry[0]: entry for entry in frozen_now}
    for name, entry in sorted(base.files.items()):
        if name not in head.files:
            if frozen_names.get(entry[0]) != entry:
                findings.append(f"{name} was removed or renamed without being frozen under its name, kind and reason")
        elif head.files[name] != entry:
            findings.append(f"{name} was rewritten: a merged raise file is never changed")
    if head.version < base.version:
        findings.append(f"the runner version fell from {base.version} to {head.version}")
    return findings


def history(root: Path, ref: str = BASE_REF) -> list[str]:
    """The findings of develop's first-parent commits since the rule began (the commit that added `README` of the raise
    directory) that touched the raises, each against its first parent; none while develop keeps the former rule."""
    began = git(root, "log", "--first-parent", "--diff-filter=A", "--format=%H", ref, "--", README).split()
    if not began:
        return []
    commits = git(root, "rev-list", "--first-parent", "--reverse", f"{began[-1]}..{ref}", "--", HUB_DIR, HUB_FILE)
    order = merge_order(root, ref)
    findings: list[str] = []
    for commit in commits.split():
        before = raises_at(root, f"{commit}^1")
        findings += [f"develop {commit[:12]}: {line}" for line in check(before, raises_at(root, commit), order)]
    return findings


def main(argv: Sequence[str] | None = None, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fetch", action="store_true", help=f"fetch the history of {BASE_REF} first")
    args = parser.parse_args(argv)
    try:
        if args.fetch:
            fetch = list(FETCH)
            if git(root, "rev-parse", "--is-shallow-repository").strip() == "true":
                fetch.insert(2, "--unshallow")
            git(root, *fetch[1:])
        base = git(root, "merge-base", BASE_REF, "HEAD").strip()
        order = merge_order(root)
        findings = check(raises_at(root, base), raises_here(root), order) + history(root)
    except (Missing, OSError, ValueError) as exc:
        print(f"runner_raises: {exc}")
        return 2
    for line in findings:
        print(line)
    if findings:
        return 1
    print(f"runner version {raises_here(root).version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
