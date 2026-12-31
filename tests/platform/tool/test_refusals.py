"""The shared helper for what a command did not do (`agent_platform.refusals`; ADR-4749, 11-agent-access.md section
8.4): the entries, the three ways to name one, the ledger that catches a write nobody named, and the answer of the
command with its exit code (`cli.execute`)."""

from __future__ import annotations

import io
import json
import threading
from collections.abc import Callable
from typing import Any

import pytest

from agent_platform import cli, refusals
from agent_platform.commands import trimmed
from agent_platform.errors import NEXT, PlatformError
from agent_platform.hub import refused

ORG = "01930000-0000-7000-8000-000000000001"


def forbidden(reason: str | None = None) -> PlatformError:
    return refused("forbidden", 403, None, None if reason is None else {"reason": reason})


def closed(work: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    with refusals.running() as ledger:
        result = work()
    return ledger.close(result)


def write(error: PlatformError | None, body: object = None, method: str = "PUT", path: str = "/v1/x") -> None:
    """One request as `AgentClient.call` makes it, its failure left to the caller."""
    with refusals.recorded(method, path, body):
        if error is not None:
            raise error


def ignored(error: PlatformError, **request: Any) -> None:
    try:
        write(error, **request)
    except PlatformError:
        return


# --- an entry ---


def test_an_entry_names_the_step_the_code_the_reason_and_the_next_step() -> None:
    found = refusals.entry("name", forbidden("not_settings_author"), org_id=ORG)
    assert found == {
        "step": "name",
        "error": "hub_refused",
        "hub_error": "forbidden",
        "status": 403,
        "reason": "not_settings_author",
        "org_id": ORG,
        "next": NEXT["hub_refused"],
    }


def test_the_reason_is_the_hubs_word_before_the_failures_own_and_never_a_sentence() -> None:
    error = PlatformError("hub_refused", reason="response_invalid")
    assert refusals.refusal_reason(error) == "response_invalid"
    error.detail = {"reason": "settings_stale"}
    assert refusals.refusal_reason(error) == "settings_stale"
    error.detail = {"reason": "Something the hub wrote."}
    assert refusals.refusal_reason(error) == "response_invalid"
    assert refusals.refusal_reason(forbidden()) is None
    assert "reason" not in refusals.entry("x", forbidden())


def test_the_place_never_covers_a_field_of_the_failure() -> None:
    error = PlatformError("not_found", org_id=ORG)
    found = refusals.entry("x", error, org_id="other", task_id="t")
    assert (found["org_id"], found["task_id"]) == (ORG, "t")


# --- what the answer says ---


def test_nothing_refused_is_a_success() -> None:
    assert closed(lambda: {"task_id": "t"}) == {"ok": True, "task_id": "t"}


def test_a_refused_part_keeps_what_was_done_and_is_no_success() -> None:
    def work() -> dict[str, Any]:
        refusals.refuse("name", forbidden(), org_id=ORG)
        return {"org_id": ORG, "saved": True}

    found = closed(work)
    assert (found["ok"], found["error"], found["next"]) == (False, "partly_refused", NEXT["partly_refused"])
    assert (found["org_id"], found["saved"]) == (ORG, True)
    assert [(item["step"], item["hub_error"]) for item in found["refused"]] == [("name", "forbidden")]


def test_an_act_that_did_not_happen_is_not_done_also_beside_a_refused_part() -> None:
    def work() -> dict[str, Any]:
        refusals.not_done("merge", PlatformError("not_found"))
        refusals.refuse("name", forbidden())
        return {}

    found = closed(work)
    assert (found["ok"], found["error"]) == (False, "not_done")
    assert [item["step"] for item in found["refused"]] == ["merge", "name"]


def test_a_read_that_missed_something_stays_a_success_and_names_it() -> None:
    def work() -> dict[str, Any]:
        refusals.not_read("names", PlatformError("hub_timeout"), org_id=ORG)
        return {"rows": []}

    found = closed(work)
    assert (found["ok"], found["rows"]) == (True, [])
    assert [(item["step"], item["error"], item["org_id"]) for item in found["not_read"]] == [
        ("names", "hub_timeout", ORG)
    ]
    assert "refused" not in found


def test_the_commands_own_next_step_comes_first() -> None:
    def work() -> dict[str, Any]:
        refusals.refuse("name", forbidden())
        return {"next": "Send the link."}

    assert closed(work)["next"] == f"Send the link. {NEXT['partly_refused']}"


def test_a_step_refused_twice_in_the_same_way_is_named_once() -> None:
    def work() -> dict[str, Any]:
        for _ in range(2):
            refusals.refuse("upkeep.catch_up", forbidden(), org_id=ORG)
        refusals.refuse("upkeep.catch_up", forbidden(), org_id="other")
        return {}

    assert [item["org_id"] for item in closed(work)["refused"]] == [ORG, "other"]


def test_a_command_that_fails_as_a_whole_names_the_refused_parts_before_it() -> None:
    def work() -> dict[str, Any]:
        refusals.refuse("name", forbidden())
        raise PlatformError("not_found")

    with pytest.raises(PlatformError) as failed:
        closed(work)
    shown = failed.value.to_json()
    assert (shown["ok"], shown["error"]) == (False, "not_found")
    assert [item["step"] for item in failed.value.fields["refused"]] == ["name"]  # type: ignore[attr-defined]


def test_cutting_the_answer_never_cuts_the_refusal() -> None:
    def work() -> dict[str, Any]:
        refusals.refuse("one", forbidden())
        refusals.refuse("two", forbidden())
        return trimmed({"rows": [{"id": 1}, {"id": 2}]}, 1, "id", "first")

    found = closed(work)
    assert found["rows"] == [{"id": 1}]
    assert [item["step"] for item in found["refused"]] == ["one", "two"]


# --- the ledger: a write nobody named ---


def test_a_refused_write_that_no_code_names_is_named_by_its_request() -> None:
    def work() -> dict[str, Any]:
        ignored(forbidden("not_settings_author"), path="/v1/workgroups/w/merge-constraints")
        return {"saved": True}

    found = closed(work)
    assert (found["ok"], found["error"], found["saved"]) == (False, "partly_refused", True)
    assert [(item["step"], item["reason"]) for item in found["refused"]] == [
        ("PUT /v1/workgroups/w/merge-constraints", "not_settings_author")
    ]


def test_a_refused_read_is_no_refused_effect() -> None:
    def work() -> dict[str, Any]:
        ignored(forbidden(), method="GET")
        return {}

    assert closed(work) == {"ok": True}


@pytest.mark.parametrize("name", ["refuse", "not_done", "settled"])
def test_a_write_the_command_accounts_for_is_not_named_again(name: str) -> None:
    def work() -> dict[str, Any]:
        try:
            write(forbidden())
        except PlatformError as error:
            getattr(refusals, name)(*(() if name == "settled" else ("step",)), error)
        return {}

    found = closed(work)
    assert [item["step"] for item in found.get("refused", [])] == ([] if name == "settled" else ["step"])
    assert found["ok"] is (name == "settled")


def test_a_refused_write_named_as_not_read_stays_refused() -> None:
    """Red on the state before: `not_read` took the write out of the ledger, and the answer was a success."""

    def work() -> dict[str, Any]:
        try:
            write(forbidden())
        except PlatformError as error:
            refusals.not_read("assigned_device", error)
        return {}

    found = closed(work)
    assert (found["ok"], found["error"]) == (False, "partly_refused")
    assert [item["step"] for item in found["refused"]] == ["PUT /v1/x"]
    assert [item["step"] for item in found["not_read"]] == ["assigned_device"]


def test_naming_a_failure_raised_from_the_refused_write_accounts_for_the_write() -> None:
    def work() -> dict[str, Any]:
        try:
            try:
                write(forbidden())
            except PlatformError as error:
                raise PlatformError("not_admin") from error
        except PlatformError as error:
            refusals.refuse("invite", error)
        return {}

    assert [item["step"] for item in closed(work)["refused"]] == ["invite"]


CONFLICT, LOST = refused("conflict", 409), PlatformError("hub_timeout")


@pytest.mark.parametrize(
    ("first", "method", "body", "path", "cleared"),
    [
        (forbidden(), "PUT", {"a": 1}, "/v1/x", True),  # the same request again
        (forbidden(), "PUT", {"a": 2}, "/v1/x", False),  # another request
        (CONFLICT, "PUT", {"a": 2}, "/v1/x", True),  # the object written anew after a conflict
        (LOST, "PUT", {"a": 2, "b": 1}, "/v1/x", True),  # the object written anew after a lost answer
        (CONFLICT, "PUT", {"b": 1}, "/v1/x", False),  # another field of the object
        (CONFLICT, "PUT", None, "/v1/x", False),
        (CONFLICT, "PUT", {"a": 1}, "/v1/y", False),  # another object
        (CONFLICT, "POST", {"a": 1}, "/v1/x", True),
        (CONFLICT, "POST", {"a": 2}, "/v1/x", False),  # the next item of a loop
        (LOST, "POST", {"a": 2}, "/v1/x", False),
    ],
)
def test_a_write_repeated_with_success_took_effect(
    first: PlatformError, method: str, body: object, path: str, cleared: bool
) -> None:
    def work() -> dict[str, Any]:
        ignored(first, method=method, body={"a": 1})
        write(None, method=method, body=body, path=path)
        return {}

    assert closed(work)["ok"] is cleared


@pytest.mark.parametrize("error", [CONFLICT, LOST], ids=["conflict", "lost"])
def test_one_refused_item_of_a_loop_is_named_although_the_others_succeed(error: PlatformError) -> None:
    """Red on the state before: the next success on the same path cleared the refused item."""

    def work() -> dict[str, Any]:
        for item in range(3):
            try:
                write(error if item == 1 else None, method="POST", path="/v1/items", body={"item": item})
            except PlatformError:
                continue
        return {"saved": 3}

    found = closed(work)
    assert (found["ok"], [item["step"] for item in found["refused"]]) == (False, ["POST /v1/items"])


@pytest.mark.parametrize(
    ("path", "sent", "cleared"), [("/v1/x", True, True), ("/v1/y", True, False), ("", False, False)]
)
def test_a_write_the_caller_sends_again_in_another_form_took_effect(path: str, sent: bool, cleared: bool) -> None:
    """`again` promises one repetition of exactly this write: without its success the write stays refused."""

    def work() -> dict[str, Any]:
        for body, error in (({"a": 1}, CONFLICT), ({"b": 1}, forbidden())):
            try:
                write(error, method="POST", body=body, path="/v1/x" if error is CONFLICT else "/v1/other")
            except PlatformError as failed:
                if error is CONFLICT:
                    refusals.again(failed)
        if sent:
            write(None, method="POST", body={"a": 2}, path=path)
        return {}

    steps = [item["step"] for item in closed(work)["refused"]]
    assert steps == ([] if cleared else ["POST /v1/x"]) + ["POST /v1/other"]


def test_outside_of_a_run_a_repetition_is_not_recorded() -> None:
    refusals.again(forbidden())
    assert refusals.current() is None


def test_the_request_is_kept_as_it_was_sent() -> None:
    body = {"a": 1}

    def work() -> dict[str, Any]:
        ignored(forbidden(), body=body)
        body["a"] = 2
        write(None, body=body)
        return {}

    assert closed(work)["ok"] is False


# --- one ledger per run ---


def test_a_run_inside_a_run_has_its_own_ledger() -> None:
    def work() -> dict[str, Any]:
        def inner() -> dict[str, Any]:
            refusals.refuse("inner", forbidden())
            return {}

        assert closed(inner)["ok"] is False
        return {}

    assert closed(work) == {"ok": True}


def test_outside_of_a_run_and_apart_from_it_nothing_is_kept() -> None:
    assert refusals.current() is None
    assert refusals.refuse("x", forbidden())["step"] == "x"
    refusals.settled(forbidden())
    ignored(forbidden())

    def work() -> dict[str, Any]:
        with refusals.apart():
            assert refusals.current() is None
            ignored(forbidden())
            refusals.refuse("round", forbidden())
        assert refusals.current() is not None
        thread = threading.Thread(target=lambda: refusals.refuse("thread", forbidden()))
        thread.start()
        thread.join()
        return {}

    assert closed(work) == {"ok": True}


# --- the command line ---


@pytest.mark.parametrize(("refuse", "code"), [(True, 1), (False, 0)])
def test_the_exit_code_follows_the_answer(monkeypatch: pytest.MonkeyPatch, refuse: bool, code: int) -> None:
    def handler(_args: object, _context: object) -> dict[str, Any]:
        if refuse:
            refusals.refuse("name", forbidden())
        return {"saved": True}

    built = cli.build_parser()
    monkeypatch.setattr(cli, "build_parser", lambda: built)
    node: Any = next(action for action in built._actions if getattr(action, "choices", None))
    monkeypatch.setitem(node.choices["status"]._defaults, "handler", handler)
    out = io.StringIO()
    assert cli.run(["status"], {"AGENT_PLATFORM_HOME": "/nonexistent"}, io.StringIO(), out) == code
    found = json.loads(out.getvalue())
    assert (found["ok"], found["saved"], "refused" in found) == (not refuse, True, refuse)
