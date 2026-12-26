"""ADR-1153 (owner decision of 2026-12-14): a merge never waives Review 2 or its fixes. The device that reports what
became of a task's pull request (`agent_runner.contexts.outcomes`) reports every merged one with its A38 review facts -
`unread` until the hub asked for them (`read_reviews`) and the device read them at the merged head with the guard's
real selection against the GitHub double (`agent_runner.contexts.obligations`) -, keeps what the hub answers about the
obligation and hands the session the hub names the platform's instruction it orders - once, named `instructed` in the
next report. The device decides nothing: what is read and who is instructed come from the hub's answer."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.contexts import obligations, outcomes
from agent_runner.github import approval_policy
from agent_runner.prompts import deliver, speaker

from ..operations.kit import TASK
from .comment_texts import FIRST_RUN, SECOND_RUN, example
from .run10_kit import R10, run10
from .test_merge_base import repo, world
from .test_pull_outcomes import Hub, contexts, merge, opened, session_state

SHIPPED = json.loads(approval_policy.PATH.read_text("utf-8"))
OBLIGATION = "01930033-0000-7000-8000-000000000007"
FABLE = "claude-fable-5-2"
UNREAD = {"review1": "unread", "review2": "unread"}


def policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, reviews: str = "a38") -> None:
    """The shipped policy serving the double's organization, `main` (the base of pull request #1) with `reviews`."""
    base: dict[str, Any] = {"heads": "feature", "reviews": reviews, "merge": "agent"}
    if reviews == "a38":
        base["review2_model"] = FABLE
    path = tmp_path / "approval-policy.json"
    path.write_text(json.dumps({**SHIPPED, "repositories": ["octo-org/*"], "bases": {"main": base}}), "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", path)


class ObligedHub(Hub):
    """`Hub` that answers like `agent_hub.tasks.obligations`: it asks for the facts of a merged item while none were
    read (`read_reviews`) and while its obligation waits for the reviews or the instruction; an obligation while the
    read facts are not complete and clean, `instruct` with `session` until an item names it `instructed`, `met` once
    the facts are clean."""

    def __init__(self, session: str | None = None) -> None:
        super().__init__(state="open")
        self.session = session
        self.known = False
        self.opened = False
        self.instructed = False

    async def request(self, method: str, target: str, body: Any = None) -> dict[str, object]:
        answer = await super().request(method, target, body)
        items = answer["items"]
        assert isinstance(items, list)
        for sent, item in zip(body["items"], items, strict=True):
            facts = sent.get("reviews")
            known = facts is not None and "unread" not in facts.values()
            clean = facts == {"review1": "ok", "review2": "clean"}
            exempt = facts == obligations.EXEMPT
            self.known = self.known or known
            self.opened = self.opened or (known and not clean and not exempt)
            self.instructed = self.instructed or sent.get("instructed") == OBLIGATION
            waits = False
            if self.opened:
                state = "met" if clean else "review"
                instruct = state != "met" and not self.instructed
                item["obligation"] = {"id": OBLIGATION, "state": state, "instruct": instruct}
                if instruct and self.session is not None:
                    item["obligation"]["session_id"] = self.session
                waits = state == "review" or instruct
            if facts is not None and (not self.known or waits):
                item["read_reviews"] = True
        return answer


class CoreHub(ObligedHub):
    """`ObligedHub` whose answers name the core repositories `core` (ADR-1137)."""

    def __init__(self, core: list[str]) -> None:
        super().__init__()
        self.core = core

    async def request(self, method: str, target: str, body: Any = None) -> dict[str, object]:
        return {**await super().request(method, target, body), "core_repos": self.core}


def post(github: Any, title: str) -> None:
    head = str(repo(github).refs["refs/heads/feature"])
    github.double.world.add_comment(repo(github), 1, example(title, head), "octo-user")


def handed(monkeypatch: pytest.MonkeyPatch, answers: list[bool]) -> list[tuple[Any, ...]]:
    """`obligations.notify` recording each hand-over (session, prompt ID, text, line), answering from `answers`."""
    seen: list[tuple[Any, ...]] = []

    async def notify(deliverer: Any, session_id: str, notice_id: str, text: str) -> bool:
        seen.append((deliverer, session_id, notice_id, text, obligations.LINE))
        return answers.pop(0) if answers else True

    monkeypatch.setattr(obligations, "notify", notify)
    monkeypatch.setattr(deliver, "deliverer_for", lambda context: "deliverer")
    return seen


