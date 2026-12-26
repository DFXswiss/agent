"""U-RUN-github HOT-43: `github.merge_base` reads only what it lacks, has a time limit before the import and phase
lines, and keeps tracked build artefacts (review of HOT-43; the slots of HOT-43 are gone: no walk waits for a place).

Before HOT-43 every merge base downloaded and rewrote the head's and the base's tarballs - the whole repository twice
(11 268 files for DFXswiss/agent) - although the pre-check had just exported the same head from the workspace; under
load (about ten at once on 2026-12-01) one took 20 to 31 minutes and two never ended. Each test here is red on the old
state.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import checkout, merge_base, merge_prep

from .conftest import REPO
from .run10_kit import R10, run10
from .test_merge_base import APP, advance, root_of, world


def tarballs(r: R10) -> list[str]:
    return [path for path in r.journal() if "/tarball/" in path]


def blob_reads(r: R10) -> list[str]:
    return [path for path in r.journal() if "/git/blobs/" in path]


def fetches(r: R10) -> list[str]:
    return [path for path in r.journal() if "/git-upload-pack" in path]


def test_a_clean_workspace_needs_no_tarball(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n", APP: "x = 3\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        before = len(tarballs(r))
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert op.result["conflicts"] == [{"path": APP, "kind": "content"}]
        # the head's files came from the pre-check's export, the other contents - docs/new.md and the base's and the
        # common ancestor's versions of src/app.py - with one Git fetch, which GitHub does not count
        assert len(tarballs(r)) == before
        assert blob_reads(r) == []
        assert len(fetches(r)) == 1
        assert (root_of(r, sid) / "docs" / "new.md").read_text() == "new\n"
        phases = [line for line in r.ok.lines if "merge_base_phase" in line]
        assert [line.split(" phase=")[1].split()[0] for line in phases] == [
            "started",
            "trees",
            "contents",
            "merged",
            "imported",
        ]
        assert any("source=fetch" in line and "local=" in line for line in phases)
        assert any("elapsed_ms=" in line and "phases=started:" in line for line in r.ok.lines)
        assert r.scratch() == []  # nothing left behind

    run10(store_dsn, github, tmp_path, body)


def test_without_an_export_only_the_base_tarball_is_read(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        monkeypatch.setattr(merge_base, "MAX_BLOB_READS", 1)
        monkeypatch.setattr(merge_base, "BLOB_READS_CHEAP", 1)
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1, "discard": True})
        assert op.state == "succeeded", op.answer
        # the base's archive first (HOT-52: one download per base tip); the head's one own change comes with a Git
        # fetch, not with a second tarball
        assert len(tarballs(r)) == 1
        assert (len(blob_reads(r)), len(fetches(r))) == (0, 1)
        assert (root_of(r, sid) / "docs" / "new.md").read_text() == "new\n"

    run10(store_dsn, github, tmp_path, body)


def test_a_merge_over_the_time_limit_fails_with_timeout(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})
    monkeypatch.setattr(merge_base, "LIMIT_S", 0.05)
    slow = merge_base.tree_files

    async def stalled(*args: Any) -> Any:
        await asyncio.sleep(1)
        return await slow(*args)

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        monkeypatch.setattr(merge_base, "tree_files", stalled)
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "failed"
        assert op.error_code == "timeout"
        assert op.answer is not None
        assert "10 minutes" in op.answer["error"]["message"]
        assert any("phase=timed_out" in line for line in r.ok.lines)
        assert r.scratch() == []
        assert not (root_of(r, sid) / "docs" / "new.md").exists()

    run10(store_dsn, github, tmp_path, body)


def test_the_time_limit_never_ends_a_started_import(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of HOT-43: the limit used to wrap the import too; a limit that ran out during it left the workspace
    changed without the preparation and the digest, so the next call found it dirty."""
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})
    real = checkout.import_tar

    async def slow_import(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(3.0)  # far longer than the limit below
        return await real(*args, **kwargs)

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        monkeypatch.setattr(checkout, "import_tar", slow_import)
        monkeypatch.setattr(merge_base, "LIMIT_S", 1.5)  # enough for the merge of this small repository
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert (root_of(r, sid) / "docs" / "new.md").read_text() == "new\n"
        monkeypatch.setattr(checkout, "import_tar", real)
        monkeypatch.setattr(merge_base, "LIMIT_S", 600.0)
        again = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert again.state == "succeeded", again.answer  # the workspace is known: not dirty

    run10(store_dsn, github, tmp_path, body)


def test_a_change_of_a_tracked_artefact_is_dirty(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """Review of HOT-43: the digest left out every artefact, also tracked ones, so a change under `node_modules/`
    that the repository tracks was silently overwritten by a merge."""
    github = start_github(world=world(**{"node_modules/kept.js": "kept\n"}))
    advance(github, "main", {"docs/new.md": "new\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        root = root_of(r, sid)
        (root / "src" / "__pycache__").mkdir()
        (root / "src" / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\0")  # untracked: never dirty
        (root / "node_modules" / "kept.js").write_text("changed\n")  # tracked: a change
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.answer is not None
        assert op.answer["error"]["code"] == "workspace_dirty"
        assert "node_modules/kept.js" in op.answer["error"]["message"]
        assert "__pycache__" not in op.answer["error"]["message"]
        (root / "node_modules" / "kept.js").write_text("kept\n")
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        async with r.ok.env.pool.connection() as conn:
            known = await merge_prep.remembered(conn, sid, "repos/octo-org/hello")
        assert known is not None
        assert known.artefacts == ("node_modules/kept.js",)

    run10(store_dsn, github, tmp_path, body)


def test_digests_keep_tracked_artefacts() -> None:
    files = {"a.py": "1" * 40, "node_modules/x.js": "2" * 40, "b/__pycache__/a.pyc": "3" * 40}
    assert merge_prep.digest(files.items()) == merge_prep.digest({"a.py": "1" * 40}.items())
    assert merge_prep.digest(files.items(), files) != merge_prep.digest(files.items())
    known = merge_prep.known_of({"a.py": "1" * 40, "node_modules/x.js": "2" * 40})
    assert known.artefacts == ("node_modules/x.js",)
    assert merge_prep.matches(files, known)  # the untracked `.pyc` makes no difference
    assert not merge_prep.matches({"a.py": "1" * 40}, known)  # the tracked artefact is gone: a deletion
    assert merge_prep.tracked_artefacts(["CLAUDE.md", "x.pyc"], {"CLAUDE.md", "x.pyc"}) == ("x.pyc",)
