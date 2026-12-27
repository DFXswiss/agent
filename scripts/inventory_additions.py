"""No pull request makes an existing entry of the hub call inventory longer (ADR-3427).

    python scripts/inventory_additions.py

Two pull requests that each add lines at the end of the same entry conflict on GitHub, although neither changes a line
of the other. So what a pull request adds to an entry that exists on `develop` is a file of its own beside it
(`V7.PR3427.md`), which `tests/platform/hub_call_inventory.py` reads as part of the entry.

The check compares the checkout with its merge base with `origin/develop`. Per entry it adds up the lines added to and
removed from the files that exist there: the entry and its additions. More added than removed lines is a finding.
Replacing or removing lines is none, and neither is folding additions into their entry while removing their files.

A branch that began before this script existed is exempt, also after it took `develop` in: it began when the entries
still grew, and nobody has to touch it again for this rule.

It runs in the light check of every pull request (`scripts/light_consistency.py platform`), on the head of the pull
request only. Exit code: 0 no finding, 1 an entry grew, 2 not judged (no git history of the base).
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE_REF = "origin/develop"
DIRECTORY = "docs/platform/hub-call-inventory"
SCRIPT = "scripts/inventory_additions.py"
ENTRY = re.compile(rf"^{DIRECTORY}/([VMPFAC][A-Za-z0-9-]*)(?:\.PR\d+)?\.md$")
"""An entry or an addition to it, by the ID of the entry; no other file of the directory matches."""


class Missing(Exception):
    """No git history to compare with."""


def ask(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise Missing(f"git {' '.join(args[:3])} failed: {done.stderr.strip()} (fetch {BASE_REF} first)")
    return done.stdout


def exempt(root: Path) -> bool:
    """Whether the branch began at a commit without this script. The oldest commit of its own line that `develop` does
    not have names that commit as its parent, whatever the branch took in later."""
    own = ask(root, "rev-list", "--first-parent", "--parents", "HEAD", f"^{BASE_REF}").splitlines()
    began = own[-1].split()[1:2] if own else ["HEAD"]
    return not began or not ask(root, "ls-tree", "--name-only", began[0], "--", SCRIPT)


def grown(root: Path) -> dict[str, int]:
    """The entries that became longer since the merge base, with the number of lines."""
    start = ask(root, "merge-base", BASE_REF, "HEAD").strip()
    changed = ask(root, "diff", "--numstat", "--no-renames", "--diff-filter=MD", "-z", start, "--", f"{DIRECTORY}/")
    lines: Counter[str] = Counter()
    for item in filter(None, changed.split("\0")):
        added, removed, path = item.split("\t")
        found = ENTRY.match(path)
        if found is not None:
            lines[found[1]] += int(added) - int(removed)
    return {ident: count for ident, count in sorted(lines.items()) if count > 0}


def main(root: Path = ROOT) -> int:
    try:
        found = {} if exempt(root) else grown(root)
    except Missing as error:
        print(f"Inventory entries: not judged: {error}", file=sys.stderr)
        return 2
    print(f"Inventory entries: {len(found)} made longer")
    for ident, count in found.items():
        print(
            f"- {DIRECTORY}/{ident}.md: {count} more lines than on develop; put what you add into"
            f" {ident}.PR<your pull request>.md beside it, with the first line '# {ident}.PR<your pull request>'"
        )
    return int(bool(found))


if __name__ == "__main__":
    sys.exit(main())
