"""The class of a head against its last reviewed head and the reduced review's start text (ADR-1193)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agent_cli import a38, a38_head_class
from agent_cli.a38_errors import RateLimitError
from agent_cli.a38_head_class import (
    AHEAD,
    CLASSES_REDUCED,
    FULL,
    MARKDOWN,
    MAX_STEPS,
    MERGE,
    OTHER,
    RECORDS_FULL,
    RESULT_COMMENT,
    RESULT_RECORD,
    SAME,
    SAME_COMMIT,
    UNREADABLE,
    GitHubReader,
    GitReader,
    Imports,
    Scope,
    classify,
    diff_of,
    imports_of,
    python_imports,
    reviewed_class,
    scope_of,
    script_imports,
    start_text,
)
from agent_cli.a38_review import COMPLIANCE_PROMPT

pytestmark = pytest.mark.no_pg

D, H, P2, BASE, M1, C1 = ("d" * 40, "a" * 40, "2" * 40, "e" * 40, "4" * 40, "c" * 40)


class FakeReader:
    def __init__(self, parents: dict[str, tuple[str, ...] | None], compares: dict[tuple[str, str], tuple]) -> None:
        self._parents = parents
        self._compares = compares

    def parents(self, sha: str) -> tuple[str, ...] | None:
        return self._parents.get(sha)

    def compare(self, earlier: str, later: str) -> tuple[str, list[str] | None]:
        return self._compares.get((earlier, later), (OTHER, None))


def _merge_reader(**changes: tuple) -> FakeReader:
    compares = {
        (D, H): (AHEAD, ["src/app.py", "src/base.py"]),
        (P2, BASE): (AHEAD, []),
        (P2, H): (AHEAD, ["src/app.py"]),
        (P2, D): (OTHER, ["src/app.py", "docs/a.md"]),
    }
    compares.update({tuple(key.split("_")): value for key, value in changes.items()})
    return FakeReader({H: (D, P2)}, compares)


def test_same_head_and_identical_compare_are_same() -> None:
    assert classify(FakeReader({}, {}), reviewed=H, head=H, base=BASE) == SAME
    assert classify(FakeReader({}, {(D, H): (SAME_COMMIT, [])}), reviewed=D, head=H, base=BASE) == SAME


def test_markdown_only_change_is_markdown() -> None:
    reader = FakeReader({}, {(D, H): (AHEAD, ["docs/a.md", "README.md"])})
    assert classify(reader, reviewed=D, head=H, base=BASE) == MARKDOWN


@pytest.mark.parametrize(
    "compare",
    [(OTHER, ["src/app.py"]), (AHEAD, None)],
    ids=["not-contained", "unreadable"],
)
def test_unrelated_or_unreadable_change_is_full(compare: tuple) -> None:
    assert classify(FakeReader({}, {(D, H): compare}), reviewed=D, head=H, base=BASE) == FULL


def test_a_clean_merge_of_the_base_is_merge() -> None:
    assert classify(_merge_reader(), reviewed=D, head=H, base=BASE) == MERGE


def test_a_cut_list_since_the_reviewed_head_still_walks_the_line() -> None:
    """A merge of a busy base lists more than 300 files since the reviewed head; the walk reads only the own line."""
    assert classify(_merge_reader(**{f"{D}_{H}": (AHEAD, None)}), reviewed=D, head=H, base=BASE) == MERGE
    markdown_line = FakeReader(
        {H: (C1,), C1: (D,)},
        {(D, H): (AHEAD, None), (C1, H): (AHEAD, ["docs/a.md"]), (D, C1): (AHEAD, ["docs/b.md"])},
    )
    assert classify(markdown_line, reviewed=D, head=H, base=BASE) == MARKDOWN


def test_github_reader_same_commit_needs_no_request() -> None:
    assert GitHubReader(Api({}), "o/r").compare(H, H) == (SAME_COMMIT, [])


def test_a_merge_that_changes_a_file_the_branch_never_touched_is_full() -> None:
    reader = _merge_reader(**{f"{P2}_{H}": (AHEAD, ["src/app.py", "src/other.py"])})
    assert classify(reader, reviewed=D, head=H, base=BASE) == FULL


def test_a_merged_parent_outside_the_base_is_full() -> None:
    assert classify(_merge_reader(**{f"{P2}_{BASE}": (OTHER, [])}), reviewed=D, head=H, base=BASE) == FULL


def test_the_base_itself_as_merged_parent_counts() -> None:
    assert classify(_merge_reader(**{f"{P2}_{BASE}": (SAME_COMMIT, [])}), reviewed=D, head=H, base=BASE) == MERGE


@pytest.mark.parametrize(
    "key,value",
    [(f"{P2}_{H}", (OTHER, ["src/app.py"])), (f"{P2}_{H}", (AHEAD, None)), (f"{P2}_{D}", (OTHER, None))],
    ids=["merge-not-ahead", "merge-unreadable", "branch-unreadable"],
)
def test_unreadable_merge_facts_are_full(key: str, value: tuple) -> None:
    assert classify(_merge_reader(**{key: value}), reviewed=D, head=H, base=BASE) == FULL


def test_markdown_commit_after_a_merge_is_still_merge() -> None:
    reader = _merge_reader(**{f"{D}_{C1}": (AHEAD, ["docs/a.md"])})
    reader._parents = {C1: (H,), H: (D, P2)}
    reader._compares[(D, C1)] = (AHEAD, ["src/app.py", "docs/a.md"])
    reader._compares[(H, C1)] = (AHEAD, ["docs/a.md"])
    assert classify(reader, reviewed=D, head=C1, base=BASE) == MERGE


@pytest.mark.parametrize(
    "own",
    [(AHEAD, ["src/app.py"]), (AHEAD, None), (OTHER, ["docs/a.md"])],
    ids=["code", "unreadable", "not-ahead"],
)
def test_an_own_commit_that_is_not_markdown_only_is_full(own: tuple) -> None:
    reader = _merge_reader()
    reader._parents = {C1: (H,), H: (D, P2)}
    reader._compares[(D, C1)] = (AHEAD, ["src/app.py"])
    reader._compares[(H, C1)] = own
    assert classify(reader, reviewed=D, head=C1, base=BASE) == FULL


@pytest.mark.parametrize("parents", [None, (), (D, P2, M1)], ids=["unreadable", "root", "octopus"])
def test_unreadable_or_odd_parents_are_full(parents: tuple | None) -> None:
    reader = _merge_reader()
    reader._parents = {H: parents}
    assert classify(reader, reviewed=D, head=H, base=BASE) == FULL


def test_a_line_longer_than_the_walk_is_full() -> None:
    chain = [f"{i:040x}" for i in range(1, MAX_STEPS + 3)]
    parents = {sha: (chain[i + 1],) for i, sha in enumerate(chain[:-1])}
    compares = {(chain[i + 1], sha): (AHEAD, ["docs/x.md"]) for i, sha in enumerate(chain[:-1])}
    compares[(chain[-1], chain[0])] = (AHEAD, ["src/app.py"])
    reader = FakeReader(parents, compares)
    assert classify(reader, reviewed=chain[-1], head=chain[0], base=BASE) == FULL


# --- GitHubReader --------------------------------------------------------------------------------------------------


class Api:
    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers

    def request(self, method: str, path: str, **_kwargs: object) -> tuple[int, object, dict]:
        answer = self.answers.get(path, (404, {}))
        if isinstance(answer, BaseException):
            raise answer
        status, data = answer
        return status, data, {}


def _files(*names: str) -> list[dict[str, str]]:
    return [{"status": "modified", "filename": name} for name in names]


def test_github_reader_reads_parents() -> None:
    api = Api({f"/repos/o/r/commits/{H}": (200, {"parents": [{"sha": D}, {"sha": P2}]})})
    assert GitHubReader(api, "o/r").parents(H) == (D, P2)


@pytest.mark.parametrize(
    "answer",
    [
        (404, {}),
        (200, []),
        (200, {"parents": "x"}),
        (200, {"parents": [{"sha": "nope"}]}),
        (200, {"parents": ["x"]}),
        RuntimeError("down"),
    ],
    ids=["missing", "not-a-dict", "not-a-list", "bad-sha", "not-an-entry", "error"],
)
def test_github_reader_unreadable_parents_are_none(answer: object) -> None:
    assert GitHubReader(Api({f"/repos/o/r/commits/{H}": answer}), "o/r").parents(H) is None


def test_github_reader_refuses_a_malformed_sha_without_asking() -> None:
    reader = GitHubReader(Api({}), "o/r")
    assert reader.parents("HEAD") is None
    assert reader.compare("HEAD", H) == (OTHER, None)


def test_github_reader_raises_a_rate_limit() -> None:
    api = Api({f"/repos/o/r/commits/{H}": RateLimitError("limit", retry_at=None)})
    with pytest.raises(RateLimitError):
        GitHubReader(api, "o/r").parents(H)


@pytest.mark.parametrize(
    "data,expected",
    [
        ({"status": "ahead", "behind_by": 0, "files": _files("a.py")}, (AHEAD, ["a.py"])),
        ({"status": "identical", "behind_by": 0, "files": []}, (SAME_COMMIT, [])),
        ({"status": "ahead", "behind_by": 2, "files": _files("a.py")}, (UNREADABLE, ["a.py"])),
        ({"status": "diverged", "behind_by": 1, "files": _files("a.py")}, (OTHER, ["a.py"])),
        ({"status": "behind", "behind_by": 1, "files": []}, (OTHER, [])),
        ({"status": "strange", "files": []}, (UNREADABLE, [])),
        ({"status": "ahead", "behind_by": 0}, (AHEAD, None)),
        ({"status": "ahead", "behind_by": 0, "files": _files(*[f"f{i}" for i in range(300)])}, (AHEAD, None)),
    ],
    ids=["ahead", "identical", "ahead-but-behind", "diverged", "behind", "unknown-status", "no-files", "cut"],
)
def test_github_reader_compares(data: dict, expected: tuple) -> None:
    api = Api({f"/repos/o/r/compare/{D}...{H}": (200, data)})
    assert GitHubReader(api, "o/r").compare(D, H) == expected


def test_github_reader_a_missing_commit_is_other() -> None:
    assert GitHubReader(Api({}), "o/r").compare(D, H) == (OTHER, None)


@pytest.mark.parametrize(
    "answer",
    [(502, {}), (200, []), RuntimeError("down")],
    ids=["server-error", "not-a-dict", "error"],
)
def test_github_reader_a_failed_compare_is_unreadable(answer: object) -> None:
    api = Api({f"/repos/o/r/compare/{D}...{H}": answer})
    assert GitHubReader(api, "o/r").compare(D, H) == (UNREADABLE, None)


# --- imports -------------------------------------------------------------------------------------------------------


def test_python_imports_resolve_relative_and_absolute_names() -> None:
    source = "import os\nfrom . import sib\nfrom .mod import x\nfrom ..up import y\nfrom pkg.lib import z\n"
    names = python_imports(source, "src/agent_cli/file.py")
    assert {"os", "src.agent_cli", "src.agent_cli.sib", "src.agent_cli.mod", "src.up", "pkg.lib", "pkg.lib.z"} <= names


def test_python_imports_of_a_top_level_file_and_a_broken_file() -> None:
    assert python_imports("from . import x\n", "top.py") == {"x"}
    assert python_imports("def (:\n", "src/a.py") == set()


def test_script_imports_are_relative_paths() -> None:
    found = script_imports("import a from './a';\nconst b = import('../lib/b');\nimport 'pkg';\n", "web/src/x.ts")
    assert {"web/src/a.ts", "web/lib/b/index.ts"} <= found
    assert not any("pkg" in path for path in found)


def test_imports_reach_their_files() -> None:
    py = imports_of("src/agent_cli/a.py", "from . import readme_only\n")
    assert py.reach("src/agent_cli/readme_only.py")
    assert py.reach("src/agent_cli/__init__.py")
    assert not py.reach("src/agent_cli/other.py")
    ts = imports_of("web/src/x.tsx", "import a from './a';\n")
    assert ts.reach("web/src/a.tsx") and not ts.reach("web/src/b.tsx")
    assert imports_of("docs/a.md", "import x") == Imports()


# --- GitReader, scope and start text on a real repository ----------------------------------------------------------


def _run(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _run(repo, "add", "-A")
    _run(repo, "commit", "-q", "-m", message)
    return _run(repo, "rev-parse", "HEAD")


@pytest.fixture()
def history(tmp_path: Path) -> dict[str, object]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _run(repo, "init", "-q", "-b", "develop")
    _run(repo, "config", "user.email", "t@example.invalid")
    _run(repo, "config", "user.name", "t")
    app = "# a\n# b\n# c\nfrom .lib import f\n"
    _commit(repo, {"pkg/app.py": app, "pkg/lib.py": "def f():\n    return 1\n", "pkg/far.py": "x = 1\n"}, "Base.")
    _run(repo, "checkout", "-q", "-b", "feature")
    reviewed = _commit(repo, {"pkg/app.py": app + "VALUE = f()\n"}, "Feature.")
    _run(repo, "checkout", "-q", "develop")
    base = _commit(
        repo,
        {"pkg/lib.py": "def f():\n    return 2\n", "pkg/far.py": "x = 2\n", "pkg/app.py": app.replace("# a", "# A")},
        "Develop.",
    )
    _run(repo, "checkout", "-q", "feature")
    _run(repo, "merge", "-q", "--no-edit", "develop")
    merged = _run(repo, "rev-parse", "HEAD")
    return {"repo": repo, "reviewed": reviewed, "base": base, "merged": merged}


def test_git_reader_on_a_merge(history: dict) -> None:
    repo, reviewed, merged, base = history["repo"], history["reviewed"], history["merged"], history["base"]
    reader = GitReader(repo)
    assert reader.parents(merged) == (reviewed, base)
    assert reader.parents("0" * 40) is None
    assert reader.compare(merged, merged) == (SAME_COMMIT, [])
    assert reader.compare("0" * 40, merged) == (OTHER, None)
    assert reader.compare(reviewed, merged)[0] == AHEAD
    assert reader.compare(merged, reviewed)[0] == OTHER
    assert classify(reader, reviewed=reviewed, head=merged, base=base) == MERGE


def test_git_reader_failed_diff_is_unreadable(history: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_cli import a38_head_class

    real = a38_head_class._git

    def broken(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if "diff" in args:
            return subprocess.CompletedProcess(args, 1, "", "boom")
        return real(repo, *args)

    monkeypatch.setattr(a38_head_class, "_git", broken)
    assert GitReader(history["repo"]).compare(history["reviewed"], history["merged"]) == (UNREADABLE, None)


def test_scope_of_a_merge_names_the_files_and_what_they_import(history: dict) -> None:
    repo = history["repo"]
    scope = scope_of(repo, reviewed=history["reviewed"], head=history["merged"], base=history["base"])
    assert scope.head_class == MERGE
    assert scope.merges == [{"merge": history["merged"], "branch": history["reviewed"], "base": history["base"]}]
    assert scope.files == ["pkg/app.py"]
    assert scope.dependencies == ["pkg/lib.py"]
    text = start_text(scope, compliance=COMPLIANCE_PROMPT, number=7)
    assert text.startswith(COMPLIANCE_PROMPT + "\n")
    assert "reduced review of head" in text and "pull request #7" in text
    assert "pkg/lib.py" in text and "pkg/far.py" not in text
    assert f"Base change in pkg/lib.py (merge {history['merged']}): +1 -1." in text
    assert "only what each merge resolved itself" in text
    # A clean merge resolved nothing itself: the base's change is named with its size, not repeated.
    assert scope.resolutions == {history["merged"]: ""}
    assert diff_of(repo, scope) == ""


def test_the_diff_of_a_merge_is_its_conflict_resolution_only(history: dict) -> None:
    """Both sides changed one line: the diff holds the resolution, not the base's other change in the same file."""
    repo = history["repo"]
    _run(repo, "checkout", "-q", "develop")
    base = _commit(
        repo,
        {"pkg/app.py": "BASE_ONLY = 1\n# A\n# b\n# c\nfrom .lib import f\n", "pkg/lib.py": "def f():\n    return 3\n"},
        "Develop again.",
    )
    _run(repo, "checkout", "-q", "feature")
    reviewed = _commit(repo, {"pkg/lib.py": "def f():\n    return 5\n"}, "Feature again.")
    subprocess.run(["git", "-C", str(repo), "merge", "-q", "--no-edit", "develop"], capture_output=True, check=False)
    assert "BASE_ONLY" in (repo / "pkg/app.py").read_text(encoding="utf-8")  # merged cleanly, no markers
    _commit(repo, {"pkg/lib.py": "def f():\n    return 8\n"}, "Merge develop.")
    head = _run(repo, "rev-parse", "HEAD")
    scope = scope_of(repo, reviewed=reviewed, head=head, base=base)
    assert scope.head_class == MERGE and scope.files == ["pkg/app.py", "pkg/lib.py"]
    diff = diff_of(repo, scope)
    assert "+    return 8" in diff and "return 3" in diff and "return 5" in diff
    assert "BASE_ONLY" not in diff
    assert "Base change in pkg/app.py" in start_text(scope, compliance=COMPLIANCE_PROMPT, number=None)


