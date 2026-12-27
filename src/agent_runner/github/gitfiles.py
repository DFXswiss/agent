"""Single files and directories of a repository, and the paths two commits differ in, over Git's smart HTTP protocol
(ADR-370 addendum of 2026-12-26, "Git data travels over the Git protocol").

`contents` answers what `GET /repos/{r}/contents/{path}` answers, in GitHub's form, and costs no request GitHub counts:
the ref names the commit (`gitdata.resolve`), the commit its tree, and each tree on the way to the path is one object
fetched by its SHA. A tree or a file that did not change keeps its SHA, so it is not fetched again (`GitHubClient.keep`,
by identity); a new commit costs the trees that lead to what changed. `changed` compares two trees the same way and
reads only the directories that differ.

A question the objects do not answer as GitHub would - a symbolic link or a submodule on the path, a file GitHub sends
without its content (`CONTENTS_MAX`), a short SHA, a name of a branch and of a tag, no answer over the Git protocol - is
asked over REST (`absent.contents`), whose answer or refusal is the one the caller sees.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from agent_runner import bulkio
from agent_runner.github import gitdata, gitobj, gitwire, objects

if TYPE_CHECKING:
    from agent_runner.github.client import GitHubClient

Entries = dict[str, tuple[str, str]]
"""The direct entries of a tree: mode and SHA by name."""

TREE_QUERY = {"recursive": "one"}
"""What the content of a single tree is kept under; it is never sent."""
CONTENTS_MAX = 1024 * 1024
"""GitHub's contents API sends no content of a larger file."""
TREES_MAX = 16 * 1024 * 1024
"""The most bytes the trees of one fetch unpack to; a directory has some 40 bytes an entry."""
ENTRIES_MAX = 50_000
"""The most entries `changed` compares. One tree can be in many places, so a few small ones make up any number."""
PATH_MAX = 1024
"""The longest path `changed` follows."""
_ELSEWHERE = gitobj.LEAF_MODES - gitobj.REGULAR_MODES
"""A symbolic link and a submodule: what is there is not in the tree."""
_TYPES = {gitobj.TREE_MODE: "dir", gitobj.LINK_MODE: "symlink"}
"""The type of an entry in GitHub's listing of a directory by its mode; any other is a `file`, a submodule as well."""


class Missing(Exception):
    """The commit has nothing at that path."""


def _trees(pack: bytes, fmt: str) -> dict[str, bytes]:
    found = gitwire.entries(memoryview(pack), fmt, limit=TREES_MAX)
    return {sha: content for sha, kind, content in found if kind == "tree"}


def _entries(raw: Mapping[str, bytes]) -> dict[str, Entries]:
    return {
        sha: {name: (mode, entry) for mode, name, entry in gitobj.tree_entries(content, gitobj.object_format(sha))}
        for sha, content in raw.items()
    }


async def _read(github: GitHubClient, repo: str, shas: Iterable[str], source: str | None = None) -> dict[str, Entries]:
    """The direct entries of the trees `shas`, those not kept with one Git fetch (`source` as `objects.received`);
    `gitdata.Unavailable` without one of them, or with more than one fetch asks for."""
    wanted = sorted(set(shas))
    held = {sha: await github.kept(gitdata.listing_path(repo, sha), TREE_QUERY) for sha in wanted}
    raw = {sha: content for sha, content in held.items() if content is not None}
    raw.update({sha: b"" for sha in wanted if sha in gitobj.EMPTY_TREES.values()})
    missing = [sha for sha in wanted if sha not in raw]
    if len(missing) > objects.WANTS_MAX:
        raise gitdata.Unavailable
    try:
        if missing:
            pack = await objects.received(
                github, repo, missing, filtered=gitwire.COMMITS_ONLY, source=source, quick=True
            )
            if pack is None:
                raise gitdata.Unavailable
            found = await bulkio.run(_trees, pack, gitobj.object_format(missing[0]))
            for sha in missing:
                raw[sha] = found[sha]
                await github.keep(gitdata.listing_path(repo, sha), TREE_QUERY, found[sha])
        return await bulkio.run(_entries, raw)
    except (KeyError, ValueError, gitwire.WireInvalid):
        raise gitdata.Unavailable from None


