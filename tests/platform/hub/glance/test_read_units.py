"""U-HUB-glance-read: the small answers of `agent_hub.glance.read` without a database - the model of the main session,
else the task's choice, the word of a task that waits for no person (ADR-4759), and what a waiting task waits for when
its record names no operation."""

from __future__ import annotations

from typing import Any

from agent_hub.glance import read


class Found:
    """A connection whose every statement answers `row`."""

    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.row = row
        self.statements: list[str] = []

    def execute(self, query: str, params: Any = None) -> Found:
        self.statements.append(query)
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.row


def connection(found: Found) -> Any:
    return found


def test_the_model_is_the_tasks_choice_when_the_main_session_names_none() -> None:
    chosen = {"main_session_id": "s", "model_id": "model-a"}
    assert read.model_of(connection(Found(("model-b",))), chosen) == "model-b"
    assert read.model_of(connection(Found((None,))), chosen) == "model-a"
    assert read.model_of(connection(Found(None)), chosen) == "model-a"
    unbound = Found(("never read",))
    assert read.model_of(connection(unbound), {"main_session_id": None, "model_id": None}) is None
    assert unbound.statements == []


def test_a_wait_for_no_person_and_an_unknown_task_have_words_of_their_own() -> None:
    def named(state: str, category: str | None, agent_state: str = "waits") -> tuple[str, Any, str]:
        task = {"state": state, "state_reason": "test_vm", "state_at": "begun"}
        attention = {"category": category, "reason": "queued", "since": "noted", "agent_state": agent_state}
        record = None if category is None else attention
        word = read.state_word(task, record)
        return (*read.wait_of(word, task, record), word)

    own = {"cause": "test_vm", "since": "begun"}
    assert named("pending", "pending") == ("pending", own, "waiting")
    assert named("unknown", "unknown", "unknown") == ("unknown", own, "waiting")
    # a quota wait of the main session is a blocked record of a task that goes on by itself
    assert named("pending", "blocked", "paused") == ("pending", own, "waiting")
    assert named("pending", None) == ("pending", own, "waiting")
    # a task without a place: its record says what it waits for
    assert named("scheduling", "pending", "starting") == ("pending", {"cause": "queued", "since": "noted"}, "waiting")
    # a question, a failure, work and rest keep their words
    assert named("pending", "needs_decision", "question") == ("waiting", None, "waiting")
    assert named("pending", "blocked", "failed") == ("failed", None, "failed")
    assert named("working", "working", "working") == ("working", None, "working")
    assert named("idle", "done", "result") == ("waiting", None, "waiting")
    assert named("closed", "done", "closed") == ("done", None, "done")


def test_a_task_whose_computer_is_silent_is_unknown() -> None:
    """ADR-1517 section 10: neither failed nor waiting, since nobody knows whether its agent still works."""
    silent = {"category": "blocked", "reason": "pulls_unheard", "agent_state": "unknown"}
    assert read.state_word({"state": "idle"}, silent) == "unknown"
    assert read.state_word({"state": "idle"}, {**silent, "agent_state": "failed"}) == "failed"
    assert read.state_word({"state": "idle"}, {**silent, "agent_state": "paused"}) == "waiting"
    assert read.state_word({"state": "closed"}, silent) == "done"
    # no wait of the task: `state_word` says the same word, and `state_since` names the beginning of the silence
    assert read.wait_of("unknown", {"state": "idle"}, silent) == ("unknown", None)


def test_a_waiting_record_without_an_operation_names_none() -> None:
    attention = {"category": "needs_decision", "reason": "question", "next_action": None, "since": "t"}
    none = Found(("never read",))
    assert read.waiting(connection(none), "waiting", attention) == {
        "reason": "question",
        "action": None,
        "operation_id": None,
        "operation_type": None,
        "params_event_id": None,
        "since": "t",
    }
    assert none.statements == []
