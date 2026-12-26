"""Walks over a tree listing (`{"path", "mode", "sha"}` per file)."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence

MODES = ("100644", "100755", "120000")


def flatten(entries: Sequence[Mapping[str, str]]) -> dict[str, str]:
    """Path -> blob ID of every file; `ValueError` for an entry that is no file of git."""
    files = {}
    for entry in entries:
        if entry["mode"] not in MODES:
            raise ValueError(f"mode {entry['mode']}")
        files[entry["path"]] = entry["sha"]
    return files


def listing_root(entries: Sequence[Mapping[str, str]]) -> str:
    """The ID of the tree the entries make."""
    lines = sorted(f"{entry['mode']} {entry['path']} {entry['sha']}" for entry in entries)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def same_paths(ours: Sequence[Mapping[str, str]], theirs: Sequence[Mapping[str, str]]) -> list[str]:
    left, right = flatten(ours), flatten(theirs)
    return sorted(path for path, sha in left.items() if right.get(path) == sha)
