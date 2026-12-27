"""Git object IDs without the `git` binary (03-api.md section 9 `github.commit`, 05-runner.md section 12.1, ADR-015).

`github.commit` computes the blob and tree SHAs of the snapshot locally and compares GitHub's tree SHA with them
(`tree_mismatch`). The formats are git's:

- object ID = the repository's hash of `<type> <size>\\0<content>`: SHA-1 (40 hex digits) in a SHA-1 repository,
  SHA-256 (64 hex digits) in a SHA-256 repository (`git init --object-format=sha256`);
- blob content = the file's bytes;
- tree content = the entries sorted by name, where a subtree sorts as `<name>/` (so `a-b` comes before the tree `a`),
  each `<mode> <name>\\0<binary object ID>` (20 bytes for SHA-1, 32 for SHA-256); modes `100644` (file), `100755`
  (executable), `120000` (symbolic link), `160000` (submodule commit), `40000` (tree, without a leading zero). `git`
  itself writes no entry for an empty directory, but a tree made otherwise may hold one, and it is part of the tree's
  ID: `bare` names such directories, and every tree built from a listing keeps them.

Object format: GitHub's REST API names no object format of a repository, but every full object ID it answers has the
length of its format, and one repository holds one format. `object_format(oid)` is that format (`SHA1` for 40 lower-case
hex digits, `SHA256` for 64, `ValueError` otherwise); `OID_RE` accepts exactly those two forms. Every function that
computes an object ID takes the format (`fmt`, default `SHA1`); a caller takes it from an object ID of the same
repository (the parent, the commit of a checkout). The empty tree differs per format (`EMPTY_TREES`).

`build_tree(files)` builds the root tree SHA of a flat mapping `path -> (mode, sha)` of leaf entries (the form of a
recursive tree listing of the Git Data API, `flatten(listing)`), `trees(files)` every tree SHA by directory path.
`tree_objects(files)` also gives their contents, which a push sends (`gitsend`), and `tree_entries(content)` reads one.
`listing_root(listing, fmt)` is the root tree SHA such a listing describes with its subtrees as listed.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Iterable, Mapping
from typing import Any, BinaryIO

FILE_MODE = "100644"
EXEC_MODE = "100755"
LINK_MODE = "120000"
SUBMODULE_MODE = "160000"
TREE_MODE = "40000"
REGULAR_MODES = frozenset({FILE_MODE, EXEC_MODE})
LEAF_MODES = frozenset({FILE_MODE, EXEC_MODE, LINK_MODE, SUBMODULE_MODE})
SHA1 = "sha1"
SHA256 = "sha256"
OID_LENGTHS = {SHA1: 40, SHA256: 64}
OID = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"
"""The pattern of a full object ID of either format, without anchors (to build routes and searches from)."""
OID_RE = re.compile(rf"^{OID}$")
"""A full object ID of either format: exactly 40 or exactly 64 lower-case hex digits."""
EMPTY_TREES = {
    SHA1: "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
    SHA256: "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321",
}
EMPTY_TREE = EMPTY_TREES[SHA1]
CHUNK = 1024 * 1024
LISTED_TREE_MODE = "040000"
"""The mode of a subtree as GitHub's trees API lists it (git writes `TREE_MODE`; `flatten` takes both)."""
_LISTING_TYPES = {
    FILE_MODE: "blob",
    EXEC_MODE: "blob",
    LINK_MODE: "blob",
    SUBMODULE_MODE: "commit",
    TREE_MODE: "tree",
    LISTED_TREE_MODE: "tree",
}
"""The type a listed entry must name for its mode; a mode outside this table is no git mode."""

Files = Mapping[str, tuple[str, str]]
"""Leaf entries by repository path: `(mode, sha)`."""


class Leaves(dict[str, tuple[str, str]]):
    """The leaf entries of a listing (`flatten`), and in `bare` the paths of its empty directories: entries of the tree
    that no leaf implies."""

    bare: frozenset[str] = frozenset()


def bare(files: Files) -> frozenset[str]:
    """The empty directories of `files` when a listing gave them (`Leaves`)."""
    return files.bare if isinstance(files, Leaves) else frozenset()


def _above(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:depth]) for depth in range(1, len(parts))]


def standing(files: Files, empty: Collection[str]) -> frozenset[str]:
    """Those of the directories `empty` that are empty beside `files`: no file is there, above it or below it."""
    if not empty:
        return frozenset()
    filled = {above for path in files for above in _above(path)}
    return frozenset(
        path for path in empty if path not in filled and not any(item in files for item in [path, *_above(path)])
    )


def merged_bare(origin: Files, ours: Files, theirs: Files) -> frozenset[str]:
    """The empty directories of a three-way merge: those both sides have, and those one side added."""
    one, other = bare(ours), bare(theirs)
    return (one & other) | ((one ^ other) - bare(origin))


