"""U-GST-contract-version: the contracts a guest validates against belong to its version (HOT-23, HOT-43, ADR-491).

A guest checks the runner's answers and requests against the contracts bundled into its golden and refuses what they
do not allow (`request_invalid`); the tool call of the session then times out. On 2026-11-26 `get_context` failed
that way on every VM of the previous golden: KOR-52 added `agent` and `children` to the answer, the guest version
stayed 0.4.0, and the runner could not tell the old guests from the new ones.

So a change to the guest's contracts gives the guest a new version, and the runner gives new fields only to guests that
have the change (`agent_runner.subagents.guest_features`). Before HOT-43 the digests stood in a table here, one row
per version, and every two pull requests that changed guest contracts conflicted in it (8 of 69 merges from
2026-11-20 to 2026-12-01); after HOT-43 they still conflicted in the two lines `__version__` and `CONTRACTS_DIGEST`
of `src/agent_guest/__init__.py`, because each pull request picked its version before it was merged. Now each change
is one file `src/agent_guest/contract_changes/<NAME>.json`, the version is derived from them
(`agent_guest.contract_version`) and `scripts/guest_version.py` checks a tree against its base (ADR-491).
`test_two_pull_requests_merge_in_either_order` proves the goal in a git repository of its own.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import agent_guest
from agent_guest import contract_version
from agent_runner.vm import golden

REPO_ROOT = Path(__file__).resolve().parents[3]


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("guest_version", REPO_ROOT / "scripts" / "guest_version.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SCRIPT = _script()
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}
OBJECTS: dict[str, Any] = {
    "$defs": {
        "first": {"type": "object", "properties": {"x": {"type": "string"}}, "additionalProperties": False},
        "padding": {"type": "object", "properties": {"p": {"type": "integer"}, "q": {"type": "integer"}}},
        "second": {"type": "object", "properties": {"x": {"type": "string"}}, "additionalProperties": False},
    }
}


# -- a tree in the layout of this repository -----------------------------------------------------------------------


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def dump(path: Path, value: Any) -> None:
    write(path, json.dumps(value, indent=2) + "\n")


def tree(root: Path, *, legacy: str | None = None, base: str = "0.31.0") -> Path:
    """What `golden.load_guest_source` and `guest_contracts` read: the guest's contracts, a reference into
    `common.json`, and either `contract_changes/base.json` or (`legacy`) the version line of the former rule."""
    write(root / "images" / "golden.yaml", "vmType: vz\n")
    write(root / "images" / "provision" / "install.sh", "#!/bin/sh\n")
    dump(root / "images" / "versions.json", {"claude_code": "2.1.400", "ubuntu_image_digest": "sha256:ab"})
    if legacy is None:
        write(root / "src" / "agent_guest" / "__init__.py", '"""G."""\n')
        dump(root / "src" / "agent_guest" / "contract_changes" / "base.json", {"version": base})
    else:
        write(root / "src" / "agent_guest" / "__init__.py", f'"""G."""\n\n__version__ = "{legacy}"\n')
    dump(root / "contracts" / "common.json", {"$defs": {"uuid": {"type": "string"}, "unused": {"type": "string"}}})
    dump(root / "contracts" / "guest" / "objects.json", OBJECTS)
    tool = {"id": {"$ref": "../common.json#/$defs/uuid"}, "example": {"$ref": "../fixtures/example.json"}}
    dump(root / "contracts" / "mcp" / "tool.json", {"properties": tool})  # fixtures/ is never bundled: not followed
    dump(root / "contracts" / "fixtures" / "example.json", {"a": 1})
    return root


def edit(root: Path, name: str, change: Callable[[Any], None]) -> None:
    path = root / "contracts" / name
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    dump(path, document)


def add_property(definition: str, key: str) -> Callable[[Any], None]:
    def change(document: Any) -> None:
        document["$defs"][definition]["properties"][key] = {"type": "string"}

    return change


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=GIT_ENV, check=False)


def commit(repo: Path, message: str) -> str:
    assert git(repo, "add", "-A").returncode == 0
    assert git(repo, "commit", "-q", "-m", message).returncode == 0
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def repository(path: Path) -> tuple[Path, str]:
    """A repository whose `develop` holds `tree()`, with `origin/develop` on it: the base of the pull requests."""
    tree(path)
    assert git(path, "init", "-q", "-b", "develop").returncode == 0
    base = commit(path, "Base.")
    assert git(path, "update-ref", "refs/remotes/origin/develop", base).returncode == 0
    return path, base


# -- the goal ------------------------------------------------------------------------------------------------------


def test_two_pull_requests_merge_in_either_order(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Two branches of one base change the same contract file and a referenced part, each the way a pull request does
    (the edit, then `--record`); merged in both orders there is no conflict and no step in between, the merged state
    passes the check against the base and its version is above the base's."""
    repo, base = repository(tmp_path / "repo")
    assert git(repo, "checkout", "-q", "-b", "a").returncode == 0
    edit(repo, "guest/objects.json", add_property("first", "y"))
    assert SCRIPT.main(["--record", "HOT-1", "--summary", "first takes y."], root=repo) == 0
    commit(repo, "First change.")
    assert git(repo, "checkout", "-q", "-b", "b", base).returncode == 0
    edit(repo, "guest/objects.json", add_property("second", "z"))
    edit(repo, "common.json", lambda document: document["$defs"]["uuid"].update(format="uuid"))
    assert SCRIPT.main(["--record", "HOT-2", "--summary", "second takes z, ids are UUIDs."], root=repo) == 0
    commit(repo, "Second change.")
    assert json.loads((repo / SCRIPT.LEDGER / "HOT-2.json").read_text(encoding="utf-8")) == {
        "summary": "second takes z, ids are UUIDs.",
        "parts": ["contracts/common.json#/$defs/uuid", "contracts/guest/objects.json"],
    }
    capsys.readouterr()
    merged = set()
    for first, second in (("a", "b"), ("b", "a")):
        assert git(repo, "checkout", "-q", "-B", "develop", base).returncode == 0
        assert git(repo, "update-ref", "refs/remotes/origin/develop", base).returncode == 0
        for branch, version in ((first, "0.32.0"), (second, "0.33.0")):
            # the pull request as it stands, checked against develop as it stands: against its merge base `base`,
            # and (the second one) merged into the moved develop, against it
            assert git(repo, "checkout", "-q", branch).returncode == 0
            assert SCRIPT.main([], root=repo) == 0
            assert capsys.readouterr().out == "agent_guest 0.32.0\n"
            assert git(repo, "checkout", "-q", "develop").returncode == 0
            done = git(repo, "merge", "--no-ff", "-q", "-m", f"Merge {branch}.", branch)
            assert done.returncode == 0, done.stdout + done.stderr  # no conflict, nothing to resolve
            # develop's own check: the merge commit against the develop it was merged into, one version higher
            assert git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD").returncode == 0
            assert SCRIPT.main([], root=repo) == 0
            assert capsys.readouterr().out == f"agent_guest {version}\n"
        assert SCRIPT.main(["--base", base], root=repo) == 0
        assert capsys.readouterr().out == "agent_guest 0.33.0\n"
        assert golden.load_guest_source(root=repo).guest_changes == ("HOT-1", "HOT-2")
        merged.add(git(repo, "rev-parse", "HEAD^{tree}").stdout)
    assert len(merged) == 1  # both orders give the same tree
    with_base = tmp_path / "base"
    with_base.mkdir()
    assert golden.load_guest_source(root=SCRIPT.base_tree(repo, base, with_base)).guest_version == "0.31.0"


