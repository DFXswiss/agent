"""The visual baseline carry of ADR-1525 on the hub's visual review records instead of the comments (switch
`records_decide`, docs/platform/pull-request-records.md, "The visual review as a record"): `files_digest`,
`recorded_verdict` and `cover_recorded` in both copies (`agent_cli.a38_visual`, `agent_hub.automerge.rules.visual_copy`)
and the hub's `guard_reviews.visual_carried` on the answers of `tests/platform/test_a38_visual.py`."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import ModuleType
from typing import Any

import pytest

from agent_cli import a38_review as guard
from agent_cli import a38_visual as visual
from agent_cli import a38_visual_record as record_cli
from agent_hub.automerge.rules import guard_reviews as hub
from agent_hub.automerge.rules import visual_copy
from tests.platform.hub.automerge.rules.test_guard_reviews_parity import Api
from tests.platform.test_a38_visual import (
    BASE,
    CHANGES,
    HEAD,
    REPO,
    REVIEWED,
    ROOT,
    SHA_A,
    blob,
    changes_in,
    compare_files,
    png,
    scene,
)

MODULES = [visual, visual_copy]
HEAD_TIME = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
"""The commit time of `HEAD` in the answers of `scene`."""


@pytest.fixture(autouse=True)
def _no_kept_verdicts() -> Iterator[None]:
    hub.VERDICTS.clear()
    yield
    hub.VERDICTS.clear()


def recorded(module: ModuleType, *, result: str = "approved", minutes: int = 60, **change: Any) -> Any:
    """A visual review record of `HEAD` against `REVIEWED` for `CHANGES`, stored `minutes` after the head's commit."""
    found = {
        "head": HEAD,
        "base": REVIEWED,
        "result": result,
        "defects": 0 if result == "approved" else 1,
        "files": len(CHANGES),
        "digest": module.files_digest(changes_in(module)),
        "at": HEAD_TIME + timedelta(minutes=minutes),
        "ident": f"0193002d-0000-7000-8000-{minutes:012d}",
    }
    found.update(change)
    return module.Recorded(**found)


@pytest.mark.parametrize("module", MODULES)
def test_the_digest_names_exactly_the_changed_baselines(module: ModuleType) -> None:
    changes = changes_in(module)
    digest = module.files_digest(changes)
    assert digest == visual.files_digest(CHANGES)
    assert len(digest) == 64
    assert module.files_digest(tuple(reversed(changes))) == digest  # in their order, whatever order they come in
    renamed = module.Change("renamed", f"{ROOT}/d.png", SHA_A, f"{ROOT}/c.png")
    assert module.files_digest((*changes[:2], renamed)) != digest
    assert module.files_digest(changes[:2]) != digest


@pytest.mark.parametrize("module", MODULES)
def test_the_newest_record_of_the_head_and_reviewed_head_decides(module: ModuleType) -> None:
    changes = changes_in(module)
    stamp = "2026-12-15T10:00:00Z"

    def verdict(*records: Any) -> str:
        return str(module.recorded_verdict(records, head=HEAD, base=REVIEWED, committed_at=stamp, changes=changes))

    approved, rejected = recorded(module), recorded(module, result="rejected", minutes=61)
    assert verdict(approved) == module.OK
    assert verdict(approved, rejected) == module.REJECTED
    assert verdict(rejected, recorded(module, minutes=62)) == module.OK
    assert verdict(recorded(module, minutes=0)) == module.MISSING  # stored before the head's commit
    assert verdict(recorded(module, base="c" * 40)) == module.MISSING
    assert verdict(recorded(module, head="c" * 40)) == module.MISSING
    assert verdict(recorded(module, at=datetime(2026, 12, 15, 12, 0))) == module.MISSING  # a time without its zone
    assert verdict(recorded(module, files=2)) == module.MISMATCH
    assert verdict(recorded(module, digest="f" * 64)) == module.MISMATCH
    assert verdict(recorded(module, defects=1)) == module.REJECTED
    assert str(module.recorded_verdict([approved], head=HEAD, base=REVIEWED, committed_at="bad", changes=changes)) == (
        module.MISSING
    )


