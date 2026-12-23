"""L5 of ADR-2020: the launcher keeps no database and no journal.

Its only files are its key, its fixed configuration and one log of bounded size; Lima's instance directories are the
state of the VMs (launcher/internal/state/rebuild_test.go rebuilds the report from them alone). Checked here: no
database dependency, no database file, and the files the source writes are exactly the log ring, the image store, the
template of one create (removed after it and at the start), the order ID beside an instance, the ID of a delete order
until its result is recorded and the record of a running limactl call (removed when it ends, and at the start after its
group was ended).
"""

from __future__ import annotations

import re

from tests.platform.launcher.source import LAUNCHER, go_files

DATABASES = ("database/sql", "sqlite", "bolt", "badger", "leveldb", "pebble", "postgres", "encoding/gob", "journal")
WRITTEN = re.compile(r"os\.WriteFile\((.+?), (?:\[\]byte|yaml)")
"""The whole first argument of an os.WriteFile call (its path), up to the data that follows it."""
WRITERS = re.compile(r"os\.WriteFile\(|os\.OpenFile\(|os\.Create\(|os\.CreateTemp\(|os\.MkdirTemp\(|O_CREAT")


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
    assert "defer os.Remove(record)" in run
    agent = go_files()["internal/agent/agent.go"]
    written = WRITTEN.findall(agent)
    assert len(written) == agent.count("os.WriteFile(")
    # the order's ID beside the instance (before the create in the run directory, after it in the instance directory),
    # the template of one create and the ID of a delete order before its removal (removed once its result is recorded)
    assert sorted(written) == [
        "a.deleteMarker(target)",
        "a.marker(spec.VMID)",
        "filepath.Join(dir, state.OrderFile)",
        "template",
    ]
    assert "_ = os.Remove(a.deleteMarker(target))" in agent
    assert "_ = os.Remove(template)" in agent
    # the image store writes one temporary file per fetch, removed in every case once the fetch ended
    store = go_files()["internal/images/images.go"]
    assert re.findall(r"os\.CreateTemp\(([^)]*)\)", store) == ['s.Dir, partial+sha+"-*"']
    assert "defer os.Remove(temp)" in store
    assert not re.search(r"os\.WriteFile\(|os\.OpenFile\(|os\.Create\(|os\.MkdirTemp\(|O_CREAT", store)
    # the log ring is the one file opened with O_CREAT
    assert [path for path, text in go_files().items() if "O_CREAT" in text] == ["internal/logs/ring.go"]