def test_a_branch_can_add_build_pins_to_an_unpinned_base(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The guest comparison reads a base from before the Codex build pins without weakening build input checks."""
    repo, _ = repository(tmp_path / "repo")
    assert git(repo, "checkout", "-q", "-b", "codex-pins").returncode == 0
    versions = json.loads((repo / "images" / "versions.json").read_text(encoding="utf-8"))
    versions.update(codex="0.166.0", codex_tarball_sha256="a" * 64)
    dump(repo / "images" / "versions.json", versions)
    edit(repo, "guest/objects.json", add_property("first", "y"))
    assert SCRIPT.main(["--record", "CODEX-PINS", "--summary", "first takes y."], root=repo) == 0
    assert capsys.readouterr().out == ("wrote src/agent_guest/contract_changes/CODEX-PINS.json\nagent_guest 0.32.0\n")
    assert SCRIPT.main([], root=repo) == 0
    assert capsys.readouterr().out == "agent_guest 0.32.0\n"


def test_a_contract_change_without_a_change_file_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, _ = repository(tmp_path / "repo")
    assert git(repo, "checkout", "-q", "-b", "c").returncode == 0
    edit(repo, "common.json", lambda document: document["$defs"]["unused"].update(format="uuid"))
    commit(repo, "No guest contract uses this definition.")
    assert SCRIPT.main([], root=repo) == 0
    assert capsys.readouterr().out == "agent_guest 0.31.0\n"
    edit(repo, "guest/objects.json", add_property("first", "y"))
    commit(repo, "A guest contract change without its file.")
    assert SCRIPT.main([], root=repo) == 1
    out = capsys.readouterr().out
    assert out.startswith(
        "The contracts the guest validates against changed (contracts/guest/objects.json) but no change file was added"
    )
    assert "--record <NAME>" in out
    assert 'guest_features.Change("<NAME>")' in out
    assert out.count("\n") == 1


def test_a_branch_behind_develop_is_checked_as_develop_gets_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A part of `common.json` no guest contract uses is changed on a branch; meanwhile develop makes it a guest
    contract. Against its merge base the branch changes no guest contract - merged into develop it does: the check
    fails before the merge (also while the edit is not committed), and develop's own check fails after a merge made
    anyway. A conflict with develop fails."""
    repo, base = repository(tmp_path / "repo")
    assert git(repo, "checkout", "-q", "-b", "uses").returncode == 0
    uses = {"$ref": "../common.json#/$defs/unused"}
    edit(repo, "guest/objects.json", lambda document: document["$defs"]["first"]["properties"].update(u=uses))
    assert SCRIPT.main(["--record", "HOT-1", "--summary", "first takes u."], root=repo) == 0
    commit(repo, "The guest uses the definition.")
    assert git(repo, "checkout", "-q", "develop").returncode == 0
    assert git(repo, "merge", "--no-ff", "-q", "-m", "Merge uses.", "uses").returncode == 0
    assert git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD").returncode == 0
    assert git(repo, "checkout", "-q", "-b", "late", base).returncode == 0
    edit(repo, "common.json", lambda document: document["$defs"]["unused"].update(format="uuid"))
    capsys.readouterr()
    finding = (
        "merged into origin/develop: The contracts the guest validates against changed "
        "(contracts/common.json#/$defs/unused) but no change file was added"
    )
    assert SCRIPT.main([], root=repo) == 1  # the edit is not committed: the check merged into develop sees it
    assert capsys.readouterr().out.startswith(finding)
    commit(repo, "A definition no guest contract used when the branch began.")
    assert SCRIPT.main([], root=repo) == 1
    assert capsys.readouterr().out.startswith(finding)
    assert SCRIPT.main(["--base", base], root=repo) == 0  # against its merge base alone it passes
    capsys.readouterr()
    assert git(repo, "checkout", "-q", "develop").returncode == 0
    assert git(repo, "merge", "--no-ff", "-q", "-m", "Merge late.", "late").returncode == 0  # merged anyway
    slipped = git(repo, "rev-parse", "HEAD").stdout.strip()
    assert git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD").returncode == 0
    assert SCRIPT.main([], root=repo) == 1  # develop's history: the merge against the develop it was merged into
    assert capsys.readouterr().out.startswith(
        f"develop {slipped[:12]}: The contracts the guest validates against changed "
        "(contracts/common.json#/$defs/unused)"
    )
    assert git(repo, "checkout", "-q", "-b", "clash", base).returncode == 0
    edit(repo, "common.json", lambda document: document["$defs"]["unused"].update(format="date"))
    commit(repo, "The same definition, otherwise.")
    assert SCRIPT.main([], root=repo) == 1
    conflict, history = capsys.readouterr().out.splitlines()  # develop still holds the change that slipped through
    assert conflict == "HEAD conflicts with origin/develop: merge origin/develop into the branch, then check again"
    assert history.startswith(f"develop {slipped[:12]}: ")


def test_record_on_a_branch_behind_develop(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Develop has moved; the contract edit and the change file `--record` writes are not committed yet. The check
    merged into develop takes the working tree as it is, like the check against the merge base, and leaves the
    repository's index, HEAD and refs alone."""
    repo, base = repository(tmp_path / "repo")
    write(repo / "images" / "note.txt", "Unrelated.\n")
    commit(repo, "An unrelated change on develop.")
    assert git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD").returncode == 0
    assert git(repo, "checkout", "-q", "-b", "late", base).returncode == 0
    edit(repo, "guest/objects.json", add_property("first", "y"))
    refs_before = git(repo, "for-each-ref").stdout
    capsys.readouterr()
    assert SCRIPT.main(["--record", "HOT-1", "--summary", "first takes y."], root=repo) == 0
    assert capsys.readouterr().out == "wrote src/agent_guest/contract_changes/HOT-1.json\nagent_guest 0.32.0\n"
    assert git(repo, "status", "--porcelain").stdout == (
        " M contracts/guest/objects.json\n?? src/agent_guest/contract_changes/HOT-1.json\n"
    )
    assert git(repo, "rev-parse", "HEAD").stdout.strip() == base
    assert git(repo, "for-each-ref").stdout == refs_before


def test_develop_history_catches_a_change_that_slipped_through(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Develop squash-merges pull requests. One reached develop without its change file (develop moved between its
    last check and its merge): every later check fails on that commit until a change file names it in `covers`."""
    repo, _ = repository(tmp_path / "repo")
    assert git(repo, "checkout", "-q", "-b", "good").returncode == 0
    edit(repo, "guest/objects.json", add_property("first", "y"))
    assert SCRIPT.main(["--record", "HOT-1", "--summary", "first takes y."], root=repo) == 0
    commit(repo, "first takes y.")
    assert git(repo, "checkout", "-q", "develop").returncode == 0
    assert git(repo, "merge", "--squash", "-q", "good").returncode == 0
    commit(repo, "first takes y (#1).")  # a squash merge: one parent
    edit(repo, "guest/objects.json", add_property("second", "z"))
    slipped = commit(repo, "second takes z (#2).")
    assert git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD").returncode == 0
    assert git(repo, "checkout", "-q", "-b", "later").returncode == 0
    capsys.readouterr()
    assert SCRIPT.main([], root=repo) == 1
    out = capsys.readouterr().out
    assert out.startswith(
        f"develop {slipped[:12]}: The contracts the guest validates against changed (contracts/guest/objects.json) "
        "but no change file was added"
    )
    assert out.endswith(f'--record <NAME> --summary "<one sentence>" --covers {slipped}`\n')
    assert out.count("\n") == 1  # the squash merge with its change file passes
    assert SCRIPT.main(["--record", "FIX-1", "--summary", "S.", "--covers", "abc"], root=repo) == 2
    assert capsys.readouterr().out == "guest_version: --covers abc: a commit is named by its 40 hex digits\n"
    assert SCRIPT.main(["--record", "FIX-1", "--summary", "second takes z.", "--covers", slipped], root=repo) == 0
    assert capsys.readouterr().out == "wrote src/agent_guest/contract_changes/FIX-1.json\nagent_guest 0.33.0\n"
    repair = json.loads((repo / SCRIPT.LEDGER / "FIX-1.json").read_text(encoding="utf-8"))
    assert repair == {"summary": "second takes z.", "parts": [], "covers": [slipped]}
    assert SCRIPT.main(["--record", "FIX-1"], root=repo) == 0  # recorded again: summary and covers stay
    assert json.loads((repo / SCRIPT.LEDGER / "FIX-1.json").read_text(encoding="utf-8")) == repair
    (repo / SCRIPT.LEDGER / "FIX-1.json").unlink()
    monkeypatch.setattr(SCRIPT, "HISTORY", 0)  # a commit out of the window is not checked any more
    capsys.readouterr()
    assert SCRIPT.main([], root=repo) == 0
    assert capsys.readouterr().out == "agent_guest 0.32.0\n"


GONE = "the guest contracts or versions cannot be compared: KeyError: 'gone'"
EITHER = "this tree cannot be read either: if this tree inherited it from develop, repair develop first"


def test_a_develop_whose_guest_contracts_cannot_be_read_and_its_repair(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two pull requests crossed on develop: one removed a definition the other began to use, and develop's guest
    contracts hold a `$ref` to a part that does not exist. A branch that cannot be read either fails with findings, not
    a traceback (also `--record`); the branch that repairs develop passes with a change file that names the broken
    commit, and after its squash merge the history passes from the broken commit to the repair - also for a branch
    that began before the break and has not merged develop."""
    repo, _ = repository(tmp_path / "repo")
    assert git(repo, "checkout", "-q", "-b", "older").returncode == 0
    write(repo / "images" / "note.txt", "Unrelated.\n")
    commit(repo, "A branch that began before the break.")
    assert git(repo, "checkout", "-q", "develop").returncode == 0
    gone = {"$ref": "../common.json#/$defs/gone"}
    edit(repo, "guest/objects.json", lambda document: document["$defs"]["first"]["properties"].update(g=gone))
    broken = commit(repo, "Two pull requests crossed.")
    assert git(repo, "update-ref", "refs/remotes/origin/develop", broken).returncode == 0
    assert git(repo, "checkout", "-q", "-b", "later").returncode == 0
    capsys.readouterr()
    assert SCRIPT.main([], root=repo) == 1
    assert capsys.readouterr().out == (f"{GONE}\ndevelop {broken[:12]}: {GONE} - {EITHER}\n")
    assert SCRIPT.main(["--record", "HOT-1", "--summary", "S."], root=repo) == 2
    assert capsys.readouterr().out == f"guest_version: this tree: {GONE}\n"
    assert git(repo, "checkout", "-q", "-b", "repair", broken).returncode == 0
    edit(repo, "guest/objects.json", lambda document: document["$defs"]["first"]["properties"].pop("g"))
    hint = f'--record <NAME> --summary "<one sentence>" --covers {broken}`'
    assert SCRIPT.main([], root=repo) == 1
    without, history = capsys.readouterr().out.splitlines()
    assert without.startswith(  # the finding of HOT-23, with the reason in place of the changed parts
        f"The contracts the guest validates against changed (the base cannot be read: {GONE}) but no change file was "
        "added, so the guest version stays"
    )
    assert history.startswith(f"develop {broken[:12]}: {GONE} - a change that repairs it names the commit: ")
    assert history.endswith(hint)
    assert SCRIPT.main(["--record", "FIX-1", "--summary", "first no longer takes g."], root=repo) == 1
    assert capsys.readouterr().out.endswith(hint + "\n")  # the change file does not name the broken commit yet
    assert SCRIPT.main(["--record", "FIX-1", "--covers", broken], root=repo) == 0
    assert capsys.readouterr().out == "wrote src/agent_guest/contract_changes/FIX-1.json\nagent_guest 0.32.0\n"
    assert json.loads((repo / SCRIPT.LEDGER / "FIX-1.json").read_text(encoding="utf-8")) == {
        "summary": "first no longer takes g.",
        "parts": [],  # against a base that cannot be read there are no parts to compare
        "covers": [broken],
    }
    commit(repo, "first no longer takes g.")
    assert git(repo, "checkout", "-q", "develop").returncode == 0
    assert git(repo, "merge", "--squash", "-q", "repair").returncode == 0
    repaired = commit(repo, "first no longer takes g (#3).")
    assert git(repo, "update-ref", "refs/remotes/origin/develop", repaired).returncode == 0
    assert git(repo, "checkout", "-q", "-b", "after").returncode == 0
    assert SCRIPT.main([], root=repo) == 0
    assert capsys.readouterr().out == "agent_guest 0.32.0\n"
    assert git(repo, "checkout", "-q", "older").returncode == 0
    assert SCRIPT.main([], root=repo) == 0  # its own change files cover nothing: the repair on develop counts
    assert capsys.readouterr().out == "agent_guest 0.31.0\n"


def test_a_break_in_a_file_the_repair_no_longer_references(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The commit that broke develop changed only a file that the repaired contracts no longer reference, so the
    history does not list it. The repair is compared with its own parent, the broken commit, not with the commit listed
    before it, whose contracts still referenced that file: after its merge the history passes."""
    repo, _ = repository(tmp_path / "repo")
    dump(repo / "contracts" / "extra.json", {"$defs": {"gone": {"type": "string"}}})
    assert git(repo, "update-ref", "refs/remotes/origin/develop", commit(repo, "A file no guest uses.")).returncode == 0
    uses = {"$ref": "../extra.json#/$defs/gone"}
    edit(repo, "guest/objects.json", lambda document: document["$defs"]["first"]["properties"].update(e=uses))
    assert SCRIPT.main(["--record", "HOT-1", "--summary", "first takes e."], root=repo) == 0
    commit(repo, "first takes e (#1).")
    edit(repo, "extra.json", lambda document: document["$defs"].pop("gone"))
    broken = commit(repo, "No guest used gone when this pull request began (#2).")
    assert git(repo, "update-ref", "refs/remotes/origin/develop", broken).returncode == 0
    assert git(repo, "checkout", "-q", "-b", "repair").returncode == 0
    edit(repo, "guest/objects.json", lambda document: document["$defs"]["first"]["properties"].pop("e"))
    capsys.readouterr()
    assert SCRIPT.main(["--record", "FIX-1", "--summary", "first no longer takes e."], root=repo) == 0
    assert capsys.readouterr().out == "wrote src/agent_guest/contract_changes/FIX-1.json\nagent_guest 0.33.0\n"
    commit(repo, "first no longer takes e.")
    assert git(repo, "checkout", "-q", "develop").returncode == 0
    assert git(repo, "merge", "--squash", "-q", "repair").returncode == 0
    assert git(repo, "update-ref", "refs/remotes/origin/develop", commit(repo, "Repair (#3).")).returncode == 0
    assert git(repo, "checkout", "-q", "-b", "after").returncode == 0
    assert SCRIPT.main([], root=repo) == 0
    assert capsys.readouterr().out == "agent_guest 0.33.0\n"


def test_a_develop_whose_guest_version_cannot_be_read(tmp_path: Path) -> None:
    repo, _ = repository(tmp_path / "repo")
    dump(repo / SCRIPT.LEDGER / "base.json", {"version": "x"})
    tip = commit(repo, "A version that cannot be read.")
    assert git(repo, "update-ref", "refs/remotes/origin/develop", tip).returncode == 0
    assert SCRIPT.history(repo, tmp_path / "scratch", set()) == [
        f"develop {tip[:12]}: the guest version cannot be read (golden_source_missing) from "
        f"src/agent_guest/contract_changes or __init__.py - {EITHER}"
    ]


def test_the_history_of_a_develop_of_the_former_rule(tmp_path: Path) -> None:
    repo = tree(tmp_path / "repo", legacy="0.31.0")
    assert git(repo, "init", "-q", "-b", "develop").returncode == 0
    assert git(repo, "update-ref", "refs/remotes/origin/develop", commit(repo, "Base.")).returncode == 0
    assert SCRIPT.history(repo, tmp_path / "scratch", set()) == []  # no change files yet: nothing to check


def test_git_answers_yes_no_or_fails(tmp_path: Path) -> None:
    repo, base = repository(tmp_path / "repo")
    assert SCRIPT.holds(repo, "merge-base", "--is-ancestor", base, "HEAD") is True
    with pytest.raises(SCRIPT.Missing, match=r"^git merge-base --is-ancestor no-such-ref HEAD failed: "):
        SCRIPT.holds(repo, "merge-base", "--is-ancestor", "no-such-ref", "HEAD")
    assert git(repo, "update-ref", "-d", "refs/remotes/origin/develop").returncode == 0
    # merge-tree answers 1 (as for a conflict) for a revision it cannot read: the missing develop is no conflict
    with pytest.raises(SCRIPT.Missing, match=r"^git rev-parse --verify origin/develop\^\{commit\} failed: "):
        SCRIPT.merged(repo, tmp_path / "scratch")


def test_this_tree_keeps_hot_23(capsys: pytest.CaptureFixture[str]) -> None:
    """This repository against its merge base with `origin/develop`: every guest contract change has its file."""
    code = SCRIPT.main([], root=REPO_ROOT)
    out = capsys.readouterr().out
    assert code == 0, out
    assert out == f"agent_guest {agent_guest.__version__}\n"


# -- the check ---------------------------------------------------------------------------------------------------


def change(root: Path, name: str, parts: list[str], summary: str = "A change.") -> None:
    dump(root / SCRIPT.LEDGER / f"{name}.json", {"summary": summary, "parts": parts})


def test_the_findings_of_the_check(tmp_path: Path) -> None:
    old, new = tree(tmp_path / "old"), tree(tmp_path / "new")
    assert SCRIPT.check(old, new) == []
    change(old, "HOT-1", [])
    change(new, "HOT-1", [], "Rewritten.")
    (new / SCRIPT.LEDGER / "base.json").unlink()
    assert SCRIPT.check(old, new) == [
        "HOT-1.json, base.json: a file of src/agent_guest/contract_changes that is on the base is never changed or "
        "removed; add a new change instead"
    ]
    new = tree(tmp_path / "again")
    change(new, "HOT-1", [])
    edit(new, "guest/objects.json", add_property("first", "y"))
    change(new, "HOT-2", ["contracts/mcp/tool.json"])
    assert SCRIPT.check(old, new) == [
        "The added change files (HOT-2) list ['contracts/mcp/tool.json'] but the changed parts are "
        "['contracts/guest/objects.json']: run `python scripts/guest_version.py --record <NAME>` again."
    ]
    change(new, "HOT-2", ["contracts/guest/objects.json"], " ")
    assert SCRIPT.check(old, new) == ["HOT-2.json: the summary is no sentence"]
    write(new / SCRIPT.LEDGER / "bad name.json", "{}")
    assert SCRIPT.check(old, new) == [
        "src/agent_guest/contract_changes: bad name.json: a change file is named <NAME>.json with NAME matching "
        + contract_version.NAME_RE.pattern
    ]


def test_a_change_without_a_contract_change_and_the_version_order(tmp_path: Path) -> None:
    """A change of the guest's behaviour alone is a change file with no parts; the version never goes down."""
    old, new = tree(tmp_path / "old", legacy="0.31.0"), tree(tmp_path / "new")
    change(new, "GUEST-BEHAVIOUR", [])
    assert SCRIPT.check(old, new) == []
    old = tree(tmp_path / "older", legacy="0.32.0")
    assert SCRIPT.check(old, new) == ["the guest version 0.32.0 is not above the base's 0.32.0"]
    old = tree(tmp_path / "oldest", legacy="0.40.0")
    (new / SCRIPT.LEDGER / "GUEST-BEHAVIOUR.json").unlink()
    assert SCRIPT.check(old, new) == ["the guest version 0.31.0 is not above the base's 0.40.0"]
    dump(new / SCRIPT.LEDGER / "base.json", {"version": "x"})
    assert SCRIPT.check(old, new) == [
        "the guest version cannot be read (golden_source_missing) from src/agent_guest/contract_changes or __init__.py"
    ]


def test_what_cannot_be_compared_is_a_finding(tmp_path: Path) -> None:
    old, new = tree(tmp_path / "old"), tree(tmp_path / "new")
    edit(new, "mcp/tool.json", lambda document: document["properties"].update(gone={"$ref": "../common.json#/$defs/x"}))
    assert SCRIPT.check(old, new) == [
        "the guest contracts or versions cannot be compared: KeyError: 'x'"
    ]  # a `$ref` to a part that does not exist
    old = tree(tmp_path / "rc", legacy="0.31.0-rc1")
    assert SCRIPT.check(old, tree(tmp_path / "again")) == [
        "the guest contracts or versions cannot be compared: ValueError: invalid literal for int() with base 10: "
        "'0-rc1'"
    ]


FORM = 'X.json: not {"summary": "<one sentence>", "parts": [...], "covers": [...]?}'
NO_SENTENCE = "X.json: the summary is no sentence"
NO_LIST = "X.json: parts is no list of contract parts"
NO_COMMITS = "X.json: covers is no list of commits (40 hex digits)"
UNSORTED = "X.json: parts are not sorted and unique"
A, B = "a" * 40, "b" * 40


@pytest.mark.parametrize(
    ("data", "parts", "repaired", "problems"),
    [
        (b'{"summary": "S.", "parts": ["a", "b"]}', ["a", "b"], [], []),
        (f'{{"summary": "S.", "parts": [], "covers": ["{A}", "{B}"]}}'.encode(), [], [A, B], []),
        (b"{", [], [], ["X.json: no JSON"]),
        (b"[]", [], [], [FORM]),
        (b'{"summary": "S.", "parts": [], "more": 1}', [], [], [FORM]),
        (b'{"summary": "S."}', [], [], [FORM]),
        (b'{"summary": 1, "parts": "a"}', [], [], [NO_SENTENCE, NO_LIST]),
        (b'{"summary": "S.", "parts": [1]}', [], [], [NO_LIST]),
        (b'{"summary": "S.", "parts": ["b", "a", "a"]}', ["b", "a", "a"], [], [UNSORTED]),
        (b'{"summary": "S.", "parts": [], "covers": "x"}', [], [], [NO_COMMITS]),
        (b'{"summary": "S.", "parts": [], "covers": ["abc"]}', [], [], [NO_COMMITS]),
        (f'{{"summary": "S.", "parts": "a", "covers": ["{B}", "{A}"]}}'.encode(), [], [B, A],
         ["X.json: covers are not sorted and unique", NO_LIST]),
    ],
)  # fmt: skip
def test_the_form_of_a_change_file(data: bytes, parts: list[str], repaired: list[str], problems: list[str]) -> None:
    assert SCRIPT.read_change("X", data) == (parts, repaired, problems)


def test_record_writes_the_change_of_the_pull_request(tmp_path: Path) -> None:
    old, new = tree(tmp_path / "old"), tree(tmp_path / "new")
    change(old, "HOT-1", [])
    change(new, "HOT-1", [])
    edit(new, "guest/objects.json", add_property("first", "y"))
    edit(new, "common.json", lambda document: document["$defs"]["uuid"].update(format="uuid"))
    for name, error in (
        ("lower", f"lower: a change name matches {contract_version.NAME_RE.pattern}"),
        ("HOT-1", "HOT-1 is on the base already: a merged change is never rewritten, choose a new name"),
        ("HOT-2", "HOT-2.json is new: --summary is required"),
    ):
        with pytest.raises(ValueError, match=f"^{re.escape(error)}$"):
            SCRIPT.record(old, new, name, None)
    change(new, "HOT-3", ["contracts/common.json#/$defs/uuid"], "Ids are UUIDs.")
    path = SCRIPT.record(old, new, "HOT-2", "first takes y.")
    assert path == new / SCRIPT.LEDGER / "HOT-2.json"
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written == {"summary": "first takes y.", "parts": ["contracts/guest/objects.json"]}
    edit(new, "guest/objects.json", add_property("second", "z"))
    SCRIPT.record(old, new, "HOT-2", None)  # again after a later edit: the summary stays
    assert json.loads(path.read_text(encoding="utf-8"))["summary"] == "first takes y."
    assert SCRIPT.check(old, new) == []
    for broken in ("[]", "{"):
        write(path, broken)
        with pytest.raises(ValueError, match=r"^HOT-2\.json has no summary: give --summary$"):
            SCRIPT.record(old, new, "HOT-2", None)


# -- the command and the base ---------------------------------------------------------------------------------------


def test_the_command_reports_and_records(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, base = repository(tmp_path / "repo")
    edit(repo, "guest/objects.json", add_property("first", "y"))
    assert SCRIPT.main(["--record", "HOT-1"], root=repo) == 2
    assert capsys.readouterr().out == "guest_version: HOT-1.json is new: --summary is required\n"
    assert SCRIPT.main(["--record", "HOT-1", "--summary", "first takes y.", "--base", base], root=repo) == 0
    assert capsys.readouterr().out == "wrote src/agent_guest/contract_changes/HOT-1.json\nagent_guest 0.32.0\n"
    with pytest.raises(SystemExit) as caught:
        SCRIPT.main(["--summary", "S."], root=repo)
    assert caught.value.code == 2
    assert "--summary and --covers need --record" in capsys.readouterr().err
    assert SCRIPT.main(["--base", "no-such-revision"], root=repo) == 2
    out = capsys.readouterr().out
    assert out.startswith("guest_version: git archive --format=tar no-such-revision")
    assert out.endswith("(the check compares with the base: fetch origin/develop)\n")
    shutil.rmtree(repo / SCRIPT.LEDGER)  # a head without the directory of the change files
    assert SCRIPT.main(["--record", "HOT-2", "--summary", "S.", "--base", base], root=repo) == 2
    assert capsys.readouterr().out.startswith("guest_version: [Errno 2] No such file or directory: ")
    plain = tree(tmp_path / "plain")  # no git history at all: nothing to compare with, and it says so
    assert SCRIPT.main([], root=plain) == 2
    assert capsys.readouterr().out.startswith("guest_version: git merge-base origin/develop HEAD failed: ")


def test_the_script_runs_as_a_program(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["guest_version.py", "--help"])
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(REPO_ROOT / "scripts" / "guest_version.py"), run_name="__main__")
    assert caught.value.code == 0
    assert "--record NAME" in capsys.readouterr().out


def test_git_that_cannot_start(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.setattr(SCRIPT.subprocess, "run", broken)
    with pytest.raises(SCRIPT.Missing, match=r"^git merge-base: \[Errno 2\] No such file or directory: 'git'$"):
        SCRIPT.merge_base(tmp_path)


def test_the_base_tree_takes_regular_files_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, kind in (("contracts/", tarfile.DIRTYPE), ("contracts/a.json", tarfile.REGTYPE),
                           ("/abs.json", tarfile.REGTYPE), ("contracts/../up.json", tarfile.REGTYPE),
                           ("contracts/link.json", tarfile.SYMTYPE)):  # fmt: skip
            info = tarfile.TarInfo(name)
            info.type = kind
            data = b"{}" if kind == tarfile.REGTYPE else b""
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    monkeypatch.setattr(SCRIPT, "git", lambda *_args: buffer.getvalue())
    target = tmp_path / "base"
    assert SCRIPT.base_tree(tmp_path, "rev", target) == target
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == [
        "base", "base/contracts", "base/contracts/a.json"
    ]  # fmt: skip


def test_the_guest_contracts_follow_references_into_other_files() -> None:
    keys = set(SCRIPT.guest_contracts())
    assert {"contracts/guest/pending-answer.request.json", "contracts/mcp/objects.json"} <= keys
    assert "contracts/common.json#/$defs/uuid" in keys  # a referenced part of a file outside guest/ and mcp/
    assert "contracts/common.json" not in keys  # never the whole file: a new, unused definition changes nothing
    assert not any(key.startswith(("contracts/tools/", "contracts/changes/")) for key in keys)  # never bundled


def test_a_json_pointer_reads_objects_lists_and_escapes() -> None:
    document = {"$defs": {"a/b": [{"c~d": 1}]}}
    assert SCRIPT.part(document, "") is document
    assert SCRIPT.part(document, "/$defs/a~1b/0/c~0d") == 1
    assert list(SCRIPT.refs({"x": [{"$ref": "a.json"}, {"$ref": 3}]})) == ["a.json"]


# -- the derived version ------------------------------------------------------------------------------------------


def test_the_version_is_derived_from_the_change_files(tmp_path: Path) -> None:
    assert agent_guest.__version__ == contract_version.version()
    assert contract_version.base() == (0, 32, 0)  # develop's last version of the former rule
    directory = tmp_path / "contract_changes"
    dump(directory / "base.json", {"version": "1.4.2"})
    assert (contract_version.changes(directory), contract_version.version(directory)) == ((), "1.4.2")
    for name in ("HOT-2.json", "ADR-491.json", "README.md", ".DS_Store", "._HOT-3.json"):
        write(directory / name, "{}")
    (directory / "HOT-4.json").mkdir()  # a directory is no change
    assert contract_version.changes(directory) == ("ADR-491", "HOT-2")
    assert contract_version.version(directory) == "1.6.2"
    write(directory / "lower.json", "{}")
    with pytest.raises(ValueError, match=r"^lower\.json: a change file is named <NAME>\.json"):
        contract_version.version(directory)


@pytest.mark.parametrize(
    ("content", "error"),
    [
        (None, "is missing or no JSON"),
        ("{", "is missing or no JSON"),
        ("[]", 'not {"version": "<major>.<minor>.<patch>"}'),
        ('{"version": 31}', 'not {"version": "<major>.<minor>.<patch>"}'),
        ('{"version": "0.31"}', 'not {"version": "<major>.<minor>.<patch>"}'),
    ],
)
def test_a_base_that_cannot_be_read(tmp_path: Path, content: str | None, error: str) -> None:
    tmp_path.joinpath("contract_changes").mkdir()
    if content is not None:
        write(tmp_path / "contract_changes" / "base.json", content)
    with pytest.raises(ValueError, match=re.escape(error)):
        contract_version.version(tmp_path / "contract_changes")
    with pytest.raises(FileNotFoundError):
        contract_version.changes(tmp_path / "missing")
