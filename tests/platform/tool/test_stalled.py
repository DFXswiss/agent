"""DFXswiss/agent#1258: an idle task whose agent announced further work of its own is surfaced as `stalled` in
`task overview` and `task list` - by the person's own client, which reads the task's chat (`agent_platform.stalled`)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import stalled
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.sessions import add_operation, add_session, device_event, state_of
from .hubfake import HubFake, User
from .seeding import assign_device, new_task

ANNOUNCING = (
    "Pushed the fix. I'll continue once the checks finish.",
    "I will post the Review 1 comment, then start the full suite.",
    "The review runs in a subagent.\n\nWaiting for the checks of head 4c1f0e6.",
    "I'm waiting for the GitHub quota to reset at 02:12 UTC.",
    "Sobald die Checks fertig sind, mache ich weiter.",
    "Danach poste ich den Review-Kommentar.",
    "Ich warte auf die CI des Pull Requests.",
    "- I will continue when the subagent returns.",
    "Once the checks finish, I'll post the Review 1 comment.",
    "We merge it as soon as the checks are green.",
    "I'm still waiting for the checks of head 4c1f0e6.",
    "Sobald die Checks grün sind, poste ich den Review.",
    # a "you" later in the sentence does not hide the agent's own wait
    "I'll continue once the checks finish, then you can review it.",
    "Ich werde mergen, sobald sie grün sind.",
    # a lowercase "sie"/"ihr"/"ihre" is "they"/"its"/"their", not the reader
    "Ich mache weiter, sobald ihr Lauf durch ist.",
    "Ich warte auf sie.",
    "ich warte auf ihre Ergebnisse",
)
FINISHED = (
    # "once ... passes" about work that is not the agent's own (no first-person subject in its sentence)
    "Auto-merge merges it once Review 2 passes.",
    "I opened the pull request. Auto-merge merges it once Review 2 passes.",
    "The pull request is still waiting for Review 2.",
    "Auto-Merge mergt ihn, sobald Review 2 durch ist.",
    "Done: the pull request is merged.",
    "Here is the summary.\n\nNothing is open any more.",
    "Erledigt: alles gemergt, die Aufgabe ist abgeschlossen.",
    "Waiting for your answer.",
    "Ich warte auf deine Entscheidung.",
    # a wait on the reader: the trigger word is followed by "you" (German "du", "dein...", "euch", "euer...", and
    # "Sie", "Ihnen", "Ihr..." only capitalised; a lowercase "ihr" or "sie" is "its"/"their"/"they")
    "Done. Let me know and I'll pick it up when you are ready.",
    "I'll start the release once you approve it.",
    "I'll merge it after your approval.",
    "I will look at it again, then you decide.",
    "I'll continue when you're back.",
    "Ich werde weitermachen, sobald du bereit bist.",
    "Ich werde es mergen, wenn Sie zustimmen.",
    "Ich werde den Release starten, nachdem euch der Plan zusagt.",
    "Ich warte auf Ihre Antwort.",
    "ich warte auf deine Antwort",
    "Ich werde es anpassen, wenn dir der Vorschlag passt.",
    "Ich mache weiter, sobald du dich meldest.",
    "Ich melde mich, wenn du mir die Daten schickst.",
    "Sobald du bereit bist, mache ich weiter.",
    # an announcement early in a long answer, not in its closing lines
    "I'll continue once the checks finish.\nThey finished.\nAll green.\nMerged.",
    "",
)


@pytest.mark.parametrize("text", ANNOUNCING)
def test_announcing_closing_lines(text: str) -> None:
    assert stalled.announced(text) is not None


@pytest.mark.parametrize("text", FINISHED)
def test_finished_closing_lines(text: str) -> None:
    assert stalled.announced(text) is None


class Board:
    """Idle tasks of the user's default workgroup, each with an idle main session and a writer of its events."""

    def __init__(self, tool: Tool, hub: HubFake, account: User) -> None:
        self.tool, self.hub, self.account = tool, hub, account
        self.org, self.wg, self.device = assign_device(tool, hub, account)
        self.sessions: dict[str, str] = {}

    def task(self, text: str | None, situation: str = "result", **attention: Any) -> str:
        """An idle task whose main session's newest output is `text` (None: no output) and whose attention record
        names `situation`."""
        task = new_task(self.tool, self.wg, f"Task {len(self.sessions)}")
        session = add_session(self.hub, task, device=self.device, state="idle")
        row = self.hub.tasks[task]["task"]
        row |= {"state": "idle", "main_session_id": session}
        row["attention"] = {"task_id": task, "situation": situation, "subagents_active": 0, **attention}
        self.hub.tasks[task]["sessions"].append({"session": state_of(self.hub).rows[session], "transitions": []})
        self.sessions[task] = session
        if text is not None:
            self.output(task, text)
        return task

    def output(self, task: str, text: str) -> None:
        body = {"message_id": uuid7(), "role": "assistant", "text": text, "turn": 1}
        place = {"wg": self.wg, "task": task, "session": self.sessions[task]}
        device_event(self.hub, self.account, self.device, "session.output", body, **place)

    def operation(self, task: str, kind: str, state: str) -> str:
        operation = add_operation(self.hub, task, self.sessions[task], kind)
        state_of(self.hub).operations[operation]["operation"]["state"] = state
        return operation

    def overview(self, *extra: str) -> dict[str, Any]:
        code, found = self.tool.run("task", "overview", "--org", self.org, *extra)
        assert code == 0, found
        return found

    def stalled(self) -> dict[str, Any]:
        """`task overview --overview stalled`: the category alone."""
        return self.overview("--overview", "stalled")


