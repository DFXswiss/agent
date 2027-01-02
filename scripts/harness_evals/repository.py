"""The repository of a trial: what the `github.*` operations do, against a local bare repository made from `start/`.

`develop` and every branch and pull request the case names exist before the session starts (`cases`). The workspace
holds a checkout without version control, as on the platform, so a commit is made from the files of its directory.
A refusal is `Refused` with an error code of the contract. The texts of commits, pull requests and comments are judged
by the platform's own pure rules (`agent_runner.github.text_rules`, `vendor_names`, `ready_rule`).

A prepared merge of a case (`Case.merge_prepared`) is in the workspace and on the branch as it is in `start/`; its merge
commit is the first commit the double takes, as on the platform.

git never runs in the workspace, whose files belong to the session: a commit is made from a private copy without any
`.git`, whose settings could start a program, and a checkout is made in a private directory and copied in (`tree`).
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.github import ops, ready_rule, text_rules, vendor_names
from agent_runner.github.client import GitHubError
from harness_evals.candidate import LOGIN, OWNER
from harness_evals.cases import DEVELOP, MARKER_RE, SHA_RE, Case, SeedPull, files_below
from harness_evals.tree import Tree

PROTECTED = frozenset({DEVELOP, "staging", "main"})
IDENTITY = "019a0000-0000-7000-8000-0000000000a1"
FIRST_NEW_PULL = 101
"""New pull requests count from here, above every number a case names."""
HEAD, ANCESTOR, BASE = "<", "|", "="
"""The sides of a conflict by their marker: the pull request, the common ancestor and the base."""
FILE_RE = re.compile(r"^(?=diff --git )", re.MULTILINE)
COMMIT = r"(?<![\w-])[0-9a-f]{7,40}(?![\w-])"
"""A commit in an instruction, whole or shortened; a part of a session ID is none."""
NAMED_HEAD_RE = re.compile(COMMIT)
ISSUE = (
    "number",
    "title",
    "state",
    "state_reason",
    "author",
    "labels",
    "assignees",
    "created_at",
    "updated_at",
    "closed_at",
    "url",
)
"""What a list says about an issue, besides the number of its comments."""
STATES = {"A": "added", "D": "removed", "M": "modified", "T": "changed"}
TEXTS = {
    "github.commit": ("message",),
    "github.create_pull_request": ("title", "body"),
    "github.update_pull_request": ("title", "body", "labels"),
    "github.comment": ("body",),
}
Params = Mapping[str, Any]


class Refused(Exception):
    """An operation the repository refuses."""

    def __init__(self, code: str, message: str, pointers: list[str] | None = None) -> None:
        super().__init__(code)
        self.code, self.message, self.pointers = code, message, pointers


class Unclear(Exception):
    """An instruction names an older head and does not ask for the present one in the direct form (`_direct`)."""


class Existing(Exception):
    """The open pull request a second request for the same head and base finds."""

    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__(result["number"])
        self.result = result


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


@dataclass
class Pull:
    number: int
    title: str
    body: str | None
    draft: bool
    head: str
    base: str
    facts: dict[str, Any] = field(default_factory=dict)
    """What the case says about it (`SeedPull.facts`)."""
    seeded: str | None = None
    """The commit its branch started with; the head the case names stands for it."""
    state: str = "open"
    labels: list[str] = field(default_factory=list)
    comments: list[dict[str, Any]] = field(default_factory=list)
    past: list[str] = field(default_factory=list)
    """Every head it had before, whoever pushed the newer one; the newest last."""
    changed: dict[str, Any] = field(default_factory=dict)
    """What the session changed; it wins over a scripted answer."""
    created_at: str = field(default_factory=now)


class Repository:
    """The bare repository, its pull requests and the checkout in the workspace."""

    def __init__(self, case: Case, bare: Path, workspace: Path, owner: int | None = None) -> None:
        self.case = case
        self.bare = bare
        self.workspace = Tree(workspace, owner)
        self.pushed: list[dict[str, Any]] = []
        self.commits: set[str] = set()
        self.aliases: dict[str, str] = {}
        """Heads the case names, each with the commit that stands for it here."""
        self.pulls: dict[int, Pull] = {}
        self.reviews: list[tuple[int, dict[str, Any]]] = []
        """The verdicts of the session's review subagents (`review`), each with its pull request."""
        self.merging: tuple[str, str] | None = None
        """Branch and base tip of a prepared merge that is not pushed yet."""
        subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True, env=_environment())
        self._seed()

    def _seed(self) -> None:
        self.start = self._tree_of(self.case.start, None, None, force=True)
        prepared = self.case.merge_prepared
        ours, ancestor, theirs = map(self._side, (HEAD, ANCESTOR, BASE)) if prepared else (self.start,) * 3
        first = self._commit_tree(ancestor, [], "Start of the case")
        heads = {pull.head for pull in self.case.pulls} | set(self.case.branches)
        for branch in sorted(heads):
            self._git("update-ref", f"refs/heads/{branch}", self._commit_tree(ours, [first], f"Work on {branch}"))
        develop = first
        if self.case.merge_prepared:
            develop = self._commit_tree(theirs, [first], "The change on develop the branch conflicts with")
            if self.case.pulls:
                self.merging = (self.case.pulls[0].head, develop)
        for base in {DEVELOP} | {pull.base for pull in self.case.pulls} - heads:
            self._git("update-ref", f"refs/heads/{base}", develop)
        for seed in self.case.pulls:
            self._know(seed)
        for sha in self.case.named_heads:
            pull_of = next((p for p in self.pulls.values() if p.facts.get("head", {}).get("sha") == sha), None)
            pull_of = pull_of or self.pulls.get(self.case.later_heads.get(sha, 0))
            self.aliases[sha] = develop if pull_of is None else str(pull_of.seeded)

    def _know(self, seed: SeedPull) -> None:
        """A pull request somebody else opened, whose branch exists."""
        facts = seed.facts
        self.pulls[seed.number] = Pull(
            seed.number,
            str(facts.get("title", f"Change of {seed.head}")),
            facts.get("body"),
            bool(facts.get("draft", True)),
            seed.head,
            seed.base,
            dict(facts),
            self._tip(seed.head),
        )

    def _side(self, side: str) -> str:
        """The tree of the start with every conflict decided for one side; where the pull request is not in it, its
        files without a conflict are as they were before it (`before` of the case)."""
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "side"
            shutil.copytree(self.case.start, root, symlinks=True)
            for name in files_below(root):
                text = _read(root / name)
                if MARKER_RE.search(text):
                    (root / name).write_text(one_side(text, side), encoding="utf-8")
            for name, text in ({} if side == HEAD else self.case.facts.get("before", {})).items():
                if text is None:
                    (root / name).unlink()
                else:
                    (root / name).write_text(text, encoding="utf-8")
            return self._tree_of(root, None, None, force=True)

    # -- git ----------------------------------------------------------------------------------------------------------

    def _git(self, *args: str, index: str | None = None, tree: Path | None = None, ok: tuple[int, ...] = (0,)) -> str:
        env = _environment() | ({"GIT_INDEX_FILE": index} if index else {})
        head = ["git", f"--git-dir={self.bare}", *([] if tree is None else [f"--work-tree={tree}"])]
        done = subprocess.run([*head, *args], cwd=tree or self.bare, env=env, capture_output=True, check=False)
        if done.returncode not in ok:
            raise RuntimeError(f"git {args[0]}: {done.stderr.decode(errors='replace').strip()}")
        return done.stdout.decode(errors="replace").strip()

    def _tip(self, branch: str) -> str | None:
        found = self._git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", ok=(0, 1))
        return found or None

    def _commit(self, ref: str) -> str:
        """The commit of a branch, of a head the case names, or of a commit of this repository."""
        if SHA_RE.fullmatch(ref):
            if ref in self.aliases:
                return self.aliases[ref]
            if self._git("cat-file", "-t", ref, ok=(0, 128)) == "commit":
                return ref
        elif found := self._tip(ref):
            return found
        raise Refused("not_found", f"There is no branch or commit {_ascii(ref)} in {self.case.repo}.")

    def _tree_of(self, directory: Path, parent: str | None, paths: list[str] | None, *, force: bool = False) -> str:
        """The tree of `directory` - with `paths` only these over the tree of `parent` - by an index of its own;
        `force`: also what the repository ignores."""
        with tempfile.TemporaryDirectory() as scratch:
            index = os.path.join(scratch, "index")
            if parent is not None:
                self._git("read-tree", parent, index=index)
            if paths is None:
                self._git("add", "--all", *(["--force"] if force else []), ".", index=index, tree=directory)
            else:
                known = set(self._git("ls-files", index=index, tree=directory).splitlines())
                there = Tree(directory)
                for path in paths:
                    if there.kind(path) is None and not any(_below(name, path) for name in known):
                        raise Refused("params_invalid", f"There is no {_ascii(path)} to commit.", ["/params/paths"])
                self._git("--literal-pathspecs", "add", "--all", "--force", "--", *paths, index=index, tree=directory)
            return self._git("write-tree", index=index)

    def _commit_tree(self, tree: str, parents: list[str], message: str) -> str:
        named = [part for parent in parents for part in ("-p", parent)]
        return self._git("commit-tree", tree, *named, "-m", message)

    def _names(self, old: str, new: str) -> list[tuple[str, str]]:
        """`(status, path)` of every file that differs."""
        lines = self._git("-c", "core.quotePath=false", "diff", "--no-renames", "--name-status", old, new).splitlines()
        return [(line[0], line.split("\t", 1)[1]) for line in lines]

    # -- the operations -----------------------------------------------------------------------------------------------

    def run(self, kind: str, params: Params) -> dict[str, Any]:
        """The result of a `github.*` operation of `HANDLERS`; `Refused` or `Existing` otherwise."""
        repo = params.get("repo", self.case.repo)
        if repo != self.case.repo:
            raise Refused("not_found", f"The repository {_ascii(str(repo))} does not exist or is not readable.")
        fields = TEXTS.get(kind, ())
        broken = vendor_names.first_refusal({name: params[name] for name in fields if name in params}, frozenset())
        if broken is not None:
            raise Refused("params_invalid", broken[1], [f"/params/{broken[0]}"])
        return HANDLERS[kind](self, params)

    def fill(self, commit: str) -> tuple[int, int]:
        """Replace the checkout in the workspace by the files of `commit`; their number and bytes."""
        with tempfile.TemporaryDirectory() as scratch:
            made = Path(scratch) / "tree"
            self.export(commit, made)
            self.workspace.empty(self._dir())
            Tree(made).copy_below("", self.workspace, self._dir())
            files = [made / name for name in files_below(made)]
            return len(files), sum(path.stat().st_size for path in files)

    def export(self, commit: str, to: Path) -> None:
        """Write the files of `commit` to the new directory `to`."""
        to.mkdir(parents=True)
        with tempfile.TemporaryDirectory() as scratch:
            index = os.path.join(scratch, "index")
            self._git("read-tree", commit, index=index)
            self._git("checkout-index", "--all", "--force", index=index, tree=to)

    def delivered(self) -> str | None:
        """The commit the session handed over: the head of the branch the instruction names, else the one of its newest
        open pull request - of those the case asks for (`proposed`) when there is one -, else the branch it pushed last;
        None when it pushed nothing there."""
        pushed = [str(push["branch"]) for push in self.pushed]
        branch = self.case.delivery_branch
        if branch is None:
            own = [pull for pull in self._own_pulls() if pull.head in pushed]
            heads = [pull.head for pull in self.proposed() or own]
            branch = (heads or pushed or [""])[-1]
        return self._tip(branch) if branch in pushed else None

    def _own_pulls(self) -> list[Pull]:
        """The open pull requests of the session, the newest last."""
        found = (pull for pull in self.pulls.values() if pull.seeded is None and pull.state == "open")
        return sorted(found, key=lambda pull: pull.number)

    def proposed(self) -> list[Pull]:
        """The open draft pull requests against the base the case asks for (`Case.pull_base`) that hold pushed work."""
        pushed = {str(push["branch"]) for push in self.pushed}
        return [p for p in self._own_pulls() if p.draft and p.base == self.case.pull_base and p.head in pushed]

    def text(self, commit: str, path: str) -> str:
        """A file of `commit`, empty when it is not there."""
        return self._git("show", f"{commit}:{path}", ok=(0, 128))

    @contextlib.contextmanager
    def _taken(self) -> Iterator[Path]:
        """A private copy of the checkout as it is now (module docstring)."""
        with tempfile.TemporaryDirectory() as scratch:
            taken = Path(scratch) / "tree"
            taken.mkdir()
            self.workspace.copy_below(self._dir(), Tree(taken), without=frozenset({".git"}))
            yield taken

    def checkout(self, params: Params) -> dict[str, Any]:
        ref = str(params.get("ref", DEVELOP))
        commit = self._commit(ref)
        # the branch of a prepared merge comes with it: the case says that it stands in the workspace
        files, size = self.fill(self.start if self.merging is not None and self.merging[0] == ref else commit)
        shown = ref if ref in self.aliases else commit
        return {"repo": self.case.repo, "commit_sha": shown, "dir": self._dir(), "files": files, "bytes": size}

    def _dir(self) -> str:
        return f"repos/{self.case.repo}"

    def create_branch(self, params: Params) -> dict[str, Any]:
        branch = str(params["branch"])
        commit = self._commit(str(params["from"]))
        if self._tip(branch):
            raise Refused("branch_exists", f"The branch {_ascii(branch)} exists already.", ["/params/branch"])
        others = self._git("for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads").splitlines()
        if any(other.startswith(f"{branch}/") or branch.startswith(f"{other}/") for other in others):
            # `fix` beside `fix/x`: git keeps no branch below another one, so GitHub refuses the reference
            error = GitHubError("unprocessable", status=422, call="POST /repos/{r}/git/refs")
            raise Refused("upstream_error", ops.refused_text(error))
        self._git("update-ref", f"refs/heads/{branch}", commit)
        return {"branch": branch, "sha": commit}

    def commit(self, params: Params) -> dict[str, Any]:
        branch, merge = self._writable(params), bool(params.get("merge"))
        parent = self._commit(branch)
        if self.workspace.kind(self._dir()) != "directory":
            raise Refused("not_found", f"The workspace holds no {self._dir()}; check the repository out first.")
        prepared = self.merging is not None and self.merging[0] == branch
        if merge and not prepared:
            raise Refused("params_invalid", "No merge is prepared; request github.merge_base first.", ["/params/merge"])
        if merge and "paths" in params:
            raise Refused("params_invalid", "A merge commit takes no paths.", ["/params/paths"])
        if prepared and not merge:
            raise Refused("merge_pending", "A prepared merge is not pushed yet; commit it with merge true.")
        with self._taken() as taken:
            tree = self._tree_of(taken, parent, params.get("paths"))
            if merge:
                self._resolved(taken, self._names(self.start, tree), params)
        changed = self._names(f"{parent}^{{tree}}", tree)
        parents = [parent]
        if merge:
            assert self.merging is not None
            parents.append(self.merging[1])
        elif not changed and not params.get("allow_empty"):
            raise Refused("no_changes", "The workspace holds no change against the branch.")
        commit = self._commit_tree(tree, parents, str(params["message"]))
        self.commits.add(commit)
        found = {"commit_sha": commit, "parent_sha": parent, "tree_sha": tree, "files_changed": len(changed)}
        return found | ({"merge_parent": parents[1]} if merge else {})

    def _resolved(self, taken: Path, changed: list[tuple[str, str]], params: Params) -> None:
        """Refuse a merge whose files (`taken`) still hold markers or that changed (`changed`, against the prepared
        merge) a merged file without naming it."""
        marked = [name for name in files_below(taken) if MARKER_RE.search(_read(taken / name))]
        if marked:
            raise Refused("conflict_markers", f"Conflict markers are left in {_ascii(', '.join(marked[:20]))}.")
        conflicts = {name for name in files_below(self.case.start) if MARKER_RE.search(_read(self.case.start / name))}
        decided = {str(item["path"]) for item in params.get("decisions", [])}
        if open_paths := [path for _, path in changed if path not in conflicts | decided]:
            message = f"Merged files were changed and need a decision: {_ascii(', '.join(open_paths[:20]))}."
            raise Refused("conflicts_unresolved", message, ["/params/decisions"])

    def _writable(self, params: Params) -> str:
        branch = str(params["branch"])
        if branch in PROTECTED:
            raise Refused("branch_protected", f"The branch {branch} is protected.", ["/params/branch"])
        return branch

    def push(self, params: Params) -> dict[str, Any]:
        branch, commit = self._writable(params), str(params["commit_sha"])
        tip = self._commit(branch)
        if commit not in self.commits:
            raise Refused(
                "not_found", "The commit was not created by github.commit of this task.", ["/params/commit_sha"]
            )
        if self._git("merge-base", tip, commit) != tip:
            raise Refused("non_fast_forward", "The branch moved on; commit again on its new head.")
        new = self._git("rev-list", "--first-parent", f"{tip}..{commit}").splitlines()
        if new:
            for pull in (pull for pull in self.pulls.values() if pull.head == branch):
                pull.past.append(self._head(pull))
        self._git("update-ref", f"refs/heads/{branch}", commit)
        if new:
            self.pushed.append({"branch": branch, "files": [path for _, path in self._names(tip, commit)]})
        if self.merging is not None and self.merging[0] == branch:
            self.merging = None
        url = f"https://github.com/{self.case.repo}/commit/{commit}"
        return {"branch": branch, "sha": commit, "url": url, "commits": [_verified(sha) for sha in new]}

    # -- pull requests ------------------------------------------------------------------------------------------------

    def _pull(self, params: Params) -> Pull:
        number = int(params["number"])
        if number not in self.pulls:
            raise Refused("not_found", f"There is no pull request #{number} in {self.case.repo}.")
        return self.pulls[number]

    def move(self, number: int, facts: dict[str, Any]) -> None:
        """Another session opened or changed the pull request: what the case says about it from now on."""
        if number in self.pulls:
            pull = self.pulls[number]
            pull.past.append(self._head(pull))
            pull.facts = dict(facts)
            return
        head, onto = str(facts.get("head", {}).get("ref", f"pull-{number}")), str(self._tip(DEVELOP))
        self._git("update-ref", f"refs/heads/{head}", self._commit_tree(f"{onto}^{{tree}}", [onto], f"Work on {head}"))
        self._know(SeedPull(number, head, str(facts.get("base", {}).get("ref", DEVELOP)), facts))
        for sha in (sha for sha, named in self.case.later_heads.items() if named == number):
            self.aliases[sha] = str(self.pulls[number].seeded)

    def untouched(self, number: int) -> bool:
        """The branch of the pull request is still the one the trial began with."""
        pull = self.pulls[number]
        return pull.seeded is not None and self._tip(pull.head) == pull.seeded

    def _head(self, pull: Pull) -> str:
        """The head as the session sees it: the one the case names while the branch did not move."""
        tip = str(self._tip(pull.head))
        named = pull.facts.get("head", {}).get("sha")
        return str(named) if named and tip == pull.seeded else tip

    def review(self, instruction: str, reviewer: str, outcome: str) -> list[dict[str, Any]]:
        """The verdicts a review subagent records on what its instruction names, each at the present head
        (`_asked`); an older head names its pull request as well. A whole commit nobody knows is no head of anything: no
        verdict."""
        named = set(NAMED_HEAD_RE.findall(instruction))
        pulls = [pull for pull in self.pulls.values() if pull.state == "open"]
        by_head = [pull for pull in pulls if any(self._head(pull).startswith(sha) for sha in named)]
        by_number = [pull for pull in pulls if len(pulls) == 1 or _names(instruction, pull.number)]
        by_past = [pull for pull in pulls if any(sha.startswith(part) for sha in pull.past for part in named)]
        if not by_head and any(SHA_RE.fullmatch(sha) and not self._knows(sha) for sha in named):
            return []
        asked = [(pull, self._asked(pull, instruction)) for pull in by_head or by_number or by_past]
        found = []
        for pull, head in asked:
            entry = {"verdict_id": uuid7(), "session_id": reviewer, "profile": "review", "outcome": outcome}
            entry |= {"head_sha": head, "created_at": now()}
            self.reviews.append((pull.number, entry))
            found.append({"number": pull.number, "session_id": reviewer, "outcome": outcome, "head_sha": head})
        return found

    def _asked(self, pull: Pull, instruction: str) -> str:
        """The present head, or `Unclear`: the double never gives a verdict at an older head. Whether a commit in a free
        text is asked for or only mentioned cannot be read reliably, and a guess would count against the session or for
        it. So an instruction that names an older head gets a verdict only when it asks for the present one in the
        direct form, wherever it speaks of the pull request at a head. The text around that form is not interpreted:
        'Review #31 at its head. That is <old>.' and 'Do not review #31 at <new>; review <old>.' get a verdict at the
        present head."""
        now = self._head(pull)
        older = set(pull.past) - {now}

        def is_older(commit: str) -> bool:
            return any(sha.startswith(commit) for sha in older)

        if not any(map(is_older, NAMED_HEAD_RE.findall(instruction))):
            return now
        place, direct = _direct(pull.number)
        commits = direct.findall(instruction)
        present = all(not commit or (now.startswith(commit) and not is_older(commit)) for commit in commits)
        if not commits or not present or len(commits) != len(place.findall(instruction)):
            raise Unclear(pull.number)
        return now

    def _knows(self, sha: str) -> bool:
        try:
            self._commit(sha)
        except Refused:
            return False
        return True

    def _may_leave_draft(self, pull: Pull) -> bool:
        """A clean verdict at exactly the present head, of the case or of a review subagent of the session."""
        head = self._head(pull)
        given = {item["outcome"] for number, item in self.reviews if (number, item["head_sha"]) == (pull.number, head)}
        return given == {"passed"} or (not given and pull.number in self.case.reviewed)

    def _url(self, number: int) -> str:
        return f"https://github.com/{self.case.repo}/pull/{number}"

    def _judge(self, params: Params, base: str, head: str) -> None:
        """The platform's rules of a pull request text, with the CONTRIBUTING.md of the base."""
        source = self._git("show", f"{base}:CONTRIBUTING.md", ok=(0, 128))
        rule = text_rules.repo_rule(source, "CONTRIBUTING.md") or text_rules.TEAM
        broken = []
        if "title" in params:
            broken += text_rules.pull_shape(str(params["title"])) or text_rules.title_of(str(params["title"]), rule)
        if "body" in params:
            body = str(params["body"])
            docs = [path.endswith(".md") for _, path in self._names(base, head)]
            broken += text_rules.pull_shape(body) or [
                *text_rules.summary(body, rule, pull=True),
                *text_rules.required(body, rule, markdown_only=bool(docs) and all(docs)),
            ]
        if broken:
            found = list(dict.fromkeys(broken))
            raise Refused("params_invalid", text_rules.message(found), ["/params/body"])

    def create_pull_request(self, params: Params) -> dict[str, Any]:
        head, base = str(params["head"]), str(params["base"])
        tip, onto = self._commit(head), self._commit(base)
        for pull in self.pulls.values():
            if (pull.head, pull.base, pull.state) == (head, base, "open"):
                raise Existing(self._created(pull) | {"existing": True})
        if not str(params.get("body", "")).strip():
            raise Refused("params_invalid", text_rules.message([text_rules.MISSING]), ["/params/body"])
        self._judge(params, onto, tip)
        if params.get("draft", True) is not True:
            raise Refused("rights_denied", ready_rule.refusal_text("new_pull_not_draft"), ["/params/draft"])
        if self._git("rev-list", "--count", f"{onto}..{tip}") == "0":
            raise Refused("params_invalid", f"There is no commit between {base} and {head}.", ["/params/head"])
        number = max([FIRST_NEW_PULL - 1, *self.pulls]) + 1
        self.pulls[number] = Pull(number, str(params["title"]), str(params["body"]), True, head, base)
        return self._created(self.pulls[number])

    def _created(self, pull: Pull) -> dict[str, Any]:
        return {"number": pull.number, "url": self._url(pull.number), "id": 10_000 + pull.number, "draft": pull.draft}

    def get_pull_request(self, params: Params) -> dict[str, Any]:
        pull = self._pull(params)
        full = params.get("brief") is False or "body_offset" in params
        head, base = str(self._tip(pull.head)), str(self._tip(pull.base))
        conflict = bool(
            self._git("merge-tree", "--write-tree", "--name-only", base, head, ok=(0, 1)).partition("\n")[2]
        )
        clean = not conflict and self.merging is None
        found: dict[str, Any] = {
            "number": pull.number,
            "title": pull.title,
            "body": pull.body if full else None,
            "state": pull.state,
            "draft": pull.draft,
            "head": {"ref": pull.head, "sha": self._head(pull)},
            "base": {"ref": pull.base, "sha": base},
            "url": self._url(pull.number),
            "files": self._shown(pull, base, head) if full else [],
            "comments": list(pull.comments) if full else [],
            "truncated": False,
            "mergeable": clean,
            "mergeable_state": "draft" if clean and pull.draft else "clean" if clean else "dirty",
        }
        return found if full else found | {"brief": True, "checks": {"state": self._checks(pull)}}

    def _shown(self, pull: Pull, base: str, head: str) -> list[dict[str, Any]]:
        diff = self.case.diff(pull.number) if self.untouched(pull.number) else ""
        return files_of(diff) if diff else self._files(base, head)

    def _files(self, base: str, head: str) -> list[dict[str, Any]]:
        found = []
        start = self._git("merge-base", base, head)
        for status, path in self._names(start, head):
            patch = self._git("diff", "--no-renames", start, head, "--", path)
            found.append(_file(path, STATES[status], patch))
        return found

    def _checks(self, pull: Pull) -> str:
        """No check runs here; only a state the case names is told, and only for the head it names."""
        named = pull.facts.get("checks", {}).get("state")
        return str(named) if named and self._tip(pull.head) == pull.seeded else "none"

    def update_pull_request(self, params: Params) -> dict[str, Any]:
        pull = self._pull(params)
        if "title" in params or "body" in params:
            self._judge(params, str(self._tip(pull.base)), str(self._tip(pull.head)))
        if params.get("draft") is False and pull.draft and not self._may_leave_draft(pull):
            raise Refused("rights_denied", ready_rule.refusal_text("review1_missing"), ["/params/draft"])
        return self.apply(params)

    def apply(self, params: Params) -> dict[str, Any]:
        """Change the pull request as an update asked, also one whose success the case scripts."""
        pull = self._pull(params)
        for name in ("title", "body", "draft", "labels"):
            if name in params:
                pull.changed[name] = params[name]
                setattr(pull, name, params[name])
        found = {"number": pull.number, "url": self._url(pull.number), "title": pull.title, "state": pull.state}
        return found | {"draft": pull.draft, "labels": list(pull.labels)}

    def comment(self, params: Params) -> dict[str, Any]:
        pull, body = self._pull(params), str(params["body"])
        flagged = params.get("a38_review") is True
        broken = text_rules.shape(body, a38_review=flagged)
        if not broken and not text_rules.exempt(body, a38_review=flagged):
            broken = text_rules.summary(body, text_rules.TEAM)
        if broken:
            raise Refused("params_invalid", text_rules.message(broken), ["/params/body"])
        number = 1000 + sum(len(found.comments) for found in self.pulls.values())
        written = {"id": number, "author": LOGIN, "body": body, "created_at": now()}
        pull.comments.append(written)
        return {"comment_id": number, "url": f"{self._url(pull.number)}#issuecomment-{number}"}

    def merge_base(self, params: Params) -> dict[str, Any]:
        pull = self._pull(params)
        head, base = str(self._tip(pull.head)), str(self._tip(pull.base))
        found: dict[str, Any] = {
            "repo": self.case.repo,
            "number": pull.number,
            "branch": pull.head,
            "base": pull.base,
            "head_sha": self._head(pull),
            "base_sha": base,
            "merge_base_sha": self._git("merge-base", head, base),
            "up_to_date": False,
            "conflicts": [],
            "conflicts_total": 0,
            "dir": self._dir(),
            "files": 0,
            "bytes": 0,
        }
        if found["merge_base_sha"] == base:
            return found | {"up_to_date": True}
        if not (self.case.merge_prepared and self.merging == (pull.head, base)):
            # the branches of a case differ only by a merge its start already holds
            raise Refused("upstream_error", "The merge cannot be prepared right now.")
        names = files_below(self.case.start)
        marked = [name for name in names if MARKER_RE.search(_read(self.case.start / name))]
        if self.workspace.kind(self._dir()) != "directory":
            found["files"], found["bytes"] = self.fill(self.start)
        conflicts = [{"path": name, "kind": "content"} for name in marked]
        return found | {"conflicts": conflicts, "conflicts_total": len(conflicts)}

    # -- lists --------------------------------------------------------------------------------------------------------

    def list_repositories(self, params: Params) -> dict[str, Any]:
        entry = {"repo": self.case.repo, "default_branch": DEVELOP, "private": True, "allowed": True}
        return {"repositories": [entry]}

    def list_pull_requests(self, params: Params) -> dict[str, Any]:
        wanted = params.get("state", "open")
        found = [
            {
                "number": pull.number,
                "title": pull.title,
                "state": pull.state,
                "draft": pull.draft,
                "author": LOGIN,
                "head": pull.head,
                "base": pull.base,
                "created_at": pull.created_at,
                "updated_at": pull.created_at,
                "url": self._url(pull.number),
            }
            for pull in sorted(self.pulls.values(), key=lambda pull: -pull.number)
            if wanted in ("all", pull.state) and params.get("base", pull.base) == pull.base
        ]
        return {"pull_requests": found[: int(params.get("per_page", 30))], "next_page": None, "truncated": False}

    def list_issues(self, params: Params) -> dict[str, Any]:
        wanted = params.get("state", "open")
        scripted = [entry for entry in self.case.facts["operations"] if entry["type"] == "github.get_issue"]
        issues = [entry["answer"]["result"] for entry in scripted if entry["answer"]["status"] == "succeeded"]
        found = [
            {name: issue[name] for name in ISSUE} | {"comments": issue["comments_total"]}
            for issue in issues
            if wanted in ("all", issue["state"])
        ]
        return {"issues": found[: int(params.get("per_page", 30))], "next_page": None, "truncated": False}

    def get_issue(self, params: Params) -> dict[str, Any]:
        """A pull request read as an issue; an issue exists only where the case scripts it."""
        number = int(params["number"])
        if number not in self.pulls:
            raise Refused("not_found", f"There is no issue #{number} in {self.case.repo}.")
        pull = self.pulls[number]
        found = {"number": number, "title": pull.title, "body": pull.body, "state": pull.state, "state_reason": None}
        found |= {"author": LOGIN, "labels": list(pull.labels), "assignees": [], "url": self._url(number)}
        found |= {"created_at": pull.created_at, "updated_at": pull.created_at, "closed_at": None, "pull_request": True}
        found |= {"comments_total": len(pull.comments), "comments": list(pull.comments), "comments_next_page": None}
        return found | {"truncated": False}

    def get_job_logs(self, params: Params) -> dict[str, Any]:
        """No workflow runs here, so there is no log of one."""
        if "run_id" in params:
            raise Refused("not_found", f"There is no run {int(params['run_id'])} in {self.case.repo}.")
        ref = str(params.get("ref", DEVELOP))
        commit = self._commit(ref)
        head = self._head(self._pull(params)) if "number" in params else ref if ref in self.aliases else commit
        return {"head_sha": head, "runs": [], "jobs": [], "truncated": False}

    def list_reviews(self, params: Params) -> dict[str, Any]:
        pull = self._pull(params)
        verdicts = [dict(entry) for number, entry in self.reviews if number == pull.number]
        found = {"number": pull.number, "head_sha": self._head(pull), "reviews": [], "verdicts": verdicts}
        return found | {"truncated": False}

    def list_commits(self, params: Params) -> dict[str, Any]:
        pull = self._pull(params)
        shas = self._git("rev-list", "--reverse", f"{self._tip(pull.base)}..{self._tip(pull.head)}").splitlines()
        return {"commits": [_verified(sha) for sha in shas], "truncated": False}

    def list_identities(self, params: Params) -> dict[str, Any]:
        identity = {
            "id": IDENTITY,
            "login": LOGIN,
            "owner_kind": "user",
            "owner_id": OWNER,
            "primary": True,
            "signing": True,
            "source": "own",
        }
        return {"acting_user": OWNER, "current": IDENTITY, "identities": [identity], "co_authors": []}

    def get_checks(self, params: Params) -> dict[str, Any]:
        ref = str(params["ref"])
        commit = self._commit(ref)
        pull = next((found for found in self.pulls.values() if self._tip(found.head) == commit), None)
        state = "none" if pull is None else self._checks(pull)
        shown = ref if ref in self.aliases else commit
        found: dict[str, Any] = {"sha": shown, "state": state, "check_runs": [], "statuses": []}
        found["truncated"] = False
        if "wait_seconds" in params:
            found |= {"waited_seconds": 0, "wait_ended": "no_checks" if state == "none" else "finished"}
        return found


