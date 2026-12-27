"""What the operation `measuring.results` may write (ADR-1759 section 4 as amended by ADR-2852): the commit and the pull
request with the results of a measuring run. `provider.ScopedClient` refuses every other path and body.

The operation holds contents at write, so its bodies are bound here: a tree changes only the two lists of the
repository, and the one ref it creates or moves, never by force, is `BRANCH`. Its pull request goes from there into
`BASE` and is never merged, closed or taken out of draft by it.
"""

from __future__ import annotations

import re
from collections.abc import Callable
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


def _tree(repo: str, body: dict[str, Any]) -> bool:
    files, paths = body["tree"], frozenset(spec.path for spec in specs(repo, (BASE,)))
    listed = isinstance(files, list) and bool(files) and all(_file(entry, paths) for entry in files)
    return listed and _sha(body["base_tree"])


def _commit(body: dict[str, Any]) -> bool:
    parents = body["parents"]
    follows = isinstance(parents, list) and len(parents) in (1, 2) and all(_sha(parent) for parent in parents)
    return follows and isinstance(body["message"], str) and _sha(body["tree"])


def _text(body: dict[str, Any]) -> bool:
    return isinstance(body["title"], str) and isinstance(body["body"], str)


def _opened(body: dict[str, Any]) -> bool:
    return _text(body) and (body["head"], body["base"]) == (BRANCH, BASE) and body["draft"] is False


def allowed(repo: str, method: str, rest: str, body: Any) -> bool:
    """Whether the operation may send `body` to `rest`, a path of `WRITES` below the repository `repo`: exactly these
    fields, so a commit never names an author, for which GitHub would not sign it."""
    kinds: dict[tuple[str, str], tuple[set[str], Callable[[dict[str, Any]], bool]]] = {
        ("POST", "git/trees"): ({"base_tree", "tree"}, lambda sent: _tree(repo, sent)),
        ("POST", "git/commits"): ({"message", "tree", "parents"}, _commit),
        ("POST", "git/refs"): ({"ref", "sha"}, lambda sent: sent["ref"] == _REF and _sha(sent["sha"])),
        ("PATCH", f"git/{_REF}"): ({"sha", "force"}, lambda sent: _sha(sent["sha"]) and sent["force"] is False),
        ("POST", "pulls"): ({"title", "body", "head", "base", "draft"}, _opened),
    }
    fields, fits = kinds.get((method, rest), ({"title", "body"}, _text))
    return isinstance(body, dict) and set(body) == fields and fits(body)