@pytest.mark.parametrize("module", MODULES)
def test_the_whole_plan_on_records_in_both_copies(module: ModuleType) -> None:
    answers, _comments = scene()
    steps = module.cover_recorded(REPO, REVIEWED, HEAD, compare_files(), [recorded(module)])
    assert guard.drive_sync(Api(answers), steps) == module.COVERED
    rejected = [recorded(module), recorded(module, result="rejected", minutes=61)]
    steps = module.cover_recorded(REPO, REVIEWED, HEAD, compare_files(), rejected)
    assert guard.drive_sync(Api(answers), steps) == module.STALE
    answers[f"/repos/{REPO}/git/blobs/{SHA_A}"] = blob(SHA_A, b"not a png")
    steps = module.cover_recorded(REPO, REVIEWED, HEAD, compare_files(), [recorded(module)])
    assert guard.drive_sync(Api(answers), steps) == module.STALE


def carried(answers: dict[str, Any], records: list[Any]) -> tuple[str, ...]:
    return asyncio.run(hub.visual_carried(Api(answers).aget, REPO, HEAD, records, base_sha=BASE))


def test_the_hub_carries_a_reviewed_head_by_its_records() -> None:
    """No comment is read: the records name the reviewed head, the compare, the commit time, the trees and the blobs
    are read as for the comments."""
    answers, _comments = scene()
    assert carried(answers, [recorded(visual_copy)]) == (REVIEWED,)
    assert carried(answers, []) == ()
    assert carried(answers, [recorded(visual_copy, head="c" * 40)]) == ()
    assert carried(answers, [recorded(visual_copy), recorded(visual_copy, result="rejected", minutes=61)]) == ()
    answers[f"/repos/{REPO}/git/blobs/{SHA_A}"] = blob(SHA_A, png(b"other"))
    hub.VERDICTS.clear()
    assert carried(answers, [recorded(visual_copy)]) == (REVIEWED,)  # another whole PNG still counts


@pytest.mark.parametrize("missing", ["compare", "base", "commit"])
def test_the_hub_carries_nothing_on_a_history_it_cannot_read(missing: str) -> None:
    answers, _comments = scene()
    path = {
        "compare": f"/repos/{REPO}/compare/{REVIEWED}...{HEAD}",
        "base": f"/repos/{REPO}/compare/{BASE}...{REVIEWED}",
        "commit": f"/repos/{REPO}/commits/{HEAD}",
    }[missing]
    del answers[path]
    assert carried(answers, [recorded(visual_copy)]) == ()


def test_a_rate_limit_is_passed_on() -> None:
    answers, _comments = scene()
    answers[f"/repos/{REPO}/compare/{REVIEWED}...{HEAD}"] = RuntimeError("boom")
    assert carried(answers, [recorded(visual_copy)]) == ()

    async def limited(_path: str) -> tuple[int, Any]:
        raise hub.RateLimited

    with pytest.raises(hub.RateLimited):
        asyncio.run(hub.visual_carried(limited, REPO, HEAD, [recorded(visual_copy)], base_sha=BASE))


def test_the_verdict_names_the_reviewed_head_the_result_and_the_changed_baselines_in_order() -> None:
    renamed = visual.Change("renamed", f"{ROOT}/d.png", SHA_A, f"{ROOT}/c.png")
    changes = [*reversed(CHANGES), renamed]
    approved = record_cli.verdict_visual(REVIEWED, changes, approved=True, defects=3)
    assert approved["outcome"] == "passed"
    assert approved["visual"]["base_sha"] == REVIEWED
    assert approved["visual"]["defects"] == 0
    files = approved["visual"]["files"]
    assert [entry["path"] for entry in files] == [change.path for change in sorted(changes)]
    assert [entry for entry in files if "previous" in entry] == [
        {"status": "renamed", "path": f"{ROOT}/d.png", "sha": SHA_A, "previous": f"{ROOT}/c.png"},
    ]
    rejected = record_cli.verdict_visual(REVIEWED, changes, approved=False, defects=0)
    assert rejected["outcome"] == "rejected"
    assert rejected["visual"]["defects"] == 1
    assert record_cli.verdict_visual(REVIEWED, changes, approved=False, defects=4)["visual"]["defects"] == 4
