"""`scripts/review_carry_proof.py` (ADR-2930): the hub's comparison of two heads, made in a clone. Each case is a
history of its own: a pull request that renewed a row of a list, added a Markdown entry and changed a line of code, and
a develop that renewed another row and changed other lines of the code, so a merge of it conflicts in the list."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_hub.pulls import review_carry
from tests.platform.conftest import REPO_ROOT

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
    # a second take-in is compared with the reviewed head as well, and both sides may have renewed one row
    clone.git("switch", "-q", "develop")
    clone.commit({LIST: rows(20, 12), "new.py": "x\n"})
    assert clone.judge(clone.merge({LIST: rows(20, 12)}, onto=head))[0] == 0
    assert clone.judge(clone.merge({LIST: rows(10, 12)}, onto=head))[1]["kept"] == [LIST]
    # so does a commit that changes only a CSV file, and none that changes another one beside it
    clone.git("switch", "-q", "--detach", head)
    assert clone.judge(clone.commit({LIST: rows(21, 12), "docs/new.csv": "a\n"}))[1]["proof"] == "lists"
    assert clone.judge(clone.commit({LIST: rows(22, 12), "new.md": "a\n"}))[1]["reason"] == "own_commit"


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


def test_a_markdown_conflict_keeps_the_review_however_it_was_resolved(clone: Clone) -> None:
    clone.git("switch", "-q", "develop")
    clone.commit({SPEC: spec("base")})
    for text in (spec("base", "own"), spec("base"), spec("other")):
        code, found = clone.judge(clone.merge(MERGED | {SPEC: text}))
        assert (code, found["proof"], found["kept"]) == (0, "lists", [SPEC, LIST])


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


def too_many(clone: Clone) -> str:
    head = clone.merge(MERGED)
    for number in range(review_carry.MAX_STEPS):
        clone.git("switch", "-q", "develop")
        clone.commit({"develop.py": f"{number}\n"})
        head = clone.merge(onto=head)
    return head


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


def test_a_text_that_is_no_utf_8_proves_nothing(clone: Clone) -> None:
    """The hub reads no such text either, though Git merges the two changes by itself."""
    lines = CODE.replace("line 20\n", "line 20 \N{LATIN SMALL LETTER E WITH ACUTE}\n")

    def commit(text: str) -> str:
        (clone.root / "old.txt").write_bytes(text.encode("latin-1"))
        return clone.commit({})

    clone.git("switch", "-q", "--detach", "pull~1")
    fork = commit(lines)
    clone.reviewed = commit(lines.replace("line 5\n", "line 5 own\n"))
    clone.git("switch", "-q", "--detach", fork)
    clone.git("switch", "-qC", "develop")
    commit(lines.replace("line 35\n", "line 35 base\n"))
    code, found = clone.judge(clone.merge())
    assert (code, found["reason"]) == (1, "unreadable")
