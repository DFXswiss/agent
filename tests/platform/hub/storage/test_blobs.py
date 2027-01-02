"""U-HUB-storage (the store of large bytes, ADR-5846): the directory store of `agent_hub.storage.blobs` - durable
writes, both forms of a key, what is set aside, the start check, the checked read and the figures. No database."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import IO
from uuid import UUID

import pytest

from agent_hub.crypto import context
from agent_hub.storage import blobs, textfile
from agent_hub.storage.sizes import Sizes

KIND = blobs.CONTEXT.name
NAME = "01930037-0000-7000-8000-0000000000a7"
OTHER = "01930037-0000-7000-8000-0000000001a7"


def files(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


def test_a_value_is_written_under_its_kind_and_name_and_read_back(tmp_path: Path) -> None:
    store = blobs.DirectoryStore(tmp_path)
    assert store.has(KIND, NAME, 0) is None
    with pytest.raises(blobs.Missing):
        store.get(KIND, NAME, 0)
    store.put(KIND, NAME, 0, b"sealed")
    store.put(KIND, NAME, 12, b"more")
    # <root>/v1/<kind>/<last two hex digits of the name>/<name>/<index, 8 digits>; no temporary file stays
    assert files(tmp_path) == [f"v1/context/a7/{NAME}/00000000", f"v1/context/a7/{NAME}/00000012"]
    assert (store.get(KIND, NAME, 0), store.has(KIND, NAME, 0)) == (b"sealed", 6)
    assert (store.get(KIND, NAME, 12), store.has(KIND, NAME, 12)) == (b"more", 4)
    # the same key again replaces the file in one step (the retry of a write whose row was never committed)
    store.put(KIND, NAME, 0, b"again")
    assert store.get(KIND, NAME, 0) == b"again"
    assert files(tmp_path) == [f"v1/context/a7/{NAME}/00000000", f"v1/context/a7/{NAME}/00000012"]
    assert isinstance(blobs.of(tmp_path), blobs.DirectoryStore)


def test_a_write_is_synced_before_it_is_renamed_and_its_directories_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order that makes a value survive a crash: the file's bytes, the rename, the names of the directories."""
    calls: list[str] = []
    fsync, replace = os.fsync, os.replace

    def synced(descriptor: int) -> None:
        calls.append("dir" if stat.S_ISDIR(os.fstat(descriptor).st_mode) else "file")
        fsync(descriptor)

    def renamed(source: str, target: Path) -> None:
        calls.append("rename")
        replace(source, target)

    monkeypatch.setattr(os, "fsync", synced)
    monkeypatch.setattr(os, "replace", renamed)
    store = blobs.DirectoryStore(tmp_path)
    store.put(KIND, NAME, 0, b"first")
    # the new directories up to the root, once and before the value
    assert calls == ["dir"] * 4 + ["file", "rename", "dir"]
    calls.clear()
    store.put(KIND, NAME, 1, b"second")
    assert calls == ["file", "rename", "dir"]
    # another process may have made the directory and ended before it synced the parents: a process that has not
    # synced them itself does, although the directory is there
    blobs._ENTERED.clear()
    calls.clear()
    store.put(KIND, NAME, 2, b"third")
    assert calls == ["dir"] * 4 + ["file", "rename", "dir"]
    # one the sweep removed meanwhile is made and synced again
    calls.clear()
    for index in range(3):
        store.path(KIND, NAME, index).unlink()
    assert store.remove_empty(KIND, NAME) is True
    store.put(KIND, NAME, 0, b"fourth")
    assert calls == ["dir"] * 4 + ["file", "rename", "dir"]


def test_the_memory_of_synced_directories_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(blobs, "ENTERED_MAX", 1)
    store = blobs.DirectoryStore(tmp_path)
    store.put(KIND, NAME, 0, b"one")
    store.put(KIND, OTHER, 0, b"other")
    assert list(blobs._ENTERED) == [store.directory(KIND, OTHER)]


def test_files_and_directories_belong_to_the_hub_alone(tmp_path: Path) -> None:
    store = blobs.DirectoryStore(tmp_path)
    store.put(KIND, NAME, 0, b"sealed")
    path = store.path(KIND, NAME, 0)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    for directory in path.parents:
        if directory == tmp_path:
            break
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700


