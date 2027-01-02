"""Run ESLint or Prettier on the files of the web client that the branch changed (ADR-2546).

    python3 scripts/web_lint.py eslint|prettier

`WEB_BASE` in the environment names the commit to compare with: the merge base with develop, which the part `web` of
`platform-pr-check.yml` has asked for. Both programs judge each file by its own text, the configuration and their own
version: no rule of `web/eslint.config.js` reads types or another file (`tests/platform/test_light_consistency.py`). So
a file the branch did not change gives the result it gave at the base, and only the changed ones are read.

Everything is read, as `npm run lint` does, when

- `WEB_BASE` is empty: a run of the merge queue, a dispatch on develop, staging or main, a merge base that could not be
  read, or a call by hand;
- the comparison fails;
- the branch changed what decides for every file (`SETTINGS`, `FOLDERS`): a configuration, the versions of the
  programs, or what starts them.

The heavy run `web/build lint and types` reads every file of develop before a release into main (ADR-2559). The exit
code is the one of the program, 0 when the branch changed no file it reads, 2 for a wrong argument.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
WEB = "web/"
COMMANDS = {
    "eslint": ("./node_modules/.bin/eslint", "--max-warnings", "0"),
    "prettier": ("./node_modules/.bin/prettier", "--check"),
}
NAMED = {"eslint": ("--no-warn-ignored",), "prettier": ("--ignore-unknown",)}
"""What a call with single files adds: a file the configuration leaves out is passed over there as in a whole folder."""
CODE = frozenset({".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx"})
"""The files ESLint reads in a folder with the configuration of the web client; Prettier knows its own."""
SETTINGS = frozenset(
    {
        *("package.json", "package.yaml", "package-lock.json", ".npmrc", ".nvmrc"),
        *(".prettierrc", ".prettierignore", ".editorconfig", ".gitignore", "eslint.config.js"),
    }
)
"""The names of files that decide for others, in any folder: Prettier looks for its own in every folder above a file."""
OTHER_SETTINGS = (".prettierrc.", "prettier.config.", "eslint.config.")
"""How the other names start under which the two programs find a configuration."""
FOLDERS = ("web/eslint/", "Makefile", "scripts/web_lint.py", ".github/workflows/platform-pr-check.yml")
"""The own rules of ESLint, and what starts the two programs."""


def changed(root: Path, base: str) -> list[str] | None:
    """The files the branch changed since `base`, also deleted ones; None when they cannot be told."""
    if not base:
        return None
    command = ["git", "-C", str(root), "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--"]
    done = subprocess.run(command, capture_output=True, check=False)
    return [name for name in os.fsdecode(done.stdout).split("\0") if name] if done.returncode == 0 else None


def decides(file: str) -> bool:
    """Whether a change of `file` can change what the programs say of other files."""
    name = PurePosixPath(file).name
    return name in SETTINGS or name.startswith(OTHER_SETTINGS) or file.startswith(FOLDERS)


def chosen(program: str, root: Path, files: Sequence[str] | None) -> list[str] | None:
    """The changed files `program` reads, by their path from `web/`; None for every file."""
    if files is None or any(map(decides, files)):
        return None
    # Prettier refuses a link that is named, and passes over one it finds in a folder; ESLint reads the file behind it
    return [
        file.removeprefix(WEB)
        for file in files
        if file.startswith(WEB)
        and (root / file).is_file()
        and (PurePosixPath(file).suffix in CODE if program == "eslint" else not (root / file).is_symlink())
    ]


def main(argv: Sequence[str], root: Path = ROOT) -> int:
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(f"usage: web_lint.py {'|'.join(COMMANDS)}", file=sys.stderr)
        return 2
    program = argv[0]
    files = chosen(program, root, changed(root, os.environ.get("WEB_BASE", "")))
    if files == []:
        print(f"{program}: the branch changes no file it reads")
        return 0
    what = ["."] if files is None else [*NAMED[program], "--", *files]
    print(f"{program}: {'every file' if files is None else f'{len(files)} changed files'}", flush=True)
    return subprocess.run([*COMMANDS[program], *what], cwd=root / WEB, check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
