"""U-RUN-taskseal (ADR-776 section 2a): a task's local event copies sealed with the task's key as well."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner import taskkeys, taskseal
from agent_runner.encoding import b64u_encode

TASK = "01930004-0000-7000-8000-000000000001"
EVENT = "01930006-0000-7000-8000-000000000001"


def header(task: str = TASK) -> dict[str, Any]:
    return {"id": EVENT, "kind": "operation.result", "task": task, "scope": "wg", "scope_id": TASK, "epoch": 1}


def test_a_draft_of_a_task_keeps_its_header_and_seals_its_body() -> None:
    draft = {"header": header(), "body": {"result": {"line": "secret"}}}
    wrapped = taskseal.wrap_draft(draft)
    assert wrapped["header"] == draft["header"]
    assert set(wrapped["body"]) == {taskseal.TASK_CT}
    assert "secret" not in repr(wrapped)
    assert taskseal.unwrap_draft(wrapped) == draft
    taskkeys.current().destroy(TASK)
    assert taskseal.unwrap_draft(wrapped) is None  # the task's key is gone: no key opens it
    # a draft without a task, or one written before the sealing, stays and opens as it is
    plain = {"header": header(task=""), "body": {"text": "x"}}
    assert taskseal.wrap_draft(plain) == plain
    assert taskseal.unwrap_draft(plain) == plain
    assert taskseal.unwrap_draft({"header": header(task=""), "body": {taskseal.TASK_CT: "x"}}) is None


def test_a_sealed_event_of_a_task_keeps_only_its_header_in_the_clear() -> None:
    sealed = {"header": header(), "ct": b64u_encode(b"ciphertext under the workgroup key"), "sig": "s"}
    wrapped = taskseal.wrap_event(sealed)
    assert set(wrapped) == {"header", taskseal.TASK_CT}
    assert wrapped["header"] == sealed["header"]
    assert taskseal.unwrap_event(wrapped) == sealed
    assert taskseal.unwrap_event({**wrapped, taskseal.TASK_CT: wrapped[taskseal.TASK_CT][:-4] + "AAAA"}) is None
    assert taskseal.unwrap_event({**wrapped, taskseal.TASK_CT: 7}) is None
    assert taskseal.unwrap_event({**wrapped, "header": header(task="")}) is None
    assert taskseal.unwrap_event({**wrapped, "header": {**header(), "epoch": 2}}) is None  # header not the sealed one
    taskkeys.current().destroy(TASK)
    assert taskseal.unwrap_event(wrapped) is None
    assert taskseal.unwrap_event(sealed) == sealed  # a copy from before the sealing opens as it is
    assert taskseal.unwrap_event("junk") is None
    assert taskseal.wrap_event({"header": header(task="")}) == {"header": header(task="")}


def test_a_text_of_a_task_opens_only_as_what_it_was_kept_as_and_while_the_key_exists() -> None:
    sealed = taskseal.wrap_text(TASK, f"result:{EVENT}", "The answer: secret.")
    assert "secret" not in sealed
    assert taskseal.unwrap_text(TASK, f"result:{EVENT}", sealed) == "The answer: secret."
    assert taskseal.unwrap_text(TASK, "result:other", sealed) is None  # kept as the result of another instruction
    assert taskseal.unwrap_text(TASK, f"result:{EVENT}", sealed[:-4] + "AAAA") is None
    assert taskseal.unwrap_text(TASK, f"result:{EVENT}", None) is None
    # something else sealed under the same name is no text
    assert taskseal.unwrap_text(TASK, f"result:{EVENT}", taskseal._seal(TASK, f"result:{EVENT}", {"text": "x"})) is None
    assert taskseal.unwrap_text(TASK, f"result:{EVENT}", taskseal.wrap_text(TASK, f"result:{EVENT}", "")) == ""
    taskkeys.current().destroy(TASK)
    assert taskseal.unwrap_text(TASK, f"result:{EVENT}", sealed) is None  # the task's key is gone: no key opens it


def test_the_tag_names_a_task_without_its_id() -> None:
    assert taskseal.tag(TASK) != taskseal.tag("01930004-0000-7000-8000-000000000002")
    assert TASK.encode() not in taskseal.tag(TASK)
    assert taskseal.task_of({"task": ""}) is None
    assert taskseal.task_of("x") is None
    assert taskseal.task_of(header()) == TASK


def test_a_key_not_in_memory_is_read_or_made_and_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = taskkeys.current()
    monkeypatch.setattr(taskseal, "cold", 0)
    taskseal.wrap_draft({"header": header(), "body": {}})  # made: no session start or inbox page made it before
    taskseal.wrap_draft({"header": header(), "body": {}})  # from memory
    assert taskseal.cold == 1
    assert keys.cached(TASK) is not None
    restarted = taskkeys.TaskKeys(keys.directory)  # a new process: the key is on disk only
    assert restarted.cached(TASK) is None
    assert restarted.warm() == 1
    assert restarted.cached(TASK) == keys.cached(TASK)
    assert restarted.tasks() == [TASK]
    assert taskkeys.TaskKeys(keys.directory / "none").tasks() == []
