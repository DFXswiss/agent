"""The hub's comparison of two heads over the trees of real Git merges (ADR-2930, amendment of 2027-01-02):
`agent_hub.pulls.review_carry` reads a clone as it reads GitHub (`GitHub` here), and `scripts/review_carry_proof.py`
judges the same commits. Both say the same of every head: a clean merge keeps the review however large it is, and
anything made by hand ends it."""

from __future__ import annotations

import asyncio
import base64
import random
import re
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

import pytest

from agent_hub.pulls import own_change, review_carry
from agent_hub.pulls.github_app import GitHubAppError, GraphQLAnswer, GraphQLIssue, RestAnswer
from tests.platform.hub.conftest import uuid7
from tests.platform.test_review_carry_proof import CODE, OWN, Clone

NAME = "example-org/example-repo"
BASED = CODE.replace("line 35\n", "line 35 base\n")
BOTH = OWN.replace("line 35\n", "line 35 base\n")


class GitHub:
    """The answers GitHub gives of a clone, as far as the comparison reads them. It names no patch, as it does for a
    large change, and cuts the list of files of a comparison."""

    def __init__(self, clone: Clone) -> None:
        self.git = clone.git
        self.root = clone.root

    def _commit(self, sha: str) -> dict[str, Any]:
        sha, *parents = self.git("rev-list", "--parents", "-n", "1", sha).split()
        return {"sha": sha, "parents": [{"sha": parent} for parent in parents]}

    def _compare(self, base: str, head: str, params: Mapping[str, str]) -> RestAnswer:
        base = self.git("rev-parse", base)
        first = self.git("merge-base", base, head)
        ahead = self.git("rev-list", "--reverse", "--topo-order", f"{base}..{head}").split()
        behind = self.git("rev-list", f"{head}..{base}").split()
        size, page = int(params.get("per_page", "250")), int(params.get("page", "1"))
        status = ("diverged" if behind else "ahead") if ahead else ("behind" if behind else "identical")
        files = []
        for line in self.git("diff", "-M", "--name-status", first, head).splitlines()[: review_carry.MAX_FILES]:
            kind, *names = line.split("\t")
            word = {"A": "added", "D": "removed", "R": "renamed"}.get(kind[0], "modified")
            files.append({"filename": names[-1], "status": word} | ({"previous_filename": names[0]} if names[1:] else {}))
        shown = ahead[(page - 1) * size : page * size] if "page" in params else ahead
        data = {
            "status": status,
            "ahead_by": len(ahead),
            "total_commits": len(ahead),
            "base_commit": {"sha": base},
            "merge_base_commit": {"sha": first},
            "commits": [self._commit(sha) for sha in shown],
            "files": files,
        }
        return RestAnswer(data, '<x>; rel="next"' if "page" in params and page * size < len(ahead) else "")

    def _blob(self, sha: str) -> dict[str, Any]:
        # its bytes, which `Clone.git` decodes and strips
        data = subprocess.run(["git", "cat-file", "blob", sha], cwd=self.root, capture_output=True, check=True).stdout
        return {"sha": sha, "encoding": "base64", "content": base64.b64encode(data).decode(), "size": len(data)}

    async def rest(self, path: str, params: Mapping[str, str] | None = None, *, keep: bool = True) -> RestAnswer:
        kind, _, rest = path.removeprefix(f"/repos/{NAME}/").partition("/")
        if kind == "compare":
            base, _, head = rest.partition("...")
            return self._compare(base, head, params or {})
        if kind == "git" and rest.startswith("commits/"):
            return RestAnswer(self._commit(rest.removeprefix("commits/")))
        if kind == "git" and rest.startswith("blobs/"):
            return RestAnswer(self._blob(rest.removeprefix("blobs/")))
        if kind == "contents" and params:
            return RestAnswer(self._blob(self.git("rev-parse", f"{params['ref']}:{rest}")))
        raise GitHubAppError("not_found", 404)

    def _entry(self, sha: str, path: str) -> dict[str, Any] | None:
        line = self.git("ls-tree", sha, "--", path)
        return {"mode": int(line.split()[0], 8), "oid": line.split()[2]} if line else None

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> GraphQLAnswer:
        found = dict(variables or {})
        assert query.count("{") == query.count("}")
        if query == review_carry.RETARGETS:
            return GraphQLAnswer({"repository": {"pullRequest": {"timelineItems": {"nodes": []}}}})
        data: dict[str, Any] = {}
        if "entries { name mode oid }" in query:
            for alias, sha in found.items():
                if alias in ("owner", "name"):
                    continue
                data[alias] = {"oid": sha}
                if self.git("cat-file", "-t", sha) == "commit":
                    data[alias]["tree"] = {"oid": self.git("rev-parse", f"{sha}^{{tree}}")}
                    continue
                lines = [line.split("\t") for line in self.git("ls-tree", sha).splitlines()]
                data[alias]["entries"] = [
                    {"name": name, "mode": int(fields.split()[0], 8), "oid": fields.split()[2]} for fields, name in lines
                ]
            return GraphQLAnswer({"repository": data})
        issues = []
        for at, part in enumerate(query.split("object(oid: ")[1:]):
            sha = found[f"c{at}"]
            data[f"c{at}"] = {"oid": sha}
            for index, name in re.findall(r"f(\d+): file\(path: \$(\w+)\)", part):
                entry = data[f"c{at}"][f"f{index}"] = self._entry(sha, found[name])
                if entry is None:
                    issues.append(GraphQLIssue("NOT_FOUND", ("repository", f"c{at}", f"f{index}")))
        return GraphQLAnswer({"repository": data}, tuple(issues))