def sent_item(hub: Hub) -> dict[str, Any]:
    return dict(hub.sent[-1]["items"][0])


def test_a_merge_without_reviews_is_read_on_the_hubs_order_instructed_once_and_read_until_met(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy(tmp_path, monkeypatch)
    github = start_github(world=world())
    merge(github)
    seen = handed(monkeypatch, [False])

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        hub = ObligedHub(session=sid)
        env = contexts(r, hub, tmp_path)
        # the first round after a start: the device has read nothing and says so; the hub asks for the facts, which
        # the device reads for its next report
        assert await outcomes.round(env) == 1
        assert sent_item(hub)["reviews"] == UNREAD
        assert obligations.kept(env).facts[op_id] == {"review1": "missing", "review2": "missing"}
        assert seen == []
        # the facts open the obligation; the session the hub names could not take it this round
        assert await outcomes.round(env) == 1
        assert sent_item(hub)["reviews"] == {"review1": "missing", "review2": "missing"}
        assert "instructed" not in sent_item(hub)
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
        assert sent_item(hub)["instructed"] == OBLIGATION
        assert len(seen) == 2  # never handed twice
        post(github, SECOND_RUN)
        assert await outcomes.round(env) == 1
        assert sent_item(hub)["reviews"] == {"review1": "ok", "review2": "missing"}
        assert await outcomes.round(env) == 1
        assert sent_item(hub)["reviews"] == {"review1": "ok", "review2": "clean"}
        assert obligations.kept(env).owed[op_id].state == "met"
        assert not obligations.wanted(env, op_id)  # met: the hub asks for nothing more

    run10(store_dsn, github, tmp_path, body)


def test_a_base_without_the_rule_reports_none_and_the_hub_decides(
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
        assert await outcomes.round(env) == 1
        assert await outcomes.round(env) == 1
        assert sent_item(hub)["reviews"] == {"review1": "none", "review2": "none"}
        assert not obligations.wanted(env, op_id)  # the hub has what it needs
        assert seen == []

    run10(store_dsn, github, tmp_path, body)


def test_a_policy_that_does_not_load_reports_unread_facts_and_the_hub_asks_again(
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
        op_id = await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 1
        assert await outcomes.round(env) == 1
        assert sent_item(hub)["reviews"] == UNREAD
        assert obligations.kept(env).facts[op_id] == UNREAD  # read again on the hub's order, still unread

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
        assert await outcomes.round(env) == 1
        github.double.world.repos.clear()  # GitHub answers nothing now
        # the merged head and base are kept in memory only (`Kept.merged`): after a restart the next read reads the
        # pull request again, and that read fails
        obligations.kept(env).merged.clear()
        lines: list[str] = []
        monkeypatch.setattr(env, "line", lines.append)
        assert await outcomes.round(env) == 1  # the obligation waits for its reviews: read again, which fails
        assert any(line.startswith("pr_reviews_unread ") for line in lines)
        assert await outcomes.round(env) == 1
        assert sent_item(hub)["reviews"] == {"review1": "missing", "review2": "missing"}

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("core", [["octo-org/hello"], ["octo-org/elsewhere"]])
def test_a_core_pull_request_is_named_only_after_the_hub_named_its_repository(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, core: list[str]
) -> None:
    """A merged pull request of a core repository the hub named is named in the clear (`pull`), of any other never."""
    named = core == ["octo-org/hello"]
    policy(tmp_path, monkeypatch)
    github = start_github(world=world())
    merge(github)
    hub = CoreHub(core)
    handed(monkeypatch, [])

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 1
        assert "pull" not in sent_item(hub)  # the core repositories are not known yet
        assert obligations.kept(env).core == frozenset(core)
        assert await outcomes.round(env) == 1
        sent = sent_item(hub)
        assert sent["reviews"] == {"review1": "missing", "review2": "missing"}
        assert sent.get("pull") == ({"repo": "octo-org/hello", "number": 1} if named else None)

    run10(store_dsn, github, tmp_path, body)


def test_the_kept_answer_carries_out_only_what_the_hub_orders() -> None:
    env: Any = type("Env", (), {})()
    assert not obligations.wanted(env, "op")  # no answer: nothing is read
    assert obligations.item_fields(env, "op", "o/r", 1) == {"reviews": UNREAD}  # never without facts
    order = {"id": OBLIGATION, "state": "fix", "instruct": True, "session_id": TASK}
    obligations.remember(env, "op", {"obligation": order, "read_reviews": True})
    owed = obligations.kept(env).owed["op"]
    assert (owed.instruct, owed.session, owed.read) == (True, TASK, True)
    assert obligations.wanted(env, "op")
    # handed and not yet recorded: named again, never ordered again
    owed.instructed = True
    obligations.remember(env, "op", {"obligation": order})
    owed = obligations.kept(env).owed["op"]
    assert (owed.instruct, owed.instructed, owed.read) == (False, True, False)
    assert obligations.item_fields(env, "op", "o/r", 1) == {"reviews": UNREAD, "instructed": OBLIGATION}
    obligations.remember(env, "op", {"obligation": {**order, "instruct": False, "session_id": 7}})
    assert obligations.kept(env).owed["op"].session is None
    assert obligations.item_fields(env, "op", "o/r", 1) == {"reviews": UNREAD}
    obligations.remember(env, "op", {"found": True})
    assert obligations.kept(env).owed["op"].id is None
    obligations.remember(env, "op", None)
    assert not obligations.wanted(env, "op")
    obligations.remember_core(env, {"core_repos": ["O/R", 3]})
    assert obligations.item_fields(env, "op", "o/r", 1)["pull"] == {"repo": "o/r", "number": 1}
    obligations.remember_core(env, None)
    assert obligations.kept(env).core == frozenset()
    assert obligations.kept(env) is obligations.kept(env)


def test_the_fallback_model_the_hub_names_reaches_the_read_of_the_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1882 amendment of 2026-12-23: the hub's answer names the model a Review 2 may name for a link whose task fell
    back (`review2_fallback`); the device keeps it with the answer and reads the facts with it, decides nothing of it,
    and keeps nothing out of form."""
    env: Any = type("Env", (), {})()
    obligations.remember(env, "op", {"read_reviews": True, "review2_fallback": "claude-fable-5-2"})
    assert obligations.kept(env).owed["op"].fallback == "claude-fable-5-2"
    order = {"id": OBLIGATION, "state": "review", "instruct": False}
    obligations.remember(env, "op", {"obligation": order, "read_reviews": True, "review2_fallback": "Bad Model!"})
    assert obligations.kept(env).owed["op"].fallback is None
    obligations.remember(env, "op", {"obligation": order, "read_reviews": True, "review2_fallback": "base-1"})
    assert obligations.kept(env).owed["op"].fallback == "base-1"
    asked: list[Any] = []

    async def merged_of(
        client: Any, repo: str, number: int, pulled: Any = None, *, rules: Any = None
    ) -> obligations.Merged:
        return obligations.Merged("a" * 40, "develop", None)

    async def facts_at(client: Any, repo: str, number: int, merged: Any, *, fallback: str | None = None) -> Any:
        asked.append(fallback)
        return {"review1": "ok", "review2": "clean"}

    monkeypatch.setattr(obligations, "merged_of", merged_of)
    monkeypatch.setattr(obligations, "facts_at", facts_at)
    asyncio.run(obligations.read(env, "op", object(), "o/r", 1))  # type: ignore[arg-type]
    assert asked == ["base-1"]
    assert obligations.kept(env).facts["op"] == {"review1": "ok", "review2": "clean"}


@pytest.mark.parametrize(("deliverer", "session"), [(None, TASK), ("deliverer", None)])
def test_no_deliverer_or_no_session_named_waits(
    deliverer: Any, session: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    env: Any = type("Env", (), {"line": lambda self, text: None})()
    pull: Any = type("Pull", (), {"operation_id": "op", "task_id": TASK, "repo": "o/r", "number": 1})()
    order: dict[str, Any] = {"id": OBLIGATION, "state": "review", "instruct": True}
    if session is not None:
        order["session_id"] = session
    obligations.remember(env, "op", {"obligation": order})
    seen = handed(monkeypatch, [])
    assert asyncio.run(obligations.instruct(env, lambda: deliverer, [pull])) == 0
    assert obligations.kept(env).owed["op"].instruct
    assert seen == []


def test_the_text_escapes_repository_data_and_names_what_is_unknown() -> None:
    owed = obligations.Owed(OBLIGATION, "review", True, False, head="", base="dev\nelop")
    found = obligations.text("o/r" + chr(0x200B), 7, owed, None)
    assert "o/r\\u200b#7" in found
    assert "dev\\nelop" in found
    assert "Review 1: unknown" in found
    assert "\n" not in found
    assert obligations.prompt_id(OBLIGATION) == obligations.prompt_id(OBLIGATION)
