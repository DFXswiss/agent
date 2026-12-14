"""ADR-1153 (owner decision of 2026-12-14): a merge never waives Review 2 or its fixes. The device that reports what
became of a task's pull request (`agent_runner.contexts.outcomes`) reads, for a merged one, the A38 review facts at its
merged head with the guard's real selection against the GitHub double (`agent_runner.contexts.obligations`), reports
them, keeps what the hub answers about the obligation and hands the task's main session the platform's instruction
the hub orders - once, named `instructed` in the next report."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.contexts import obligations, outcomes
from agent_runner.github import approval_policy, keeper
from agent_runner.prompts import deliver, speaker

from ..operations.kit import TASK
from .comment_texts import FIRST_RUN, SECOND_RUN, example
from .run10_kit import R10, run10
from .test_merge_base import repo, world
from .test_pull_outcomes import Hub, contexts, merge, opened, session_state

SHIPPED = json.loads(approval_policy.PATH.read_text("utf-8"))
OBLIGATION = "01930033-0000-7000-8000-000000000007"
FABLE = "claude-fable-5-2"


def policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, reviews: str = "a38") -> None:
    """The shipped policy serving the double's organization, `main` (the base of pull request #1) with `reviews`."""
    base: dict[str, Any] = {"heads": "feature", "reviews": reviews, "merge": "agent"}
    if reviews == "a38":
        base["review2_model"] = FABLE
    path = tmp_path / "approval-policy.json"
    path.write_text(json.dumps({**SHIPPED, "repositories": ["octo-org/*"], "bases": {"main": base}}), "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", path)


class ObligedHub(Hub):
    """`Hub` that answers like `agent_hub.tasks.obligations`: an obligation while the facts of a merged item are not
    complete and clean, `instruct` until an item names it `instructed`, `met` once the facts are clean."""

    def __init__(self) -> None:
        super().__init__(state="open")
        self.opened = False
        self.instructed = False

    async def request(self, method: str, target: str, body: Any = None) -> dict[str, object]:
        answer = await super().request(method, target, body)
        items = answer["items"]
        assert isinstance(items, list)
        for sent, item in zip(body["items"], items, strict=True):
            facts = sent.get("reviews")
            clean = facts == {"review1": "ok", "review2": "clean"}
            self.opened = self.opened or (facts is not None and not clean)
            self.instructed = self.instructed or sent.get("instructed") == OBLIGATION
            if self.opened:
                state = "met" if clean else "review"
                item["obligation"] = {"id": OBLIGATION, "state": state, "instruct": not self.instructed}
        return answer


class CoreHub(ObligedHub):
    """`ObligedHub` whose answers name the core repositories `core` (ADR-1137)."""

    def __init__(self, core: list[str]) -> None:
        super().__init__()
        self.core = core

    async def request(self, method: str, target: str, body: Any = None) -> dict[str, object]:
        return {**await super().request(method, target, body), "core_repos": self.core}


def known(env: Any) -> None:
    """The hub answered an earlier report of this daemon and named no core repository."""
    obligations.remember_core(env, {"items": []})


def post(github: Any, title: str) -> None:
    head = str(repo(github).refs["refs/heads/feature"])
    github.double.world.add_comment(repo(github), 1, example(title, head), "octo-user")


def handed(monkeypatch: pytest.MonkeyPatch, answers: list[bool]) -> list[tuple[Any, ...]]:
    """`keeper.notify` recording each hand-over (session, prompt ID, text, line), answering from `answers`."""
    seen: list[tuple[Any, ...]] = []

    async def notify(deliverer: Any, session_id: str, notice_id: str, text: str, line: str = keeper.LINE) -> bool:
        seen.append((deliverer, session_id, notice_id, text, line))
        return answers.pop(0) if answers else True

    monkeypatch.setattr(keeper, "notify", notify)
    monkeypatch.setattr(deliver, "deliverer_for", lambda context: "deliverer")
    return seen