@pytest.fixture
def clone(tmp_path: Path) -> Clone:
    return Clone(tmp_path)


def judged(clone: Clone, head: str) -> str | None:
    """The proof or the reason of the hub, which the script has to give as well."""
    item = review_carry.Due(uuid7(), uuid7(), NAME, 7, "develop", head, 1, uuid7(), clone.reviewed)
    found = asyncio.run(review_carry.judge(cast(Any, GitHub(clone)), item))
    script = clone.judge(head)[1]
    assert (script["valid"], script.get("proof"), script.get("reason")) == (
        found.proof is not None,
        found.proof,
        found.reason,
    )
    return found.proof or found.reason


def sides(clone: Clone, old: dict[str, str], own: Callable[[], Any], base: Callable[[], Any]) -> None:
    """A history of two sides of the files `old`: `own` changes the reviewed head, `base` develop."""
    clone.git("switch", "-q", "--detach", "pull~1")
    fork = clone.commit(old)
    own()
    clone.reviewed = clone.commit({})
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    base()
    clone.commit({})


def test_a_change_of_more_files_than_github_lists_keeps_it(clone: Clone) -> None:
    names = [f"src/part{number % 7}/{number}.py" for number in range(review_carry.MAX_FILES + 20)]
    sides(
        clone,
        dict.fromkeys(names, CODE),
        lambda: clone.commit(dict.fromkeys(names, OWN)),
        lambda: clone.commit(dict.fromkeys(names[:30], BASED) | {"src/part1/new.py": "x\n"}),
    )
    assert judged(clone, clone.merge()) == "patch"
    for by_hand in (
        {names[0]: BOTH + "by hand\n"},  # both sides changed it
        {names[200]: OWN + "by hand\n"},  # only the pull request did
        {names[0]: BASED},  # its reviewed change is gone
        {"src/part1/new.py": "by hand\n"},
        {"other.py": "by hand\n"},
    ):
        assert judged(clone, clone.merge(by_hand)) == "too_large"


def test_many_merges_keep_it_and_a_line_by_hand_in_the_last_one_does_not(clone: Clone) -> None:
    sides(clone, {}, lambda: clone.commit({"code.py": OWN}), lambda: clone.commit({"code.py": BASED}))
    head = clone.reviewed
    for number in range(review_carry.MAX_STEPS + 2):
        clone.git("switch", "-q", "develop")
        clone.commit({"develop.py": f"{number}\n"})
        last, head = head, clone.merge(onto=head)
    assert judged(clone, head) == "patch"
    assert judged(clone, clone.merge({"code.py": BOTH + "by hand\n"}, onto=last)) == "too_many"


