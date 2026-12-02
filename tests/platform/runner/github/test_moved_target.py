"""U-RUN-github ADR-497: a moved target branch is never a reason to wait - the platform answers a session that ends
its turn with it as the reason (`agent_runner.github.moved_target`), against the GitHub double, the real journal of
the session area and a real PostgreSQL.

Red on the old state: nothing looked at why a session went idle; on 2026-12-02 sessions stopped "until develop stops
moving" or after "develop has moved again, merged, not tested" and stayed idle.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import registry
from agent_runner.billing import pause as credit
from agent_runner.crypto.ids import uuid7
from agent_runner.github import keeper, moved_target, tasks
from agent_runner.github.client import GitHubError
from agent_runner.guestlink.client import JournalRecord
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.metrics import counters
from agent_runner.prompts import speaker
from agent_runner.prompts.resume import RESUMED
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.extensions import state_observers

from ..operations.kit import TASK, WG
from .run10_kit import R10, run10
from .test_keeper import Deliverer, PromptGuest, opened, state
from .test_merge_base import APP, advance, world

EXCUSE = "The change is merged with develop. develop has moved again, merged, not tested."
SEQ = [5000]


@dataclass
class Guest(PromptGuest):
    """The keeper's prompt guest that can refuse to be reached."""

    unreachable: bool = False

    async def register_prompt(self, sid: str, prompt_id: str, text: str, speaker: str | None = None) -> None:
        if self.unreachable:
            raise GuestUnreachable("register_prompt")
        await super().register_prompt(sid, prompt_id, text, speaker)


def guest(tmp_path: Path) -> Guest:
    return Guest(root=tmp_path / "guest")


async def emit(r: R10, sid: str, kind: str, body: dict[str, Any]) -> None:
    """One guest journal record of `sid`, through every registered handler and observer of the runner."""
    SEQ[0] += 1
    record = JournalRecord(seq=SEQ[0], ts="2026-12-02T12:00:00.000Z", session_id=sid, kind=kind, body=body)
    reader = VmJournal(
        r.ok.kit.session_env, await r.ok.vm(), handlers=registry.journal_handlers(), observers=state_observers()
    )
    await reader.handle([record])


async def turn_ends(r: R10, sid: str, text: str, event: str = "Stop") -> None:
    """The session's last message, its turn end and `idle`, as the guest journals them."""
    message = uuid7()
    await emit(r, sid, "session.output", {"message_id": message, "role": "assistant", "text": text, "turn": 1})
    await emit(r, sid, "session.hook", {"event": event, "decision": "none"})
    await state(r, sid, "idle")


async def session_with_pull(r: R10) -> tuple[str, Deliverer]:
    sid = await r.session()
    await opened(r, sid)
    return sid, Deliverer(r.ok.kit.session_env)


async def operation(r: R10, sid: str, op_type: str) -> None:
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, %s, 'succeeded', %s, %s)",
            (uuid7(), sid, TASK, WG, op_type, json.dumps({}), json.dumps({})),
        )


def alerts(outbox: list[tuple[str, Any]]) -> list[dict[str, Any]]:
    return [
        body for kind, body in outbox if kind == "audit" and body.get("detail", {}).get("alert") == moved_target.ALERT
    ]


# -- detection -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # the sentences observed on 2026-12-02
        "The suite is allowed only once on the final state; it runs when develop stops moving.",
        "develop has moved again, merged, not tested.",
        "Tests wait for the final state.",
        # other forms of the same excuse
        "The base branch moved, so I will run the review later.",
        "main has moved again; the tests are deferred.",
        "Ich warte, bis develop stillsteht.",
        "develop hat sich bewegt, die Tests sind zurückgestellt.",
        "I am waiting until the target branch is stable.",
    ],
)
def test_the_excuse_is_found(text: str) -> None:
    assert moved_target.reason(f"All commits are pushed.\n{text}") == " ".join(text.split())


@pytest.mark.parametrize(
    "text",
    [
        "Waiting for your answer to the question about the database.",
        "The main change moves the config parser; the tests run later.",
        "I merged develop because GitHub reported a conflict in src/app.py, resolved it and pushed.",
        "Done: the suite passed on the final head and both reviews are posted.",
        "The database moves old rows to the archive later.",
        "A developer changed the parser; I test it now.",
        # a sentence that states the rule is no excuse
        "develop moved meanwhile, which is never a reason to wait; the suite ran on the head.",
        "develop hat sich bewegt, das ist kein Grund zu warten.",
        "",
    ],
)
def test_legitimate_ends_are_no_excuse(text: str) -> None:
    assert moved_target.reason(text) is None