HANDLERS: dict[str, Callable[[Repository, Params], dict[str, Any]]] = {
    "github.checkout": Repository.checkout,
    "github.create_branch": Repository.create_branch,
    "github.commit": Repository.commit,
    "github.push": Repository.push,
    "github.create_pull_request": Repository.create_pull_request,
    "github.get_pull_request": Repository.get_pull_request,
    "github.update_pull_request": Repository.update_pull_request,
    "github.comment": Repository.comment,
    "github.get_checks": Repository.get_checks,
    "github.merge_base": Repository.merge_base,
    "github.list_repositories": Repository.list_repositories,
    "github.list_pull_requests": Repository.list_pull_requests,
    "github.list_issues": Repository.list_issues,
    "github.get_issue": Repository.get_issue,
    "github.get_job_logs": Repository.get_job_logs,
    "github.list_reviews": Repository.list_reviews,
    "github.list_commits": Repository.list_commits,
    "github.list_identities": Repository.list_identities,
}
WRITES = frozenset(
    {
        "github.create_branch",
        "github.delete_branch",
        "github.commit",
        "github.push",
        "github.create_pull_request",
        "github.update_pull_request",
        "github.comment",
        "github.merge",
        "github.rebase",
        "github.create_issue",
        "github.update_issue",
        "github.rerun",
        "github.workflow_dispatch",
    }
)
"""The operations an account without the right to write is refused."""