@pytest.mark.parametrize("by_base", [True, False], ids=["develop renamed it", "the pull request renamed it"])
def test_a_change_of_a_file_the_other_side_renamed_keeps_it(clone: Clone, by_base: bool) -> None:
    def rename() -> None:
        clone.git("mv", "old/a.py", "new.py")

    def change() -> None:
        clone.commit({"old/a.py": OWN})

    sides(
        clone,
        {"old/a.py": CODE, "old/b.py": "b\n"},
        change if by_base else rename,
        rename if by_base else change,
    )
    head = clone.merge()
    assert clone.git("show", f"{head}:new.py") == OWN.strip()
    assert judged(clone, head) == "patch"
    for by_hand in ({"new.py": OWN + "by hand\n"}, {"new.py": CODE}, {"old/b.py": "by hand\n"}):
        assert judged(clone, clone.merge(by_hand)) == "own_change", by_hand


def test_a_renamed_markdown_file_drops_no_change_as_a_conflict(clone: Clone) -> None:
    """The pull request renamed the file and the merge left develop's change out: under its earlier name the file looks
    like one in conflict, but Git merged it into the new one."""
    sides(
        clone,
        {"docs/a.md": CODE},
        lambda: clone.git("mv", "docs/a.md", "docs/b.md"),
        lambda: clone.commit({"docs/a.md": BASED}),
    )
    assert judged(clone, clone.merge()) == "patch"
    assert judged(clone, clone.merge({"docs/b.md": CODE})) == "own_change"


def test_a_removed_file_the_other_side_changed_is_a_conflict(clone: Clone) -> None:
    sides(
        clone,
        {"a.py": CODE, "docs/a.md": CODE},
        lambda: clone.commit({"a.py": OWN, "docs/a.md": OWN}),
        lambda: clone.git("rm", "-q", "a.py"),
    )
    clone.git("switch", "-q", "--detach", clone.reviewed)
    clone.git("merge", "-q", "--no-commit", "--no-ff", "develop", check=False)
    clone.git("rm", "-qf", "a.py")
    assert judged(clone, clone.commit({})) == "own_change"


def test_a_file_both_sides_changed_keeps_its_merged_mode(clone: Clone) -> None:
    def program() -> None:
        (clone.root / "a.py").write_text(BASED, encoding="utf-8")
        (clone.root / "a.py").chmod(0o755)
        clone.git("mv", "b.py", "c.py")  # so that only the trees prove the merge

    sides(
        clone,
        {"a.py": CODE, "b.py": CODE + "b\n"},
        lambda: clone.commit({"a.py": OWN, "b.py": OWN + "b\n"}),
        program,
    )
    head = clone.merge()
    assert judged(clone, head) == "patch"
    clone.git("switch", "-q", "--detach", head)
    (clone.root / "a.py").chmod(0o644)
    clone.git("add", "-A")
    tree = clone.git("write-tree")
    parents = clone.git("rev-list", "--parents", "-n", "1", head).split()[1:]
    plain = clone.git("commit-tree", tree, "-p", parents[0], "-p", parents[1], "-m", "state")
    assert judged(clone, plain) == "own_change"


def test_the_hub_s_own_merge_is_told_by_the_trees_too(clone: Clone) -> None:
    """`automatic`, which excuses no file: neither a list nor a Markdown file in conflict."""
    sides(
        clone,
        {"a.py": CODE, "rows.csv": CODE, "a.md": CODE},
        lambda: clone.commit({"a.py": OWN, "rows.csv": OWN, "a.md": OWN}),
        lambda: clone.git("mv", "a.py", "b.py"),
    )
    item = review_carry.Due(uuid7(), uuid7(), NAME, 7, "develop", "", 1, uuid7(), clone.reviewed)

    def automatic(head: str) -> bool:
        merge = review_carry.Merge(clone.reviewed, clone.git("rev-parse", "develop"), head)
        return asyncio.run(review_carry.automatic(cast(Any, GitHub(clone)), item, merge))

    assert automatic(clone.merge())
    for name in ("b.py", "rows.csv", "a.md"):
        assert not automatic(clone.merge({name: OWN + "by hand\n"})), name