def test_a_root_that_is_gone_is_never_made(tmp_path: Path) -> None:
    """A volume that is not mounted fails the write instead of filling another file system."""
    with pytest.raises(FileNotFoundError):
        blobs.DirectoryStore(tmp_path / "gone").put(KIND, NAME, 0, b"sealed")
    assert files(tmp_path) == []
    assert not (tmp_path / "gone").exists()


def test_a_read_finds_a_value_taken_back_between_its_two_looks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = blobs.DirectoryStore(tmp_path)
    store.put(KIND, NAME, 0, b"sealed")
    store.forget(KIND, NAME, 0, 1.0)
    path, opened = store.path(KIND, NAME, 0), open

    def looked(name: Path, mode: str) -> IO[bytes]:
        try:
            return opened(name, mode)
        finally:
            if name == path:  # the sweep or the check takes the value back right after the first look
                store.recall(KIND, NAME, 0)

    monkeypatch.setattr(blobs, "open", looked, raising=False)
    assert store.get(KIND, NAME, 0) == b"sealed"


def test_a_failed_write_leaves_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = blobs.DirectoryStore(tmp_path)

    def full(_descriptor: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="No space"):
        store.put(KIND, NAME, 0, b"sealed")
    assert files(tmp_path) == []
    assert store.has(KIND, NAME, 0) is None


@pytest.mark.parametrize(
    ("kind", "name", "index"),
    [
        ("other", NAME, 0),  # a kind the store does not know
        (KIND, "../../etc", 0),  # never a path of the caller
        (KIND, NAME.upper(), 0),
        (KIND, "a7", 0),
        (KIND, NAME, -1),
        (KIND, NAME, 10**8),
    ],
)
def test_a_key_that_is_none_of_the_store_is_refused(tmp_path: Path, kind: str, name: str, index: int) -> None:
    store = blobs.DirectoryStore(tmp_path)
    for call in (
        lambda: store.put(kind, name, index, b"x"),
        lambda: store.get(kind, name, index),
        lambda: store.has(kind, name, index),
        lambda: store.forget(kind, name, index, 1.0),
        lambda: store.recall(kind, name, index),
        lambda: store.drop(kind, name, index),
    ):
        with pytest.raises(blobs.StoreError, match="the key of a stored value"):
            call()
    assert files(tmp_path) == []


def test_a_value_is_from_one_byte_to_the_largest_sealed_chunk(tmp_path: Path) -> None:
    store = blobs.DirectoryStore(tmp_path)
    assert blobs.LARGEST_BYTES == context.CHUNK_CT_BYTES == 2 * 1024 * 1024 + 28
    for data in (b"", bytes(blobs.LARGEST_BYTES + 1)):
        with pytest.raises(blobs.StoreError, match="from 1 byte"):
            store.put(KIND, NAME, 0, data)
    assert files(tmp_path) == []
    store.put(KIND, NAME, 0, bytes(blobs.LARGEST_BYTES))
    assert store.get(KIND, NAME, 0) == bytes(blobs.LARGEST_BYTES)
    # a file that grew beyond it is never read whole
    store.path(KIND, NAME, 0).write_bytes(bytes(blobs.LARGEST_BYTES + 1))
    with pytest.raises(blobs.Damaged, match="larger than"):
        store.get(KIND, NAME, 0)


def test_a_value_set_aside_is_still_read_taken_back_or_dropped(tmp_path: Path) -> None:
    store = blobs.DirectoryStore(tmp_path)
    store.put(KIND, NAME, 3, b"sealed")
    assert store.forget(KIND, NAME, 3, 1_000.0) is True
    assert store.forget(KIND, NAME, 3, 1_000.0) is False  # not there any more
    assert files(tmp_path) == [f"v1/context/a7/{NAME}/00000003.orphan"]
    assert store.has(KIND, NAME, 3) is None  # not a value of a row
    assert store.get(KIND, NAME, 3) == b"sealed"  # a reader that had the row still gets its bytes
    [entry] = store.entries(KIND, NAME)
    assert (entry.name, entry.index, entry.orphan, entry.temporary, entry.size, entry.mtime) == (
        "00000003.orphan",
        3,
        True,
        False,
        6,
        1_000.0,
    )
    assert store.recall(KIND, NAME, 3) is True
    assert store.recall(KIND, NAME, 3) is False
    assert (store.has(KIND, NAME, 3), files(tmp_path)) == (6, [f"v1/context/a7/{NAME}/00000003"])
    assert store.drop(KIND, NAME, 3) == 0  # only a value set aside is dropped
    assert store.has(KIND, NAME, 3) == 6
    store.forget(KIND, NAME, 3, 2_000.0)
    assert store.drop(KIND, NAME, 3) == 6
    assert store.drop(KIND, NAME, 3) == 0
    with pytest.raises(blobs.Missing):
        store.get(KIND, NAME, 3)
    assert store.remove_empty(KIND, NAME) is True
    assert store.remove_empty(KIND, NAME) is False  # gone
    assert store.entries(KIND, NAME) == []


