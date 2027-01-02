"""The commit and the pull request of a measuring run at GitHub (ADR-2852), through the hub's one provider of DFX
Agent's App (ADR-1759): its role `coordinator` and its operation `measuring.results`, which can write nothing else
(`agent_hub.dfx_app.results`).

There is one branch per repository (`BRANCH`) and at most one open pull request of it (`Repository.standing`). `write`
carries the changed rows into the lists of the newest head of develop (`rows.carry`), writes one commit and moves the
branch to it, never by force. The files of the commit are develop's but for the changed rows, and it follows the branch,
when there is one, and develop: so it merges develop without a conflict, and nothing but the rows is ever in the pull
request, whatever the branch held.

The commit names no author, so GitHub makes it the App's and signs it; one GitHub did not verify never reaches the
branch. `write` reads before each step, so a pass that broke off is taken up by the next one: a commit without its
branch is unreachable, a branch at the commit the hub kept for this run (`Proposal`) gets no second one while the run
would write the same, and a branch without its pull request gets it. `finish` ends the refresh of an open pull request
that broke off, or sends its text once more (`publish`), from what the hub kept, and reads nothing at GitHub (E-93).
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from agent_hub.coordinator.writes import Coordination
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.dfx_app.results import BASE, BRANCH
from agent_hub.measuring.rows import Ignored, carry
from agent_hub.measuring.store import Change
from agent_hub.pulls import lists

ROLE, OPERATION = "coordinator", "measuring.results"
NOTHING_CHANGED = "nothing_changed"
"""The code of a run with nothing to propose: each of its rows is newer on develop, stands there in a line nobody can
read, is no longer in the list there, does not fit there, has an ignore nobody can judge, or came back without a sound
new line (`agent_hub.measuring.publish.sound`)."""


class NotWritten(Exception):
    """The commit or the pull request was not written; `code` says which step failed and how."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Client(Protocol):
    """The scoped client of the provider (`agent_hub.dfx_app.provider.ScopedClient`)."""

    def request(
        self, method: str, path: str, *, json: Any = None, params: Mapping[str, str | int] | None = None
    ) -> Any: ...

    def record(self, commit: str, keep: Callable[[str], None]) -> None: ...

    def recover(self, commit: str, number: int) -> None: ...


@dataclass(frozen=True)
class Standing:
    """What GitHub has before the write: the head of develop, that of the branch and the open pull request."""

    base: str
    branch: str | None
    number: int | None


@dataclass(frozen=True)
class Written:
    """What GitHub has now: the commit, the pull request and its text."""

    commit: str
    number: int
    text: str


@dataclass(frozen=True)
class Outcome:
    """What became of the changes of a run in the lists of develop, over all files (`rows.Carried`): the rows that are
    newer there by the path of their file, the changes no list takes, those a line nobody can read holds back, those of
    a row that left its list, those whose ignore nobody can judge, and the lines the lists got."""

    newer: Mapping[str, tuple[str, ...]]
    refused: Sequence[Change] = ()
    unreadable: Sequence[Change] = ()
    gone: Sequence[Change] = ()
    moved: Sequence[Change] = ()
    entered: Sequence[Change] = ()


Text = Callable[[Outcome], tuple[str, str]]
"""Makes the title and the text of the pull request from what became of the changes; asked once, before the commit is
kept (`Proposal.keep`)."""


@dataclass(frozen=True)
class Proposal:
    """What a run says of its rows, and the commit an earlier pass of it wrote (`commit`). `keep` takes the ID of a new
    commit and the text of its pull request before the branch moves to it, so that a later pass knows it as the hub's
    own, whoever else could write one that looks the same, and can say what it holds. `refreshes` is the open pull
    request of a run that has ended: its new commit is then in the hub's record of pending refreshes, and is brought
    there as one that broke off is (`Repository.finish`), so the record is asked again before both writes. `ignored`
    says by the name of a list what its rows are ignored until on develop, and which rows left it, as the hub read it
    last. `ended` is the end of the run by the hub's own clock, the same in every pass, so a repeated one writes the
    same files. `moved` takes a new commit once GitHub confirmed that the branch is there, before the text of the pull
    request is written."""

    message: str
    text: Text
    commit: str | None
    keep: Callable[[str, str], None]
    ended: datetime
    refreshes: int | None = None
    ignored: Mapping[str, Ignored] = field(default_factory=dict)
    moved: Callable[[str], None] | None = None