def test_a_merge_without_reviews_is_reported_instructed_once_and_read_until_met(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy(tmp_path, monkeypatch)
    github = start_github(world=world())
    merge(github)
    hub = ObligedHub()
    seen = handed(monkeypatch, [False])

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        known(env)
        assert await outcomes.round(env) == 1
        assert hub.sent[-1]["items"][0]["reviews"] == {"review1": "missing", "review2": "missing"}
        assert "instructed" not in hub.sent[-1]["items"][0]
        # the session could not take it this round; the next one hands it, once
        assert len(seen) == 1
        assert await outcomes.round(env) == 1
        assert len(seen) == 2
        deliverer, session, notice, text, line = seen[-1]
        assert (deliverer, session, notice, line) == (
            "deliverer",
            sid,
            obligations.prompt_id(OBLIGATION),
            obligations.LINE,
        )
        assert "octo-org/hello#1" in text
        assert "Review 2: missing" in text
        assert "into main" in text
        assert line.startswith(speaker.PLATFORM)
        post(github, FIRST_RUN)
        assert await outcomes.round(env) == 1
        assert hub.sent[-1]["items"][0]["instructed"] == OBLIGATION
        assert hub.sent[-1]["items"][0]["reviews"] == {"review1": "ok", "review2": "missing"}
        assert len(seen) == 2  # never handed twice
        post(github, SECOND_RUN)
        assert await outcomes.round(env) == 1
        assert hub.sent[-1]["items"][0]["reviews"] == {"review1": "ok", "review2": "clean"}
        assert obligations.kept(env).owed[op_id].state == "met"
        assert not obligations.wanted(env, op_id)  # met: not read again

    run10(store_dsn, github, tmp_path, body)


def test_a_base_without_the_rule_reports_no_facts_and_is_not_read_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy(tmp_path, monkeypatch, reviews="none")
    github = start_github(world=world())
    merge(github)
    hub = ObligedHub()
    seen = handed(monkeypatch, [])

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        known(env)
        assert await outcomes.round(env) == 1
        assert "reviews" not in hub.sent[-1]["items"][0]
        assert not obligations.wanted(env, op_id)  # the hub answered: nothing owed
        assert seen == []

    run10(store_dsn, github, tmp_path, body)


def test_a_policy_that_does_not_load_reports_unread_facts(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{", "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", broken)
    github = start_github(world=world())
    merge(github)
    hub = ObligedHub()
    handed(monkeypatch, [])

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        known(env)
        assert await outcomes.round(env) == 1
        assert hub.sent[-1]["items"][0]["reviews"] == {"review1": "unread", "review2": "unread"}

    run10(store_dsn, github, tmp_path, body)


def test_facts_that_do_not_read_keep_what_was_read(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy(tmp_path, monkeypatch)
    github = start_github(world=world())
    merge(github)
    hub = ObligedHub()
    handed(monkeypatch, [])

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        known(env)
        assert await outcomes.round(env) == 1
        github.double.world.repos.clear()  # GitHub answers nothing now
        lines: list[str] = []
        monkeypatch.setattr(env, "line", lines.append)
        assert await outcomes.round(env) == 1
        assert hub.sent[-1]["items"][0]["reviews"] == {"review1": "missing", "review2": "missing"}
        assert any(line.startswith("pr_reviews_unread ") for line in lines)

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("core", [["octo-org/hello"], ["octo-org/elsewhere"]])
def test_a_core_pull_request_is_named_only_after_the_hub_named_its_repository(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, core: list[str]
) -> None:
    """The facts are read only once the hub answered a report of this daemon, so the device knows the core
    repositories first; a merged pull request of one of them is named in the clear (`pull`), of any other never."""
    named = core == ["octo-org/hello"]
    policy(tmp_path, monkeypatch)
    github = start_github(world=world())
    merge(github)
    hub = CoreHub(core)
    handed(monkeypatch, [])

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        assert not obligations.wanted(env, op_id)  # the core repositories are not known yet
        assert await outcomes.round(env) == 1
        assert "reviews" not in hub.sent[-1]["items"][0]
        assert obligations.kept(env).core == frozenset(core)
        assert await outcomes.round(env) == 1
        sent = hub.sent[-1]["items"][0]
        assert sent["reviews"] == {"review1": "missing", "review2": "missing"}
        assert sent.get("pull") == ({"repo": "octo-org/hello", "number": 1} if named else None)

    run10(store_dsn, github, tmp_path, body)


def test_the_kept_answer_hands_nothing_without_an_order_a_deliverer_or_a_session() -> None:
    env: Any = type("Env", (), {})()
    obligations.remember(env, "op", {"obligation": {"id": OBLIGATION, "state": "fix", "instruct": True}})
    assert obligations.kept(env).owed["op"].instruct
    # handed and not yet recorded: named again, never ordered again
    obligations.kept(env).owed["op"].instructed = True
    obligations.remember(env, "op", {"obligation": {"id": OBLIGATION, "state": "fix", "instruct": True}})
    owed = obligations.kept(env).owed["op"]
    assert (owed.instruct, owed.instructed) == (False, True)
    assert obligations.item_fields(env, "op", "o/r", 1) == {"instructed": OBLIGATION}
    obligations.remember(env, "op", {"obligation": {"id": OBLIGATION, "state": "fix", "instruct": False}})
    assert obligations.item_fields(env, "op", "o/r", 1) == {}
    obligations.remember(env, "op", {"found": True})
    assert obligations.kept(env).owed["op"].answered
    assert not obligations.wanted(env, "op")
    obligations.remember_core(env, {"items": []})
    assert obligations.wanted(env, "op")  # its facts were never read: the hub's answer knew none
    obligations.kept(env).read.add("op")
    assert not obligations.wanted(env, "op")  # read and nothing owed
    assert obligations.kept(env) is obligations.kept(env)


@pytest.mark.parametrize("deliverer", [None, "deliverer"])
def test_no_deliverer_or_no_main_session_waits(deliverer: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    env: Any = type("Env", (), {"line": lambda self, text: None})()
    pull: Any = type("Pull", (), {"operation_id": "op", "task_id": TASK, "repo": "o/r", "number": 1})()
    obligations.remember(env, "op", {"obligation": {"id": OBLIGATION, "state": "review", "instruct": True}})

    async def no_session(env: Any, task_id: str) -> None:
        return None

    monkeypatch.setattr(obligations, "main_session", no_session)
    assert asyncio.run(obligations.instruct(env, lambda: deliverer, [pull])) == 0
    assert obligations.kept(env).owed["op"].instruct


def test_the_text_escapes_repository_data_and_names_what_is_unknown() -> None:
    owed = obligations.Owed(OBLIGATION, "review", True, False, "", "dev\nelop")
    found = obligations.text("o/r\u200b", 7, owed, None)
    assert "o/r\\u200b#7" in found
    assert "dev\\nelop" in found
    assert "Review 1: unknown" in found
    assert "\n" not in found
    assert obligations.prompt_id(OBLIGATION) == obligations.prompt_id(OBLIGATION)
