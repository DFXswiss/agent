"""L5 of ADR-2020: the launcher keeps no database and no journal.

Its only files are its key, its fixed configuration and one log of bounded size; Lima's instance directories are the
state of the VMs (launcher/internal/state/rebuild_test.go rebuilds the report from them alone). Checked here: no
database dependency, no database file, and the files the source writes are exactly the log ring, the image store, the
template of one create (removed after it and at the start), the order ID beside an instance, the ID of a delete order
until its result is recorded and the record of a running limactl call (removed once its group is confirmed gone, and at
the start after its group was ended). Each file of the launcher's own is replaced whole through a temporary file beside
it (launcher/internal/whole), so a crash keeps the previous complete file; the next start removes such temporary files.
"""

from __future__ import annotations

import re

import pytest

from tests.platform.launcher.source import LAUNCHER, go_files

DATABASES = ("database/sql", "sqlite", "bolt", "badger", "leveldb", "pebble", "postgres", "encoding/gob", "journal")
WHOLE = re.compile(r"\bwriteWhole\((.+?), (?:\[\]byte|yaml)")
"""The whole first argument of a call of agent.go's writeWhole (its path), up to the data that follows it."""
WRITERS = re.compile(r"os\.WriteFile\b|os\.OpenFile\b|os\.Create\b|os\.CreateTemp\b|os\.MkdirTemp\b|O_CREAT")
"""A writer of a file, called or taken as a value (`var writeFile = os.WriteFile`)."""
AGENT_WRITES = [
    "a.deleteMarker(target)",
    "a.marker(spec.VMID)",
    "filepath.Join(dir, state.OrderFile)",
    "template",
]
"""What agent.go writes: the order's ID beside the instance (before the create in the run directory, after it in the
instance directory), the template of one create and the ID of a delete order before its removal (removed once its
result is recorded)."""
TEMPORARY = 'os.CreateTemp(filepath.Dir(path), TempPrefix+filepath.Base(path)+"-*")'
"""The one temporary file of a replacement: beside the file it replaces, under the prefix Clean removes."""
SETTLED = 'if errors.Is(signal(-group, 0), syscall.ESRCH) {\n\t\t\tif record != "" {\n\t\t\t\t_ = os.Remove(record)\n'
"""The record of a call goes only once the probe of its group answered that the group is gone (settle)."""


def agent_writes(agent: str) -> list[str]:
    """The paths agent.go writes, sorted: whole.Write only as the value of `writeWhole`, and every other use of
    `writeWhole` a call whose path is listed."""
    assert not WRITERS.search(agent)
    assert re.findall(r"\bwhole\.Write\b", agent) == ["whole.Write"]
    assert "var writeWhole = whole.Write" in agent
    written = WHOLE.findall(agent)
    assert len(written) == len(re.findall(r"\bwriteWhole\b", agent)) - 1
    return sorted(written)


def test_no_database_dependency_or_file() -> None:
    for path, text in go_files().items():
        lowered = text.lower()
        for name in DATABASES:
            assert name not in lowered, (path, name)
    suffixes = (".db", ".sqlite", ".sqlite3", ".journal", ".wal")
    assert [path for path in LAUNCHER.rglob("*") if path.suffix in suffixes] == []