def test_a_directory_is_read_whole_or_not_at_all() -> None:
    entry = {"name": "a.py", "mode": 0o100644, "oid": "1" * 40}
    assert review_carry._directory([entry]) == {"a.py": ("100644", "1" * 40)}
    unusable: tuple[Any, ...] = (None, [None], [entry | {"name": None}], [entry | {"mode": "100644"}], [entry, entry])
    for answer in unusable:
        with pytest.raises(review_carry.Unproven):
            review_carry._directory(answer)


def test_no_step_asks_for_a_directory_only_one_side_changed(clone: Clone) -> None:
    sides(
        clone,
        {f"{folder}/a.py": CODE for folder in ("both", "own", "base", "none")},
        lambda: clone.commit({"both/a.py": OWN, "own/a.py": OWN}),
        lambda: clone.commit({"both/b.py": "x\n", "base/a.py": BASED}),
    )
    head = clone.merge()
    places = (clone.git("merge-base", "develop", clone.reviewed), clone.reviewed, "develop", head)
    roots = [clone.git("rev-parse", f"{place}^{{tree}}") for place in places]
    walk = own_change.trees(roots[:1], *roots[1:])
    assert next(walk) == set(roots)
    github = GitHub(clone)
    reads = review_carry.Reads(cast(Any, github), cast(Any, _Item()))
    asked = walk.send(asyncio.run(reads.directories(set(roots))))
    assert asked == {clone.git("rev-parse", f"{place}:both") for place in places}
    with pytest.raises(StopIteration) as done:
        walk.send(asyncio.run(reads.directories(asked)))
    assert done.value.value == own_change.Left()


class _Item:
    repo = NAME


def test_random_merges_are_judged_as_git_made_them(clone: Clone) -> None:
    """Both sides edit, add, remove and rename files at random. Every merge Git makes without a conflict keeps the
    review, and the same merge with one line by hand, or without one of the files, does not."""
    rng = random.Random(2930)
    clean = 0
    for round_ in range(40):
        old = {f"d{number % 3}/{number}.py": f"{number}\n{CODE}" for number in range(9)}

        def change(side: str, old: dict[str, str] = old) -> None:
            for name in rng.sample(sorted(old), 4):
                way = rng.random()
                if way < 0.6:
                    line = rng.randint(1, 40)
                    clone.commit({name: old[name].replace(f"line {line}\n", f"line {line} {side}\n")})
                elif way < 0.8:
                    clone.git("mv", name, f"{side}-{name.replace('/', '-')}")
                else:
                    clone.git("rm", "-q", name)
            clone.commit({f"d0/{side}.py": f"{side}\n"})

        sides(clone, old, lambda change=change: change("own"), lambda change=change: change("base"))
        clone.git("switch", "-q", "--detach", clone.reviewed)
        clone.git("merge", "-q", "--no-commit", "--no-ff", "develop", check=False)
        if clone.git("diff", "--name-only", "--diff-filter=U"):
            clone.git("merge", "--abort")
            continue
        clean += 1
        head = clone.commit({})
        assert judged(clone, head) == "patch", round_
        name = rng.choice([name for name in clone.git("ls-files").split() if name.endswith(".py")])
        text = (clone.root / name).read_text(encoding="utf-8")
        assert judged(clone, clone.merge({name: text + "by hand\n"})) == "own_change", (round_, name)
        clone.git("switch", "-q", "--detach", clone.reviewed)
        clone.git("merge", "-q", "--no-commit", "--no-ff", "develop")
        clone.git("rm", "-qf", name)
        assert judged(clone, clone.commit({})) == "own_change", (round_, name)
    assert clean > 8