def test_the_names_of_a_shard_are_listed_in_order_and_in_parts(tmp_path: Path) -> None:
    store = blobs.DirectoryStore(tmp_path)
    names = sorted(str(UUID(int=(number << 64) | 0xA7)) for number in range(1, 6))
    for name in reversed(names):
        store.put(KIND, name, 0, b"x")
    store.put(KIND, "01930037-0000-7000-8000-0000000000b8", 0, b"x")  # another shard
    (store.shard(KIND, 0xA7) / "lost+found").mkdir()  # no name of the store: never listed, never judged
    assert store.names(KIND, 0xA7, "", 10) == names
    assert store.names(KIND, 0xA7, "", 2) == names[:2]
    assert store.names(KIND, 0xA7, names[1], 2) == names[2:4]
    assert store.names(KIND, 0xA7, names[-1], 2) == []
    assert store.names(KIND, 0xB8, "", 10) == ["01930037-0000-7000-8000-0000000000b8"]
    assert store.names(KIND, 0x00, "", 10) == []  # a shard nothing was written to
    assert store.remove_empty(KIND, names[0]) is False  # it holds a value


def test_the_files_of_a_name_and_its_temporary_files(tmp_path: Path) -> None:
    store = blobs.DirectoryStore(tmp_path)
    store.put(KIND, NAME, 1, b"one")
    directory = store.directory(KIND, NAME)
    (directory / ".tmp-left").write_bytes(b"half")
    (directory / "notes").write_bytes(b"other")
    found = {entry.name: entry for entry in store.entries(KIND, NAME)}
    assert [entry.name for entry in store.entries(KIND, NAME)] == [".tmp-left", "00000001", "notes"]
    assert (found[".tmp-left"].temporary, found[".tmp-left"].index, found[".tmp-left"].orphan) == (True, None, False)
    assert (found["00000001"].temporary, found["00000001"].index) == (False, 1)
    assert (found["notes"].temporary, found["notes"].index) == (False, None)
    store.remove_temporary(KIND, NAME, "00000001")  # no temporary file: left
    store.remove_temporary(KIND, NAME, "notes")
    store.remove_temporary(KIND, NAME, ".tmp-left")
    store.remove_temporary(KIND, NAME, ".tmp-left")  # gone already
    assert [entry.name for entry in store.entries(KIND, NAME)] == ["00000001", "notes"]


def test_one_whole_value_is_addressed_by_its_hash(tmp_path: Path) -> None:
    """The second form of a key (module docstring): the SHA-256 of the bytes as the name, index 0, the same files and
    calls as a piece."""
    store = blobs.DirectoryStore(tmp_path)
    data = b"one whole sealed value"
    name = blobs.put_whole(store, KIND, data)
    assert name == blobs.whole_name(data) == hashlib.sha256(data).hexdigest()
    assert files(tmp_path) == [f"v1/context/{name[-2:]}/{name}/00000000"]
    assert blobs.get_whole(store, KIND, name) == data
    assert blobs.put_whole(store, KIND, data) == name  # the same value again is the same file
    assert store.names(KIND, int(name[-2:], 16), "", 5) == [name]
    store.path(KIND, name, 0).write_bytes(b"other bytes")
    with pytest.raises(blobs.Damaged, match="SHA-256"):
        blobs.get_whole(store, KIND, name)


def test_read_bytes_are_checked_against_their_row() -> None:
    data = b"sealed"
    digest = hashlib.sha256(data).digest()
    assert blobs.checked(data, digest, 6) == data
    assert blobs.checked(data, digest, None) == data  # a row of before names no size
    with pytest.raises(blobs.Damaged, match="size"):
        blobs.checked(data, digest, 7)
    with pytest.raises(blobs.Damaged, match="SHA-256"):
        blobs.checked(b"sealeD", digest, 6)