def bare_entries(old: Files, new: Files, empty: Collection[str], fmt: str = SHA1) -> list[dict[str, Any]]:
    """The entries of `POST /git/trees` that make the empty directories of `old` those of `empty` beside the files
    `new`; none for one that files fill or replace now, whose own entries say so."""
    before = bare(old)
    if not before and not empty:
        return []
    after = standing(new, empty)
    gone = sorted(standing(new, before - after))
    made = [{"path": path, "mode": LISTED_TREE_MODE, "type": "tree", "sha": None} for path in gone]
    return made + [
        {"path": path, "mode": LISTED_TREE_MODE, "type": "tree", "sha": EMPTY_TREES[fmt]}
        for path in sorted(after - before)
    ]


def object_format(oid: object) -> str:
    """The object format of a full object ID (module docstring); `ValueError` for anything else."""
    if not isinstance(oid, str) or OID_RE.fullmatch(oid) is None:
        raise ValueError("object id")
    return SHA1 if len(oid) == OID_LENGTHS[SHA1] else SHA256


def hasher(fmt: str = SHA1) -> Any:
    """A fresh hash object of the object format `fmt` (`ValueError` for an unknown format)."""
    if fmt == SHA1:
        return hashlib.sha1(usedforsecurity=False)
    if fmt == SHA256:
        return hashlib.sha256()
    raise ValueError(f"object format {fmt!r}")


def object_sha(kind: str, content: bytes, fmt: str = SHA1) -> str:
    digest = hasher(fmt)
    digest.update(f"{kind} {len(content)}\0".encode("ascii") + content)
    return str(digest.hexdigest())


def blob_sha(data: bytes, fmt: str = SHA1) -> str:
    return object_sha("blob", data, fmt)


def blob_sha_stream(stream: BinaryIO, size: int, *, chunk: int = CHUNK, fmt: str = SHA1) -> str:
    """The blob SHA of exactly `size` bytes read from `stream` (a shorter stream is a `ValueError`)."""
    digest = hasher(fmt)
    digest.update(f"blob {size}\0".encode("ascii"))
    left = size
    while left:
        data = stream.read(min(chunk, left))
        if not data:
            raise ValueError("stream shorter than its size")
        digest.update(data)
        left -= len(data)
    return str(digest.hexdigest())


def _sort_key(entry: tuple[str, str, str]) -> bytes:
    mode, name, _sha = entry
    return name.encode("utf-8") + (b"/" if mode == TREE_MODE else b"")


def _entry_id(sha: str, fmt: str) -> bytes:
    """The binary object ID of a tree entry; an ID of another format than the tree's is a `ValueError`."""
    if object_format(sha) != fmt:
        raise ValueError("object id of another format")
    return bytes.fromhex(sha)


def tree_content(entries: Iterable[tuple[str, str, str]], fmt: str = SHA1) -> bytes:
    """The content of one tree from its direct entries `(mode, name, sha)` (module docstring)."""
    return b"".join(
        f"{mode} {name}\0".encode() + _entry_id(sha, fmt) for mode, name, sha in sorted(entries, key=_sort_key)
    )


def tree_sha(entries: Iterable[tuple[str, str, str]], fmt: str = SHA1) -> str:
    """The SHA of one tree from its direct entries `(mode, name, sha)`."""
    return object_sha("tree", tree_content(entries, fmt), fmt)


def tree_entries(content: bytes, fmt: str = SHA1) -> list[tuple[str, str, str]]:
    """The direct entries `(mode, name, sha)` of a tree's content, in its order; `ValueError` for anything that is no
    tree of the object format `fmt`: an entry without its end, a mode outside git's, a name that is empty, no UTF-8,
    `.`, `..` or holds a slash."""
    found: list[tuple[str, str, str]] = []
    at, length = 0, OID_LENGTHS[fmt] // 2
    while at < len(content):
        end = content.find(b"\0", at)
        if end < 0 or end + 1 + length > len(content):
            raise ValueError("tree entry")
        mode, _, name = content[at:end].decode("utf-8").partition(" ")
        if mode not in LEAF_MODES | {TREE_MODE} or "/" in name:
            raise ValueError("tree entry")
        found.append((mode, _listing_path(name), content[end + 1 : end + 1 + length].hex()))
        at = end + 1 + length
    return found


def trees(files: Files, fmt: str = SHA1, empty: Collection[str] = ()) -> dict[str, str]:
    """The SHA of every tree of `files` by directory path (`""` is the root), with the directories `empty`."""
    return {path: sha for path, (sha, _content) in tree_objects(files, fmt, empty).items()}


