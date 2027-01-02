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
AFTER = "after"
"""The query of a log read that goes on from a position; a read of the whole log has none."""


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
    def forge(data: dict[str, Any]) -> None:
        data["value"]["entries"][0]["sig"] = "A" * 86

    shown.change(shown.log_path(), forge)
    found = logs(asked(hub, shown.show))
    assert [AFTER in query for query in found] == [False]  # the whole log, in one read
    assert logs(asked(hub, shown.show)) == []


def position(seq: object) -> Callable[[dict[str, Any]], None]:
    """An edit of a kept log that names another position of its head."""

    def edit(data: dict[str, Any]) -> None:
        data["value"]["head"]["seq"] = seq

    return edit


def longer_log(shown: Shown, hub: HubFake) -> Any:
    """The organization of the task after one more entry of its log, which `task show` kept."""
    org = next(org for org in hub.orgs.values() if shown.wg in org.log.state.workgroups)
    code, made = shown.tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org.id, "--name", "Second")
    assert code == 0, made
    shown.show()
    return org


def test_a_kept_head_that_is_not_the_hubs_is_asked_for_what_follows_it(shown: Shown, hub: HubFake) -> None:
    seq = int(longer_log(shown, hub).log.head.seq)
    path = shown.log_path()

    def cut(data: dict[str, Any]) -> None:
        data["value"]["head"]["hash"] = "A" * 43

    # another hash at the same position: nothing follows, and the kept entries verify to the head the hub names
    shown.change(path, cut)
    assert [query.get(AFTER) for query in logs(asked(hub, shown.show))] == [str(seq)]
    assert logs(asked(hub, shown.show)) == []
    # a position before the last kept entry: the hub answers an entry the kept ones hold, so the whole log is read
    shown.change(path, position(seq - 1))
    assert [query.get(AFTER) for query in logs(asked(hub, shown.show))] == [str(seq - 1), None]
    assert logs(asked(hub, shown.show)) == []
    # no position the hub could be asked to go on from
    for unsound in (-1, True, "1", None):
        shown.change(path, position(unsound))
        assert [query.get(AFTER) for query in logs(asked(hub, shown.show))] == [None]


def test_a_kept_log_that_is_longer_than_the_hubs_is_read_again(shown: Shown, hub: HubFake) -> None:
    org = next(org for org in hub.orgs.values() if shown.wg in org.log.state.workgroups)
    shorter = org.log
    longer = int(longer_log(shown, hub).log.head.seq)
    org.log = shorter  # the hub answers an older log than the kept one, as after a restore
    assert [query.get(AFTER) for query in logs(asked(hub, shown.show))] == [str(longer), None]
    assert logs(asked(hub, shown.show)) == []


def test_a_refusal_of_the_hub_leaves_the_kept_log(shown: Shown, hub: HubFake) -> None:
    seq = int(longer_log(shown, hub).log.head.seq)
    path = shown.log_path()
    shown.change(path, position(seq + 1))  # not the head the hub names: the hub is asked
    hub.hooks[("GET", path)] = lambda body, request: (403, {"error": "forbidden"})
    code, refused = shown.tool.run("task", "show", "--task", shown.task)
    assert (code, refused["error"], refused["hub_error"]) == (1, "hub_refused", "forbidden")
    del hub.hooks[("GET", path)]
    # the kept entries were not dropped: the next command goes on from them
    assert [query.get(AFTER) for query in logs(asked(hub, shown.show))] == [str(seq + 1)]


def test_a_kept_platform_log_that_lacks_what_a_membership_log_names_is_read_again(shown: Shown, hub: HubFake) -> None:
    def assign() -> None:
        """A platform device certified and assigned since the platform log was kept."""
        device, seq = hub.certify_device()
        hub.candidates[shown.wg] = [{"device_id": device, "platform_seq": seq}]
        code, assigned = shown.tool.run("device", "assign", "--wg", shown.wg)
        assert code == 0, assigned

    def platform(found: list[tuple[str, dict[str, str]]]) -> int:
        return [path for path, _query in found].count(PLATFORM_LOG)

    assign()
    shown.show()  # the membership log names a platform device from here on, so the platform log is kept with it
    # the kept membership log goes on with an entry that names a platform entry the kept platform log lacks
    assign()
    found = asked(hub, shown.show)
    assert platform(found) == 1
    assert [AFTER in query for query in logs(found)] == [True, False]
    again = asked(hub, shown.show)
    assert (platform(again), logs(again)) == (0, [])
    # and so does a membership log the hub answers whole
    assign()
    shown.file(shown.log_path()).unlink()
    found = asked(hub, shown.show)
    assert platform(found) == 1
    assert [AFTER in query for query in logs(found)] == [False]
    # a membership log that does not verify against the platform log the hub itself answers stays refused
    shown.file(shown.log_path()).unlink()
    shown.file(PLATFORM_LOG).unlink()
    hub.platform_entries[-1:] = []
    code, refused = shown.tool.run("task", "show", "--task", shown.task)
    assert (code, refused["error"]) == (1, "hub_refused")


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


def test_a_list_reads_kept_wraps_without_a_current_key_again(shown: Shown, hub: HubFake) -> None:
    def listed() -> None:
        code, found = shown.tool.run("task", "list", "--wg", shown.wg)
        assert code == 0, found
        assert [row["title"] for row in found["tasks"]] == [TITLE]

    listed()
    shown.change(kept.WRAPS, lambda data: data["value"].update(wraps=[]))
    # the list answers a repeated read from its first answer: the wraps it reads again must come from the hub
    assert [path for path, _query in asked(hub, listed)].count(kept.WRAPS) == 1
    assert kept.WRAPS not in [path for path, _query in asked(hub, listed)]


def test_a_writing_command_takes_nothing_kept(shown: Shown, hub: HubFake) -> None:
    def write() -> None:
        code, written = shown.tool.run("task", "prompt", "--task", shown.task, "--text", "Next")
        assert code == 0, written

    found = asked(hub, write)
    assert [AFTER in query for query in logs(found)][:1] == [False]  # the whole log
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


def test_the_kept_answers_go_with_the_state(shown: Shown, tmp_path: Path) -> None:
    home = state.Home(shown.tool.home, "", keychain=False)
    assert home.kept_dir.is_dir()
    home.delete(None, state.FILE)
    assert not home.kept_dir.exists()
    # a link in its place goes as well, and what it points to stays
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "file").write_text("not the state's")
    home.kept_dir.symlink_to(elsewhere)
    home.delete(None, state.FILE)
    assert not home.kept_dir.is_symlink()
    assert (elsewhere / "file").exists()


def test_a_link_in_the_place_of_the_kept_answers_is_named(shown: Shown, tmp_path: Path) -> None:
    directory, elsewhere = shown.tool.home / state.KEPT_DIR, tmp_path / "linked"
    elsewhere.mkdir(mode=0o700)
    shutil.rmtree(directory)
    directory.symlink_to(elsewhere)
    assert shown.tool.run("task", "show", "--task", shown.task)[1]["error"] == "state_damaged"
    assert list(elsewhere.iterdir()) == []  # nothing was written through it
