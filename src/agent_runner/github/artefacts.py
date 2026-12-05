"""Build and test artefacts in a workspace that a commit never adds (HOT-43).

A session runs tests and builds in its work VM and brings files back into the workspace (`workvm_sync from_vm`);
compiled Python files, tool caches and installed packages come along. `git` never adds such files, because every
repository ignores them; the runner exports the workspace without `git` and used to commit them as new files - the
merge commit of #320 on 2026-12-01 was refused with `size_exceeded` for that reason, and commit `985081a9` of the same
task carried 29 `__pycache__` files.

`artefact(path)`: a path with a segment in `DIRS` (a cache or package directory a tool builds again, the same names
as `contexts.gitpart` and the bundle of `vm.golden` leave out) or a file name in `NAMES` or with a suffix of
`SUFFIXES`. Only a **new** path is left out (`untracked`): an artefact the repository tracks stays a normal file, so a
repository that commits such a file on purpose keeps it, and its deletion in the workspace is still a deletion.
"""

from __future__ import annotations

from collections.abc import Container, Iterable

DIRS = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".venv", "node_modules"}
)
NAMES = frozenset({".DS_Store", ".coverage"})
SUFFIXES = (".pyc", ".pyo")
PREFIXES = (".coverage.",)


def artefact(path: str) -> bool:
    """Whether `path` (relative, `/`-separated) is a build or test artefact (module docstring)."""
    parts = path.split("/")
    name = parts[-1]
    if any(part in DIRS for part in parts[:-1]):
        return True
    return name in NAMES or name.endswith(SUFFIXES) or name.startswith(PREFIXES)


def untracked(paths: Iterable[str], tracked: Container[str]) -> set[str]:
    """The artefacts of `paths` that `tracked` (the paths of the commit's parent) does not hold."""
    return {path for path in paths if path not in tracked and artefact(path)}
