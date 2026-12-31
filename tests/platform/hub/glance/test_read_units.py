"""U-HUB-glance-read: the small answers of `agent_hub.glance.read` without a database - the model of the main session,
else the task's choice, and what a waiting task waits for when its record names no operation."""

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


def test_a_task_whose_computer_is_silent_is_unknown() -> None:
    """ADR-1517 section 10: neither failed nor waiting, since nobody knows whether its agent still works."""
    silent = {"category": "blocked", "reason": "pulls_unheard", "agent_state": "unknown"}
    assert read.state_word({"state": "idle"}, silent) == "unknown"
    assert read.state_word({"state": "idle"}, {**silent, "agent_state": "failed"}) == "failed"
    assert read.state_word({"state": "idle"}, {**silent, "agent_state": "paused"}) == "waiting"
    assert read.state_word({"state": "closed"}, silent) == "done"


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
