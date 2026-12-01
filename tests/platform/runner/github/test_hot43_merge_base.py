"""U-RUN-github HOT-43: `github.merge_base` reads only what it lacks, has a time limit and phase lines, and the
whole-repository parts of the GitHub operations share slots.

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

from agent_runner.github import heavy, merge_base

from .conftest import REPO
from .run10_kit import R10, run10
from .test_merge_base import APP, advance, root_of, world


def tarballs(r: R10) -> list[str]:
    return [path for path in r.journal() if "/tarball/" in path]


def blob_reads(r: R10) -> list[str]:
    return [path for path in r.journal() if "/git/blobs/" in path]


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
        # the head's files came from the pre-check's export, the other contents one by one: docs/new.md and the
        # base's and the common ancestor's versions of src/app.py
        assert len(tarballs(r)) == before
        assert len(blob_reads(r)) == 3
        assert (root_of(r, sid) / "docs" / "new.md").read_text() == "new\n"
        phases = [line for line in r.ok.lines if "merge_base_phase" in line]
        assert [line.split(" phase=")[1].split()[0] for line in phases] == [
            "started",
            "trees",
            "contents",
            "merged",
            "imported",
        ]
        assert any("source=blobs" in line and "local=" in line for line in phases)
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
        # the base's archive first (HOT-52: one kept download per base tip); the head's one own change is read on
        # its own, not with a second tarball
        assert len(tarballs(r)) == 1
        assert len(blob_reads(r)) == 1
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


def test_heavy_slots_let_parallel_walks_wait_in_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(heavy, "PARALLEL", 1)
    monkeypatch.setattr(heavy, "WAIT_LOG_S", 0.0)

    class Context:
        pass

    context = Context()
    lines: list[str] = []
    order: list[str] = []

    async def walk(name: str) -> None:
        async with heavy.slot(context, name, lines.append):
            order.append(f"{name}+")
            await asyncio.sleep(0.01)
            order.append(f"{name}-")

    async def main() -> None:
        await asyncio.gather(walk("a"), walk("b"))
        async with heavy.slot(context, "quiet"):  # no log callable: nothing to write
            pass

    asyncio.run(main())
    assert order == ["a+", "a-", "b+", "b-"]
    assert any("heavy_wait what=b" in line for line in lines)
    assert getattr(context, heavy.ATTRIBUTE)._value == 1  # every slot is back