def _failing(monkeypatch: pytest.MonkeyPatch, flag: str) -> None:
    """Every git command with ``flag`` fails, as an old git or a broken clone would."""
    from agent_cli import a38_head_class

    real = a38_head_class._git

    def failing(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if flag in args:
            return subprocess.CompletedProcess(args, 129, "", "unknown option")
        return real(repo, *args)

    monkeypatch.setattr(a38_head_class, "_git", failing)


def _unrelated_merge(history: dict) -> tuple[str, str, str]:
    """A merge of the base that changes only a file the pull request neither changes nor imports."""
    repo = history["repo"]
    _run(repo, "checkout", "-q", "develop")
    base = _commit(repo, {"pkg/far.py": "x = 3\n"}, "Develop far only.")
    _run(repo, "checkout", "-q", "feature")
    _run(repo, "merge", "-q", "--no-edit", "develop")
    return history["merged"], _run(repo, "rev-parse", "HEAD"), base


def test_a_merge_that_brings_nothing_into_the_pull_request_has_no_diff(history: dict) -> None:
    repo = history["repo"]
    reviewed, head, base = _unrelated_merge(history)
    scope = scope_of(repo, reviewed=reviewed, head=head, base=base)
    assert scope.head_class == MERGE
    assert (scope.files, scope.dependencies, scope.brought) == ([], [], [])
    assert scope.resolutions == {head: ""}
    assert diff_of(repo, scope) == ""
    text = start_text(scope, compliance=COMPLIANCE_PROMPT, number=None)
    assert "Files of the pull request the merges changed: none." in text
    assert "Files they import that the merges changed: none." in text


def test_without_remerge_diff_a_merge_without_files_has_no_diff(history: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    _failing(monkeypatch, "--remerge-diff")
    repo = history["repo"]
    reviewed, head, base = _unrelated_merge(history)
    scope = scope_of(repo, reviewed=reviewed, head=head, base=base)
    assert scope.resolutions is None
    assert diff_of(repo, scope) == ""


@pytest.mark.parametrize("flag", ["--remerge-diff", "--numstat"])
def test_an_unreadable_merge_fact_gives_the_complete_diff(
    history: dict, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    """A git without --remerge-diff, or a failed --numstat, falls back to everything the merges changed in the files
    (fail complete): the start text never claims a list of base changes it does not hold."""
    _failing(monkeypatch, flag)
    repo = history["repo"]
    scope = scope_of(repo, reviewed=history["reviewed"], head=history["merged"], base=history["base"])
    assert scope.resolutions is None
    diff = diff_of(repo, scope)
    assert "return 2" in diff and "x = 2" not in diff
    text = start_text(scope, compliance=COMPLIANCE_PROMPT, number=None)
    assert "everything the merges changed" in text and "Base change in" not in text


def test_scope_of_a_markdown_head(history: dict) -> None:
    repo = history["repo"]
    head = _commit(repo, {"docs/a.md": "Text.\n"}, "Docs.")
    scope = scope_of(repo, reviewed=history["merged"], head=head, base=history["base"])
    assert (scope.head_class, scope.files) == (MARKDOWN, ["docs/a.md"])
    assert "only Markdown changed" in start_text(scope, compliance=COMPLIANCE_PROMPT, number=None)
    assert "Text." in diff_of(repo, scope)


def test_git_reader_keeps_paths_with_spaces_and_non_ascii_letters(history: dict) -> None:
    """The same paths GitHub lists: a space and a non-ASCII letter stay one `.md` path each."""
    repo = history["repo"]
    head = _commit(repo, {"docs/a b.md": "Text.\n", "docs/ä.md": "Text.\n"}, "Docs.")
    assert sorted(GitReader(repo).compare(history["merged"], head)[1]) == ["docs/a b.md", "docs/ä.md"]
    assert classify(GitReader(repo), reviewed=history["merged"], head=head, base=history["base"]) == MARKDOWN


def test_scope_of_a_full_head_keeps_the_full_review(history: dict) -> None:
    repo = history["repo"]
    head = _commit(repo, {"pkg/app.py": "VALUE = 3\n"}, "Code.")
    scope = scope_of(repo, reviewed=history["merged"], head=head, base=history["base"])
    assert scope.head_class == FULL and scope.files == [] and diff_of(repo, scope) == ""
    text = start_text(scope, compliance=COMPLIANCE_PROMPT, number=None)
    assert "Review the complete diff of this pull request." in text


def test_merge_scope_without_files_has_no_diff_and_names_none() -> None:
    scope = Scope(MERGE, D, H, merges=[{"merge": H, "branch": D, "base": P2}])
    assert diff_of(Path("/nonexistent"), scope) == ""
    assert "changed: none." in start_text(scope, compliance=COMPLIANCE_PROMPT, number=None)


def test_scope_skips_a_file_the_head_deleted(history: dict) -> None:
    repo = history["repo"]
    _run(repo, "checkout", "-q", "develop")
    base = _commit(repo, {"pkg/lib.py": "def f():\n    return 4\n"}, "Develop again.")
    _run(repo, "checkout", "-q", "feature")
    _run(repo, "rm", "-q", "pkg/far.py")
    _run(repo, "commit", "-q", "-m", "Drop far.")
    reviewed = _run(repo, "rev-parse", "HEAD")
    _run(repo, "merge", "-q", "--no-edit", "develop")
    head = _run(repo, "rev-parse", "HEAD")
    scope = scope_of(repo, reviewed=reviewed, head=head, base=base)
    assert scope.head_class == MERGE and scope.dependencies == ["pkg/lib.py"]


def test_scope_shows_a_file_of_the_pull_request_that_a_merge_set_back(history: dict) -> None:
    """The merge keeps the base's version of a file the branch had changed: the pull request lost that change."""
    repo = history["repo"]
    _run(repo, "reset", "-q", "--hard", history["reviewed"])
    _run(repo, "merge", "-q", "--no-commit", "develop")
    _run(repo, "checkout", "develop", "--", "pkg/app.py")
    _run(repo, "commit", "-q", "-m", "Merge and keep develop's app.")
    head = _run(repo, "rev-parse", "HEAD")
    scope = scope_of(repo, reviewed=history["reviewed"], head=head, base=history["base"])
    assert scope.head_class == MERGE
    assert "pkg/app.py" in scope.files
    assert "-VALUE = f()" in diff_of(repo, scope)


def test_scope_of_a_merge_head_reads_its_markdown_commits_too(history: dict) -> None:
    repo = history["repo"]
    head = _commit(repo, {"docs/a.md": "Rule text.\n"}, "Docs.")
    scope = scope_of(repo, reviewed=history["reviewed"], head=head, base=history["base"])
    assert scope.head_class == MERGE
    assert scope.texts == [{"commit": head, "parent": history["merged"]}]
    assert scope.text_files == ["docs/a.md"]
    assert "docs/a.md" in start_text(scope, compliance=COMPLIANCE_PROMPT, number=None)
    diff = diff_of(repo, scope)
    assert "Rule text." in diff
    assert "return 2" not in diff


def test_merge_scope_with_only_markdown_commits_reads_their_text() -> None:
    scope = Scope(MERGE, D, H, texts=[{"commit": H, "parent": C1}], text_files=[])
    assert "changed on this line (review the text too): none." in start_text(
        scope, compliance=COMPLIANCE_PROMPT, number=None
    )


def test_first_parent_walk_stops_at_a_root(tmp_path: Path) -> None:
    from agent_cli.a38_head_class import _first_parent_line as _first_parent_merges

    repo = tmp_path / "r"
    repo.mkdir()
    _run(repo, "init", "-q")
    _run(repo, "config", "user.email", "t@example.invalid")
    _run(repo, "config", "user.name", "t")
    only = _commit(repo, {"a.txt": "a"}, "Root.")
    assert _first_parent_merges(repo, "0" * 40, only) is None  # it never reached the reviewed head
    assert _first_parent_merges(repo, only, only) == []


def test_review_scope_command(history: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    prompt = tmp_path / "prompt.txt"
    code = a38.main(
        [
            "review-scope",
            "--repo",
            str(history["repo"]),
            "--reviewed",
            history["reviewed"],
            "--head",
            history["merged"],
            "--base-sha",
            history["base"],
            "--pr",
            "9",
            "--prompt",
            str(prompt),
        ]
    )
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["class"] == MERGE and printed["files"] == ["pkg/app.py"]
    written = prompt.read_text(encoding="utf-8")
    assert COMPLIANCE_PROMPT in written and "Base change in pkg/lib.py" in written
    # The clean merge resolved nothing itself, so the prompt carries no diff of what the base brought.
    assert "```diff" not in written


def test_review_scope_command_without_prompt_or_diff(
    history: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["review-scope", "--repo", str(history["repo"]), "--reviewed", history["merged"]]
    assert a38.main([*args, "--head", history["merged"], "--base-sha", history["base"]]) == 0
    assert json.loads(capsys.readouterr().out)["class"] == SAME
    prompt = tmp_path / "p.txt"
    assert a38.main([*args, "--head", history["merged"], "--base-sha", history["base"], "--prompt", str(prompt)]) == 0
    assert "```diff" not in prompt.read_text(encoding="utf-8")


@pytest.mark.parametrize("classes", [False, True])
@pytest.mark.parametrize("kind", [MERGE, MARKDOWN])
def test_the_reduced_start_text_carries_the_finding_classes_only_with_the_switch(
    history: dict, kind: str, classes: bool
) -> None:
    """Review 2 of #2294 (D2): with the switch `finding_classes` (`classes`) the reduced review of a merge or Markdown
    head ends with the finding classes - the classes and harms, the to-do list first, the to-dos claimed done, the
    class of each finding and the harm of each merge blocker - and keeps its reduced scope; off, it is exactly as
    before."""
    repo = history["repo"]
    if kind == MARKDOWN:
        head = _commit(repo, {"docs/a.md": "Text.\n"}, "Docs.")
        scope = scope_of(repo, reviewed=history["merged"], head=head, base=history["base"])
    else:
        scope = scope_of(repo, reviewed=history["reviewed"], head=history["merged"], base=history["base"])
    assert scope.head_class == kind
    before = start_text(scope, compliance=COMPLIANCE_PROMPT, number=7)
    text = start_text(scope, compliance=COMPLIANCE_PROMPT, number=7, classes=classes)
    assert "reduced review of head" in text
    if not classes:
        assert text == before
        assert "task.todo_list" not in text
        return
    assert text == before + "\n".join(CLASSES_REDUCED) + "\n"  # the reduced scope stays, the classes follow it
    for word in ("task.todo_list", "claim as done", "merge_blocker", "task_todo", "hint", "false_rule"):
        assert word in text
    assert "the harm of every merge blocker" in text


def test_a_full_head_keeps_the_full_start_text_with_the_switch(history: dict) -> None:
    """A head that needs the full review gets the job's own prompt, which names the classes itself: `--classes`
    changes nothing of its start text."""
    repo = history["repo"]
    head = _commit(repo, {"pkg/app.py": "VALUE = 3\n"}, "Code.")
    scope = scope_of(repo, reviewed=history["merged"], head=head, base=history["base"])
    assert scope.head_class not in (MERGE, MARKDOWN)
    off = start_text(scope, compliance=COMPLIANCE_PROMPT, number=None)
    assert start_text(scope, compliance=COMPLIANCE_PROMPT, number=None, classes=True) == off


def _conflict(history: dict, *, resolved: str = "def f():\n    return 8\n") -> tuple[str, str, str]:
    """Both sides changed `pkg/lib.py`: the reviewed head, the merge that resolved the conflict, and the base."""
    repo = history["repo"]
    reviewed = _commit(repo, {"pkg/lib.py": "def f():\n    return 5\n"}, "Feature again.")
    _run(repo, "checkout", "-q", "develop")
    base = _commit(repo, {"pkg/lib.py": "def f():\n    return 3\n"}, "Develop again.")
    _run(repo, "checkout", "-q", "feature")
    merge = ["git", "-C", str(repo), "merge", "-q", "--no-edit", "develop"]
    assert subprocess.run(merge, capture_output=True, check=False).returncode != 0  # a real conflict
    return reviewed, _commit(repo, {"pkg/lib.py": resolved}, "Merge develop."), base


def _started(history: dict, reviewed: str, base: str = "develop") -> str:
    """The commit a review of `reviewed` against `base` starts its diff at."""
    return _run(history["repo"], "merge-base", reviewed, base)


def _fetched(history: dict) -> str:
    """The tip of `develop`, which the clone of a new bundle holds as the base branch of its remote."""
    tip = _run(history["repo"], "rev-parse", "develop")
    _run(history["repo"], "update-ref", "refs/remotes/origin/base", tip)
    return tip


def _proof(history: dict, reviewed: str) -> dict[str, str]:
    """The two commits the hub's job names for `reviewed`, in a clone with the present base."""
    return {"reviewed_base": _started(history, reviewed), "base_tip": _fetched(history)}


def _proof_args(history: dict, reviewed: str) -> list[str]:
    proof = _proof(history, reviewed)
    return ["--reviewed-base", proof["reviewed_base"], "--base-tip", proof["base_tip"]]


@pytest.mark.parametrize("classes", [False, True])
@pytest.mark.parametrize("run", [1, 2])
def test_a_conflict_resolution_gets_the_reduced_review_of_each_run_while_the_records_decide(
    history: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str], run: int, classes: bool
) -> None:
    """ADR-3099: a head that only merged the base since the last clean record of a run gets that run over the conflict
    resolution, Review 1 and Review 2 alike, and the ordinary record of the run."""
    reviewed, head, base = _conflict(history)
    prompt = tmp_path / "prompt.txt"
    args = ["review-scope", "--repo", str(history["repo"]), "--reviewed", reviewed, "--head", head]
    args += ["--base-sha", base, "--pr", "7", "--prompt", str(prompt), "--records", "--run", str(run)]
    started = _started(history, reviewed)
    args += _proof_args(history, reviewed)
    assert a38.main([*args, *(["--classes"] if classes else [])]) == 0
    assert json.loads(capsys.readouterr().out)["class"] == MERGE
    text = prompt.read_text(encoding="utf-8")
    assert text.startswith(COMPLIANCE_PROMPT + "\n")
    assert f"This is the reduced Review {run} of head {head} of pull request #7" in text
    assert f"The last head with a clean Review {run} record is {reviewed}" in text
    assert f"Merge {head}: branch {reviewed} with base {base}." in text
    assert "git show --remerge-diff <merge>" in text and "its callers, its tests" in text
    assert "Every merge blocker you find there holds the merge as in any review" in text
    assert "requests changes" in text and "is no release base" in text
    assert "Check that the base is still the one the earlier review read its diff against" in text
    assert f"names that head with the base commit {started} and the proved base tip {base}, which" in text
    assert "that was not rewritten" in text and "the summary of that review" not in text
    assert f"The command found both in {base}, which must be the newest commit of the pull request's base" in text
    assert "a commit computed from today's base proves nothing" in text
    assert f"every rejected verdict on an earlier head is older than every passed verdict on {reviewed}" in text
    assert "The list of verdicts is not truncated" in text and "The list names no run" in text
    assert f"names that head as the last head with a clean Review {run} record" in text
    assert "passed verdicts of two sessions name it" in text and "review_record accepted" in text
    assert ("has review2_model, also as null, only the platform job shows it" in text) is (run == 2)
    assert "does not hold or cannot be read, review the complete diff of pull request #7." in text
    assert "a verdict passed names" not in text and "the newest verdict" not in text
    assert "Where a resolution cannot be judged on its own" in text
    assert "review the complete diff of pull request #7 and say so" in text
    assert RESULT_RECORD.format(run=run) in text
    assert RESULT_COMMENT not in text and RECORDS_FULL not in text
    assert (CLASSES_REDUCED[0] in text) is classes
    assert "never hold the comment" not in text
    diff = text.split("```diff\n")[1]
    assert "+    return 8" in diff and "return 3" in diff and "return 5" in diff


def test_a_chain_of_base_merges_reads_every_resolution_while_the_records_decide(history: dict) -> None:
    repo = history["repo"]
    reviewed, first, _base = _conflict(history)
    _run(repo, "checkout", "-q", "develop")
    base = _commit(repo, {"pkg/lib.py": "def f():\n    return 4\n"}, "Develop once more.")
    _run(repo, "checkout", "-q", "feature")
    subprocess.run(["git", "-C", str(repo), "merge", "-q", "develop"], capture_output=True, check=False)
    head = _commit(repo, {"pkg/lib.py": "def f():\n    return 9\n"}, "Merge develop again.")
    scope = scope_of(repo, reviewed=reviewed, head=head, base=base, records=True, **_proof(history, reviewed))
    assert reviewed_class(scope, records=True) == MERGE
    assert [merge["merge"] for merge in scope.merges] == [head, first]
    diff = diff_of(repo, scope)
    assert "+    return 8" in diff and "+    return 9" in diff


def _refused(history: dict, case: str) -> tuple[str, str, str]:
    """The reviewed head, a head that gets no reduced review while the records decide, and the base."""
    repo = history["repo"]
    reviewed, head, base = _conflict(history)
    if case == "own code after the merge":
        head = _commit(repo, {"pkg/app.py": "VALUE = 3\n"}, "Code.")
    elif case == "own Markdown after the merge":
        head = _commit(repo, {"docs/a.md": "Text.\n"}, "Docs.")
    elif case == "Markdown only":
        reviewed, head = head, _commit(repo, {"docs/a.md": "Text.\n"}, "Docs.")
    elif case == "a merge of another branch":
        _run(repo, "checkout", "-q", "-b", "other", base)
        _commit(repo, {"pkg/other.py": "y = 1\n"}, "Other.")
        _run(repo, "checkout", "-q", "feature")
        _run(repo, "merge", "-q", "--no-edit", "other")
        head = _run(repo, "rev-parse", "HEAD")
    elif case == "a file the branch had not changed":
        (repo / "pkg/far.py").write_text("x = 7\n", encoding="utf-8")
        _run(repo, "commit", "-q", "-a", "--amend", "--no-edit")
        head = _run(repo, "rev-parse", "HEAD")
    elif case == "an unreadable reviewed commit":
        reviewed = "0" * 40
    elif case == "a base that does not hold the merged commit":
        base = history["base"]
    return reviewed, head, base


@pytest.mark.parametrize("run", [1, 2])
@pytest.mark.parametrize(
    "case",
    [
        "own code after the merge",
        "own Markdown after the merge",
        "Markdown only",
        "a merge of another branch",
        "a file the branch had not changed",
        "an unreadable reviewed commit",
        "a base that does not hold the merged commit",
    ],
)
def test_every_other_later_head_gets_the_full_review_while_the_records_decide(
    history: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str, run: int
) -> None:
    """Whatever is no merge of the base alone, or cannot be read, counts as changed: the class is `full`, and the text
    asks for the complete diff and the record of the run, without a diff and without an earlier verdict."""
    reviewed, head, base = _refused(history, case)
    prompt = tmp_path / "prompt.txt"
    args = ["review-scope", "--repo", str(history["repo"]), "--reviewed", reviewed, "--head", head]
    args += ["--base-sha", base, "--pr", "7", "--prompt", str(prompt), "--records", "--run", str(run)]
    if case != "an unreadable reviewed commit":
        args += _proof_args(history, reviewed)
    assert a38.main(args) == 0
    assert json.loads(capsys.readouterr().out)["class"] == FULL
    text = prompt.read_text(encoding="utf-8")
    assert "Review the complete diff of pull request #7." in text
    assert RECORDS_FULL in text and RESULT_RECORD.format(run=run) in text
    assert "reduced Review" not in text and "```diff" not in text


@pytest.mark.parametrize("run", [1, 2])
@pytest.mark.parametrize("named", ["the base it was reviewed against", "nothing", "no commit"])
def test_a_retargeted_pull_request_gets_the_full_review_while_the_records_decide(
    history: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str], named: str, run: int
) -> None:
    """ADR-3099 point 3: reviewed against another feature branch, moved to `develop`, then merged with `develop`: the
    diff now holds that branch's code, which no review of the pull request read, so the class is `full`."""
    repo = history["repo"]
    _run(repo, "checkout", "-q", "-b", "other", "develop")
    other = _commit(repo, {"pkg/auth.py": "ALLOWED = True\n"}, "Another feature.")
    _run(repo, "checkout", "-q", "-b", "stacked")
    reviewed = _commit(repo, {"pkg/new.py": "VALUE = 1\n"}, "The reviewed change.")
    assert _run(repo, "diff", "--name-only", f"other...{reviewed}").split() == ["pkg/new.py"]
    _run(repo, "checkout", "-q", "develop")
    base = _commit(repo, {"pkg/far.py": "x = 9\n"}, "Develop again.")
    _run(repo, "checkout", "-q", "stacked")
    _run(repo, "merge", "-q", "--no-edit", "develop")
    head = _run(repo, "rev-parse", "HEAD")
    assert _run(repo, "diff", "--name-only", f"develop...{head}").split() == ["pkg/auth.py", "pkg/new.py"]
    prompt = tmp_path / "prompt.txt"
    args = ["review-scope", "--repo", str(repo), "--reviewed", reviewed, "--head", head, "--base-sha", base]
    args += ["--prompt", str(prompt), "--records", "--run", str(run)]
    value = {"the base it was reviewed against": _started(history, reviewed, "other"), "no commit": "develop"}
    assert value["the base it was reviewed against"] == other
    assert _fetched(history) == base
    args += ["--reviewed-base", value[named], "--base-tip", base] if named in value else []
    assert a38.main(args) == 0
    assert json.loads(capsys.readouterr().out)["class"] == FULL
    text = prompt.read_text(encoding="utf-8")
    assert "Review the complete diff of this pull request." in text and "reduced Review" not in text


@pytest.mark.parametrize("delivered", ["the commit before", "the dropped commit"])
def test_a_base_rewritten_under_its_name_gets_the_full_review_while_the_records_decide(
    history: dict, delivered: str
) -> None:
    """ADR-3099 point 3: the reviewed head holds a commit of the base that a force-push of the base dropped; merged
    with the new base the diff holds that commit's file, which no review of the pull request read. The hub does not know
    the force-push yet: its proved tip is still the dropped commit. The base commit named beside it may be that commit
    or an older one the new base holds: the proved tip shows the rewrite either way."""
    repo = history["repo"]
    before = _run(repo, "rev-parse", "develop")
    _run(repo, "checkout", "-q", "develop")
    dropped = _commit(repo, {"pkg/auth.py": "ALLOWED = True\n"}, "On the base for a while.")
    _run(repo, "checkout", "-q", "-b", "rewritten")
    reviewed = _commit(repo, {"pkg/new.py": "VALUE = 1\n"}, "The reviewed change.")
    assert _run(repo, "diff", "--name-only", f"develop...{reviewed}").split() == ["pkg/new.py"]
    _run(repo, "checkout", "-q", "develop")
    _run(repo, "reset", "-q", "--hard", before)
    base = _commit(repo, {"pkg/far.py": "x = 9\n"}, "The base written anew.")
    _run(repo, "checkout", "-q", "rewritten")
    _run(repo, "merge", "-q", "--no-edit", "develop")
    head = _run(repo, "rev-parse", "HEAD")
    assert _run(repo, "diff", "--name-only", f"develop...{head}").split() == ["pkg/auth.py", "pkg/new.py"]
    named = {"reviewed": reviewed, "head": head, "base": base, "records": True}
    assert classify(GitReader(repo), **named) == MERGE  # the line alone shows only a merge of the base
    started = before if delivered == "the commit before" else dropped
    assert _fetched(history) == base
    assert scope_of(repo, **named, reviewed_base=started, base_tip=dropped).head_class == FULL
    # the hub got neither the push of that commit nor its reset, so its proved tip is the commit before; the merge base
    # its comparison read while the base still held the commit is the dropped one, which that tip and the base lack
    assert scope_of(repo, **named, reviewed_base=dropped, base_tip=before).head_class == FULL


@pytest.mark.parametrize(
    "case",
    [
        "no tip",
        "no base commit",
        "a short tip",
        "a tip the clone does not have",
        "a tip that does not hold the base commit",
        "a base that is no branch tip",
        "the pull request's own branch as the base",
        "a short head",
        "tips that cannot be read",
    ],
)
def test_a_base_that_is_not_proved_gets_the_full_review_while_the_records_decide(
    history: dict, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """ADR-3099 point 3: every value the proof rests on is shown by the commits of the clone, or the class is `full`."""
    repo = history["repo"]
    reviewed, head, base = _conflict(history)
    proof: dict[str, str | None] = {**_proof(history, reviewed)}
    named = {"reviewed": reviewed, "head": head, "base": base, "records": True}
    assert scope_of(repo, **named, **proof).head_class == MERGE
    if case == "no tip":
        proof["base_tip"] = None
    elif case == "no base commit":
        proof["reviewed_base"] = None
    elif case == "a short tip":
        proof["base_tip"] = base[:12]
    elif case == "a tip the clone does not have":
        proof["base_tip"] = "0" * 40
    elif case == "a tip that does not hold the base commit":
        proof = {"reviewed_base": base, "base_tip": proof["reviewed_base"]}
    elif case == "a base that is no branch tip":  # the proved tip repeated, while the clone's base is another commit
        _run(repo, "update-ref", "refs/remotes/origin/base", history["base"])
    elif case == "the pull request's own branch as the base":
        _run(repo, "update-ref", "refs/remotes/origin/head", head)
        named["base"] = head
    elif case == "a short head":
        named["head"] = head[:12]
    else:
        _failing(monkeypatch, "for-each-ref")
    assert classify(GitReader(repo), **named) == MERGE  # the line alone would give the reduced review
    assert scope_of(repo, **named, **proof).head_class == FULL


def test_the_base_an_earlier_review_names_itself_proves_the_base_without_a_job(history: dict) -> None:
    """A session without the hub's job names the base commit of that review for both values; the text asks for it."""
    reviewed, head, base = _conflict(history)
    started = _started(history, reviewed)
    _fetched(history)
    named = {"reviewed": reviewed, "head": head, "base": base, "records": True}
    scope = scope_of(history["repo"], **named, reviewed_base=started, base_tip=started)
    assert scope.head_class == MERGE
    text = start_text(scope, compliance=COMPLIANCE_PROMPT, number=7, records=True)
    assert f"or the summary of that review names {started} as its base commit or the commit its diff started" in text


@pytest.mark.parametrize("named", ["the tip of the base", "the commit its diff started at"])
def test_a_base_that_only_moved_on_keeps_the_reduced_review_while_the_records_decide(history: dict, named: str) -> None:
    """The tip the base had when the reviewed head came may be newer than the commit its diff started at, and the base
    of the clone newer than the proved tip."""
    repo = history["repo"]
    reviewed = _commit(repo, {"pkg/lib.py": "def f():\n    return 5\n"}, "Feature again.")
    started = _started(history, reviewed)
    _run(repo, "checkout", "-q", "develop")
    tip = _commit(repo, {"pkg/far.py": "x = 8\n"}, "The tip at that time.")
    base = _commit(repo, {"pkg/far.py": "x = 9\n"}, "Develop again.")
    _run(repo, "checkout", "-q", "feature")
    _run(repo, "merge", "-q", "--no-edit", "develop")
    head = _run(repo, "rev-parse", "HEAD")
    assert tip != started
    value = tip if named == "the tip of the base" else started
    assert _fetched(history) == base
    proof = {"reviewed_base": value, "base_tip": tip}
    scope = scope_of(repo, reviewed=reviewed, head=head, base=base, records=True, **proof)
    assert scope.head_class == MERGE


def _pointer(repo: Path, commit: str) -> None:
    """The submodule `vendor/lib` at `commit` in the index, with an empty directory as in a clone without submodules."""
    (repo / "vendor/lib").mkdir(parents=True, exist_ok=True)
    _run(repo, "update-index", "--add", "--cacheinfo", f"160000,{commit},vendor/lib")


@pytest.mark.parametrize("records", [False, True])
@pytest.mark.parametrize("own", [False, True])
def test_a_merge_that_moves_a_submodule_is_never_taken_for_a_clean_one(history: dict, own: bool, records: bool) -> None:
    """`ignore = all` in `.gitmodules` hides a moved submodule from a plain `git diff`. A merge that moves one the
    branch had not changed is `full`; one the branch had moved itself is a resolution, and the reviewer reads it."""
    repo = history["repo"]
    modules = '[submodule "lib"]\n\tpath = vendor/lib\n\turl = ../lib\n\tignore = all\n'
    _run(repo, "checkout", "-q", "develop")
    (repo / ".gitmodules").write_text(modules, encoding="utf-8")
    _run(repo, "add", ".gitmodules")
    _pointer(repo, "1" * 40)
    _run(repo, "commit", "-q", "-m", "A submodule.")
    _run(repo, "checkout", "-q", "feature")
    _run(repo, "merge", "-q", "--no-edit", "develop")
    if own:
        _pointer(repo, "2" * 40)
        _run(repo, "commit", "-q", "-m", "The submodule moves.")
    reviewed = _run(repo, "rev-parse", "HEAD")
    _run(repo, "checkout", "-q", "develop")
    base = _commit(repo, {"pkg/far.py": "x = 9\n"}, "Develop again.")
    _run(repo, "checkout", "-q", "feature")
    _run(repo, "merge", "-q", "--no-commit", "--no-ff", "develop")
    _pointer(repo, "3" * 40)
    _run(repo, "commit", "-q", "-m", "Merge develop.")
    head = _run(repo, "rev-parse", "HEAD")
    assert _run(repo, "ls-tree", "HEAD", "vendor/lib").split()[2] == "3" * 40
    assert "vendor/lib" not in _run(repo, "diff", "--name-only", reviewed, head).split()  # a plain diff hides it
    proof = _proof(history, reviewed) if records else {}
    scope = scope_of(repo, reviewed=reviewed, head=head, base=base, records=records, **proof)
    assert reviewed_class(scope, records=records) == (MERGE if own else FULL)
    assert ("+Subproject commit " + "3" * 40 in diff_of(repo, scope)) is own
    assert [entry["path"] for entry in scope.brought] == (["vendor/lib"] if own else [])


def test_a_merge_base_that_cannot_be_read_proves_no_base(history: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    reviewed, head, base = _conflict(history)
    named = {"reviewed": reviewed, "head": head, "base": base, **_proof(history, reviewed)}
    assert a38_head_class._same_base(history["repo"], **named)
    with monkeypatch.context() as patched:
        _failing(patched, "--all")
        assert not a38_head_class._same_base(history["repo"], **named)
    _failing(monkeypatch, "merge-base")
    assert not a38_head_class._same_base(history["repo"], **named)


@pytest.mark.parametrize("flag", ["--remerge-diff", "--numstat"])
def test_a_resolution_git_cannot_show_gets_the_full_review_while_the_records_decide(
    history: dict, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    """The comment mode falls back to the complete merge diff; a record's reduced review needs the resolution itself."""
    reviewed, head, base = _conflict(history)
    _failing(monkeypatch, flag)
    scope = scope_of(history["repo"], reviewed=reviewed, head=head, base=base)
    assert reviewed_class(scope) == MERGE
    assert reviewed_class(scope, records=True) == FULL
    text = start_text(scope, compliance=COMPLIANCE_PROMPT, number=7, records=True)
    assert "Review the complete diff of pull request #7." in text


def _breaking(monkeypatch: pytest.MonkeyPatch, sha: str, after: int) -> None:
    """Reading the parents of `sha` works `after` times and fails from then on."""
    real, reads = GitReader.parents, []

    def parents(self: GitReader, commit: str) -> tuple[str, ...] | None:
        if commit == sha:
            reads.append(commit)
            if len(reads) > after:
                return None
        return real(self, commit)

    monkeypatch.setattr(GitReader, "parents", parents)


@pytest.mark.parametrize("records", [False, True])
@pytest.mark.parametrize("broken", ["the head", "an earlier merge"])
def test_a_line_that_cannot_be_read_again_gets_the_full_review(
    history: dict, monkeypatch: pytest.MonkeyPatch, records: bool, broken: str
) -> None:
    """The class walks the line and the text walks it again: a second walk that fails, at once or after the first
    merge, never leaves a merge out in silence."""
    repo = history["repo"]
    reviewed, first, _base = _conflict(history)
    _run(repo, "checkout", "-q", "develop")
    base = _commit(repo, {"pkg/far.py": "x = 4\n"}, "Develop once more.")
    _run(repo, "checkout", "-q", "feature")
    _run(repo, "merge", "-q", "--no-edit", "develop")
    head = _run(repo, "rev-parse", "HEAD")
    named = {"reviewed": reviewed, "head": head, "base": base, "records": records, **_proof(history, reviewed)}
    assert reviewed_class(scope_of(repo, **named), records=records) == MERGE
    _breaking(monkeypatch, head if broken == "the head" else first, 1)
    scope = scope_of(repo, **named)
    assert reviewed_class(scope, records=records) == FULL
    text = start_text(scope, compliance=COMPLIANCE_PROMPT, number=7, records=records)
    assert "Review the complete diff of pull request #7." in text


def test_a_list_of_files_that_cannot_be_read_gets_the_full_review(
    history: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    reviewed, head, base = _conflict(history)
    real = GitReader.compare

    def compare(self: GitReader, earlier: str, later: str) -> tuple[str, list[str] | None]:
        return (UNREADABLE, None) if (earlier, later) == (base, head) and asked else real(self, earlier, later)

    asked: list[bool] = []
    monkeypatch.setattr(GitReader, "compare", compare)
    named = {"reviewed": reviewed, "head": head, "base": base, "records": True, **_proof(history, reviewed)}
    assert scope_of(history["repo"], **named).head_class == MERGE
    real_line = a38_head_class._first_parent_line

    def line(*args: object) -> object:
        asked.append(True)
        return real_line(*args)

    monkeypatch.setattr(a38_head_class, "_first_parent_line", line)
    assert scope_of(history["repo"], **named).head_class == FULL


def test_a_merge_without_its_resolution_is_no_reduced_review_while_the_records_decide() -> None:
    """Every merge needs its own entry, and there must be a merge at all."""
    merges = [{"merge": H, "branch": M1, "base": P2}, {"merge": M1, "branch": D, "base": P2}]
    assert reviewed_class(Scope(MERGE, D, H, merges=merges, resolutions={H: "", M1: ""}), records=True) == MERGE
    assert reviewed_class(Scope(MERGE, D, H, merges=merges, resolutions={H: ""}), records=True) == FULL
    assert reviewed_class(Scope(MERGE, D, H, merges=merges, resolutions=None), records=True) == FULL
    assert reviewed_class(Scope(MERGE, D, H), records=True) == FULL


@pytest.mark.parametrize("case", ["Markdown only", "nothing"])
def test_a_merge_that_changed_only_markdown_or_nothing_stays_a_merge_while_the_records_decide(
    history: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    """The line is read before the list of changed files: a conflict in Markdown alone, or one resolved with the
    branch's own version, gets the reduced review of the records and stays `markdown` for the review comments."""
    repo = history["repo"]
    name = "docs/a.md" if case == "Markdown only" else "pkg/lib.py"
    reviewed = _commit(repo, {name: "ours = 1\n"}, "Feature again.")
    _run(repo, "checkout", "-q", "develop")
    base = _commit(repo, {name: "theirs = 1\n"}, "Develop again.")
    _run(repo, "checkout", "-q", "feature")
    merge = ["git", "-C", str(repo), "merge", "-q", "--no-edit", "develop"]
    assert subprocess.run(merge, capture_output=True, check=False).returncode != 0  # a real conflict
    (repo / name).write_text("both = 2\n" if case == "Markdown only" else "ours = 1\n", encoding="utf-8")
    _run(repo, "add", "-A")
    _run(repo, "commit", "-q", "-m", "Merge develop.")
    head = _run(repo, "rev-parse", "HEAD")
    prompt = tmp_path / "prompt.txt"
    args = ["review-scope", "--repo", str(repo), "--reviewed", reviewed, "--head", head, "--base-sha", base]
    assert a38.main(args) == 0
    assert json.loads(capsys.readouterr().out)["class"] == MARKDOWN
    args += [*_proof_args(history, reviewed), "--records", "--run", "2", "--prompt", str(prompt)]
    assert a38.main(args) == 0
    assert json.loads(capsys.readouterr().out)["class"] == MERGE
    text = prompt.read_text(encoding="utf-8")
    assert f"This is the reduced Review 2 of head {head}" in text
    assert "theirs = 1" in text.split("```diff\n")[1]


@pytest.mark.parametrize("kind", [MERGE, MARKDOWN])
def test_the_reduced_review_of_the_comments_stays_as_it_is(history: dict, kind: str) -> None:
    """Without `records` a merge or Markdown head keeps the reduced review of ADR-1193 and its review comment."""
    repo = history["repo"]
    if kind == MARKDOWN:
        head = _commit(repo, {"docs/a.md": "Text.\n"}, "Docs.")
        scope = scope_of(repo, reviewed=history["merged"], head=head, base=history["base"])
    else:
        scope = scope_of(repo, reviewed=history["reviewed"], head=history["merged"], base=history["base"])
    text = start_text(scope, compliance=COMPLIANCE_PROMPT, number=7)
    assert reviewed_class(scope) == kind
    assert "reduced review of head" in text and "their verdict stands" in text and RESULT_COMMENT in text
    assert RECORDS_FULL not in text and "review.verdict" not in text


def test_a_full_head_keeps_its_start_text_and_asks_for_the_record_while_the_records_decide(history: dict) -> None:
    """A head that needs the full review keeps its start text; with `records` it only adds the two record lines."""
    repo = history["repo"]
    head = _commit(repo, {"pkg/app.py": "VALUE = 3\n"}, "Code.")
    scope = scope_of(repo, reviewed=history["merged"], head=head, base=history["base"])
    off = start_text(scope, compliance=COMPLIANCE_PROMPT, number=None)
    assert reviewed_class(scope, records=True) == scope.head_class == FULL
    assert start_text(scope, compliance=COMPLIANCE_PROMPT, number=None, records=True) == off + "\n".join(
        [RECORDS_FULL, RESULT_RECORD.format(run=1), ""]
    )


def test_a_merge_without_a_resolution_names_the_base_changes_and_no_diff_with_records(
    history: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A merge git made alone holds no resolution: the reduced text names what the base brought, without a diff; the
    run defaults to Review 1."""
    prompt = tmp_path / "prompt.txt"
    args = ["review-scope", "--repo", str(history["repo"]), "--reviewed", history["reviewed"], "--records"]
    args += ["--head", history["merged"], "--base-sha", history["base"], "--prompt", str(prompt)]
    args += _proof_args(history, history["reviewed"])
    assert a38.main(args) == 0
    assert json.loads(capsys.readouterr().out)["class"] == MERGE
    written = prompt.read_text(encoding="utf-8")
    assert RESULT_RECORD.format(run=1) in written and "of this pull request" in written
    assert f"Base change in pkg/lib.py (merge {history['merged']}): +1 -1." in written
    assert "```diff" not in written


@pytest.mark.parametrize("records", [False, True])
def test_review_scope_command_leaves_the_diff_of_a_markdown_head_out_with_records(
    history: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str], records: bool
) -> None:
    """A Markdown head has a diff that is not empty: the command writes it into the reduced review's text without
    `--records` and leaves it out with it, where the head gets the full review."""
    repo = history["repo"]
    head = _commit(repo, {"docs/a.md": "A changed text.\n"}, "Docs.")
    prompt = tmp_path / "prompt.txt"
    args = ["review-scope", "--repo", str(repo), "--reviewed", history["merged"], "--head", head]
    args += ["--base-sha", history["base"], "--prompt", str(prompt)]
    assert a38.main([*args, *(["--records"] if records else [])]) == 0
    assert json.loads(capsys.readouterr().out)["class"] == (FULL if records else MARKDOWN)
    written = prompt.read_text(encoding="utf-8")
    assert ("```diff" in written) is not records
    assert ("+A changed text." in written) is not records


def test_review_scope_with_records_keeps_the_class_same(history: dict) -> None:
    """The head is the last reviewed head: `--records` keeps the class `same`, as the help says."""
    scope = scope_of(history["repo"], reviewed=history["merged"], head=history["merged"], base=history["base"])
    assert reviewed_class(scope, records=True) == scope.head_class == SAME


@pytest.mark.parametrize("classes", [False, True])
def test_review_scope_command_with_classes(
    history: dict, tmp_path: Path, capsys: pytest.CaptureFixture[str], classes: bool
) -> None:
    prompt = tmp_path / "prompt.txt"
    args = ["review-scope", "--repo", str(history["repo"]), "--reviewed", history["reviewed"]]
    args += ["--head", history["merged"], "--base-sha", history["base"], "--prompt", str(prompt)]
    assert a38.main([*args, *(["--classes"] if classes else [])]) == 0
    assert json.loads(capsys.readouterr().out)["class"] == MERGE
    assert (CLASSES_REDUCED[0] in prompt.read_text(encoding="utf-8")) is classes