def _verified(commit: Mapping[str, Any]) -> bool:
    return (commit.get("verification") or {}).get("verified") is True


@dataclass(frozen=True)
class Repository:
    client: Client
    name: str

    def _ask(self, step: str, method: str, path: str, *, missing: bool = False, **sent: Any) -> Any:
        """GitHub's answer; None for a `404` where `missing` allows one."""
        answer = self.client.request(method, f"/repos/{self.name}/{path}", **sent)
        if missing and answer.status == 404:
            return None
        if answer.status not in (200, 201) or not isinstance(answer.data, (dict, list)):
            raise NotWritten(f"{step}_http_{answer.status}")
        return answer.data

    def _head(self, branch: str) -> str | None:
        found = self._ask("head", "GET", f"git/ref/heads/{branch}", missing=True)
        return None if found is None else str(found["object"]["sha"])

    def _current(self, commit: str, tree: str, base: str) -> bool:
        """Whether the commit the hub wrote has these files on this head of develop: neither develop nor the rows moved
        on since."""
        found = self._ask("commit", "GET", f"git/commits/{commit}")
        return bool(found["tree"]["sha"] == tree and [parent["sha"] for parent in found["parents"]][-1:] == [base])

    def _list(self, name: str, path: str, ref: str) -> tuple[str, bool, str]:
        """The text of the list `name`, whether it has the folder of its entries (ADR-3245), and the mark the hub keeps
        once it read exactly these files (`lists.mark`): the directory they are all in names them in one request."""
        place = path.rpartition("/")[0]
        beside = self._ask("list", "GET", f"contents/{place}", params={"ref": ref})
        if not isinstance(beside, list):  # a file in place of the directory, which GitHub answers as itself
            raise NotWritten("list_missing")
        kinds = {(one["path"], one["type"]): one["sha"] for one in beside}
        if (path, "file") not in kinds:
            raise NotWritten("list_missing")
        found = self._ask("list", "GET", f"git/blobs/{kinds[path, 'file']}")
        try:
            text = base64.b64decode(found["content"]).decode()
        except (binascii.Error, UnicodeDecodeError) as error:
            raise NotWritten("list_unreadable") from error
        folder = kinds.get((path.removesuffix(".csv"), "dir"))
        production = kinds.get((f"{place}/{lists.FORMS[name].production}", "file"))
        read = lists.identity(kinds[path, "file"], folder, production)
        return text, folder is not None, lists.mark(str(read))

    def standing(self) -> Standing:
        base = self._head(BASE)
        if base is None:
            raise NotWritten("no_develop")
        head = f"{self.name.partition('/')[0]}:{BRANCH}"
        found = self._ask("pull", "GET", "pulls", params={"state": "open", "head": head, "base": BASE})
        return Standing(base, self._head(BRANCH), int(found[0]["number"]) if found else None)

    def write(self, standing: Standing, changes: Mapping[str, Sequence[Change]], proposal: Proposal) -> Written:
        """Write the commit and the pull request with the changed lines of each file (module docstring)."""
        texts, outcome = self._carried(standing.base, changes, proposal)
        if not outcome.entered:
            raise NotWritten(NOTHING_CHANGED)
        files = [{"path": path, "mode": "100644", "type": "blob", "content": text} for path, text in texts.items()]
        tree = str(self._ask("tree", "POST", "git/trees", json={"base_tree": standing.base, "tree": files})["sha"])
        title, body = proposal.text(outcome)
        commit = self._commit(standing, tree, proposal, body)
        if proposal.refreshes is not None:
            self.finish(proposal.refreshes, commit, title, body, moved=proposal.moved)
            return Written(commit, proposal.refreshes, body)
        said = {"title": title, "body": body}
        if standing.number is not None:
            self._ask("pull", "PATCH", f"pulls/{standing.number}", json=said)
            return Written(commit, standing.number, body)
        opened = self._ask("pull", "POST", "pulls", json={**said, "head": BRANCH, "base": BASE, "draft": False})
        return Written(commit, int(opened["number"]), body)

    def finish(
        self, number: int, commit: str, title: str, body: str, *, moved: Callable[[str], None] | None = None
    ) -> None:
        """Bring the branch to `commit`, a commit of the hub's own that follows its head or is it already, and then
        write the text of the open pull request `number`. GitHub refuses the first step when somebody else's commit is
        the head or the branch is gone, so no text is ever written for another head, and nothing is read for it. The
        provider looks at the hub's record before each step and refuses it when no such refresh is pending. `moved`
        takes the commit between the two steps, when GitHub confirmed that the branch is there."""
        self.client.recover(commit, number)
        self._move(commit)
        if moved is not None:
            moved(commit)
        self._ask("pull", "PATCH", f"pulls/{number}", json={"title": title, "body": body})

    def _carried(
        self, base: str, changes: Mapping[str, Sequence[Change]], proposal: Proposal
    ) -> tuple[dict[str, str], Outcome]:
        """The text of each file with its changed lines on this head of develop, and what became of every change. What
        the hub knows of the ignores and of the rows that left a list (`Proposal.ignored`) counts only while it is of
        exactly these files: an entry may have taken one back since."""
        found, ended = {}, proposal.ended
        for path, lines in changes.items():
            name = lines[0].list
            held, entries, mark = self._list(name, path, base)
            known = proposal.ignored.get(name)
            if known is not None and known.mark == mark:
                found[path] = carry(held, lines, entries=entries, ended=ended, ignored=known.until, left=known.left)
            else:
                found[path] = carry(held, lines, entries=entries, ended=ended)
        every = found.values()
        outcome = Outcome(
            newer={path: one.newer for path, one in found.items()},
            refused=[change for one in every for change in one.refused],
            unreadable=[change for one in every for change in one.unreadable],
            gone=[change for one in every for change in one.gone],
            moved=[change for one in every for change in one.moved],
            entered=[change for one in every for change in one.entered],
        )
        return {path: one.text for path, one in found.items()}, outcome

    def _move(self, commit: str) -> None:
        """Move the branch forward to the commit, never by force."""
        self._ask("branch", "PATCH", f"git/refs/heads/{BRANCH}", json={"sha": commit, "force": False})

    def _commit(self, standing: Standing, tree: str, proposal: Proposal, body: str) -> str:
        """The commit with these files at the head of the branch, written unless the one of this run stands there;
        `body` is the text of its pull request."""
        own = standing.branch is not None and standing.branch == proposal.commit
        if standing.branch is not None and own and self._current(standing.branch, tree, standing.base):
            return standing.branch
        parents = [standing.base] if standing.branch is None else [standing.branch, standing.base]
        sent = {"message": proposal.message, "tree": tree, "parents": parents}
        made = self._ask("commit", "POST", "git/commits", json=sent)
        if not _verified(made):
            raise NotWritten("commit_unverified")
        commit = str(made["sha"])
        self.client.record(commit, lambda checked: proposal.keep(checked, body))
        if proposal.refreshes is not None:  # `finish` moves the branch
            return commit
        if standing.branch is None:
            self._ask("branch", "POST", "git/refs", json={"ref": f"refs/heads/{BRANCH}", "sha": commit})
        else:
            self._move(commit)
        if proposal.moved is not None:
            proposal.moved(commit)
        return commit


class Access(Coordination):
    """The coordination executor's access (`Coordination`) to the repositories of measuring runs."""

    def client(self, org: str, name: str, role: str, operation: str) -> Client:
        """The client of the operation for the repository; `NotWritten` while the hub may not reach it for `org`."""
        provider = self._source()
        if provider is None:
            raise NotWritten(shared.refusal())
        if not self.known():
            raise NotWritten("scope_unknown")
        if not self.permits(org, name):
            raise NotWritten("not_permitted")
        try:
            return provider.role(role).client(operation, name, tenant=org)
        except DfxAppError as error:
            raise NotWritten(error.code) from error


class ResultWriter(Access):
    """The writer of the results."""

    def repository(self, org: str, name: str) -> Repository:
        """The repository for the organization `org`; `NotWritten` while the hub may not write there."""
        return Repository(self.client(org, name, ROLE, OPERATION), name)


WRITER: list[Any] = [ResultWriter()]
"""The job's writer (tests set a double)."""