def test_the_quote_is_safe_and_short() -> None:
    assert moved_target.quote('develop "moved"') == "develop 'moved'"
    long = "develop moved " + "x" * 400
    assert len(moved_target.quote(long)) == moved_target.QUOTE_MAX
    assert moved_target.quote(long).endswith("…")


def test_what_github_says_of_a_pull_request() -> None:
    assert moved_target.conflict_of({"state": "closed"}) is None
    assert moved_target.conflict_of({"state": "open", "merged": True}) is None
    assert moved_target.conflict_of({"state": "open", "mergeable": False}) is True
    assert moved_target.conflict_of({"state": "open", "mergeable": True, "mergeable_state": "dirty"}) is True
    assert moved_target.conflict_of({"state": "open", "mergeable": True, "mergeable_state": "clean"}) is False
    assert moved_target.conflict_of({"state": "open", "mergeable": None}) is None


def test_the_platform_line_passes_the_contract() -> None:
    assert speaker.check(speaker.PLATFORM_RULE) == moved_target.LINE
    assert speaker.check(speaker.PLATFORM_BRANCH) == keeper.LINE
    assert "moved" not in speaker.PLATFORM_BRANCH  # a movement alone is never news for a session


# -- the check through the real code paths --------------------------------------------------------------------------


def test_a_session_that_waits_for_a_moved_target_is_answered_counted_and_reported(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})  # the target moved, without a conflict
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, EXCUSE)
        before = moved_target.found_total(r.ok.kit.session_env.context, 0)
        await moved_target.run_once(deliverer)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, moved_target.LINE)
        assert '"develop has moved again, merged, not tested."' in text
        assert "a moved target branch is never a reason to wait" in text
        assert "pull request #1 (octo-org/hello)" in text
        assert "Continue now" in text
        context = r.ok.kit.session_env.context
        assert moved_target.found_total(context, 0) == before + 1
        assert moved_target.counts(context).answered == 1
        values = counters.device_values(context, 0)
        assert values["agent_runner_device_target_moved_idle_total"] == before + 1
        [alert] = alerts(await r.ok.outbox())
        assert (alert["action"], alert["task_id"], alert["session_id"]) == ("runner.alert", TASK, sid)
        assert alert["detail"] == {"alert": moved_target.ALERT, "value": 1}
        assert any(f"moved_target found session_id={sid} answer=1" in line for line in r.ok.lines)
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute("SELECT cause, actor_id IS NOT NULL FROM runner.platform_prompt")
            assert await cur.fetchall() == [("branch", True)]
        # the same turn end is checked once
        await moved_target.run_once(deliverer)
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_the_answers_stop_after_two_in_a_row_but_every_case_is_counted(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        context = r.ok.kit.session_env.context
        before = moved_target.found_total(context, 0)
        for _ in range(moved_target.MAX_ANSWERS + 1):
            await state(r, sid, "working")
            await turn_ends(r, sid, "Tests wait for the final state.")
            await moved_target.run_once(deliverer)
            async with r.ok.env.pool.connection() as conn:  # a new turn end: another prompt of the session
                await conn.execute(
                    "INSERT INTO runner.platform_prompt (prompt_id, session_id, actor_id, cause)"
                    " VALUES (%s, %s, NULL, 'retry')",
                    (uuid7(), sid),
                )
        assert len(files.prompts) == moved_target.MAX_ANSWERS
        assert moved_target.found_total(context, 0) == before + moved_target.MAX_ANSWERS + 1
        assert [a["detail"]["value"] for a in alerts(await r.ok.outbox())] == [1, 2, 3]
        assert any(f"moved_target exhausted session_id={sid} answers=2" in line for line in r.ok.lines)
        # a turn that ends for another reason starts the count again
        await state(r, sid, "working")
        await turn_ends(r, sid, "All tests pass on the head; the reviews are posted.")
        assert await moved_target.check(deliverer, sid, [keeper.Candidate(sid, "octo-org/hello", 1)]) is None
        assert sid not in moved_target.checked(context).answers

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_legitimate_ends_are_left_alone(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        items = [keeper.Candidate(sid, "octo-org/hello", 1)]
        # a real question to the owner (and the same for an approval, a colleague or a finished task)
        await turn_ends(r, sid, EXCUSE)
        await operation(r, sid, "human.question")
        assert await moved_target.check(deliverer, sid, items) == "legitimate"
        assert await moved_target.check(deliverer, sid, items) is None  # final for this turn end
        # an operation of an earlier turn - before the last prompt of a person, or of the platform - is not of this turn
        for update in (
            "UPDATE runner.session SET last_prompt_at = now() + interval '1 hour' WHERE id = %s",
            "UPDATE runner.session SET last_prompt_at = NULL WHERE id = %s",
        ):
            async with r.ok.env.pool.connection() as conn:
                await conn.execute(update, (sid,))
            if update.endswith("NULL WHERE id = %s"):
                async with r.ok.env.pool.connection() as conn:
                    await conn.execute(
                        "INSERT INTO runner.platform_prompt (prompt_id, session_id, actor_id, cause, accepted_at)"
                        " VALUES (%s, %s, NULL, 'retry', now() + interval '1 hour')",
                        (uuid7(), sid),
                    )
            assert await moved_target.legitimate(r.ok.kit.session_env, sid) is False
        moved_target.checked(r.ok.kit.session_env.context).markers.clear()
        assert await moved_target.check(deliverer, sid, items) == "found"
        # a turn a model error ended is model.retry's; a session in a turn or unknown is left alone
        await state(r, sid, "working")
        await turn_ends(r, sid, EXCUSE, event="StopFailure")
        assert await moved_target.check(deliverer, sid, items) is None
        await state(r, sid, "working")
        assert await moved_target.check(deliverer, sid, items) is None
        assert await moved_target.check(deliverer, "01930005-0000-7000-8000-000000000077", items) is None
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files)


@pytest.mark.parametrize("kind", ["human.approval", "person.request", "task.complete"])
def test_a_person_asked_or_finished_work_is_legitimate(
    store_dsn: str, start_github: Any, tmp_path: Path, kind: str
) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, EXCUSE)
        await operation(r, sid, kind)
        assert await moved_target.check(deliverer, sid, [keeper.Candidate(sid, "octo-org/hello", 1)]) == "legitimate"
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_real_conflict_being_resolved_is_left_alone(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    advance(github, "main", {APP: "x = 3\n"})  # GitHub reports a conflict
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, "develop moved and conflicts; I resolve it later.")
        before = moved_target.found_total(r.ok.kit.session_env.context, 0)
        assert await moved_target.check(deliverer, sid, [keeper.Candidate(sid, "octo-org/hello", 1)]) == "conflict"
        assert files.prompts == []
        assert moved_target.found_total(r.ok.kit.session_env.context, 0) == before
        assert alerts(await r.ok.outbox()) == []

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_without_an_answer_from_github_the_session_is_left_alone(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        items = [keeper.Candidate(sid, "octo-org/hello", 1)]
        await turn_ends(r, sid, EXCUSE)
        # a repository outside the workgroup's list: nothing GitHub could say - asked again in the next tick
        for _ in range(2):
            assert await moved_target.check(deliverer, sid, [keeper.Candidate(sid, "octo-org/second", 1)]) == "unknown"
        # an identity that cannot be used, and a refusal of GitHub
        client_data, read_pull = keeper._client_data, moved_target.pulls.read_pull

        async def no_identity(*_args: Any) -> Any:
            raise keeper.Skip("identity")

        async def refused(*_args: Any) -> Any:
            raise GitHubError("server_error", status=502)

        monkeypatch.setattr(keeper, "_client_data", no_identity)
        assert await moved_target.check(deliverer, sid, items) == "unknown"
        monkeypatch.setattr(keeper, "_client_data", client_data)
        monkeypatch.setattr(moved_target.pulls, "read_pull", refused)
        assert await moved_target.check(deliverer, sid, items) == "unknown"
        monkeypatch.setattr(moved_target.pulls, "read_pull", read_pull)
        # the account's quota below its reserve: background work waits (HOT-52)
        assert await moved_target.check(deliverer, sid, items) == "found"  # GitHub's settings exist from here on
        budget = r.ok.env.context.github_settings.gate("account:101").budget("core")
        budget.limit, budget.remaining, budget.reset = 5000, 999, github.clock() + 3600
        await state(r, sid, "working")
        await turn_ends(r, sid, EXCUSE)
        assert await moved_target.check(deliverer, sid, items) == "unknown"
        # no acting user of the last turn
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_actor = NULL WHERE id = %s", (sid,))
        budget.remaining = 5000
        assert await moved_target.check(deliverer, sid, items) == "unknown"
        assert any(f"moved_target left session_id={sid} conflict=unknown" in line for line in r.ok.lines)
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_closed_and_merged_pull_requests_are_nothing_to_work_on(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = {
        1: {"state": "closed"},
        2: {"state": "open", "mergeable": True, "mergeable_state": "clean"},
        3: {"state": "open", "mergeable": False},
    }

    async def read_pull(_client: Any, _repo: str, number: int) -> dict[str, Any]:
        return answers[number]

    monkeypatch.setattr(moved_target.pulls, "read_pull", read_pull)
    client: Any = None

    def ask(*numbers: int) -> tuple[bool | None, list[str]]:
        return asyncio.run(moved_target.conflicted(client, [keeper.Candidate("s", "o/r", n) for n in numbers]))

    assert ask(1) == (None, [])
    assert ask(1, 2) == (False, ["pull request #2 (o/r)"])
    assert ask(2, 3) == (True, [])
    assert ask() == (None, [])


def test_the_check_also_covers_pull_requests_from_a_fork() -> None:
    assert moved_target.CANDIDATES != keeper.CANDIDATES
    assert "'fork'" not in moved_target.CANDIDATES


def test_an_answer_is_never_forced_on_a_session(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prompt of a person waits, a credit pause holds the session, it cannot be resumed, its VM is gone or its guest
    refuses: the case is counted and reported once, the answer follows in a later tick."""
    github = start_github(world=world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        items = [keeper.Candidate(sid, "octo-org/hello", 1)]
        context = r.ok.kit.session_env.context

        async def prompts() -> int:
            async with r.ok.env.pool.connection() as conn:
                cur = await conn.execute("SELECT count(*) FROM runner.platform_prompt")
                row = await cur.fetchone()
            assert row is not None
            return int(row[0])

        await turn_ends(r, sid, EXCUSE)
        deliverer.wanted.add(sid)  # a prompt of a person waits for the lock
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        deliverer.wanted.clear()
        monkeypatch.setattr(credit, "deferred", lambda _env, _session: True)
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        monkeypatch.undo()
        await state(r, sid, "suspended")
        deliverer.answer = "not_resumed"
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        assert deliverer.resumed == [sid]
        deliverer.answer = RESUMED
        vm_running = moved_target.vm_running

        async def no_vm(*_args: Any) -> None:
            return None

        monkeypatch.setattr(moved_target, "vm_running", no_vm)
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        monkeypatch.setattr(moved_target, "vm_running", vm_running)
        files.unreachable = True
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        assert any(f"moved_target answer_failed session_id={sid}" in line for line in r.ok.lines)
        assert await prompts() == 0  # nothing of the refused answer is left: the turn end stays the same
        assert files.prompts == []
        assert moved_target.counts(context).answered == 0
        files.unreachable = False
        assert await moved_target.check(deliverer, sid, items) == "found"  # a suspended session, resumed for it
        assert len(files.prompts) == 1
        assert await prompts() == 1
        assert moved_target.found_total(context, 0) == 1  # one turn end, counted once
        assert [a["detail"]["value"] for a in alerts(await r.ok.outbox())] == [1]

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_session_that_left_idle_before_the_answer_gets_none(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, EXCUSE)
        session = SimpleNamespace(id=sid)
        await state(r, sid, "working")
        assert await moved_target._answer(deliverer, session, 1, "x") is False  # type: ignore[arg-type]
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_failing_session_ends_only_its_own_check(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)

    async def boom(*_args: Any) -> None:
        raise RuntimeError("boom")

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await opened(r, sid, 2, fork={"repo": "someone/hello"})  # two pull requests (one from a fork): one check
        seen: list[tuple[str, int]] = []
        check = moved_target.check

        async def counting(deliverer: Any, session_id: str, items: list[keeper.Candidate]) -> Any:
            seen.append((session_id, len(items)))
            return await check(deliverer, session_id, items)

        monkeypatch.setattr(moved_target, "check", counting)
        await moved_target.run_once(deliverer)
        assert seen == [(sid, 2)]
        monkeypatch.setattr(moved_target, "check", boom)
        await moved_target.run_once(deliverer)
        assert any(f"moved_target failed session_id={sid} error=RuntimeError" in line for line in r.ok.lines)

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_the_daemon_tick_runs_the_check_after_the_keeper(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def keeper_round(_deliverer: Any) -> None:
        calls.append("keeper")

    async def check_round(_deliverer: Any) -> None:
        calls.append("moved_target")

    class Stopping:
        def __init__(self) -> None:
            self.calls = 0

        def is_set(self) -> bool:
            self.calls += 1
            return self.calls > 1

    async def sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(keeper, "run_once", keeper_round)
    monkeypatch.setattr(moved_target, "run_once", check_round)
    monkeypatch.setattr(tasks, "deliverer_for", lambda _context: object())
    context = SimpleNamespace(stopping=Stopping(), host=SimpleNamespace(sleep=sleep))
    asyncio.run(tasks.run_keeper(context))
    assert calls == ["keeper", "moved_target"]


def test_memory_lives_on_the_context() -> None:
    context = SimpleNamespace()
    assert moved_target.counts(context) is moved_target.counts(context)
    assert moved_target.checked(context) is moved_target.checked(context)
    assert moved_target.found_total(context, 0) == 0
