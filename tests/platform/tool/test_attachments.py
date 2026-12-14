"""`task prompt --file` and `task attachment` (ADR-109; twin of `web/src/core/attachments/transfer.ts`): files sealed
on this computer, uploaded and committed chunk by chunk, named by the prompt and opened again, against the hub double.
The hub stores ciphertext only."""

from __future__ import annotations

import mimetypes
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import attachments, tasks
from agent_platform.errors import PlatformError
from agent_runner.crypto import attachment

from .conftest import Tool
from .hubfake import HubFake, Request, User
from .test_tasks import default_wg

OBJECT = r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/attachments/(?P<object>[0-9a-f-]+)"


class Store:
    """The attachment routes of the hub double: chunks by object and index, the commits as received; an upload needs
    the right to write the workgroup (`task:write` of `agent_hub.attachments.routes`, `403 forbidden` otherwise)."""

    def __init__(self, hub: HubFake) -> None:
        self.hub = hub
        self.chunks: dict[tuple[str, int], str] = {}
        self.commits: dict[str, dict[str, Any]] = {}
        hub.add_route("PUT", OBJECT + r"/chunks/(?P<index>[0-9]+)", self.put)
        hub.add_route("GET", OBJECT + r"/chunks/(?P<index>[0-9]+)", self.get)
        hub.add_route("POST", OBJECT + r"/commit", self.commit)

    def writes(self, request: Request, wg: str) -> bool:
        """Whether the caller (or the user of the calling agent) may write the workgroup."""
        for org in self.hub.orgs.values():
            state = org.log.state
            found = state.member(str(request.user))
            acting = found.parent if found is not None and found.parent else str(request.user)
            if state.can_write_wg(acting, wg):
                return True
        return False

    def put(self, request: Request, body: Any, wg: str, object: str, index: str) -> tuple[int, Any]:
        if not self.writes(request, wg):
            return 403, {"error": "forbidden"}
        self.chunks[(object, int(index))] = body["ct"]
        return 200, {}

    def get(self, request: Request, body: Any, wg: str, object: str, index: str) -> tuple[int, Any]:
        return 200, {"ct": self.chunks[(object, int(index))]}

    def commit(self, request: Request, body: Any, wg: str, object: str) -> tuple[int, Any]:
        if not self.writes(request, wg):
            return 403, {"error": "forbidden"}
        assert body["chunks"] == len([key for key in self.chunks if key[0] == object])
        self.commits[object] = body
        return 200, {"object": object}


@pytest.fixture
def store(hub: HubFake) -> Store:
    return Store(hub)


def prompted(tool: Tool, hub: HubFake, account: User, *files: Path) -> tuple[str, dict[str, Any]]:
    code, created = tool.run("task", "create", "--wg", default_wg(hub, account), "--text", "Look at the files")
    assert code == 0, created
    argv = [argument for path in files for argument in ("--file", str(path))]
    code, answer = tool.run("task", "prompt", "--task", created["task_id"], "--text", "Here they are", *argv)
    assert code == 0, answer
    return str(created["task_id"]), answer


def test_files_are_sealed_uploaded_named_and_opened_again(
    tool: Tool, hub: HubFake, account: User, store: Store, tmp_path: Path
) -> None:
    report = tmp_path / "report.txt"
    report.write_bytes(b"the totals of October" * 4000)  # more than one chunk
    picture = tmp_path / "chart.png"
    picture.write_bytes(b"\x89PNG not really")
    task, answer = prompted(tool, hub, account, report, picture)
    assert [(a["name"], a["type"], a["bytes"]) for a in answer["attachments"]] == [
        ("report.txt", "text/plain", report.stat().st_size),
        ("chart.png", "image/png", picture.stat().st_size),
    ]
    assert len(store.commits) == 2
    assert b"totals of October" not in b"".join(hub.bodies)  # the hub received ciphertext only
    shown = tool.run("task", "show", "--task", task)[1]
    (refs,) = [event["body"]["attachments"] for event in shown["events"] if event["body"]["text"] == "Here they are"]
    assert [ref["object"] for ref in refs] == [a["object"] for a in answer["attachments"]]
    out = tmp_path / "saved.txt"
    code, saved = tool.run("task", "attachment", "--task", task, "--object", refs[0]["object"], "--output", str(out))
    assert code == 0, saved
    assert (saved["name"], saved["bytes"], saved["file"]) == ("report.txt", report.stat().st_size, str(out))
    # the task's page (`agent_platform.weblinks`), as `task show` names it
    assert saved["url"] == shown["task"]["url"] == f"{hub.origin}/o/{shown['task']['org_id']}/t/{task}"
    assert out.read_bytes() == report.read_bytes()
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_refusals_of_the_files(tool: Tool, hub: HubFake, account: User, store: Store, tmp_path: Path) -> None:
    _code, created = tool.run("task", "create", "--wg", default_wg(hub, account), "--text", "x")
    task = created["task_id"]
    prompt = ("task", "prompt", "--task", task, "--text", "y")
    missing = tool.run(*prompt, "--file", str(tmp_path / "missing.txt"))[1]
    assert (missing["error"], missing["reason"]) == ("invalid_argument", "file_unreadable")
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    refused = tool.run(*prompt, "--file", str(empty))[1]
    assert (refused["error"], refused["reason"], refused["file"]) == ("invalid_argument", "size_exceeded", str(empty))
    one = tmp_path / "one.txt"
    one.write_bytes(b"1")
    many = tool.run(*prompt, *[argument for _ in range(11) for argument in ("--file", str(one))])[1]
    assert (many["error"], many["reason"]) == ("invalid_argument", "too_many_files")
    cancel = tool.run("task", "prompt", "--task", task, "--cancel", task, "--file", str(one))[1]
    assert cancel["error"] == "invalid_argument"
    # a refused file after a good one: every file is sealed before anything is sent, so the good one is not left behind
    mixed = tool.run(*prompt, "--file", str(one), "--file", str(empty))[1]
    assert (mixed["error"], mixed["reason"], mixed["file"]) == ("invalid_argument", "size_exceeded", str(empty))
    gone = tool.run(*prompt, "--file", str(one), "--file", str(tmp_path / "gone.txt"))[1]
    assert (gone["error"], gone["reason"]) == ("invalid_argument", "file_unreadable")
    assert (store.chunks, store.commits) == ({}, {})