async def _found(github: GitHubClient, repo: str, path: str, ref: str) -> tuple[str, str]:
    """Mode and SHA of what is at `path` at `ref`; `Missing` for nothing, `gitdata.Unavailable` when only GitHub can
    say."""
    mode, sha = gitobj.TREE_MODE, await gitdata.root(github, repo, ref)
    for name in path.split("/") if path else []:
        if mode in _ELSEWHERE:
            raise gitdata.Unavailable  # GitHub follows a link and names the repository of a submodule
        entries = (await _read(github, repo, [sha]))[sha] if mode == gitobj.TREE_MODE else {}
        if name not in entries:
            raise Missing
        mode, sha = entries[name]
    if mode in _ELSEWHERE:
        raise gitdata.Unavailable
    return mode, sha


async def contents(github: GitHubClient, repo: str, path: str, ref: str | None = None) -> Any:
    """What GitHub answers to `GET /repos/{repo}/contents/{path}?ref={ref}` (None: the default branch): the file with
    its base64 `content`, or the list of a directory's entries; `Missing` when there is nothing and
    `gitdata.Unavailable` when only GitHub can say (module docstring)."""
    mode, sha = await _found(github, repo, path, "HEAD" if ref is None else ref)
    if mode == gitobj.TREE_MODE:
        entries = (await _read(github, repo, [sha]))[sha]
        prefix = f"{path}/" if path else ""
        return [
            {"name": name, "path": prefix + name, "type": _TYPES.get(kind, "file"), "sha": entry}
            for name, (kind, entry) in entries.items()
        ]
    await objects.fetch(github, repo, [sha], limit=CONTENTS_MAX)
    raw = await github.kept(objects.blob_path(repo, sha), {})
    blob = {} if raw is None or len(raw) > 2 * CONTENTS_MAX else json.loads(raw)  # base64 is a third longer
    if blob.get("encoding") != "base64" or blob["size"] > CONTENTS_MAX:
        raise gitdata.Unavailable
    return {**blob, "type": "file", "name": path.rsplit("/", 1)[-1], "path": path}


Sides = tuple[str, str | None, str | None]
"""A directory to compare: its path with a slash at the end, and its tree on each side, None where there is none."""


def _differing(level: Sequence[Sides], trees: Mapping[str, Entries], room: int) -> tuple[list[str], list[Sides], int]:
    """The files that differ in the directories `level`, the directories to compare next, and how many of `room` entries
    are left; `gitdata.Unavailable` beyond them (`ENTRIES_MAX`, `PATH_MAX`)."""
    files: list[str] = []
    below: list[Sides] = []
    for prefix, one, other in level:
        before, after = trees.get(one or "", {}), trees.get(other or "", {})
        room -= len(before) + len(after)
        if room < 0 or len(prefix) > PATH_MAX:
            raise gitdata.Unavailable
        for name in sorted(before.keys() | after.keys()):
            sides = before.get(name), after.get(name)
            if sides[0] == sides[1]:
                continue
            old, new = (side[1] if side is not None and side[0] == gitobj.TREE_MODE else None for side in sides)
            if old is not None or new is not None:
                below.append((f"{prefix}{name}/", old, new))
            if any(side is not None and side[0] != gitobj.TREE_MODE for side in sides):
                files.append(prefix + name)
    return files, below, room


async def changed(
    github: GitHubClient, repo: str, base: str, head: str, *, limit: int, source: str | None = None
) -> list[str]:
    """The paths of the files that differ between the merge base of `base` and `head` and `head` itself - the files of
    GitHub's comparison `{base}...{head}`, with both paths of a renamed one -, `limit` or a few more of them at most.
    `head` is a ref of `source`, the repository of the fork network that holds it (None: `repo`).
    `gitdata.Unavailable` when the Git protocol does not tell, also without a common history or with too
    much to compare."""
    ours, theirs = await gitdata.resolve(github, repo, base), await gitdata.resolve(github, source or repo, head)
    common = None
    if ours is not None and theirs is not None:
        common = await gitdata.merge_base(github, repo, theirs, ours, source=source)
    if common is None or theirs is None:
        raise gitdata.Unavailable
    old, new = await gitdata.root(github, repo, common), await gitdata.root(github, source or repo, theirs)
    todo: list[Sides] = [("", old, new)] if old != new else []
    found: list[str] = []
    room = ENTRIES_MAX
    while todo and len(found) < limit:
        trees = await _read(github, repo, [sha for _, *sides in todo for sha in sides if sha is not None], source)
        files, todo, room = await bulkio.run(_differing, todo, trees, room)
        found.extend(files)
    return found