def tree_objects(files: Files, fmt: str = SHA1, empty: Collection[str] = ()) -> dict[str, tuple[str, bytes]]:
    """The SHA and the content of every tree of `files` by directory path (`""` is the root), every tree after the trees
    it names; with those of the directories `empty` that `files` leave empty (`standing`)."""
    children: dict[str, dict[str, tuple[str, str]]] = {"": {}}
    for path in standing(files, empty):
        for item in [*_above(path), path]:
            directory, _, name = item.rpartition("/")
            children.setdefault(directory, {})[name] = (TREE_MODE, "")
            children.setdefault(item, {})
    for path, (mode, sha) in files.items():
        if mode not in LEAF_MODES:
            raise ValueError(f"mode {mode!r} of {path!r}")
        parts = path.split("/")
        for depth in range(len(parts)):
            directory = "/".join(parts[:depth])
            entries = children.setdefault(directory, {})
            name = parts[depth]
            leaf = depth == len(parts) - 1
            found = entries.get(name)
            if found is not None and (leaf or found[0] != TREE_MODE):
                raise ValueError(f"path conflict at {path!r}")
            entries[name] = (mode, sha) if leaf else (TREE_MODE, "")
    done: dict[str, tuple[str, bytes]] = {}
    for directory in sorted(children, key=lambda d: d.count("/") + (1 if d else 0), reverse=True):
        entries = children[directory]
        prefix = f"{directory}/" if directory else ""
        named = [
            (mode, name, done[prefix + name][0] if mode == TREE_MODE else sha) for name, (mode, sha) in entries.items()
        ]
        content = tree_content(named, fmt)
        done[directory] = object_sha("tree", content, fmt), content
    return done


def build_tree(files: Files, fmt: str = SHA1, empty: Collection[str] = ()) -> str:
    """The root tree SHA of `files` and the empty directories `empty` (the format's empty tree, `EMPTY_TREES`, without
    either)."""
    return trees(files, fmt, empty)[""]


def listed_type(mode: str) -> str:
    """The type GitHub's trees API names for an entry of the git mode `mode`."""
    return _LISTING_TYPES[mode]


def _listing_path(value: object) -> str:
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError("tree path")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("tree path")
    return value


def flatten(listing: Iterable[object], fmt: str | None = None) -> Leaves:
    """The leaf entries of a recursive tree listing (`GET /repos/{r}/git/trees/{sha}?recursive=1`, member `tree`);
    subtrees are implied by the paths, but for the empty ones (`Leaves.bare`). Anything outside the git format is a
    `ValueError`, and so is an entry whose ID is not of the repository's object format `fmt` (when given): every entry
    names a git mode as a string and the type that mode demands (`_LISTING_TYPES`), so a missing mode or type never
    passes as a match of two absent values."""
    found, empty = Leaves(), set[str]()
    for item in listing:
        if not isinstance(item, dict):
            raise ValueError("tree entry")
        mode, kind, sha = item.get("mode"), item.get("type"), item.get("sha")
        if not isinstance(sha, str) or not OID_RE.fullmatch(sha):
            raise ValueError("tree sha")
        if fmt is not None and object_format(sha) != fmt:
            raise ValueError("tree sha of another object format")
        if not isinstance(mode, str) or mode not in _LISTING_TYPES:
            raise ValueError("tree mode")
        if not isinstance(kind, str) or kind != _LISTING_TYPES[mode]:
            raise ValueError("tree entry type")
        path = _listing_path(item.get("path"))
        if kind == "tree":
            if sha in EMPTY_TREES.values():
                empty.add(path)
            continue
        if path in found:
            raise ValueError("duplicate tree path")
        found[path] = (mode, sha)
    found.bare = frozenset(empty)
    return found


def listing_root(listing: Iterable[object], fmt: str) -> str:
    """The root tree ID a complete recursive tree listing (member `tree`, not truncated) describes, from its entries as
    listed: every subtree with its listed ID, also one without entries.
    The ID of each listed subtree must be the ID of its listed entries. What `flatten` refuses, a path listed twice, an
    entry whose directory is not listed and a subtree of another ID are a `ValueError`."""
    items = list(listing)
    leaves = flatten(items, fmt)
    subtrees: dict[str, str] = {}
    for item in items:
        if isinstance(item, dict) and item.get("type") == "tree":
            path = _listing_path(item.get("path"))
            if path in subtrees or path in leaves:
                raise ValueError("duplicate tree path")
            subtrees[path] = str(item.get("sha"))
    children: dict[str, list[tuple[str, str, str]]] = {"": []}
    children.update({path: [] for path in subtrees})
    entries = [(path, mode, sha) for path, (mode, sha) in leaves.items()]
    entries += [(path, TREE_MODE, sha) for path, sha in subtrees.items()]
    for path, mode, sha in entries:
        directory, _, name = path.rpartition("/")
        if directory not in children:
            raise ValueError("tree entry outside a listed tree")
        children[directory].append((mode, name, sha))
    for directory, found in children.items():
        if directory and tree_sha(found, fmt) != subtrees[directory]:
            raise ValueError("tree sha of a subtree")
    return tree_sha(children[""], fmt)