def test_a_prompt_refused_on_this_computer_sends_no_file(
    tool: Tool, hub: HubFake, account: User, store: Store, *, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The prompt is sealed before the files are uploaded: when sealing it is refused (here a rotation that is owed),
    no chunk and no commit reach the hub."""
    _code, created = tool.run("task", "create", "--wg", default_wg(hub, account), "--text", "x")
    one = tmp_path / "one.txt"
    one.write_bytes(b"1")

    def refused(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise PlatformError("hub_refused", reason="rotation_pending")

    monkeypatch.setattr(tasks, "_seal", refused)
    answer = tool.run("task", "prompt", "--task", created["task_id"], "--text", "y", "--file", str(one))[1]
    assert (answer["error"], answer["reason"]) == ("hub_refused", "rotation_pending")
    assert (store.chunks, store.commits) == ({}, {})


def test_refusals_of_a_saved_file(tool: Tool, hub: HubFake, account: User, store: Store, tmp_path: Path) -> None:
    source = tmp_path / "notes.md"
    source.write_bytes(b"# notes")
    task, answer = prompted(tool, hub, account, source)
    (ref,) = answer["attachments"]
    save = ("task", "attachment", "--task", task, "--object")
    unknown = tool.run(*save, task, "--output", str(tmp_path / "x"))[1]
    assert unknown["error"] == "not_found"
    unwritable = tool.run(*save, ref["object"], "--output", str(tmp_path / "no" / "dir"))[1]
    assert (unwritable["error"], unwritable["reason"]) == ("invalid_argument", "output_unwritable")
    sealed = store.chunks[(ref["object"], 0)]
    store.chunks[(ref["object"], 0)] = sealed[:-4] + ("AAAA" if not sealed.endswith("AAAA") else "BBBB")
    forged = tool.run(*save, ref["object"], "--output", str(tmp_path / "y"))[1]
    assert (forged["error"], forged["reason"]) == ("hub_refused", "header_invalid")
    store.chunks[(ref["object"], 0)] = 7  # type: ignore[assignment]
    malformed = tool.run(*save, ref["object"], "--output", str(tmp_path / "z"))[1]
    assert (malformed["error"], malformed["reason"]) == ("hub_refused", "response_invalid")


def test_media_types(monkeypatch: pytest.MonkeyPatch) -> None:
    assert attachments.media_type("a.PNG") == "image/png"
    assert attachments.media_type("no-extension") == attachments.DEFAULT_TYPE
    monkeypatch.setattr(mimetypes, "guess_type", lambda *_args, **_kwargs: ("text/plain; charset=utf-8", None))
    assert attachments.media_type("a.txt") == attachments.DEFAULT_TYPE


class Log:
    def __init__(self) -> None:
        self.state = SimpleNamespace(pending=set(), epoch=lambda _scope, _scope_id: 1)


class Keyless:
    """An account that holds no key of the workgroup (`epoch_stale`)."""

    def org_log(self, _org: str) -> Log:
        return Log()

    def keys(self, _org: str) -> dict[object, bytes]:
        return {}


def test_without_the_workgroup_key(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_bytes(b"a")
    account: Any = Keyless()
    with pytest.raises(PlatformError) as up:
        attachments.seal(account, "org", "wg", [str(file)])
    with pytest.raises(PlatformError) as down:
        attachments.download(account, ("org", "wg"), {"epoch": 1, "bytes": 1}, os.devnull)
    assert [error.value.fields["reason"] for error in (up, down)] == ["epoch_stale", "epoch_stale"]
    assert attachment.MAX_ATTACHMENTS == 10
