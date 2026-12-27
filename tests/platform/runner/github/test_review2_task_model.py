"""ADR-1882 second amendment of 2026-12-23: `github.get_pull_request` names, as `review2_model`, the base's model for a
session whose task the device state names in `review2_task_models`, and the base's decision for a session of another
task or without one (`agent_runner.github.pulls._task_of`, `review2_of`, `review2_decision.for_task`).

Through the executor's own paths: the brief answer from the hub's kept state (`hubpull.brief`) and the full answer read
once from GitHub (`read_pull`) and continued with `body_offset`, which reads no files or comments."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_runner.github import hubpull, mirror, pulls, review2_decision

ASTRA, FABLE = "gpt-6.3-astra", "claude-fable-5-2"
REPO, BASE = "DFXswiss/agent", "develop"
TASK, OTHER = UUID(int=5), UUID(int=6)
HEAD = "a" * 40
PULL: dict[str, Any] = {
    "number": 1,
    "title": "A change",
    "body": "Text of the change.",
    "state": "open",
    "draft": True,
    "head": {"ref": "feature", "sha": HEAD},
    "base": {"ref": BASE, "sha": "b" * 40},
    "html_url": f"https://github.com/{REPO}/pull/1",
}
KEPT: dict[str, Any] = {
    "number": 1,
    "title": "A change",
    "state": "open",
    "draft": True,
    "head": {"ref": "feature", "sha": HEAD},
    "base": {"ref": BASE, "sha": "b" * 40},
}


@pytest.fixture(autouse=True)
def _state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The hub keeps the pull request (brief) and GitHub answers it (full); the device state names the preferred
    model for `develop` and `TASK` as a task that cannot start it."""

    async def brief(_ctx: Any, _repo: str, _number: int) -> dict[str, Any]:
        return dict(KEPT)

    async def read_pull(_client: Any, _repo: str, _number: int, *, settled: bool = True) -> dict[str, Any]:
        return dict(PULL)

    async def not_mirrored(_ctx: Any, _repo: str, _number: int) -> None:
        return None

    monkeypatch.setattr(hubpull, "brief", brief)
    monkeypatch.setattr(mirror, "pull", not_mirrored)
    monkeypatch.setattr(pulls, "read_pull", read_pull)
    review2_decision.take({"review2_models": {BASE: ASTRA}, "review2_task_models": {str(TASK): {ASTRA: FABLE}}})
    yield
    review2_decision.forget()


def _named(session: Any, params: dict[str, Any]) -> Any:
    # a device that is not enrolled has no hub client: the mirror is not asked, the read goes to the patched `read_pull`
    ctx: Any = SimpleNamespace(
        session=session, params={"repo": REPO, "number": 1, **params}, context=SimpleNamespace(identity=None)
    )
    client: Any = SimpleNamespace(saw_commit=lambda _repo, _sha: None)  # the brief read notes the head it was given
    return asyncio.run(pulls.get_pull_request(ctx, client)).get("review2_model")


@pytest.mark.parametrize("params", [{}, {"body_offset": 1}], ids=["brief", "full"])
def test_the_answer_names_the_base_model_for_a_session_of_a_task_the_hub_named(params: dict[str, Any]) -> None:
    assert _named(SimpleNamespace(id=UUID(int=1), task_id=TASK), params) == FABLE
    assert _named(SimpleNamespace(id=UUID(int=1), task_id=OTHER), params) == ASTRA
    assert _named(SimpleNamespace(id=UUID(int=1)), params) == ASTRA  # a session without a task
    assert _named(SimpleNamespace(id=UUID(int=1), task_id=None), params) == ASTRA


def test_a_task_entry_that_is_no_mapping_names_nothing_apart() -> None:
    """`review2_decision.take` keeps only the entries that are mappings; the others are read past."""
    review2_decision.take(
        {"review2_models": {BASE: ASTRA}, "review2_task_models": {str(TASK): FABLE, str(OTHER): {ASTRA: FABLE}}}
    )
    session = SimpleNamespace(id=UUID(int=1), task_id=TASK)
    assert _named(session, {}) == ASTRA
    assert _named(SimpleNamespace(id=UUID(int=1), task_id=OTHER), {}) == FABLE
