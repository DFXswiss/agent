"""L5 of ADR-2020: the launcher keeps no database and no journal.

Its only files are its key, its fixed configuration and one log of bounded size; Lima's instance directories are the
state of the VMs (launcher/internal/state/rebuild_test.go rebuilds the report from them alone). Checked here: no
database dependency, no database file, and the files the source writes are exactly the log ring, the image store, the
template of one create (removed after it and at the start), the order ID beside an instance, the ID of a delete order
until its result is recorded and the record of a running limactl call (removed once its group is gone, and at the
start after its group was ended).
"""

from __future__ import annotations

import re

import pytest

from tests.platform.launcher.source import LAUNCHER, go_files

DATABASES = ("database/sql", "sqlite", "bolt", "badger", "leveldb", "pebble", "postgres", "encoding/gob", "journal")
WRITTEN = re.compile(r"os\.WriteFile\((.+?), (?:\[\]byte|yaml)")
"""The whole first argument of an os.WriteFile call (its path), up to the data that follows it."""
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


def agent_writes(agent: str) -> list[str]:
    """The paths agent.go writes, sorted: os.WriteFile only as the value of `writeFile`, `writeFile` called once, in
    `writeWhole` with its own path, and every other use of `writeWhole` a call whose path is listed."""
    assert re.findall(r"os\.WriteFile\b", agent) == ["os.WriteFile"]
    assert "var writeFile = os.WriteFile" in agent
    assert len(re.findall(r"\bwriteFile\b", agent)) == 2
    whole = re.search(r"^func writeWhole\(path string, data \[\]byte\) error \{\n(.*?)\n\}", agent, re.M | re.S)
    assert whole, "agent.go has no writeWhole"
    assert re.findall(r"\bwriteFile\((\w+),", whole.group(1)) == ["path"]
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
    writers = {path for path, text in go_files().items() if WRITERS.search(text)}
    # the record of a running limactl call (its group and the leader's start time) lives only while the call runs
    assert writers == {
        "internal/agent/agent.go",
        "internal/images/images.go",
        "internal/lima/run.go",
        "internal/logs/ring.go",
    }
    run = go_files()["internal/lima/run.go"]
    assert WRITTEN.findall(run) == ["path"]
    assert run.count("os.WriteFile(") == 1
    # the record goes once the call's group is gone: after its leader ended, also after its kill (settle)
    assert re.findall(r"\bos\.Remove\((\w+)\)", run) == ["record"] + ["path"] * 5
    assert 'if endGroup(group) == nil && record != "" {\n\t\t_ = os.Remove(record)\n' in run
    assert run.count("settle(group, record)") == 2
    agent = go_files()["internal/agent/agent.go"]
    assert agent_writes(agent) == AGENT_WRITES
    assert "_ = os.Remove(a.deleteMarker(target))" in agent
    assert "_ = os.Remove(template)" in agent
    # the image store writes one temporary file per fetch, removed in every case once the fetch ended
    store = go_files()["internal/images/images.go"]
    assert re.findall(r"os\.CreateTemp\(([^)]*)\)", store) == ['s.Dir, partial+sha+"-*"']
    assert "defer os.Remove(temp)" in store
    assert not re.search(r"os\.WriteFile\(|os\.OpenFile\(|os\.Create\(|os\.MkdirTemp\(|O_CREAT", store)
    # the log ring is the one file opened with O_CREAT
    assert [path for path, text in go_files().items() if "O_CREAT" in text] == ["internal/logs/ring.go"]


def test_another_write_of_the_agent_fails_the_guard() -> None:
    """A further destination of writeWhole, a further call of writeFile and a direct os.WriteFile each fail the
    guard."""
    agent = go_files()["internal/agent/agent.go"]
    extra = '\nfunc (a *Agent) extra() error { return writeWhole(a.marker("x"), []byte("x")) }\n'
    assert agent_writes(agent + extra) != AGENT_WRITES
    for added in (
        '\nfunc extra() error { return writeFile("x", nil, 0o600) }\n',
        '\nfunc extra() error { return os.WriteFile("x", []byte("x"), 0o600) }\n',
        "\nvar keep = writeWhole\n",
    ):
        with pytest.raises(AssertionError):
            agent_writes(agent + added)
