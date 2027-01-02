"""What the operation `measuring.results` may write (ADR-1759 section 4 as amended by ADR-2852): the commit and the pull
request with the results of a measuring run. `provider.ScopedClient` refuses every other path and body.

The operation holds contents at write, so its bodies are bound here: a tree changes only the two lists of the
repository, and the one ref it creates or moves, never by force, is `BRANCH`. Its pull request goes from there into
`BASE` and is never merged, closed or taken out of draft by it.

Every ID a body names is one GitHub gave this same client (`Seen`): a tree starts from the head of `BASE` it read, a
commit has a tree it made and follows only the heads it read, the branch moves only to a commit it made and GitHub
verified, and the one pull request whose text it changes is an open one from `BRANCH` into `BASE` it read. So no caller
can bring other files to the branch or write into another pull request.

A client that finishes what an earlier one began reads nothing (E-93): `provider.ScopedClient.recover` finds the commit
and the pull request in the hub's own record of the pending run (`pending`), never in what its caller says, and only
then names them here (`Seen.recovers`). It may move the branch to this commit, and change the text of this pull request
once GitHub answered that the branch is there. Neither ID serves for anything else.

That authorization (`Recovery`) serves for these two writes, once each and in this order. Every write of the client
takes it away before anything is checked (`Seen.taken`), and it comes back only for the text and only after GitHub
confirmed the move. So a refusal, a failure, any other write or the finished text ends it, and the provider asks the
hub's record again right before each send of the two writes, once the token is there, also before it repeats one GitHub
answered with `401`. A recovery also takes away every ID the client had (`Seen.begins`), the commit it made among them.
So a refused or a finished one leaves no write to the branch and none to the text, until the client reads anew in the
ordinary way. The branch needs the heads again, for a new tree and a new commit. The text needs no commit: one read of
the list of the open pull requests (`pulls`) names the open pull request of the branch again and gives the text back.
Only that list read does; a read of the single pull request (`pulls/<number>`) gives nothing back (`Seen._read`).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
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


def _at(data: Any, *names: str) -> Any:
    """The value below these names of an answer, None where it has none."""
    for name in names:
        data = data.get(name) if isinstance(data, dict) else None
    return data


@dataclass(frozen=True)
class Recovery:
    """The authorization to finish one pending refresh (module docstring): the move of the branch to `commit`, then,
    once it `moved`, the text of the pull request `number`."""

    commit: str
    number: int
    moved: bool = False

    def fits(self, method: str, rest: str, body: Any) -> bool:
        """Whether this is the one write the authorization is for now."""
        if method != "PATCH" or not isinstance(body, dict):
            return False
        if self.moved:
            return rest == f"pulls/{self.number}" and set(body) == {"title", "body"} and _text(body)
        own = set(body) == {"sha", "force"} and _sha(body["sha"]) and body["sha"] == self.commit
        return rest == f"git/{_REF}" and own and body["force"] is False

    def after(self, status: int, data: Any) -> Recovery | None:
        """What is left once GitHub answered that write: the text after a confirmed move, else nothing."""
        there = not self.moved and status == 200 and _at(data, "object", "sha") == self.commit
        return replace(self, moved=True) if there else None


class Seen:
    """What GitHub answered one client of the operation, and the writes it may send after that."""

    def __init__(self, repo: str) -> None:
        self.repo = repo
        self._heads: dict[str, str] = {}
        self._trees: set[str] = set()
        self._commits: set[str] = set()
        self._pulls: set[int] = set()
        self._recovery: Recovery | None = None

    def begins(self) -> None:
        """A recovery begins, whatever becomes of it: an earlier one ends, and so does every permission from what the
        client read or made before (module docstring)."""
        self._recovery = None
        self._heads.clear()
        self._trees.clear()
        self._commits.clear()
        self._pulls.clear()

    def recovers(self, recovery: Recovery | None) -> None:
        """Take the authorization to finish a refresh, once the provider found it pending in the hub's record (module
        docstring); nobody but `provider.ScopedClient` calls it."""
        self._recovery = recovery

    def taken(self) -> Recovery | None:
        """The authorization to finish a refresh, which the client no longer has from here on."""
        recovery, self._recovery = self._recovery, None
        return recovery

    def took(self, method: str, rest: str, status: int, data: Any) -> None:
        """Keep the IDs of an answer (module docstring)."""
        sha, verified = _at(data, "sha"), _at(data, "verification", "verified") is True
        if (method, status) == ("GET", 200):
            self._read(rest, data)
        elif (method, status, rest) == ("POST", 201, "git/trees") and _sha(sha):
            self._trees.add(sha)
        elif (method, status, rest) == ("POST", 201, "git/commits") and _sha(sha) and verified:
            self._commits.add(sha)

    def _read(self, rest: str, data: Any) -> None:
        branch, head = rest.removeprefix("git/ref/heads/"), _at(data, "object", "sha")
        if branch in (BASE, BRANCH) and branch != rest and _sha(head):
            self._heads[branch] = head
        elif rest == "pulls" and isinstance(data, list):
            self._pulls.update(pull["number"] for pull in data if self._own(pull))

    def _own(self, pull: Any) -> bool:
        """Whether an answer names the open pull request of the branch, of this repository and no fork."""
        origin = str(_at(pull, "head", "repo", "full_name")).lower()
        refs = (_at(pull, "head", "ref"), _at(pull, "base", "ref"), _at(pull, "state"))
        return refs == (BRANCH, BASE, "open") and origin == self.repo.lower() and type(_at(pull, "number")) is int

    def _tree(self, body: dict[str, Any]) -> bool:
        files, paths = body["tree"], frozenset(spec.path for spec in specs(self.repo, (BASE,)))
        listed = isinstance(files, list) and bool(files) and all(_file(entry, paths) for entry in files)
        return listed and _sha(body["base_tree"]) and body["base_tree"] == self._heads.get(BASE)

    def _commit(self, body: dict[str, Any]) -> bool:
        heads = [self._heads[name] for name in (BRANCH, BASE) if name in self._heads]
        follows = BASE in self._heads and body["parents"] == heads
        return follows and isinstance(body["message"], str) and _sha(body["tree"]) and body["tree"] in self._trees

    def made(self, sha: Any) -> bool:
        """Whether this client made the commit, of the two lists alone, and GitHub verified it."""
        return _sha(sha) and sha in self._commits

    def _moved(self, body: dict[str, Any]) -> bool:
        return self.made(body["sha"]) and body["force"] is False

    def allowed(self, method: str, rest: str, body: Any) -> bool:
        """Whether the operation may send `body` to `rest`, a path of `WRITES` below the repository: exactly these
        fields, so a commit never names an author, for which GitHub would not sign it."""
        kinds: dict[tuple[str, str], tuple[set[str], Callable[[dict[str, Any]], bool]]] = {
            ("POST", "git/trees"): ({"base_tree", "tree"}, self._tree),
            ("POST", "git/commits"): ({"message", "tree", "parents"}, self._commit),
            ("POST", "git/refs"): ({"ref", "sha"}, lambda sent: sent["ref"] == _REF and self.made(sent["sha"])),
            ("PATCH", f"git/{_REF}"): ({"sha", "force"}, self._moved),
            ("POST", "pulls"): ({"title", "body", "head", "base", "draft"}, _opened),
        }
        known = any(rest == f"pulls/{number}" for number in self._pulls)
        fields, fits = kinds.get((method, rest), ({"title", "body"}, lambda sent: known and _text(sent)))
        return isinstance(body, dict) and set(body) == fields and fits(body)


def _text(body: dict[str, Any]) -> bool:
    return isinstance(body["title"], str) and isinstance(body["body"], str)


def _opened(body: dict[str, Any]) -> bool:
    return _text(body) and (body["head"], body["base"]) == (BRANCH, BASE) and body["draft"] is False