def test_the_hub_cannot_start_without_a_directory_it_can_write(tmp_path: Path) -> None:
    assert blobs.unusable(None) == (
        "AGENT_HUB_BLOB_STORE_DIR is not set: the hub stores large bytes outside the database (ADR-5846)"
    )
    with pytest.raises(blobs.NotConfigured, match="AGENT_HUB_BLOB_STORE_DIR is not set"):
        blobs.of(None)
    missing = blobs.unusable(tmp_path / "missing")
    assert missing == "AGENT_HUB_BLOB_STORE_DIR is not a directory the hub can write and sync (FileNotFoundError)"
    assert str(tmp_path) not in missing  # never a path
    (tmp_path / "file").write_bytes(b"")
    assert blobs.unusable(tmp_path / "file") == (
        "AGENT_HUB_BLOB_STORE_DIR is not a directory the hub can write and sync (NotADirectoryError)"
    )
    assert blobs.unusable(tmp_path) is None
    assert blobs.unusable(tmp_path) is None  # again, on the layout directory that exists now
    assert [path.name for path in tmp_path.iterdir() if path.name != "file"] == ["v1"]
    assert list((tmp_path / "v1").iterdir()) == []  # the probe is gone


def test_a_directory_that_refuses_the_write_refuses_the_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(_descriptor: int) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "fsync", refused)
    assert blobs.unusable(tmp_path) == (
        "AGENT_HUB_BLOB_STORE_DIR is not a directory the hub can write and sync (PermissionError)"
    )
    assert list((tmp_path / "v1").iterdir()) == []


def test_the_figures_are_written_per_kind() -> None:
    figures = blobs.Figures()
    lines = figures.lines()
    # every counter from zero on, so an alert sees the first increase; no gauge before a round was complete
    assert 'agent_hub_blob_store_read_failures_total{kind="context"} 0' in lines
    assert 'agent_hub_blob_store_orphans_removed_total{kind="context"} 0' in lines
    assert "# TYPE agent_hub_blob_store_missing gauge" in lines
    assert not [line for line in lines if line.startswith("agent_hub_blob_store_missing{")]
    figures.add(KIND, "read_failures")
    figures.add(KIND, "orphan_bytes_removed", 40)
    figures.set(KIND, {"missing": 2, "rows_in_store": 7})
    lines = figures.lines()
    assert 'agent_hub_blob_store_read_failures_total{kind="context"} 1' in lines
    assert 'agent_hub_blob_store_orphan_bytes_removed_total{kind="context"} 40' in lines
    assert 'agent_hub_blob_store_missing{kind="context"} 2' in lines
    assert 'agent_hub_blob_store_rows_in_store{kind="context"} 7' in lines
    assert not [line for line in lines if line.startswith("agent_hub_blob_store_files{")]
    assert figures.read() == (
        {(KIND, "read_failures"): 1, (KIND, "orphan_bytes_removed"): 40},
        {(KIND, "missing"): 2, (KIND, "rows_in_store"): 7},
    )
    figures.reset()
    assert figures.read() == ({}, {})
    names = {line.split()[2] for line in lines if line.startswith("# TYPE ")}
    assert len(names) == 15
    assert all(name.startswith("agent_hub_blob_store_") for name in names)


def test_the_textfile_names_the_store_only_with_a_store(tmp_path: Path) -> None:
    assert textfile.store_lines(None) == []
    lines = textfile.store_lines(tmp_path)
    found = os.statvfs(tmp_path)
    assert f"agent_hub_blob_store_volume_size_bytes {found.f_blocks * found.f_frsize}" in lines
    assert any(line.startswith("agent_hub_blob_store_volume_free_bytes ") for line in lines)
    assert 'agent_hub_blob_store_read_failures_total{kind="context"} ' in "\n".join(lines)
    # a directory that cannot be measured still shows what the passes found
    unmeasured = textfile.store_lines(tmp_path / "missing")
    assert not [line for line in unmeasured if "volume" in line]
    assert unmeasured == blobs.FIGURES.lines()
    text = textfile.render(Sizes(3000, ()), 1, 1.0, store=lines)
    assert "agent_hub_blob_store_volume_size_bytes " in text
    assert "agent_hub_blob_store" not in textfile.render(Sizes(3000, ()), 1, 1.0)