def _stalled(found: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["task_id"]: row["stalled"] for row in found["tasks"] if row.get("stalled")}


def test_an_idle_task_that_announced_its_next_step_is_stalled(tool: Tool, hub: HubFake, account: User) -> None:
    board = Board(tool, hub, account)
    waiting = board.task("Pushed the fix.\nI'll continue once the checks finish.")
    board.task("Done: the pull request is merged.")
    board.task(None)
    merge = board.task("Sobald die Checks grün sind, poste ich den Review.", situation="merge")
    pull = board.task("I'll post the review once the checks finish.", situation="pull")
    board.task("I'll continue once you answered.", situation="answer")
    found = board.stalled()
    marked = _stalled(found)
    assert set(marked) == {waiting, merge, pull}
    assert marked[waiting] == {
        "reason": "announced",
        "said": "I'll continue once the checks finish.",
        "next": f"agent-platform task prompt --task {waiting} --text 'continue'",
    }
    assert (found["stalled"], found["stalled_complete"]) == (3, True)
    # its own category: only the stalled tasks, in the list's order (the newest activity first)
    assert [row["task_id"] for row in found["tasks"]] == [pull, merge, waiting]
    # `task list --wg` names it on the row and lists the category alone
    code, listed = tool.run("task", "list", "--wg", board.wg, "--overview", "stalled")
    assert code == 0, listed
    assert [row["task_id"] for row in listed["tasks"]] == [pull, merge, waiting]
    assert (listed["tasks"][2]["stalled"]["reason"], listed["stalled"]) == ("announced", 3)
    # a working task, or one whose main session works again, is not stalled
    hub.tasks[waiting]["task"]["state"] = "working"
    assert waiting not in _stalled(board.stalled())
    hub.tasks[waiting]["task"]["state"] = "idle"
    state_of(hub).rows[board.sessions[waiting]]["state"] = "working"
    assert waiting not in _stalled(board.stalled())


def test_a_plain_list_checks_nothing(tool: Tool, hub: HubFake, account: User) -> None:
    """Without `--overview stalled` neither `task overview` nor `task list` reads a task's chat or operations, and no
    row or answer carries `stalled` - the other categories are unchanged."""
    board = Board(tool, hub, account)
    waiting = board.task("I'll continue once the checks finish.")
    finished = board.task("Done: the pull request is merged.")
    hub.requests.clear()
    idle = board.overview("--state", "idle")
    code, listed = tool.run("task", "list", "--wg", board.wg)
    assert code == 0, listed
    assert {row["task_id"] for row in idle["tasks"]} == {waiting, finished}
    assert {row["task_id"] for row in listed["tasks"]} == {waiting, finished}
    for answer in (board.overview(), idle, listed):
        assert stalled.STALLED not in answer
        assert "stalled_complete" not in answer
        assert all(stalled.STALLED not in row for row in answer["tasks"])
    assert [request.path for request in hub.requests if request.path.endswith("/operations")] == []


def test_a_failed_read_leaves_the_task_unchecked(tool: Tool, hub: HubFake, account: User) -> None:
    """A check whose read the hub refuses (404, 429, 5xx) or answers badly (`response_invalid`) counts the task as
    unchecked (`stalled_complete` false); the list and the other checks go on."""
    board = Board(tool, hub, account)
    waiting = board.task("I'll continue once the checks finish.")
    refused = board.task("I'll continue once the checks finish.")
    garbled = board.task("I'll continue once the checks finish.")
    hub.hooks[("GET", f"/v1/tasks/{refused}/operations")] = lambda body, request: (404, {"error": "not_found"})
    other = {"task": {"task_id": waiting, "wg_id": board.wg, "state": "idle"}, "sessions": [], "transitions": []}
    hub.hooks[("GET", f"/v1/tasks/{garbled}")] = lambda body, request: (200, other)
    found = board.stalled()
    assert set(_stalled(found)) == {waiting}
    assert (found["stalled"], found["stalled_complete"]) == (1, False)
    code, listed = tool.run("task", "list", "--wg", board.wg, "--overview", "stalled")
    assert code == 0, listed
    assert ([row["task_id"] for row in listed["tasks"]], listed["stalled_complete"]) == ([waiting], False)


