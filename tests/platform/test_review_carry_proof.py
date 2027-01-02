"""`scripts/review_carry_proof.py` (ADR-2930, ADR-3588): the hub's comparison of two heads, made in a clone. Each case
is a history of its own: a pull request that renewed a row of a list, added a Markdown entry and changed a line of code,
and a develop that renewed another row and changed other lines of the code, so a merge of it conflicts in the list."""

from __future__ import annotations

import importlib.util
import json
import os
import random
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_hub.pulls import own_change, review_carry
from tests.platform.conftest import REPO_ROOT
from tests.platform.hub.pulls.github_double import blob_id
from tests.platform.hub.pulls.markdown_merges import MERGES

SCRIPT = REPO_ROOT / "scripts" / "review_carry_proof.py"
LIST, SPEC = "docs/platform/test-results.csv", "docs/platform/spec/03-api.md"
CODE = "".join(f"line {number}\n" for number in range(1, 41))


def rows(a: int, b: int) -> str:
    return "test,last_run,duration_seconds,cpu_cores,result,ignored_until\n" + "".join(
        f"\n{name},2026-12-{day:02d}T10:00:00Z,1.000,1,pass,\n" for name, day in (("a", a), ("b", b))
    )


def spec(*entries: str) -> str:
    return "# API\n\n" + "".join(f"- {entry}\n" for entry in ("one", "two", *entries))


OWN = CODE.replace("line 5\n", "line 5 own\n")
MERGED = {
    "code.py": "top\n" + OWN.replace("line 35\n", "line 35 base\n"),
    LIST: rows(10, 12),
    SPEC: spec("own"),
}
"""What a merge of develop into the pull request makes of the files when it keeps both sides."""


class Clone:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.git("init", "-q", "-b", "develop")
        fork = self.commit({"code.py": CODE, LIST: rows(1, 1), SPEC: spec()})
        self.git("switch", "-qc", "pull")
        self.reviewed = self.commit({"code.py": OWN, LIST: rows(10, 1), SPEC: spec("own")})
        self.git("switch", "-q", "--detach", fork)
        self.git("switch", "-qC", "develop")
        base = "top\n" + CODE.replace("line 35\n", "line 35 base\n")
        self.commit({"code.py": base, LIST: rows(1, 12)})

    def git(self, *arguments: str, check: bool = True) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
        done = subprocess.run(
            ["git", *identity, *arguments], cwd=self.root, env=env, capture_output=True, text=True, check=check
        )
        return done.stdout.strip()

    def commit(self, files: dict[str, str]) -> str:
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "state")
        return self.git("rev-parse", "HEAD")

    def merge(self, files: dict[str, str] | None = None, *, onto: str = "", other: str = "develop") -> str:
        """The merge of `other` into the reviewed head (or `onto`), with these files as its result."""
        self.git("switch", "-q", "--detach", onto or self.reviewed)
        self.git("merge", "-q", "--no-commit", "--no-ff", other, check=False)
        return self.commit(files or {})

    def judge(self, head: str, *more: str) -> tuple[int, dict[str, Any]]:
        done = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), self.reviewed, head, "--base", "develop", *more],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, json.loads(done.stdout) if done.stdout else {"error": done.stderr}


@pytest.fixture
def clone(tmp_path: Path) -> Clone:
    return Clone(tmp_path)


def test_a_merge_that_keeps_both_sides_keeps_the_review(clone: Clone) -> None:
    head = clone.merge(MERGED)
    code, found = clone.judge(head)
    assert (code, found["valid"], found["proof"], found["kept"]) == (0, True, "lists", [LIST])
    # a second take-in is compared with the reviewed head as well, and any rows may stand in the list
    clone.git("switch", "-q", "develop")
    clone.commit({LIST: rows(20, 12), "new.py": "x\n"})
    for resolved in (rows(20, 12), rows(10, 12), "other\n"):
        assert clone.judge(clone.merge({LIST: resolved}, onto=head))[0] == 0


def test_a_merge_without_a_conflict_is_the_same_patch(clone: Clone) -> None:
    clone.git("switch", "-q", "--detach", "pull~1")
    clone.git("switch", "-qC", "develop")
    clone.commit({"code.py": "top\n" + CODE, "logo.bin": "\0develop"})
    code, found = clone.judge(clone.merge())
    assert (code, found["proof"], found["kept"]) == (0, "patch", [])


