"""What the operation `measuring.results` may write (ADR-1759 section 4 as amended by ADR-2852): the commit and the pull
request with the results of a measuring run. `provider.ScopedClient` refuses every other path and body.

The operation holds contents at write, so its bodies are bound here: a tree changes only the two lists of the
repository, and the one ref it creates or moves, never by force, is `BRANCH`. Its pull request goes from there into
`BASE` and is never merged, closed or taken out of draft by it.
"""

from __future__ import annotations

import re
from typing import Any

from agent_hub.pulls.lists import specs

BASE = "develop"
BRANCH = "measuring/results"
_REF = f"refs/heads/{BRANCH}"
_SHA = re.compile(r"[0-9a-f]{40}")
WRITES = (
    ("POST", re.compile(r"git/trees")),
    ("POST", re.compile(r"git/commits")),
    ("POST", re.compile(r"git/refs")),
    ("PATCH", re.compile(rf"git/{re.escape(_REF)}")),
    ("POST", re.compile(r"pulls")),
    ("PATCH", re.compile(r"pulls/[0-9]{1,10}")),
)


def _sha(value: Any) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _file(entry: Any, paths: frozenset[str]) -> bool:
    return (
        isinstance(entry, dict)
        and set(entry) == {"path", "mode", "type", "content"}
        and entry["path"] in paths
        and (entry["mode"], entry["type"]) == ("100644", "blob")
        and isinstance(entry["content"], str)
    )


def allowed(repo: str, method: str, rest: str, body: Any) -> bool:
    """Whether the operation may send `body` to `rest`, a path of `WRITES` below the repository `repo`."""
    if not isinstance(body, dict):
        return False
    fields = set(body)
    if rest == "git/trees":
        files, paths = body.get("tree"), frozenset(spec.path for spec in specs(repo, (BASE,)))
        return (
            fields == {"base_tree", "tree"}
            and _sha(body["base_tree"])
            and isinstance(files, list)
            and bool(files)
            and all(_file(entry, paths) for entry in files)
        )
    if rest == "git/commits":
        # no author and no committer: GitHub signs the commit as the App's only then
        parents = body.get("parents")
        return (
            fields == {"message", "tree", "parents"}
            and isinstance(body["message"], str)
            and _sha(body["tree"])
            and isinstance(parents, list)
            and len(parents) in (1, 2)
            and all(_sha(parent) for parent in parents)
        )
    if rest == "git/refs":
        return fields == {"ref", "sha"} and body["ref"] == _REF and _sha(body["sha"])
    if rest.startswith("git/"):
        return fields == {"sha", "force"} and _sha(body["sha"]) and body["force"] is False
    text = {"title", "body"} <= fields and isinstance(body["title"], str) and isinstance(body["body"], str)
    if method == "PATCH":
        return text and fields == {"title", "body"}
    target = {"title", "body", "head", "base", "draft"}
    return text and fields == target and (body["head"], body["base"]) == (BRANCH, BASE) and body["draft"] is False
