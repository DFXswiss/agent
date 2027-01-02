"""What the hub answered, kept for the commands that only read (`agent_platform.kept`, `Account.kept_reads`): which
requests a second command saves, and everything that makes a kept answer not count."""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_platform import kept, state
from agent_platform.account import PLATFORM_LOG

from .conftest import Tool
from .fakes.sessions import add_session, state_of
from .fakes.subscriptions import add
from .hubfake import HubFake, User
from .test_session_subscriptions import _block, _now, _served
from .test_subscriptions import body, reading, sealed
from .test_tasks import default_wg

CONFIG = "/v1/config"
TITLE = "Ship the change"


def asked(hub: HubFake, run: Callable[[], object]) -> list[tuple[str, dict[str, str]]]:
    """The `GET` requests of `run`, each as its path and query."""
    before = len(hub.requests)
    run()
    return [(request.path, request.query) for request in hub.requests[before:] if request.method == "GET"]


def logs(found: list[tuple[str, dict[str, str]]]) -> list[dict[str, str]]:
    return [query for path, query in found if path.startswith("/v1/orgs/") and path.endswith("/log")]


class Shown:
    """One task and its `task show`, run once so that everything is kept."""

    def __init__(self, tool: Tool, hub: HubFake, account: User) -> None:
        self.tool, self.hub, self.wg = tool, hub, default_wg(hub, account)
        code, created = tool.run("task", "create", "--wg", self.wg, "--text", TITLE)
        assert code == 0, created
        self.task = str(created["task_id"])
        self.show()

    def show(self) -> dict[str, Any]:
        code, shown = self.tool.run("task", "show", "--task", self.task)
        assert code == 0, shown
        assert shown["title"] == TITLE
        assert shown["unverified"] == 0
        return shown

    def file(self, path: str) -> Path:
        return self.tool.home / state.KEPT_DIR / kept.file_name(path)

    def log_path(self) -> str:
        found = [str(json.loads(file.read_text())["path"]) for file in (self.tool.home / state.KEPT_DIR).iterdir()]
        return next(path for path in found if path.startswith("/v1/orgs/"))

    def change(self, path: str, edit: Callable[[dict[str, Any]], None]) -> None:
        data = json.loads(self.file(path).read_text())
        edit(data)
        self.file(path).write_text(json.dumps(data))


@pytest.fixture
def shown(tool: Tool, hub: HubFake, account: User) -> Shown:
    return Shown(tool, hub, account)


def test_a_second_reading_command_asks_only_for_what_can_have_changed(shown: Shown, hub: HubFake) -> None:
    first = shown.show()
    found = asked(hub, shown.show)
    paths = [path for path, _query in found]
    assert logs(found) == []
    assert not {PLATFORM_LOG, kept.WRAPS, CONFIG} & set(paths)
    assert paths.count("/v1/me") == 1
    titles = [query for path, query in found if path.endswith("/events") and "task.meta" in query.get("kinds", "")]
    assert len(titles) == 1  # the title and the main agent's name come from one read
    assert shown.show()["task"] == first["task"]
    # the kept answers hold no opened key, and nobody else reads them
    directory = shown.tool.home / state.KEPT_DIR
    assert directory.stat().st_mode & 0o777 == 0o700
    assert {file.stat().st_mode & 0o777 for file in directory.iterdir()} == {0o600}


def test_a_session_is_shown_with_what_an_earlier_command_kept(shown: Shown, hub: HubFake, account: User) -> None:
    served = _served(add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0)), account.id, 1.0)
    session = add_session(hub, shown.task)
    state_of(hub).served[session] = _block("subscription", _now(served), served)

    def show() -> None:
        code, found = shown.tool.run("session", "show", "--session", session)
        assert code == 0, found
        assert found["subscriptions"]["now"]["name"] == "Team"

    kinds = {PLATFORM_LOG, kept.WRAPS, CONFIG}
    shutil.rmtree(shown.tool.home / state.KEPT_DIR)
    assert kinds & {path for path, _query in asked(hub, show)}
    again = asked(hub, show)
    assert not kinds & {path for path, _query in again}
    assert logs(again) == []


def test_a_longer_log_is_read_from_the_kept_entries_on(shown: Shown, hub: HubFake, account: User) -> None:
    org = next(org for org in hub.orgs.values() if shown.wg in org.log.state.workgroups)
    last = org.log.head.seq
    code, made = shown.tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org.id, "--name", "Second")
    assert code == 0, made
    found = logs(asked(hub, shown.show))
    assert [query.get("after") for query in found] == [str(last)]
    assert logs(asked(hub, shown.show)) == []


def test_a_kept_log_that_does_not_verify_is_read_again(shown: Shown, hub: HubFake) -> None:
    path = shown.log_path()

    def forge(data: dict[str, Any]) -> None:
        data["value"]["entries"][0]["sig"] = "A" * 86

    def cut(data: dict[str, Any]) -> None:
        data["value"]["head"]["hash"] = "A" * 43

    for edit in (forge, cut):
        shown.change(path, edit)
        found = logs(asked(hub, shown.show))
        assert found[-1].get("after") is None  # the whole log
        assert logs(asked(hub, shown.show)) == []


@pytest.mark.parametrize(
    "edit",
    [
        {"agent_id": "another"},
        {"hub": "https://another.example"},
        {"path": "/v1/other"},
        {"v": 0},
        {"at": 0},
        {"at": time.time() + 86_400},
        {"at": None},
        {"value": []},
    ],
)
def test_an_answer_of_another_pairing_or_time_does_not_count(
    shown: Shown, hub: HubFake, edit: dict[str, object]
) -> None:
    shown.change(CONFIG, lambda data: data.update(edit))
    assert CONFIG in [path for path, _query in asked(hub, shown.show)]
    assert CONFIG not in [path for path, _query in asked(hub, shown.show)]


def test_kept_wraps_without_a_current_key_are_read_again(shown: Shown, hub: HubFake) -> None:
    shown.change(kept.WRAPS, lambda data: data["value"].update(wraps=[]))
    assert [path for path, _query in asked(hub, shown.show)].count(kept.WRAPS) == 1
    assert kept.WRAPS not in [path for path, _query in asked(hub, shown.show)]


def test_a_writing_command_takes_nothing_kept(shown: Shown, hub: HubFake) -> None:
    def edit() -> None:
        code, edited = shown.tool.run("task", "edit", "--task", shown.task, "--urgency", "high")
        assert code == 0, edited

    found = asked(hub, edit)
    assert [query.get("after") for query in logs(found)][:1] == [None]
    assert kept.WRAPS in [path for path, _query in found]


def test_a_kept_file_that_is_unsound_is_named_and_one_that_cannot_be_written_is_not(
    shown: Shown, hub: HubFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = shown.file(CONFIG)
    file.write_text("{")
    shown.show()
    file.chmod(0o644)
    assert shown.tool.run("task", "show", "--task", shown.task)[1]["error"] == "state_damaged"
    file.unlink()

    def full(self: Any, name: str, data: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(state.Home, "save_kept", full)
    shown.show()
    assert not file.exists()


def test_the_kept_answers_go_with_the_state(shown: Shown) -> None:
    home = state.Home(shown.tool.home, "", keychain=False)
    assert home.kept_dir.is_dir()
    home.delete(None, state.FILE)
    assert not home.kept_dir.exists()
