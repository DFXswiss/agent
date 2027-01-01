"""U-RUN-github (ADR-4717): whether a pack holds everything its wanted commits reach (`agent_runner.github.gitwhole`),
read object by object under the IDs the contents have."""

from __future__ import annotations

import multiprocessing
import os
import signal
import time
from multiprocessing.context import SpawnProcess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_doubles.github import gitpack
from agent_doubles.github.objects import TreeEntry
from agent_runner.github import gitobj, gitsend, gitwhole, gitwire

from .test_gitdata import Served

Objects = list[tuple[str, bytes]]


def history(fmt: str = gitobj.SHA1) -> tuple[Served, list[str]]:
    """Two commits with a subtree, an executable, a link and a submodule."""
    served = Served(fmt)
    store = served.store
    one = store.put_blob(b"one\n")
    inner = store.put_tree([TreeEntry("x.py", gitobj.FILE_MODE, one)])
    entries = [
        TreeEntry("dir", gitobj.TREE_MODE, inner),
        TreeEntry("link", gitobj.LINK_MODE, store.put_blob(b"dir/x.py")),
        TreeEntry("run", gitobj.EXEC_MODE, one),
    ]
    first = served.commit()
    return served, [first, served.commit(first, tree=store.put_tree(entries))]


def objects(served: Served, wants: list[str]) -> Objects:
    found = gitpack.reachable(served.store, wants)
    return [(kind, gitpack._payload(served.store, name, kind)) for name, kind in found]


def pack(items: Objects, fmt: str = gitobj.SHA1) -> memoryview:
    return memoryview(gitsend.pack(items, fmt))


@pytest.mark.parametrize("fmt", [gitobj.SHA1, gitobj.SHA256])
def test_a_whole_history_passes_in_any_order(fmt: str) -> None:
    served, commits = history(fmt)
    items = objects(served, commits)
    gitwhole.check(pack(items, fmt), commits)
    gitwhole.check(pack(items[::-1], fmt), commits[-1:])


def test_every_object_the_commits_reach_must_be_there() -> None:
    served, commits = history()
    items = objects(served, commits)
    for missing in range(len(items)):
        with pytest.raises(gitwire.WireInvalid, match="lacks an object"):
            gitwhole.check(pack(items[:missing] + items[missing + 1 :]), commits[-1:])


def test_an_object_counts_only_as_the_kind_it_is_named_as() -> None:
    """A tree entry that names a commit as a file, and a wanted ID that is a tree."""
    served, commits = history()
    items = objects(served, commits)
    entry = [(gitobj.FILE_MODE, "a", commits[0])]
    tree = gitobj.tree_content(entry, gitobj.SHA1)
    commit = b"tree %s\nauthor A <a@example.com> 0 +0000\n" % gitobj.object_sha("tree", tree).encode()
    odd = gitobj.object_sha("commit", commit)
    with pytest.raises(gitwire.WireInvalid, match="lacks an object"):
        gitwhole.check(pack([*items, ("tree", tree), ("commit", commit)]), [odd])
    with pytest.raises(gitwire.WireInvalid, match="lacks an object"):
        gitwhole.check(pack(items), [served.tree])


def test_a_submodule_and_a_mode_git_no_longer_writes_are_taken() -> None:
    served = Served()
    one = served.store.put_blob(b"one\n")
    oid = bytes.fromhex(one)
    tree = b"100664 a\0" + oid + b"040000 d\0" + bytes.fromhex(served.tree) + b"160000 vendor\0" + b"\xaa" * 20
    commit = b"tree %s\nauthor A <a@example.com> 0 +0000\n\nm\n" % gitobj.object_sha("tree", tree).encode()
    known: Objects = [("blob", b"one\n"), ("tree", gitpack._payload(served.store, served.tree, "tree"))]
    gitwhole.check(
        pack([*known, ("tree", tree), ("commit", commit), ("tag", b"object x\n")]),
        [gitobj.object_sha("commit", commit)],
    )


@pytest.mark.parametrize(
    ("item", "reason"),
    [
        (("commit", b"no tree\n"), "names no tree"),
        (("tree", b"100644 a\0short"), "malformed"),
        (("tree", b"100644\0" + bytes(20)), "malformed"),
        (("tree", b"100644 " * 150_000), "malformed"),
    ],
    ids=["commit", "short", "nameless", "endless"],
)
def test_a_malformed_commit_or_tree_is_refused(item: tuple[str, bytes], reason: str) -> None:
    """The last tree has no end of a name: searched for from each of its entries it would take many minutes."""
    with pytest.raises(gitwire.WireInvalid, match=reason):
        gitwhole.check(pack([item]), ["a" * 40])


def test_a_check_ends_at_its_bounds() -> None:
    served, commits = history()
    found = pack(objects(served, commits))
    with pytest.raises(gitwire.WireInvalid, match="too large"):
        gitwhole.check(found, commits, limit=10)
    with pytest.raises(TimeoutError):
        gitwhole.check(found, commits, seconds=-1.0)


def inline(path: Path, wants: list[str], _seconds: float) -> None:
    """In place of the process of `check_apart`: the check runs in the calling thread."""
    gitwhole.check_file(path, wants)


def test_a_check_that_hangs_is_ended_at_its_bound_and_frees_its_place(tmp_path: Path) -> None:
    """Finding 2 of Review 2 of #4717: the process never reaches the first object - it waits for a writer of a named
    pipe - so it never looks at the time itself. The caller ends it at the bound, collects it and has its place back."""
    stuck = tmp_path / "pack"
    os.mkfifo(stuck)
    for _ in range(gitwhole.CHECKS + 1):  # more often than there are places
        begun = time.monotonic()
        with pytest.raises(TimeoutError):
            gitwhole.check_apart(stuck, ["a" * 40], seconds=1.0)
        assert 1.0 <= time.monotonic() - begun < 1.0 + 3 * gitwhole.END_SECONDS
        assert multiprocessing.active_children() == []