@pytest.mark.parametrize(
    ("files", "changed"),
    [
        ({"code.py": MERGED["code.py"].replace("5 own", "5 other")}, "code.py"),
        ({"code.py": MERGED["code.py"] + "extra\n"}, "code.py"),
        ({"extra.py": "x\n"}, "extra.py"),
        ({SPEC: spec()}, SPEC),
        ({SPEC: "# API\n- own\n\n- one\n- two\n"}, SPEC),
    ],
)
def test_every_other_result_of_the_merge_voids_it(clone: Clone, files: dict[str, str], changed: str) -> None:
    code, found = clone.judge(clone.merge(MERGED | files))
    assert (code, found["reason"], found["files"]) == (1, "own_change", [changed])


def test_a_conflict_in_any_csv_file_keeps_the_review_whatever_its_rows_say(clone: Clone) -> None:
    """A file no list of the platform names: both sides changed the same row, so Git leaves a conflict."""
    name, head = "docs/values.csv", "name,value\n"
    clone.git("switch", "-q", "--detach", "pull~1")
    fork = clone.commit({name: head + "a,1\nb,1\n"})
    clone.reviewed = clone.commit({name: head + "a,2\nb,1\n", "code.py": OWN})
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    clone.commit({name: head + "a,3\nb,4\n"})
    for row in ("a,2", "a,3", "a,5"):
        found = clone.judge(clone.merge({name: f"{head}{row}\nb,4\n"}))[1]
        assert (row, found["valid"]) == (row, True)
    assert clone.judge(clone.merge({name: head + "a,2\nb,4\n", "code.py": OWN + "by hand\n"}))[1]["files"] == [
        "code.py"
    ]


@pytest.mark.parametrize("text", ["x\n", ""], ids=["a line", "empty"])
def test_an_entry_both_sides_removed_or_one_brought_back_keeps_the_review(clone: Clone, text: str) -> None:
    name = "docs/platform/test-results/20261227T080000Z-0011aabb.csv"
    clone.git("switch", "-q", "--detach", "pull~1")
    fork = clone.commit({name: text})
    clone.git("rm", "-q", name)
    clone.reviewed = clone.commit({"code.py": OWN})
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    clone.commit({"new.py": "x\n"})
    assert clone.judge(clone.merge())[1]["valid"] is True
    assert clone.judge(clone.merge({name: text}))[1]["kept"] == [name]
    clone.git("switch", "-q", "develop")
    clone.git("rm", "-q", name)
    clone.commit({})
    assert clone.judge(clone.merge())[1]["valid"] is True


def test_a_markdown_conflict_keeps_it_and_an_edit_beside_it_does_not(clone: Clone) -> None:
    other = "docs/other.md"
    clone.git("switch", "-q", "develop")
    clone.commit({SPEC: spec("base"), other: "# Other\n"})
    for text in (spec("base", "own"), spec("own"), spec("base"), "# Rewritten\n"):
        code, found = clone.judge(clone.merge(MERGED | {SPEC: text}))
        assert (code, found["proof"], found["kept"]) == (0, "lists", sorted([LIST, SPEC]))
    found = clone.judge(clone.merge(MERGED | {SPEC: spec("base", "own"), other: "# Edited\n"}))[1]
    assert (found["reason"], found["files"]) == ("own_change", [other])


def test_a_markdown_file_one_side_removed_is_in_conflict_but_a_renamed_one_is_not(clone: Clone) -> None:
    text = "".join(f"- entry {number}\n" for number in range(20))
    clone.git("switch", "-q", "--detach", "pull~1")
    fork = clone.commit({"docs/a.md": text})
    clone.reviewed = clone.commit({"docs/a.md": text + "- own\n", "code.py": OWN})
    for rename in (False, True):
        clone.git("switch", "-q", "--detach", fork)
        clone.git("switch", "-qC", "develop")
        clone.git(*(("mv", "docs/a.md", "docs/b.md") if rename else ("rm", "-q", "docs/a.md")))
        clone.commit({})
        clone.git("switch", "-q", "--detach", clone.reviewed)
        clone.git("merge", "-q", "--no-commit", "--no-ff", "develop", check=False)
        if rename:  # Git put the change into the new name without a conflict; the merge drops it by hand
            clone.git("checkout", "-q", "develop", "--", "docs/b.md")
        else:
            clone.git("rm", "-qf", "docs/a.md")
        assert clone.judge(clone.commit({}))[1]["valid"] is not rename