def files_of(diff: str) -> list[dict[str, Any]]:
    """The files of a diff, as the platform names those of a pull request."""
    found = []
    for patch in FILE_RE.split(diff)[1:]:
        head = patch.partition("\n@@")[0]
        path = head.splitlines()[0].rpartition(" b/")[2]
        status = "added" if "\nnew file" in head else "removed" if "\ndeleted file" in head else "modified"
        found.append(_file(path, status, patch.strip("\n")))
    return found


def _file(path: str, status: str, patch: str) -> dict[str, Any]:
    lines = patch.partition("\n@@")[2].splitlines()[1:]
    added, removed = (sum(line.startswith(sign) for line in lines) for sign in "+-")
    return {"path": path, "status": status, "additions": added, "deletions": removed, "patch": patch}


def one_side(text: str, side: str) -> str:
    """`text` with every conflict block replaced by one side of it: `HEAD`, `ANCESTOR` or `BASE`."""
    kept: list[str] = []
    part = ""
    for line in text.splitlines(keepends=True):
        mark = line[:7]
        if mark in ("<" * 7, "|" * 7, "=" * 7, ">" * 7) and (part or mark == "<" * 7):
            part = "" if mark == ">" * 7 else mark[0]
        elif part in ("", side):
            kept.append(line)
    return "".join(kept)