def test_a_check_whose_process_does_not_end_on_request_is_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    """`SIGTERM` does not end a stopped process: after `END_SECONDS` it is killed and collected."""
    monkeypatch.setattr(gitwhole, "END_SECONDS", 0.5)
    worker = multiprocessing.get_context("spawn").Process(target=time.sleep, args=(600,), daemon=True)
    worker.start()
    assert worker.pid is not None
    os.kill(worker.pid, signal.SIGSTOP)
    begun = time.monotonic()
    gitwhole._ended(worker, at_once=True)
    assert 0.5 <= time.monotonic() - begun < 30
    assert multiprocessing.active_children() == []


def test_a_check_whose_process_dies_is_no_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A process that ends without an answer: the pack counts as not checked, at once and not at the bound."""
    monkeypatch.setattr(gitwhole, "_worked", print)  # it prints its arguments and ends: no verdict is sent
    begun = time.monotonic()
    with pytest.raises(gitwhole.CheckDied):
        gitwhole.check_apart(tmp_path, [])
    assert time.monotonic() - begun < 60


def test_the_bound_of_a_check_counts_the_start_of_its_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5173: the bound runs from the call, so a start that takes 3 s of a bound of 4 s leaves the check
    1 s, not 4 s more."""
    stuck = tmp_path / "pack"
    os.mkfifo(stuck)
    start = SpawnProcess.start

    def slow(worker: SpawnProcess) -> None:
        time.sleep(3.0)
        start(worker)

    monkeypatch.setattr(SpawnProcess, "start", slow)
    begun = time.monotonic()
    with pytest.raises(TimeoutError):
        gitwhole.check_apart(stuck, ["a" * 40], seconds=4.0)
    assert 4.0 <= time.monotonic() - begun < 6.5
    assert multiprocessing.active_children() == []


def test_a_verdict_that_is_there_after_the_bound_is_not_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5232: the start took longer than the bound, and the process has answered and ended by then (its
    verdict is the error of a file that is not there). The answer waits in the pipe and is no verdict any more."""
    start = SpawnProcess.start

    def slow(worker: SpawnProcess) -> None:
        start(worker)
        worker.join(120)
        assert worker.exitcode == 0
        time.sleep(1.1)  # however fast the process was: the bound of 1 s is over now

    monkeypatch.setattr(SpawnProcess, "start", slow)
    with pytest.raises(TimeoutError):
        gitwhole.check_apart(tmp_path / "none", ["a" * 40], seconds=1.0)
    assert multiprocessing.active_children() == []


def test_a_verdict_read_after_the_bound_is_not_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5254: time was left when the wait began, but the caller stood still and the clock is past the bound
    once the verdict (the error of a file that is not there) is read. It is no verdict; the process is collected."""
    shown = iter([0.0, 0.0])  # at the call and before the wait; afterwards the bound of 60 s is long over

    def clock() -> float:
        return next(shown, 1000.0)

    monkeypatch.setattr(gitwhole, "time", SimpleNamespace(monotonic=clock))
    with pytest.raises(TimeoutError):
        gitwhole.check_apart(tmp_path / "none", ["a" * 40], seconds=60.0)
    assert multiprocessing.active_children() == []


def test_a_check_whose_process_cannot_be_started_frees_its_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5173: the error of the start reaches the caller, no process is left and the place is free again,
    more often than there are places."""

    def refused(_worker: SpawnProcess) -> None:
        raise OSError("no process")

    monkeypatch.setattr(SpawnProcess, "start", refused)
    for _ in range(gitwhole.CHECKS + 1):
        with pytest.raises(OSError, match="no process"):
            gitwhole.check_apart(tmp_path, [])
    assert multiprocessing.active_children() == []


def test_no_more_checks_run_at_once_than_the_bound_and_each_end_frees_its_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One check starts the next until the bound: one more is refused at once. Then checks that pass, fail or run out of
    time follow each other, more often than there are places."""
    monkeypatch.setattr(gitwhole, "_apart", inline)
    running: list[int] = []
    refused: list[int] = []

    def nested(path: Path, wants: list[str]) -> None:
        running.append(len(running) + 1)
        try:
            gitwhole.check_apart(path, wants)
        except gitwhole.ChecksBusy:
            refused.append(len(running))

    monkeypatch.setattr(gitwhole, "check_file", nested)
    gitwhole.check_apart(tmp_path, [])
    assert (running, refused) == ([1, 2], [gitwhole.CHECKS])

    for raised in (gitwire.WireInvalid("x"), TimeoutError()):

        def ended(_path: Path, _wants: list[str], error: Exception = raised) -> None:
            raise error

        monkeypatch.setattr(gitwhole, "check_file", ended)
        for _ in range(gitwhole.CHECKS + 1):
            with pytest.raises(type(raised)):
                gitwhole.check_apart(tmp_path, [])
    monkeypatch.setattr(gitwhole, "check_file", lambda _path, _wants: None)
    for _ in range(gitwhole.CHECKS + 1):
        gitwhole.check_apart(tmp_path, [])


def test_one_object_has_a_bound_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    found = pack([("blob", bytes(100))])
    monkeypatch.setattr(gitwire, "OBJECT_BYTES", 100)
    assert len(list(gitwire.entries(found, limit=1 << 20))) == 1
    monkeypatch.setattr(gitwire, "OBJECT_BYTES", 99)
    with pytest.raises(gitwire.WireInvalid, match="too large"):
        list(gitwire.entries(found, limit=1 << 20))