def test_the_files_the_launcher_writes_are_the_closed_list() -> None:
    files = go_files()
    writers = {path for path, text in files.items() if WRITERS.search(text)}
    assert writers == {
        "internal/images/images.go",
        "internal/logs/ring.go",
        "internal/whole/whole.go",
    }
    # every file of the launcher's own goes through whole.Write: a temporary file beside it, renamed over it
    assert {path for path, text in files.items() if re.search(r"\bwhole\.Write\b", text)} == {
        "internal/agent/agent.go",
        "internal/lima/run.go",
    }
    replace = files["internal/whole/whole.go"]
    assert replace.count("os.CreateTemp(") == 1
    assert TEMPORARY in replace
    assert "if err := rename(temp, path); err != nil {\n\t\t_ = os.Remove(temp)\n" in replace
    assert replace.count("os.Remove(temp)") == 2
    assert not re.search(r"os\.WriteFile\(|os\.OpenFile\(|os\.Create\(|os\.MkdirTemp\(|O_CREAT", replace)
    # the record of a running limactl call (its group and the leader's start time) lives only while the call runs
    run = files["internal/lima/run.go"]
    assert re.findall(r"\bwhole\.Write\((\w+),", run) == ["path"]
    # the record goes once the call's group is confirmed gone: after its leader ended, also after its kill (settle)
    assert re.findall(r"\bos\.Remove\((\w+)\)", run) == ["record"] + ["path"] * 4
    assert SETTLED in run
    assert run.count("settle(group, record)") == 1
    agent = files["internal/agent/agent.go"]
    assert agent_writes(agent) == AGENT_WRITES
    assert "_ = os.Remove(a.deleteMarker(target))" in agent
    assert "_ = os.Remove(template)" in agent
    # the next start removes what an interrupted replacement left, in the run directory and beside every instance
    assert "removed := whole.Clean(a.Config.Run())" in agent
    assert "removed += whole.Clean(filepath.Join(a.Config.LimaHome(), instance.Name()))" in agent
    # the image store writes one temporary file per fetch, removed in every case once the fetch ended
    store = files["internal/images/images.go"]
    assert re.findall(r"os\.CreateTemp\(([^)]*)\)", store) == ['s.Dir, partial+sha+"-*"']
    assert "defer os.Remove(temp)" in store
    assert not re.search(r"os\.WriteFile\(|os\.OpenFile\(|os\.Create\(|os\.MkdirTemp\(|O_CREAT", store)
    # the log ring is the one file opened with O_CREAT
    assert [path for path, text in files.items() if "O_CREAT" in text] == ["internal/logs/ring.go"]


READS = {
    "internal/agent/agent.go": ["maxMarker", "maxMarker"],
    "internal/lima/run.go": ["maxRecord"],
    "internal/state/state.go": ["maxPID", "maxOrder", "maxYAML"],
}
"""The bound of every read of a file the launcher or Lima keeps, in the order of the source: a marker, the record of a
call, a host agent's pid file, the order file beside an instance and its lima.yaml."""


def test_every_kept_file_is_read_within_its_bound_and_never_through_a_link() -> None:
    """The files the launcher reads back (its markers and call records, Lima's pid file and lima.yaml, the order file)
    go through whole.Read with a bound of their kind: no link is followed, no special file is opened to block, and a
    file beyond its bound is no file of its kind (whole.ErrInvalid), told apart from a read that failed."""
    files = go_files()
    read = files["internal/whole/whole.go"]
    assert "syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)" in read
    assert "!info.Mode().IsRegular() || info.Size() > limit" in read
    assert "io.ReadAll(io.LimitReader(file, limit+1))" in read
    for path, bounds in READS.items():
        assert "os.ReadFile(" not in files[path], path
        assert re.findall(r"\bwhole\.Read\(.*, (\w+)\)", files[path]) == bounds, path
    assert "errors.Is(err, whole.ErrInvalid)" in files["internal/lima/run.go"]


def test_another_write_of_the_agent_fails_the_guard() -> None:
    """A further destination of writeWhole, a direct whole.Write, a direct os.WriteFile and writeWhole taken as a
    value each fail the guard."""
    agent = go_files()["internal/agent/agent.go"]
    extra = '\nfunc (a *Agent) extra() error { return writeWhole(a.marker("x"), []byte("x")) }\n'
    assert agent_writes(agent + extra) != AGENT_WRITES
    for added in (
        '\nfunc extra() error { return whole.Write("x", []byte("x")) }\n',
        '\nfunc extra() error { return os.WriteFile("x", []byte("x"), 0o600) }\n',
        "\nvar keep = writeWhole\n",
    ):
        with pytest.raises(AssertionError):
            agent_writes(agent + added)
