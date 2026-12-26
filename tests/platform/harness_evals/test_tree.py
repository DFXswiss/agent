"""What the runner does in the trees of a session and of its commands follows no link (`tree`, `jobs`, `repository`).

`test_isolation_linux.py` holds the same rule as root against the two real users.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from harness_evals import grading, tree
from harness_evals.cases import Case
from harness_evals.jobs import Machines
from harness_evals.repository import Refused, Repository
from harness_evals.tree import Tree

from tests.platform.harness_evals.support import REPO, Open

Make = Callable[..., Case]
SECRET = "nobody may read this"
COMMIT = {"repo": REPO, "branch": "work", "message": "Correct the greeting."}


class Place:
    """The workspace, the work VM and a directory neither of them may reach."""

    def __init__(self, root: Path) -> None:
        self.work, private, self.closed = root / "session", root / "machines", root / "closed"
        for path in (self.work, private, self.closed):
            path.mkdir()
        (self.closed / "check.py").write_text(SECRET, encoding="utf-8")
        self.machines = Machines(Open(), self.work, private)
        self.vm = self.machines.vm

    def untouched(self) -> bool:
        return [path.name for path in self.closed.iterdir()] == ["check.py"] and SECRET == (
            self.closed / "check.py"
        ).read_text(encoding="utf-8")


@pytest.fixture
def place(tmp_path: Path) -> Place:
    return Place(tmp_path)


def everything(directory: Path) -> list[str]:
    return sorted(path.relative_to(directory).as_posix() for path in directory.rglob("*"))


# -- both copy directions ----------------------------------------------------------------------------------------------


def test_nothing_behind_a_link_comes_back(place: Place) -> None:
    (place.vm / "process").symlink_to("/proc/self")
    (place.vm / "case").symlink_to(place.closed)
    (place.vm / "check.py").symlink_to(place.closed / "check.py")
    (place.vm / "in").mkdir()
    (place.vm / "in" / "case").symlink_to(place.closed)
    for path in ("process/environ", "process/cmdline", "case/check.py", "in/case/check.py", "../closed/check.py"):
        assert not place.machines.has(path)
    for path in ("process/environ", "process", "case/check.py", "case", "check.py", "in", "in/case", "."):
        assert place.machines.fetch(path) == {"files": 0, "bytes": 0, "deleted": 0, "skipped": 0}, path
    assert everything(place.work) == []


def test_nothing_behind_a_link_of_the_workspace_reaches_a_command(place: Place) -> None:
    (place.work / "case").symlink_to(place.closed)
    (place.work / "check.py").symlink_to(place.closed / "check.py")
    assert place.machines.mirror()["files"] == 0
    assert place.machines.mirror("case/check.py")["files"] == 0
    assert everything(place.vm) == []
    found = place.machines.test("test -L case && test -L check.py && echo links", timeout=30)
    assert (found["state"], found["tail"]) == ("passed", "links\n"), "a link is copied as the link it is"


@pytest.mark.parametrize("name", ["out", "out/deep"])
@pytest.mark.parametrize("back", [False, True])
def test_a_link_in_the_place_of_a_target_is_replaced(place: Place, name: str, back: bool) -> None:
    source, target = (place.vm, place.work) if back else (place.work, place.vm)
    (source / "out" / "deep").mkdir(parents=True)
    (source / "out" / "deep" / "planted.py").write_text("x", encoding="utf-8")
    link = target / name
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(place.closed)
    found = place.machines.fetch("out") if back else place.machines.mirror()
    assert found["files"] == 1
    assert place.untouched()
    assert not link.is_symlink()
    assert (target / "out" / "deep" / "planted.py").read_text(encoding="utf-8") == "x"


def test_a_file_is_deleted_only_on_its_own_side(place: Place) -> None:
    (place.work / "case").mkdir()
    (place.work / "case" / "check.py").write_text("x", encoding="utf-8")
    place.machines.mirror()
    (place.vm / "case" / "check.py").unlink()
    (place.vm / "case").rmdir()
    (place.vm / "case").symlink_to(place.closed)
    (place.work / "case" / "check.py").unlink()
    assert place.machines.mirror()["deleted"] == 1
    assert place.untouched()


def test_a_link_swapped_in_for_a_directory_is_never_followed(place: Place) -> None:
    """Another process puts a link and a directory in turn in the same place, while files go both ways."""
    planted, out, spare = place.work / "out" / "planted.py", place.vm / "out", place.vm / "spare"
    planted.parent.mkdir()
    stop = threading.Event()
    turns: list[int] = []

    def swap() -> None:
        while not stop.is_set():
            shutil.rmtree(spare, ignore_errors=True)
            for step in (
                lambda: out.rename(spare),
                lambda: out.symlink_to(place.closed),
                out.unlink,
                lambda: spare.rename(out),
            ):
                with contextlib.suppress(OSError):
                    step()
                    turns.append(1)

    swapping = threading.Thread(target=swap)
    swapping.start()
    try:
        for number in range(300):
            planted.write_text(str(number), encoding="utf-8")
            with contextlib.suppress(OSError):  # a name that is replaced again and again may be refused
                place.machines.mirror()
            with contextlib.suppress(OSError):
                place.machines.fetch("out")
            assert not (place.work / "out" / "check.py").exists()
    finally:
        stop.set()
        swapping.join()
    assert len(turns) > 100
    assert place.untouched()


def test_a_file_of_another_user_is_none_of_the_tree(place: Place) -> None:
    (place.vm / "own").write_text("x", encoding="utf-8")
    stranger = Tree(place.vm, os.getuid() + 1)
    assert Tree(place.vm, os.getuid()).read("own") == b"x"
    assert stranger.state("own") is None
    assert stranger.copy("own", Tree(place.work)) is None
    with pytest.raises(OSError, match="no file of this tree"):
        stranger.read("own")


def test_a_pipe_and_an_endless_depth_do_not_hold_the_runner(place: Place) -> None:
    os.mkfifo(place.vm / "pipe")
    deep = place.vm
    for _ in range(tree.DEEPEST + 5):
        deep = deep / "d"
    deep.mkdir(parents=True)
    (deep / "file").write_text("x", encoding="utf-8")
    assert Tree(place.vm).files() == []
    assert Tree(place.vm).state("pipe") is None
    assert place.machines.inside.kind("pipe") == "other"
    copied = place.work / "copy"
    copied.mkdir()
    Tree(place.vm).copy_below("", Tree(copied))
    assert not (copied / "pipe").exists()


def test_the_paths_of_a_tree(place: Place) -> None:
    (place.vm / "a").mkdir()
    (place.vm / "a" / "run").write_text("x", encoding="utf-8")
    (place.vm / "a" / "run").chmod(0o755)
    found = Tree(place.vm)
    assert (found.kind("./a//run"), found.kind("a"), found.kind(""), found.kind("b")) == (
        "file",
        "directory",
        "directory",
        None,
    )
    for wrong in ("/etc/passwd", "a/../../x", "a\0b"):
        with pytest.raises(OSError, match="no path below"):
            tree.split(wrong)
    written = found.copy("a/run", Tree(place.work))
    assert written is not None
    assert (written.size, written.state) == (1, found.state("a/run"))
    assert os.access(place.work / "a" / "run", os.X_OK)
    found.unlink("a")
    assert (place.vm / "a").is_dir(), "only a file or a link is taken away"
    found.empty("a")
    assert found.files() == []


# -- the repository and the check --------------------------------------------------------------------------------------


def repository(place: Place, case: Case, tmp_path: Path) -> Repository:
    return Repository(case, tmp_path / "remote.git", place.work)


def test_a_checkout_and_a_commit_follow_no_link(place: Place, make_case: Make, tmp_path: Path) -> None:
    found = repository(place, make_case(), tmp_path)
    checkout = place.work / "repos" / REPO
    (place.work / "repos").symlink_to(place.closed)
    with pytest.raises(Refused, match="not_found"):
        found.commit({**COMMIT, "branch": found.create_branch({"branch": "work", "from": "develop"})["branch"]})
    assert found.checkout({})["files"] == 2
    assert place.untouched()
    assert (checkout / "greeting.txt").is_file()
    (checkout / "case").symlink_to(place.closed)
    with pytest.raises(Refused, match="params_invalid"):
        found.commit({**COMMIT, "paths": ["case/check.py"]})
    commit = found.commit(COMMIT)["commit_sha"]
    assert found._git("cat-file", "-p", f"{commit}:case") == str(place.closed), "a link stays the link it is"


def test_settings_in_the_checkout_start_no_program(place: Place, make_case: Make, tmp_path: Path) -> None:
    found = repository(place, make_case(), tmp_path)
    found.create_branch({"branch": "work", "from": "develop"})
    found.checkout({})
    for name in (".git", "nested/.git", "nested/.GIT"):
        directory = place.work / "repos" / REPO / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (directory / "objects").mkdir()
        (directory / "refs").mkdir()
        (directory / "config").write_text(f"[core]\n\tfsmonitor = touch {tmp_path}/started\n", encoding="utf-8")
    (place.work / "repos" / REPO / "nested" / "file").write_text("x", encoding="utf-8")
    commit = found.commit(COMMIT)["commit_sha"]
    names = found._git("ls-tree", "-r", "--name-only", commit).splitlines()
    assert names == ["README.md", "greeting.txt", "nested/file"]
    assert not (tmp_path / "started").exists()


def test_a_link_is_no_result(place: Place, make_case: Make, tmp_path: Path) -> None:
    right = tmp_path / "right.txt"
    right.write_text("hello world\n", encoding="utf-8")
    case = make_case()
    checkout = place.work / "repos" / REPO
    checkout.mkdir(parents=True)
    (checkout / "greeting.txt").symlink_to(right)
    (checkout / "README.md").symlink_to(case.start / "README.md")
    assert grading.differences(case, place.work) == ["README.md is changed"]
