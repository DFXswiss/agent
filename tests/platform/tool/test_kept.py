"""What the hub answered, kept for the commands that only read (`agent_platform.kept`, `Account.kept_reads`): which
requests a second command saves, and everything that makes a kept answer not count."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_platform import kept, reader, state
from agent_platform.account import PLATFORM_LOG, Account
from agent_platform.errors import PlatformError

from .conftest import Tool
from .fakes.sessions import add_session, state_of
from .fakes.subscriptions import add
from .hubfake import HubFake, User
from .seeding import assign_device
from .teams import assign, decertify
from .test_pr_who import REF, GitHub, github, made
from .test_session_subscriptions import _block, _now, _served
from .test_subscriptions import body, reading, sealed
from .test_tasks import default_wg

__all__ = ["github"]

CONFIG = "/v1/config"
TITLE = "Ship the change"
AFTER = "after"
"""The query of a log read that goes on from a position; a read of the whole log has none."""
WRITTEN = "/v1/written"
"""A route of the double that takes a write of a test and answers nothing."""


def asked(hub: HubFake, run: Callable[[], object]) -> list[tuple[str, dict[str, str]]]:
    """The `GET` requests of `run`, each as its path and query."""
    before = len(hub.requests)
    run()
    return [(request.path, request.query) for request in hub.requests[before:] if request.method == "GET"]


def logs(found: list[tuple[str, dict[str, str]]]) -> list[dict[str, str]]:
    return [query for path, query in found if path.startswith("/v1/orgs/") and path.endswith("/log")]


def platform(found: list[tuple[str, dict[str, str]]]) -> list[str | None]:
    """The position each read of the platform log went on from (None: the whole log)."""
    return [query.get(AFTER) for path, query in found if path == PLATFORM_LOG]


def paths(found: list[tuple[str, dict[str, str]]]) -> list[str]:
    return [path for path, _query in found]


@contextlib.contextmanager
def command(tool: Tool) -> Iterator[Account]:
    """The account of one reading command of the computer: a process of its own, within `kept_reads`."""
    account = Account.open(state.Home.from_env(tool.env))
    try:
        with account.kept_reads():
            yield account
    finally:
        account.close()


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
    assert logs(found) == []
    assert not {kept.WRAPS, CONFIG} & set(paths(found))
    # the platform log, where the command needs it at all: never whole, at most one read of what follows the kept one
    assert None not in platform(found)
    assert len(platform(found)) <= 1
    assert paths(found).count("/v1/me") == 1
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

    shutil.rmtree(shown.tool.home / state.KEPT_DIR)
    assert kept.WRAPS in paths(asked(hub, show))
    again = asked(hub, show)
    assert logs(again) == []
    assert CONFIG not in paths(again)
    # the name is sealed under the user's credential key, whose current epoch no log names: the wraps that open it
    # are the hub's of this command, read once, never kept ones
    assert paths(again).count(kept.WRAPS) == 1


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


def test_a_kept_log_without_entries_or_without_a_head_is_read_whole(shown: Shown, hub: HubFake) -> None:
    def with_value(value: dict[str, object]) -> Callable[[dict[str, Any]], None]:
        def edit(data: dict[str, Any]) -> None:
            data["value"].update(value)

        return edit

    path = shown.log_path()
    unsound: list[dict[str, object]] = [{"entries": []}, {"entries": {}}, {"head": [1]}, {"head": None}]
    for value in unsound:
        shown.change(path, with_value(value))
        assert [query.get(AFTER) for query in logs(asked(hub, shown.show))] == [None]
        assert logs(asked(hub, shown.show)) == []


def test_the_kept_platform_log_is_asked_for_what_follows_it_by_every_command(shown: Shown, hub: HubFake) -> None:
    assign(shown.tool, hub, shown.wg)
    shown.show()  # the membership log names a platform device from here on, so the platform log is read and kept
    head = int(hub.platform_entries[-1]["body"]["seq"])
    # however young the kept platform log is: one request for the entries after it, and the hub names the head
    found = asked(hub, shown.show)
    assert platform(found) == [str(head)]
    assert logs(found) == []
    assert not {kept.WRAPS, CONFIG} & set(paths(found))
    # entries the hub got since are read from the kept ones on, and kept
    hub.certify_device()
    assert platform(asked(hub, shown.show)) == [str(head)]
    assert platform(asked(hub, shown.show)) == [str(head + 2)]
    # another log of the same length (another head at the same position): the kept one is dropped, the whole log read
    hub.platform_entries[-2:] = []
    hub.certify_device()
    assert platform(asked(hub, shown.show)) == [str(head + 2), None]
    assert platform(asked(hub, shown.show)) == [str(head + 2)]
    # a kept platform log that is longer than the hub's, as after a restore: dropped and read whole as well
    hub.platform_entries[-2:] = []
    assert platform(asked(hub, shown.show)) == [str(head + 2), None]
    assert platform(asked(hub, shown.show)) == [str(head)]
    # a membership log the hub answers whole is verified against the platform log of the same command
    device, seq = hub.certify_device()
    assign(shown.tool, hub, shown.wg, device, seq)
    shown.file(shown.log_path()).unlink()
    found = asked(hub, shown.show)
    assert (platform(found), [AFTER in query for query in logs(found)]) == ([str(head)], [False])
    # a refusal of the hub leaves the kept platform log and fails the command
    hub.hooks[("GET", PLATFORM_LOG)] = lambda body, request: (403, {"error": "forbidden"})
    code, refused = shown.tool.run("task", "show", "--task", shown.task)
    assert (code, refused["error"], refused["hub_error"]) == (1, "hub_refused", "forbidden")
    del hub.hooks[("GET", PLATFORM_LOG)]
    assert platform(asked(hub, shown.show)) == [str(head + 2)]


def test_a_device_decertified_between_two_commands_is_decertified_in_the_next_one(shown: Shown, hub: HubFake) -> None:
    device, _seq = assign(shown.tool, hub, shown.wg)
    org = str(hub.org_of_wg(shown.wg))

    def excluded() -> frozenset[str]:
        """The decertified devices as one reading command takes them for every event it checks (`reader.settle`)."""
        with command(shown.tool) as account:
            account.me()
            return reader.excluded(account, account.org_log(org))

    assert excluded() == frozenset()
    assert excluded() == frozenset()  # the platform log is kept by now
    decertify(hub, device)
    seen: list[frozenset[str]] = []
    found = asked(hub, lambda: seen.append(excluded()))
    assert seen == [frozenset({device})]  # the very next command, however young the kept platform log is
    assert [after is not None for after in platform(found)] == [True]  # from one read of what follows the kept log


def test_a_forgotten_log_is_asked_for_what_follows_the_kept_one(shown: Shown, hub: HubFake) -> None:
    org = str(hub.org_of_wg(shown.wg))
    with command(shown.tool) as account:
        account.me()
        log = account.org_log(org)
        assert asked(hub, lambda: account.org_log(org)) == []
        # `reader.settle` forgets the log when an event names a later head than the one `GET /v1/me` named
        account.forget(org)
        found = asked(hub, lambda: account.org_log(org))
        assert [query.get(AFTER) for query in logs(found)] == [str(log.head.seq)]
        assert paths(found) == [path for path in paths(found) if path.endswith("/log")]
        assert account.org_log(org).head.to_json() == log.head.to_json()


def test_the_first_write_of_a_command_forgets_what_it_took_from_kept_files(shown: Shown, hub: HubFake) -> None:
    assign(shown.tool, hub, shown.wg)
    shown.show()
    org = str(hub.org_of_wg(shown.wg))
    hub.hooks[("POST", WRITTEN)] = lambda body, request: (200, {})

    def keys(account: Account) -> Callable[[], object]:
        return lambda: account.keys(org)

    def from_the_hub(found: list[tuple[str, dict[str, str]]]) -> None:
        """Everything the keys of the organization need was read from the hub, whole."""
        assert [AFTER in query for query in logs(found)] == [False]
        assert platform(found) == [None]
        assert paths(found).count(kept.WRAPS) == 1

    with command(shown.tool) as account:
        account.me()
        before = asked(hub, keys(account))
        assert (logs(before), kept.WRAPS in paths(before)) == ([], False)  # from the kept files
        assert asked(hub, keys(account)) == []  # and from then on from this command
        account.call("POST", WRITTEN, {})
        from_the_hub(asked(hub, keys(account)))
        assert asked(hub, keys(account)) == []
    # the reads right before a write end the use the same way
    with command(shown.tool) as account:
        account.me()
        account.keys(org)
        with account.fresh_reads():
            from_the_hub(asked(hub, keys(account)))


def seven(tool: Tool, hub: HubFake, account: User) -> list[tuple[str, ...]]:
    """The seven commands that run within `kept_reads`, each on something the hub holds."""
    _org, wg, _device = assign_device(tool, hub, account)
    task, _main, _second, _other = made(tool, hub, account, wg)
    return [
        ("task", "show", "--task", task),
        ("task", "list", "--wg", wg),
        ("session", "show", "--session", add_session(hub, task)),
        ("pr", "list", "--wg", wg, "--no-status"),
        ("pr", "show", REF, "--no-status"),
        ("pr", "who", REF),
        ("pr", "responsible", REF),
    ]


def test_each_of_the_seven_commands_only_reads_and_takes_what_is_kept(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    for argv in seven(tool, hub, account):

        def run(argv: tuple[str, ...] = argv) -> None:
            code, found = tool.run(*argv)
            assert code == 0, (argv, found)

        run()
        before = len(hub.requests)
        found = asked(hub, run)
        # nothing but reads: a command within `kept_reads` must never write
        assert {request.method for request in hub.requests[before:]} == {"GET"}, argv
        # the second one sends no request for a membership log or the configuration
        assert logs(found) == [], argv
        assert CONFIG not in paths(found), argv
        # none for the wraps either; only a session served by a subscription reads them, once (credential keys)
        assert paths(found).count(kept.WRAPS) <= (1 if argv[0] == "session" else 0), argv
        # and at most one for the platform log, for what follows the kept entries
        assert None not in platform(found), argv
        assert len(platform(found)) <= 1, argv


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


def test_the_directory_of_the_kept_answers_gets_its_mode_whatever_the_umask(shown: Shown) -> None:
    home = state.Home(shown.tool.home, "", keychain=False)
    shutil.rmtree(home.kept_dir)
    before = os.umask(0o100)  # a directory made under it could not be entered by its owner
    try:
        home.save_kept("one.json", {"v": 1})
    finally:
        os.umask(before)
    assert home.kept_dir.stat().st_mode & 0o777 == 0o700
    assert home.load_kept("one.json") == {"v": 1}
    shown.show()


def test_nothing_is_dropped_in_a_directory_that_is_not_sound(shown: Shown, tmp_path: Path) -> None:
    home = state.Home(shown.tool.home, "", keychain=False)
    name = kept.file_name(CONFIG)
    home.drop_kept("none.json")  # without the file: nothing to do
    home.kept_dir.chmod(0o744)  # readable by others: not the mode of the state's directories
    with pytest.raises(PlatformError) as refused:
        home.drop_kept(name)
    assert refused.value.code == "state_damaged"
    home.kept_dir.chmod(0o700)
    assert (home.kept_dir / name).exists()
    # a link in its place: what it points to keeps its files
    elsewhere = tmp_path / "linked"
    elsewhere.mkdir(mode=0o700)
    (elsewhere / name).write_text("{}")
    shutil.rmtree(home.kept_dir)
    home.kept_dir.symlink_to(elsewhere)
    with pytest.raises(PlatformError):
        home.drop_kept(name)
    assert (elsewhere / name).exists()
    home.kept_dir.unlink()
    home.drop_kept(name)  # without the directory: nothing to do


def test_two_commands_at_once_leave_one_whole_answer(shown: Shown) -> None:
    home = state.Home(shown.tool.home, "", keychain=False)
    name, rounds = kept.file_name(CONFIG), 60
    failed: list[Exception] = []

    def write(mark: int) -> None:
        try:
            for _ in range(rounds):
                home.save_kept(name, {"mark": mark, "fill": "x" * 8192})
        except (OSError, PlatformError) as error:  # what ends a writer fails the test below
            failed.append(error)

    writers = [threading.Thread(target=write, args=(mark,)) for mark in (1, 2)]
    for writer in writers:
        writer.start()
    seen = [home.load_kept(name) for _ in range(rounds)]  # a third command reads meanwhile
    for writer in writers:
        writer.join()
    assert failed == []
    # a reader never sees a part of a file: the answer kept before, or one writer's whole answer
    assert all(found and ("path" in found or len(found["fill"]) == 8192) for found in seen)
    assert home.load_kept(name)["mark"] in (1, 2)  # the last one to finish wins
    assert [file.name for file in home.kept_dir.iterdir() if file.name.endswith(".tmp")] == []
    shown.show()  # an answer of another form does not count: the hub is asked, and its answer kept
    assert home.load_kept(name)["path"] == CONFIG