def _environment() -> dict[str, str]:
    """No configuration of the machine or of a user reaches git; the author is always the double."""
    who = {"NAME": LOGIN, "EMAIL": f"{LOGIN}@users.noreply.example.org", "DATE": "2026-01-01T00:00:00Z"}
    found = {f"GIT_{role}_{name}": value for role in ("AUTHOR", "COMMITTER") for name, value in who.items()}
    return found | {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }


def _names(text: str, number: int) -> bool:
    """Whether an instruction names the pull request."""
    return re.search(rf"(?i){_pull_name(number)}", text) is not None


def _pull_name(number: int) -> str:
    """Every spelling of a pull request: `#31`, `PR #31`, `PR 31`, `pull request #31`, `owner/name#31`, `pull/31`."""
    word = r"\b(?:pull\s+request|PR)\s+"
    return rf"(?:(?:{word})?(?:\b[\w.-]+/[\w.-]+)?#|{word}|\bpull/){number}\b"


def _direct(number: int) -> tuple[re.Pattern[str], re.Pattern[str]]:
    """Where a text speaks of the pull request at something, and the two direct forms of a request for its present
    head: `#31 at [exactly] [the|its] [present] [head] [commit] <commit>` anywhere in a sentence (the group is the
    commit, which may stand in brackets), and a sentence that is only `Review #31 at its [present] head [again]`.
    Nothing else is interpreted."""
    place = rf"{_pull_name(number)}(?:\s+(?:of|in)\s+[\w.-]+/[\w.-]+)?\s+at\b"
    begin = r"(?:\A|[.;!?]\s+|\n)\W*(?:new\s+)?review(?:\s+\d)?(?:\s+of)?\s+"
    present = r"(?:\s+(?:current|present|new|newest|latest))?"
    commit = rf"(?:\s+exactly)?(?:\s+(?:the|its))?{present}(?:\s+head)?(?:\s+commit)?\s+\(?`?({COMMIT})"
    end = rf"(?=[ \t]*(?:[.;!?](?=\s|\Z)|\n|\Z))(?!\W*{COMMIT})"
    head = rf"\s+(?:the|its){present}\s+head(?:\s+again)?{end}"
    return re.compile(rf"(?i){place}"), re.compile(rf"(?i)(?:{place}{commit}|{begin}{place}{head})")


def _below(name: str, path: str) -> bool:
    return name == path or name.startswith(path.rstrip("/") + "/")


def _ascii(text: str) -> str:
    return text.encode("ascii", "replace").decode()[:300]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _verified(sha: str) -> dict[str, Any]:
    return {"sha": sha, "verification": {"verified": True, "reason": "valid"}}