def test_a_wait_for_a_person_is_not_stalled(tool: Tool, hub: HubFake, account: User) -> None:
    board = Board(tool, hub, account)
    asking = board.task("I'll continue once you answered the question.")
    board.operation(asking, "human.question", "executing")
    requested = board.task("Ich warte auf die Antwort von Bob.")
    operation = board.operation(requested, "person.request", "succeeded")
    other = new_task(tool, board.wg, "For Bob")
    result = {"operation_id": operation, "status": "succeeded", "result": {"task_id": other}}
    place = {"wg": board.wg, "task": requested, "session": board.sessions[requested], "ref": operation}
    device_event(hub, account, board.device, "operation.result", result, **place)
    assert _stalled(board.stalled()) == {}
    # the person closed the task captured for them: nothing waits for a person any more
    hub.tasks[other]["task"]["state"] = "closed"
    assert set(_stalled(board.stalled())) == {requested}


def test_an_open_operation_is_stalled_a_live_idle_subagent_is_not(tool: Tool, hub: HubFake, account: User) -> None:
    """An idle task never has a working subagent (a working one makes the task `working`): a subagent left over and
    counted in `subagents_active` is no further work of the agent and makes no task stalled."""
    board = Board(tool, hub, account)
    pending = board.task("Here is what I did.")
    board.operation(pending, "github.get_checks", "executing")
    board.task("Here is what I did.", subagents_active=1)
    done = board.task("Here is what I did.")
    board.operation(done, "github.get_checks", "succeeded")
    marked = _stalled(board.stalled())
    assert {task: found["reason"] for task, found in marked.items()} == {pending: "operation"}


class _Account:
    """An account whose every hub call answers `answer`."""

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        return self.answer


_TASK = "01a1ee56-5e00-7242-9e24-f87629ad2977"
_OPERATION = "01a1ee56-5e00-7242-9e24-f87629ad2978"


def test_a_task_that_is_no_candidate_is_not_checked() -> None:
    account: Any = _Account({})
    assert stalled.candidate({"state": "working", "attention": None}) is False
    assert stalled.candidate({"state": "idle", "attention": {"situation": "answer"}}) is False
    assert stalled.candidate({"state": "idle"}) is True
    # a row that is no candidate, or whose task ID is missing or malformed, reads nothing
    for row in ({"state": "working", "task_id": _TASK}, {"state": "idle"}, {"state": "idle", "task_id": "x"}):
        assert stalled.check(account, "org", "wg", row) is None


def test_an_answer_without_a_list_has_no_operations() -> None:
    account: Any = _Account({"operations": "x"})
    assert stalled._operations(account, _TASK) == []


def test_a_person_request_without_a_readable_captured_task_holds_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A succeeded `person.request` whose result names no task, or names one the reader cannot read, keeps nothing
    open (rule 3)."""
    from agent_platform import tasks  # noqa: PLC0415 - patched for this test only
    from agent_platform.errors import PlatformError  # noqa: PLC0415

    account: Any = _Account({})
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(stalled, "pull", lambda *args: ([], None))
    monkeypatch.setattr(stalled, "open_all", lambda *args: (events, 0))
    request = {"type": "person.request", "state": "succeeded", "operation_id": _OPERATION}
    # an event without a task ID, one of another operation and one whose body is no object: no captured task
    events[:] = [
        {"ref": _OPERATION, "body": {"result": {"status": "succeeded"}}},
        {"ref": _TASK, "body": {"result": {"task_id": _TASK}}},
        {"ref": _OPERATION, "body": "x"},
        {"ref": _OPERATION, "body": {"result": {"task_id": "x"}}},
    ]
    assert stalled._requested_task(account, "org", "wg", _OPERATION) is None
    assert stalled._person_open(account, "org", "wg", [request]) is False
    # a captured task the reader cannot read holds nothing
    events[:] = [{"ref": _OPERATION, "body": {"result": {"task_id": _TASK}}}]
    assert stalled._requested_task(account, "org", "wg", _OPERATION) == _TASK

    def refused(account: Any, task: str) -> dict[str, Any]:
        raise PlatformError("not_found")

    monkeypatch.setattr(tasks, "task_answer", refused)
    assert stalled._person_open(account, "org", "wg", [request]) is False


def test_a_list_checks_a_bounded_number_of_tasks(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = Board(tool, hub, account)
    for _ in range(3):
        board.task("I'll continue once the checks finish.")
    monkeypatch.setattr(stalled, "CHECK_MAX", 2)
    found = board.stalled()
    assert (found["stalled"], found["stalled_complete"]) == (2, False)