def test_a_program_moved_over_a_markdown_file_in_conflict_voids_it(clone: Clone) -> None:
    """Develop removed the file the pull request changed, and the merge resolves that with a moved program (R100)."""
    program = "".join(f"step {number}\n" for number in range(20))
    clone.git("switch", "-q", "--detach", "pull~1")
    fork = clone.commit({"x.md": "- a\n- b\n", "important.py": program})
    clone.reviewed = clone.commit({"x.md": "- a\n- b own\n"})
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    clone.git("rm", "-q", "x.md")
    clone.commit({})
    assert clone.judge(clone.merge({"x.md": "- resolved\n"}))[1]["kept"] == ["x.md"]
    clone.git("switch", "-q", "--detach", clone.reviewed)
    clone.git("merge", "-q", "--no-commit", "--no-ff", "develop", check=False)
    clone.git("rm", "-qf", "x.md", check=False)
    clone.git("mv", "important.py", "x.md")
    head = clone.commit({})
    assert clone.git("diff", "-M", "--name-status", "develop", head).startswith("R100")
    found = clone.judge(head)[1]
    assert (found["reason"], found["files"]) == ("own_change", ["important.py"])


def test_a_conflict_of_one_merge_excuses_no_edit_in_another_one(clone: Clone) -> None:
    clone.git("switch", "-q", "develop")
    clone.commit({SPEC: spec("base")})
    resolved = clone.merge(MERGED | {SPEC: spec("own", "base")})
    clone.git("switch", "-q", "develop")
    clone.commit({"new.py": "x\n"})
    assert clone.judge(clone.merge(onto=resolved))[1]["kept"] == sorted([LIST, SPEC])
    found = clone.judge(clone.merge({SPEC: spec("own", "base", "by hand")}, onto=resolved))[1]
    assert (found["reason"], found["files"]) == ("own_change", [SPEC])
    # a commit of only CSV files between the two merges changes nothing of it
    clone.git("switch", "-q", "--detach", resolved)
    pushed = clone.commit({ENTRY: "a\n"})
    assert clone.judge(clone.merge(onto=pushed))[1]["valid"] is True
    assert clone.judge(clone.merge({SPEC: spec("own", "by hand")}, onto=pushed))[1]["files"] == [SPEC]
    # an edit of the first merge counts, also when the second one takes it back
    edited = clone.merge(MERGED | {SPEC: spec("own", "base"), "code.py": MERGED["code.py"] + "by hand\n"})
    clone.git("switch", "-q", "develop")
    clone.commit({"new.py": "y\n"})
    assert clone.judge(clone.merge({"code.py": MERGED["code.py"]}, onto=edited))[1]["files"] == ["code.py"]


@pytest.mark.parametrize("name", MERGES)
def test_a_markdown_file_with_repeated_lines_is_in_conflict_where_git_says_so(clone: Clone, name: str) -> None:
    old, own, new, conflict = MERGES[name]
    text = "docs/text.md"
    clone.git("switch", "-q", "--detach", "pull~1")
    fork = clone.commit({text: old})
    clone.reviewed = clone.commit({text: own})
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    clone.commit({text: new})
    assert in_conflict(clone, clone.reviewed) == ({text} if conflict else set())
    clone.git("merge", "--abort", check=False)
    code, found = clone.judge(clone.merge({text: "written by hand\n"}))
    assert (code, found.get("proof"), found.get("reason")) == (
        (0, "lists", None) if conflict else (1, None, "own_change")
    )


def test_a_merge_with_two_merge_bases_keeps_it_unless_a_line_is_by_hand(clone: Clone) -> None:
    """Develop took a commit of the pull request itself in, and the pull request develop. The hub reads the same from
    the numbers of commits its head is ahead by (`Reads.one_base`), and the trees of both bases decide."""
    first, base = clone.reviewed, clone.git("rev-parse", "develop")
    clone.git("switch", "-q", "develop")
    clone.git("merge", "-q", "--no-ff", "--no-commit", first, check=False)
    clone.commit(MERGED)
    clone.reviewed = clone.merge(MERGED, onto=first, other=base)
    assert set(clone.git("merge-base", "--all", "develop", clone.reviewed).split()) == {first, base}
    ahead = [clone.git("rev-list", "--count", f"{place}..{clone.reviewed}") for place in ("develop", first, base)]
    assert ahead[0] not in ahead[1:]
    clone.git("switch", "-q", "develop")
    clone.commit({"new.py": "x\n"})
    clone.reviewed = clone.merge({"own.py": "x\n"}, onto=clone.reviewed, other=base)  # the change that is left
    assert clone.judge(clone.merge())[1]["valid"] is True
    for files in ({"code.py": MERGED["code.py"] + "by hand\n"}, {"new.py": "by hand\n"}, {"own.py": ""}):
        code, found = clone.judge(clone.merge(files))
        assert (code, found["reason"]) == (1, "unreadable")


def test_the_script_judges_the_place_by_the_whole_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """A patch with one place that does not make the file of each head is left to its texts, as in the hub."""
    spec = importlib.util.spec_from_file_location("review_carry_proof", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    base, head = "top\na\nb\n", "top\na\nc whole\n"
    monkeypatch.setattr(script, "content", lambda place, name: base)
    monkeypatch.setattr(script, "settled", lambda file, places, work: "judged by its texts")
    entries = tuple(("100644", blob_id(text)) for text in (base, head, base, head))
    for last, proofs in (("c whole", {}), ("c", {"a.py": "judged by its texts"})):
        file = script.own_change.File("a.py", "modified", None, f"@@ -1,3 +1,3 @@\n top\n a\n-b\n+{last}")
        found = script.own_change.Difference((), (), (file,))
        assert script.own_change.placed(file, base, base) is True
        work = script.own_change.budget()
        assert script.proven(found, ("1", "2", "3", "4"), {"a.py": entries}, work) == proofs


def lined(count: int, *, own: str = "", base: str = "") -> str:
    """A text of `count` lines whose sides each replace all of them but the first and the last."""
    return "".join(
        f"{at} {own or base}\n" if (own or base) and 0 < at < count - 1 else f"{at}\n" for at in range(count)
    )


@pytest.mark.parametrize("lines", [3, 600])
@pytest.mark.parametrize(
    ("place", "attributes", "driven"),
    [
        (".gitattributes", "*.md merge=union\n", True),
        ("docs/.gitattributes", "a.md merge=union\n", True),
        (".gitattributes", "[attr]joined merge=union\n*.md joined\n", True),
        (".gitattributes", "*.png binary\n*.lock merge=union\n", False),
        ("other/.gitattributes", "*.md merge=union\n", False),
    ],
)
def test_a_markdown_file_git_merges_with_another_driver_is_in_no_conflict(
    clone: Clone, lines: int, place: str, attributes: str, driven: bool
) -> None:
    """The repository names Git's union merge for its Markdown files: Git merges what its default merge leaves in
    conflict, so a text by hand in its place is a change nobody reviewed."""
    text = "docs/a.md"
    clone.git("switch", "-q", "--detach", "pull~1")
    fork = clone.commit({text: lined(lines), place: attributes})
    clone.reviewed = clone.commit({text: lined(lines, own="own")})
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    clone.commit({text: lined(lines, base="base")})
    assert own_change.conflicted(lined(lines), lined(lines, own="own"), lined(lines, base="base"))
    assert in_conflict(clone, clone.reviewed) == (set() if driven else {text})
    clone.git("merge", "--abort", check=False)
    code, found = clone.judge(clone.merge({text: "written by hand\n"}))
    if driven:
        assert (code, found["reason"], found["files"]) == (1, "own_change", [text])
    else:
        assert (code, found["proof"], found["kept"]) == (0, "lists", [text])


ODD = (":(odd)notes.CSV", ":(glob)*.csv", ":!no.csv", "*.csv", "a[b]?.csv", "-x.csv", "two words\n.csv", 'a"b\\c.csv')
"""Names Git reads as patterns, as options or in quotes where nobody tells it otherwise."""


def test_a_name_git_reads_as_a_pattern_is_that_very_file(clone: Clone) -> None:
    clone.git("switch", "-q", "--detach", clone.reviewed)
    head = clone.commit(dict.fromkeys(ODD, "x\n"))
    code, found = clone.judge(head)
    assert (code, found["proof"], found["kept"]) == (0, "lists", sorted(ODD))
    assert clone.judge(clone.commit({"*.py": "x\n"}))[1]["reason"] == "own_commit"
    # of a file beside them the change itself is compared, not that of what its name matches
    names = [name.lower().replace(".csv", ".py") for name in ODD]
    clone.git("switch", "-q", "--detach", "pull~1")
    fork = clone.commit(dict.fromkeys((*names, *ODD), CODE))
    clone.reviewed = clone.commit(dict.fromkeys((*names, *ODD), OWN))
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    clone.commit(dict.fromkeys((*names, *ODD), "top\n" + CODE))
    code, found = clone.judge(clone.merge())
    assert (code, found["proof"], found["kept"]) == (0, "lists", sorted(ODD))
    code, found = clone.judge(clone.merge({"*.py": "top\n" + OWN + "by hand\n"}))
    assert (code, found["files"]) == (1, ["*.py"])


def test_no_patch_is_loaded_before_the_files_are_counted_nor_of_a_csv_file(
    clone: Clone, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace = tmp_path_factory.mktemp("trace") / "git"
    monkeypatch.setenv("GIT_TRACE", str(trace))

    def patches(head: str) -> list[str]:
        trace.write_text("", encoding="utf-8")
        clone.judge(head)
        return [line.rpartition(" -- ")[2] for line in trace.read_text("utf-8").splitlines() if "-U3" in line]

    clone.git("switch", "-q", "--detach", clone.reviewed)
    assert patches(clone.commit({ENTRY: "a\n"})) == []
    assert set(patches(clone.merge(MERGED))) == {"code.py", SPEC}
    names = [f"src/{number}.py" for number in range(review_carry.MAX_FILES)]
    clone.git("switch", "-q", "--detach", "pull~1")
    clone.reviewed = clone.commit(dict.fromkeys(names, "x\n"))
    assert patches(clone.merge()) == []


def in_conflict(clone: Clone, head: str) -> set[str]:
    """The files Git leaves in conflict when it merges develop into a head."""
    clone.git("switch", "-q", "--detach", head)
    clone.git("merge", "-q", "--no-commit", "--no-ff", "develop", check=False)
    return set(clone.git("diff", "--name-only", "--diff-filter=U").split())


def some(rng: random.Random, kind: str) -> list[str]:
    """The lines of a text in which some lines stand more than once."""
    if kind == "paragraphs":
        return [line for _ in range(rng.randint(1, 8)) for line in (f"text {rng.randint(1, 8)}\n", "\n")]
    if kind == "sections":
        parts = range(rng.randint(1, 6))
        return [line for at in parts for line in (f"## {at}\n", "\n", "```\n", f"run {at % 2}\n", "```\n", "\n")]
    if kind == "distinct lines":
        return [f"line {number}\n" for number in range(12)]
    return [rng.choice(["a\n", "b\n", "c\n", "\n"]) for _ in range(rng.randint(0, 14))]


def edited(rng: random.Random, lines: list[str], kind: str, side: str) -> str:
    found = list(lines)
    for _ in range(rng.randint(1, 3)):
        at, way = rng.randint(0, len(found)), rng.random()
        if way < 0.5:
            found[at:at] = some(rng, kind)[: rng.randint(1, 8)]
        elif way < 0.75:
            del found[at : at + rng.randint(1, 4)]
        else:
            found[at : at + rng.randint(1, 3)] = [f"{side} {rng.randint(0, 2)}\n", "\n"][: rng.randint(1, 2)]
    return "".join(found)


def test_a_file_is_in_conflict_where_git_says_so(clone: Clone) -> None:
    """Random edits of both sides of many files, merged by Git at once: `conflicted` claims no conflict Git does not
    have and misses none."""
    rng = random.Random(3588)
    kinds = ("paragraphs", "sections", "distinct lines", "repeated lines")
    documents = [REPO_ROOT / "docs" / "platform" / name for name in ("README.md", "pull-request-records.md")]
    cases: dict[str, tuple[str, str, str]] = {}
    for number in range(1200):
        kind = kinds[number % 4]
        old = some(rng, kind)
        if number % 10 == 0:  # a part of a document of this repository
            whole = documents[number // 10 % 2].read_text(encoding="utf-8").splitlines(keepends=True)
            at = rng.randrange(len(whole))
            old = whole[at : at + 60]
        cases[f"{number}.md"] = ("".join(old), edited(rng, old, kind, "own"), edited(rng, old, kind, "base"))
    clone.git("switch", "-q", "develop")
    clone.commit({name: texts[0] for name, texts in cases.items()})
    clone.git("switch", "-q", "--detach")
    own = clone.commit({name: texts[1] for name, texts in cases.items()})
    clone.git("switch", "-q", "develop")
    clone.commit({name: texts[2] for name, texts in cases.items()})
    conflicts = in_conflict(clone, own)
    claimed = {name for name, texts in cases.items() if own_change.conflicted(*texts)}
    assert (claimed - conflicts, conflicts - claimed) == (set(), set())
    assert min(len(conflicts), len(cases) - len(conflicts)) > 300
    # and `clean` knows every merge Git made by itself, but none with a line by hand
    made = {name: (clone.root / name).read_text("utf-8") for name in cases.keys() - conflicts}
    assert {name for name, head in made.items() if not own_change.clean(*cases[name], head)} == set()
    assert {name for name, head in made.items() if own_change.clean(*cases[name], head + "by hand\n")} == set()


ENTRY = "docs/platform/measurements/response-times/20261227T222448Z-cc247cd9.csv"


def test_a_commit_that_only_changes_csv_files_keeps_the_review(clone: Clone) -> None:
    """The head of DFXswiss/agent#3406, then more rows, a take-in of develop and a list that is gone."""
    clone.git("switch", "-q", "--detach", clone.reviewed)
    head = clone.commit({ENTRY: "GET /v1/a,1.0,2026-12-27T22:24:48.000Z,\n"})
    code, found = clone.judge(head)
    assert (code, found["proof"], found["kept"]) == (0, "lists", [ENTRY])
    assert clone.judge(clone.commit({LIST: rows(11, 1), ENTRY: "x\n"}))[1]["valid"] is True
    merged = clone.merge(MERGED, onto=clone.git("rev-parse", "HEAD"))
    assert clone.judge(merged)[1]["kept"] == sorted([ENTRY, LIST])
    clone.git("rm", "-q", LIST)
    clone.git("mv", ENTRY, "docs/moved.csv")
    assert clone.judge(clone.commit({}))[1]["valid"] is True


def test_a_head_without_a_change_inherits_no_review(clone: Clone) -> None:
    """As in the hub (`Reads.empty`): the only change is a list, and a commit of that list alone takes it back."""
    clone.git("switch", "-q", "--detach", "pull~1")
    clone.reviewed = clone.commit({LIST: rows(10, 1)})
    code, found = clone.judge(clone.commit({LIST: rows(1, 1)}))
    assert (code, found["reason"], found["files"]) == (1, "own_change", [])
    clone.git("switch", "-q", "--detach", clone.reviewed)
    assert clone.judge(clone.commit({LIST: rows(11, 1)}))[1]["valid"] is True


def test_a_commit_of_too_many_csv_files_proves_nothing(clone: Clone) -> None:
    """As in the hub, whose answer of GitHub may be cut there."""
    clone.git("switch", "-q", "--detach", clone.reviewed)
    names = [f"rows/{number}.csv" for number in range(review_carry.MAX_FILES)]
    code, found = clone.judge(clone.commit(dict.fromkeys(names, "x\n")))
    assert (code, found["reason"]) == (1, "too_large")
    clone.git("switch", "-q", "--detach", clone.reviewed)
    assert clone.judge(clone.commit(dict.fromkeys(names[1:], "x\n")))[1]["valid"] is True


def to_csv(clone: Clone) -> None:
    clone.git("mv", "code.py", "code.csv")


def from_csv(clone: Clone) -> None:
    clone.git("mv", LIST, "list.py")


def beside(clone: Clone) -> None:
    clone.commit({LIST: rows(11, 1), "new.py": "x\n"})


def markdown(clone: Clone) -> None:
    clone.commit({SPEC: spec("own", "more")})


@pytest.mark.parametrize("change", [to_csv, from_csv, beside, markdown])
def test_a_commit_that_changes_anything_else_voids_it(clone: Clone, change: Callable[[Clone], None]) -> None:
    clone.git("switch", "-q", "--detach", clone.reviewed)
    change(clone)
    assert clone.judge(clone.commit({}))[1]["reason"] == "own_commit"


@pytest.mark.parametrize("kind", ["program", "link", "submodule"])
@pytest.mark.parametrize("name", [LIST, "docs/new.csv"])
def test_a_csv_file_that_becomes_anything_but_a_plain_file_voids_it(clone: Clone, kind: str, name: str) -> None:
    clone.git("switch", "-q", "--detach", clone.reviewed)
    path = clone.root / name
    text = path.read_text(encoding="utf-8") if path.exists() else "x\n"
    if kind == "submodule":
        clone.git("rm", "-q", "--cached", "--ignore-unmatch", name)
        clone.git("update-index", "--add", "--cacheinfo", f"160000,{clone.reviewed},{name}")
        clone.git("commit", "-q", "-m", "state")
    else:
        path.unlink(missing_ok=True)
        if kind == "link":
            path.symlink_to("../code.py")
        else:
            path.write_text(text, encoding="utf-8")
            path.chmod(0o755)
        clone.commit({})
    changed = clone.git("rev-parse", "HEAD")
    assert clone.judge(changed)[1]["reason"] == "own_commit"
    # nor does it count less when the next commit takes it back
    clone.git("rm", "-q", "--cached", name)
    clone.git("checkout", "-q", clone.reviewed, "--", LIST)
    if name != LIST:
        path.unlink(missing_ok=True)
    head = clone.commit({})
    assert clone.git("diff", "--name-only", clone.reviewed, head) == ""
    assert clone.judge(head)[1]["reason"] == "own_commit"


def test_a_csv_file_that_is_a_program_is_no_data(clone: Clone) -> None:
    clone.git("switch", "-q", "--detach", clone.reviewed)
    (clone.root / LIST).chmod(0o755)
    clone.reviewed = clone.commit({})
    assert clone.judge(clone.commit({LIST: rows(11, 1)}))[1]["reason"] == "own_commit"


def test_rows_of_test_runs_on_both_sides_are_no_change(clone: Clone) -> None:
    folder = "docs/platform/test-results"
    names = [f"{folder}/20261227T0{hour}0000Z-0011aabb.csv" for hour in (7, 8, 9)]
    clone.git("switch", "-q", "--detach", clone.reviewed)
    clone.reviewed = clone.commit({names[0]: "a\n", names[1]: "b\n"})
    clone.git("switch", "-q", "develop")
    clone.commit({names[1]: "b\n", names[2]: "c\n"})  # one of them came the same way into develop
    code, found = clone.judge(clone.merge(MERGED))
    assert (code, found["kept"]) == (0, [names[1], LIST] if names[1] < LIST else [LIST, names[1]])


def test_a_change_with_two_places_voids_it(clone: Clone) -> None:
    """Develop added a copy of the lines around the change: the same patch fits at both places, and only the automatic
    merge, which leaves the change where it was reviewed, keeps the review."""
    copy = "".join(CODE.splitlines(keepends=True)[1:9])
    clone.git("switch", "-q", "develop")
    clone.commit({"code.py": "top\n" + CODE + copy})
    wrong = "top\n" + CODE + copy.replace("line 5\n", "line 5 own\n")
    assert clone.judge(clone.merge(MERGED | {"code.py": "top\n" + OWN + copy}))[1]["valid"] is True
    code, found = clone.judge(clone.merge(MERGED | {"code.py": wrong}))
    assert (code, found["reason"], found["files"]) == (1, "own_change", ["code.py"])


@pytest.mark.parametrize("left_over", [True, False], ids=["left over", "new"])
def test_an_equal_place_elsewhere_voids_it(tmp_path: Path, left_over: bool) -> None:
    """The reviewed head changed one place; develop changed that one as well, and the merge put the change at an equal
    one, there before or brought by develop: the same patch at a place nobody reviewed."""
    block = "a\nb\nc\nold\nd\ne\nf\n"
    clone = Clone(tmp_path)
    clone.git("switch", "-q", "--detach", "pull~1")
    rest = "middle\n" + (block if left_over else "")
    fork = clone.commit({"two.py": block + rest})
    clone.reviewed = clone.commit({"two.py": block.replace("old", "own") + rest})
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    theirs = block.replace("old", "theirs") + "middle\n"
    clone.commit({"two.py": theirs + block})
    code, found = clone.judge(clone.merge({"two.py": theirs + block.replace("old", "own")}))
    assert (code, found["files"]) == (1, ["two.py"])


def renamed(clone: Clone) -> str:
    """The reviewed head renames a binary; the merge of develop follows it."""
    clone.git("switch", "-q", "--detach", clone.reviewed)
    clone.commit({"old.bin": "\0" * 400})
    clone.git("switch", "-q", "develop")
    clone.git("merge", "-q", "-X", "ours", "--no-edit", "HEAD@{1}")
    base = clone.git("rev-parse", "HEAD")
    clone.git("switch", "-qc", "rename")
    clone.git("mv", "old.bin", "new.bin")
    clone.reviewed = clone.commit({})
    clone.git("switch", "-q", "develop")
    clone.commit({"develop.py": "x\n"})
    assert base != clone.reviewed
    return clone.merge()


def test_a_renamed_binary_and_a_mode_are_compared_by_their_content(clone: Clone) -> None:
    head = renamed(clone)
    assert clone.judge(head)[1]["proof"] == "patch"
    clone.git("switch", "-q", "--detach", clone.reviewed)
    clone.git("merge", "-q", "--no-commit", "--no-ff", "develop", check=False)
    assert clone.judge(clone.commit({"new.bin": "\0" * 399 + "1"}))[1]["files"] == ["new.bin"]
    clone.git("switch", "-q", "--detach", clone.reviewed)
    clone.git("merge", "-q", "--no-commit", "--no-ff", "develop", check=False)
    (clone.root / "new.bin").chmod(0o755)
    assert clone.judge(clone.commit({}))[1]["files"] == ["new.bin"]


def own_commit(clone: Clone) -> str:
    clone.merge(MERGED)
    return clone.commit({"new.py": "x\n"})


def other_branch(clone: Clone) -> str:
    clone.git("switch", "-q", "--detach", "develop")
    clone.git("switch", "-qc", "other")
    clone.commit({"other.py": "x\n"})
    return clone.merge(MERGED, other="other")


def many(clone: Clone) -> str:
    """More merges of develop than the commits followed one by one."""
    head = clone.merge(MERGED)
    for number in range(review_carry.MAX_STEPS):
        clone.git("switch", "-q", "develop")
        clone.commit({"develop.py": f"{number}\n"})
        head = clone.merge(onto=head)
    return head


def too_many(clone: Clone) -> str:
    head = many(clone)
    clone.git("switch", "-q", "develop")
    clone.commit({"develop.py": "x\n"})
    return clone.merge({"develop.py": "by hand\n"}, onto=head)


def test_any_number_of_merges_of_develop_keeps_it(clone: Clone) -> None:
    code, found = clone.judge(many(clone))
    assert (code, found["valid"], found["kept"]) == (0, True, [LIST])


@pytest.mark.parametrize("make", [own_commit, other_branch, too_many])
def test_commits_that_are_no_merges_of_develop_void_it(clone: Clone, make: Callable[[Clone], str]) -> None:
    code, found = clone.judge(make(clone))
    assert (code, found["reason"]) == (1, make.__name__)


def test_an_argument_that_names_no_commit_is_refused(clone: Clone) -> None:
    code, found = clone.judge("gone")
    assert code == 2
    assert "gone" in found["error"] or "single revision" in found["error"]


def test_the_script_has_the_limits_of_the_hub() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert f"MAX_STEPS = {review_carry.MAX_STEPS}\n" in text
    assert f"MAX_FILES = {review_carry.MAX_FILES}\n" in text
    assert "MAX_TEXT_BYTES = 5 * 1024 * 1024\n" in text
    assert review_carry.MAX_TEXT_BYTES == 5 * 1024 * 1024


def test_a_text_over_the_limit_of_the_hub_proves_nothing(clone: Clone) -> None:
    """Only a file whose text the comparison needs counts: develop changed it as well."""
    large = "".join(f"{number:07d}\n" for number in range(review_carry.MAX_TEXT_BYTES // 8 + 1))
    clone.git("switch", "-q", "--detach", "pull~1")
    fork = clone.commit({"large.txt": large})
    clone.reviewed = clone.commit({"large.txt": large.replace("0000005\n", "own\n")})
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    clone.commit({"new.py": "x\n"})
    assert clone.judge(clone.merge())[1]["valid"] is True
    clone.git("switch", "-q", "develop")
    clone.commit({"large.txt": large.replace("0000500\n", "base\n")})
    code, found = clone.judge(clone.merge())
    assert (code, found["reason"]) == (1, "too_large")
    # a file that changed says more: it is named, whatever the large one would prove
    code, found = clone.judge(clone.merge({"extra.py": "x\n"}))
    assert (code, found["reason"], found["files"]) == (1, "own_change", ["extra.py"])


def test_a_text_that_is_no_utf_8_is_merged_by_its_bytes(clone: Clone) -> None:
    lines = CODE.replace("line 20\n", "line 20 \N{LATIN SMALL LETTER E WITH ACUTE}\n")

    def write(text: str) -> None:
        (clone.root / "old.txt").write_bytes(text.encode("latin-1"))

    def commit(text: str) -> str:
        write(text)
        return clone.commit({})

    clone.git("switch", "-q", "--detach", "pull~1")
    fork = commit(lines)
    clone.reviewed = commit(lines.replace("line 5\n", "line 5 own\n"))
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    commit(lines.replace("line 35\n", "line 35 base\n"))
    assert clone.judge(clone.merge())[1]["valid"] is True
    clone.git("switch", "-q", "--detach", clone.reviewed)
    clone.git("merge", "-q", "--no-commit", "--no-ff", "develop")
    # another byte in the line that is no UTF-8, made by hand
    write((clone.root / "old.txt").read_bytes().replace(b"\xe9", b"\xe8").decode("latin-1"))
    code, found = clone.judge(clone.commit({}))
    assert (code, found["reason"]) == (1, "unreadable")
