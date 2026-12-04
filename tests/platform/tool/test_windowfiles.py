"""Files into the window of a cloud task (KONZEPT E-56, ADR-544 section "Files into the window"): the person's keys on
their way to `ssh` - a drag of real files with every quoting macOS Terminal uses, Ctrl+V with an image on the clipboard,
everything else unchanged -, the upload as prompt attachments and the follow-up of the window's own `terminal.attach`
request against the hub double, `terminal.attach` with the filter, and the pseudo terminal between this terminal and
`ssh` with a real child process (`agent_platform.ptyrelay`). The device's side is in
`tests/platform/runner/terminal/test_requests.py`, the whole path with real `ssh`, `sshd` and tmux in
`tests/platform/hub/stream/test_terminal_e2e.py`."""

from __future__ import annotations

import fcntl
import os
import pty
import select
import shlex
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from agent_platform import attachments, devicereq, errors, ptyrelay, terminal, windowfiles
from agent_platform.errors import PlatformError
from agent_runner.crypto import attachment
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.relay import opened, relay, respond
from .hubfake import HubFake, User
from .seeding import assign_device
from .test_attachments import Store
from .test_terminal import OFFER, SESSION, Device, Ssh, account_of, target_of

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
VM = "/srv/sessions/0193a000-0000-7000-8000-000000000001/work/attachments/window-x"


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)


@pytest.fixture
def store(hub: HubFake) -> Store:
    return Store(hub)


def shot(tmp_path: Path, name: str = "Bildschirmfoto 2026-12-04 um 10.15.00.png", data: bytes = PNG) -> Path:
    """A screenshot as macOS names it (spaces, dots), in a folder with a space as `/var/folders/...` has none."""
    folder = tmp_path / "Temporary Items"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    return path


def escaped(path: Path) -> str:
    """The path as macOS Terminal types a dropped file: every space and special character escaped by a backslash."""
    return "".join(f"\\{char}" if char in " ()'\"&;$`!*?[]{}<>|#~" else char for char in str(path))


# --- what a drag is ---


def test_a_drag_is_one_or_more_absolute_paths_of_files_on_this_computer(tmp_path: Path) -> None:
    one = shot(tmp_path)
    two = shot(tmp_path, "notes (draft).txt", b"notes")
    assert windowfiles.dropped(escaped(one) + " ") == [str(one)]
    assert windowfiles.dropped(f"{escaped(one)} {escaped(two)} ") == [str(one), str(two)]
    assert windowfiles.dropped(f"'{one}'") == [str(one)]  # quoted, as iTerm2 and others do
    assert windowfiles.dropped(f'"{two}"') == [str(two)]
    assert windowfiles.dropped(shlex.quote(str(two))) == [str(two)]
    for other in (
        "",
        "   ",
        "hello",
        f"look at {escaped(one)}",  # text around a path
        escaped(tmp_path / "missing.png"),  # a path that does not exist here
        escaped(tmp_path),  # a directory
        "Temporary\\ Items/" + one.name,  # not absolute
        f"{escaped(one)}\n",  # a line break: pasted text, not a drag
        f"{escaped(one)}\r",
        f"'{one}",  # an open quote
    ):
        assert windowfiles.dropped(other) is None, other


def test_the_pane_gets_the_paths_as_one_bracketed_paste() -> None:
    assert windowfiles.pasted(["/a/1-x.png", "/a/2-y.txt"], " ") == b"\x1b[200~/a/1-x.png /a/2-y.txt \x1b[201~"


# --- the filter of the keys ---


class Placer:
    """The upload of the files of one connection, stood in for: what it was given (with the files' bytes at that time)
    and the paths it answers, or the error it raises."""

    def __init__(self, error: PlatformError | None = None) -> None:
        self.error = error
        self.given: list[list[str]] = []
        self.data: list[bytes] = []

    def __call__(self, paths: list[str]) -> list[str]:
        self.given.append(list(paths))
        self.data.extend(Path(path).read_bytes() for path in paths)
        if self.error is not None:
            raise self.error
        return [f"{VM}/{number}-{Path(path).name.replace(' ', '_')}" for number, path in enumerate(paths, 1)]


def filtered(place: Placer, *chunks: bytes, clipboard: bytes | None = None) -> tuple[bytes, list[str]]:
    said: list[str] = []
    keys = windowfiles.Filter(place, said.append, clipboard=lambda: clipboard, clock=lambda: 0.0)
    return b"".join(keys.feed(chunk) for chunk in chunks), said


def test_a_drag_in_a_bracketed_paste_reaches_the_pane_as_the_paths_in_the_vm(tmp_path: Path) -> None:
    one = shot(tmp_path)
    place = Placer()
    paste = windowfiles.PASTE_START + (escaped(one) + " ").encode() + windowfiles.PASTE_END
    out, said = filtered(place, b"ab", paste, b"cd")
    vm = f"{VM}/1-Bildschirmfoto_2026-12-04_um_10.15.00.png"
    assert out == b"ab" + windowfiles.PASTE_START + f"{vm} ".encode() + windowfiles.PASTE_END + b"cd"
    assert place.given == [[str(one)]]
    assert place.data == [PNG]
    assert said == [f"Putting {one.name} into the session on agent.dfx.swiss ...", f"Put {one.name} into the session."]


def test_a_paste_that_arrives_in_pieces_is_collected(tmp_path: Path) -> None:
    one, two = shot(tmp_path), shot(tmp_path, "b.txt", b"b")
    place = Placer()
    text = f"{escaped(one)} {escaped(two)} ".encode()
    out, said = filtered(place, b"x" + windowfiles.PASTE_START + text[:10], text[10:], windowfiles.PASTE_END + b"y")
    assert place.given == [[str(one), str(two)]]
    assert out.startswith(b"x\x1b[200~")
    assert out.endswith(b"\x1b[201~y")
    assert said[0] == "Putting 2 files into the session on agent.dfx.swiss ..."


def test_everything_else_goes_on_unchanged(tmp_path: Path) -> None:
    one = shot(tmp_path)
    place = Placer()
    text = windowfiles.PASTE_START + b"some pasted text\nwith two lines" + windowfiles.PASTE_END
    missing = windowfiles.PASTE_START + escaped(tmp_path / "gone.png").encode() + windowfiles.PASTE_END
    latin = windowfiles.PASTE_START + b"/caf\xe9.png" + windowfiles.PASTE_END
    for keys in (b"a", b"/", b"hello", b"\x1b[A", b"\r", text, missing, latin, b"\x03", b"\x1b"):
        assert filtered(place, keys) == (keys, [])
    typed = [bytes([byte]) for byte in escaped(one).encode()]  # a path typed key by key
    assert filtered(place, *typed)[0] == escaped(one).encode()
    long = windowfiles.PASTE_START + b"x" * (windowfiles.PASTE_MAX + 1)
    assert filtered(place, long, b"tail" + windowfiles.PASTE_END)[0] == long + b"tail" + windowfiles.PASTE_END
    assert place.given == []


def test_a_drag_without_bracketed_paste_is_one_read_of_plain_text(tmp_path: Path) -> None:
    one = shot(tmp_path)
    place = Placer()
    out, _said = filtered(place, (escaped(one) + " ").encode())
    assert out == windowfiles.PASTE_START + f"{VM}/1-Bildschirmfoto_2026-12-04_um_10.15.00.png ".encode() + b"\x1b[201~"
    assert filtered(place, b"\xff\xfe")[0] == b"\xff\xfe"  # no text: unchanged


def test_keys_typed_while_the_window_waited_are_no_drag(tmp_path: Path) -> None:
    """While the window waits (an upload, the clipboard) the keys typed meanwhile arrive in the next read together: a
    path typed key by key is then no drag, nothing is uploaded; the read after that is judged as ever."""
    one, two = shot(tmp_path), shot(tmp_path, "notes.txt", b"n")
    place = Placer()
    said: list[str] = []
    keys = windowfiles.Filter(place, said.append, clipboard=lambda: None)
    typed = (escaped(two) + " ").encode()
    keys.feed(windowfiles.PASTE_START + escaped(one).encode() + windowfiles.PASTE_END)  # a drag: the window waits
    assert keys.feed(typed) == typed  # what was typed meanwhile goes on as typed
    assert keys.feed(b"\x16") == b"\x16"  # Ctrl+V without an image: the window asked the clipboard, so it waited
    assert keys.feed(typed) == typed
    assert keys.feed(typed).startswith(windowfiles.PASTE_START)  # a drag again
    assert place.given == [[str(one)], [str(two)]]


def test_a_filter_error_lets_every_held_byte_go_on(tmp_path: Path) -> None:
    """An unexpected error while a paste that came in several reads is placed: the bytes held for it and the read go
    on as typed, so nothing of the paste is lost."""
    one = shot(tmp_path)

    def broken(_paths: list[str]) -> list[str]:
        raise RuntimeError("a defect of the upload")

    keys = windowfiles.Filter(broken)
    paste = windowfiles.PASTE_START + (escaped(one) + " ").encode() + windowfiles.PASTE_END
    first, second = keys.feed(paste[:12]), keys.feed(paste[12:])
    assert (first, first + second) == (b"", paste)
    assert keys.pasting is None
    assert keys.feed(b"ab") == b"ab"


def test_ctrl_v_with_an_image_on_the_clipboard_pastes_it_into_the_session(tmp_path: Path) -> None:
    place = Placer()
    out, said = filtered(place, b"a\x16b", clipboard=PNG)
    ((path,),) = place.given
    assert Path(path).name == time.strftime("clipboard-%Y%m%d-%H%M%S.png", time.localtime(0.0))
    assert place.data == [PNG]
    assert not Path(path).parent.exists()  # the temporary file is gone after the upload
    assert out == b"a" + windowfiles.PASTE_START + f"{VM}/1-{Path(path).name} ".encode() + windowfiles.PASTE_END + b"b"
    assert said[-1] == f"Put {Path(path).name} into the session."
    # without an image Ctrl+V goes on: Claude Code reads the VM's clipboard then, as before
    assert filtered(Placer(), b"\x16", clipboard=None) == (b"\x16", [])


def test_a_clipboard_image_this_computer_cannot_write_is_refused(tmp_path: Path) -> None:
    """A full or closed temporary directory: a plain line in the window's words, nothing typed, nothing uploaded, and
    the keys after it go on."""

    def full() -> str:
        raise OSError(28, "No space left on device")

    for temporary in (full, lambda: str(tmp_path / "gone")):  # no directory, or one where the file cannot be made
        place = Placer()
        said: list[str] = []
        keys = windowfiles.Filter(place, said.append, clipboard=lambda: PNG, temporary=temporary)
        assert keys.feed(b"\x16x") == b"x"
        assert place.given == []
        assert said == ["Nothing was put into the session. This computer stopped it: internal. An unexpected error"
                        " happened; run the command again."]  # fmt: skip


def test_a_refusal_is_one_plain_line_and_nothing_is_typed(tmp_path: Path) -> None:
    one = shot(tmp_path)
    paste = windowfiles.PASTE_START + escaped(one).encode() + windowfiles.PASTE_END
    refused = Placer(PlatformError("no_write_access"))  # a window of a person who may only read the task
    out, said = filtered(refused, paste)
    assert out == b""
    assert said[-1] == (
        "Nothing was put into the session. agent.dfx.swiss refused it: no_write_access. The user has no write access to"
        " this workgroup; ask an admin of the organization for it."
    )
    out, said = filtered(Placer(PlatformError("hub_unreachable")), escaped(one).encode())
    unreachable = "Nothing was put into the session. agent.dfx.swiss is not reachable (network or hub)."
    assert (out, said[-1]) == (b"", unreachable)  # as the window says it (`window.problem`)
    out, _said = filtered(Placer(PlatformError("hub_unreachable")), b"\x16", clipboard=PNG)
    assert out == b""


def _device(code: str) -> PlatformError:
    """A follow-up the session's device answered `failed` with `code`, as `windowfiles.Place` raises it."""
    return PlatformError("device_request_failed", failure=code, reason=code, request_id="r")


@pytest.mark.parametrize(
    ("error", "line"),
    [
        (
            PlatformError("invalid_argument", reason="too_many_files"),
            "This computer stopped it: invalid_argument (too_many_files). At most 10 files go with one prompt or one",
        ),
        (
            PlatformError("invalid_argument", reason="size_exceeded", file="/x/big.mov"),
            "big.mov: This computer stopped it: invalid_argument (size_exceeded). The file (`file`) is empty or larger"
            " than 32 MiB",
        ),
        (
            PlatformError("invalid_argument", reason="file_unreadable", file="/x/a.png"),
            "a.png: This computer stopped it: invalid_argument (file_unreadable). The file (`file`) cannot be read",
        ),
        (PlatformError("no_write_access"), "agent.dfx.swiss refused it: no_write_access. The user has no write"),
        (
            _device("timeout"),
            "The session's device did not finish it: device_request_failed (timeout). The session's device did not"
            " answer in time",
        ),
        (
            _device("upstream_error"),
            "The session's device did not finish it: device_request_failed (upstream_error). The session's device could"
            " not open the file or put it into the session's workspace",
        ),
        (
            _device("upstream_unreachable"),
            "The session's device did not finish it: device_request_failed (upstream_unreachable). The session's device"
            " could not reach the hub",
        ),
        (PlatformError("hub_refused", reason="epoch_stale"), "agent.dfx.swiss refused it: hub_refused (epoch_stale)."),
    ],
)
def test_the_words_of_a_refusal(error: PlatformError, line: str) -> None:
    """Every refusal in the window's own words (`window.problem`) and the next steps of `errors`; never a text of its
    own, so `task prompt --file` and the window say a refused file alike."""
    said = windowfiles.refusal(error)
    assert said.startswith("Nothing was put into the session. " + line)  # what matters first: the row cuts the rest
    assert (
        f"{attachment.MAX_BYTES // (1024 * 1024)} MiB" in errors.NEXT_FOR_REASON[("invalid_argument", "size_exceeded")]
    )
    assert (
        f"At most {attachment.MAX_ATTACHMENTS} files" in errors.NEXT_FOR_REASON[("invalid_argument", "too_many_files")]
    )


def test_the_clipboard_image_is_read_with_osascript() -> None:
    calls: list[list[str]] = []

    def answering(stdout: str, code: int = 0) -> Callable[..., subprocess.CompletedProcess[str]]:
        def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            assert options["timeout"] == windowfiles.CLIPBOARD_SECONDS
            return subprocess.CompletedProcess(argv, code, stdout, "")

        return run

    assert windowfiles.clipboard_png(answering("«data PNGf89504E470D0A»\n")) == bytes.fromhex("89504E470D0A")
    assert calls[0] == [windowfiles.OSASCRIPT, "-e", windowfiles.CLIPBOARD_SCRIPT]
    assert windowfiles.clipboard_png(answering("", 1)) is None  # no image on the clipboard
    assert windowfiles.clipboard_png(answering("some text")) is None
    assert windowfiles.clipboard_png(answering("«data PNGf89504»")) is None  # an odd number of hex digits

    def missing(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(argv[0])  # no osascript: not a Mac

    def slow(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 10)

    assert windowfiles.clipboard_png(missing) is None
    assert windowfiles.clipboard_png(slow) is None


# --- the upload and the follow-up, against the hub double ---


def _root(account: Any, target: Any) -> str:
    """The connection's own `terminal.attach` request, active at the hub double (its device has not ended it)."""
    relay_of = devicereq.submit(account, target, "terminal.attach", {"session": SESSION, "window": uuid7()}, slot="w")
    return str(relay_of["id"])


def test_the_files_are_uploaded_sealed_and_named_in_a_follow_up_of_the_connection(
    tool: Tool, hub: HubFake, account: User, store: Store, tmp_path: Path
) -> None:
    org, wg, device = assign_device(tool, hub, account)
    account_ = account_of(tool)
    target = target_of(account_, device)
    relay(hub).script["terminal.attach"] = [[]]
    root = _root(account_, target)
    one, two = shot(tmp_path), shot(tmp_path, "server.txt", b"log line\n" * 300_000)  # more than one chunk
    seen: list[Any] = []

    def device_side(body: Any) -> dict[str, Any]:
        """The device: it takes what the follow-up names and answers the paths (opened below, as the device would)."""
        seen.append(body)
        return {"step": "files", "paths": [f"{VM}/1-a.png", f"{VM}/2-server.txt"]}

    relay(hub).script["terminal.attach"] = [[(device_side, False)]]
    place = windowfiles.Place(account_, wg, SESSION, target, root)
    assert place([str(one), str(two)]) == [f"{VM}/1-a.png", f"{VM}/2-server.txt"]
    assert place.org == org
    ((body,),) = [seen]
    assert set(body) == {"session", "files"}
    assert body["session"] == SESSION
    assert [ref["name"] for ref in body["files"]] == [one.name, "server.txt"]
    assert [ref["type"] for ref in body["files"]] == ["image/png", "text/plain"]
    for number, ref in enumerate(body["files"], 1):  # opened with the workgroup's key, as the device does
        attachments.download(account_, (org, wg), ref, str(tmp_path / f"opened-{number}"))
    assert (tmp_path / "opened-1").read_bytes() == PNG  # byte-identical after sealing, upload and opening
    assert (tmp_path / "opened-2").read_bytes() == two.read_bytes()
    assert len(store.commits) == 2
    assert PNG[16:200] not in b"".join(hub.bodies)  # the hub got ciphertext only
    follow = [item for item in relay(hub).requests.values() if item["follows"] == root]
    assert len(follow) == 1
    assert relay(hub).requests[root]["state"] == "pending"  # the connection's request goes on


def test_the_upload_and_the_follow_up_say_why_a_file_did_not_arrive(
    tool: Tool, hub: HubFake, account: User, store: Store, *, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _org, wg, device = assign_device(tool, hub, account)
    account_ = account_of(tool)
    target = target_of(account_, device)
    relay(hub).script["terminal.attach"] = [[]]
    root = _root(account_, target)
    one = shot(tmp_path)
    place = windowfiles.Place(account_, wg, SESSION, target, root)

    def failing(code: str) -> PlatformError:
        relay(hub).script["terminal.attach"] = [[({"step": "failed", "code": code}, False)]]
        with pytest.raises(PlatformError) as failed:
            place([str(one)])
        return failed.value

    assert failing("forbidden").code == "no_write_access"  # a reader's window
    broken = failing("upstream_error")
    assert (broken.code, broken.fields["failure"], broken.fields["reason"]) == (
        "device_request_failed",
        "upstream_error",
        "upstream_error",
    )
    # no answer in time
    monkeypatch.setattr(windowfiles, "PLACE_WAIT_S", 0)
    relay(hub).script["terminal.attach"] = [[]]
    with pytest.raises(PlatformError) as quiet:
        place([str(one)])
    assert (quiet.value.fields["failure"], quiet.value.fields["reason"]) == ("timeout", "timeout")
    # an answer that names another number of files than were sent is not taken
    monkeypatch.setattr(windowfiles, "PLACE_WAIT_S", 5)
    relay(hub).script["terminal.attach"] = [[({"step": "files", "paths": ["/a", "/b"]}, False)]]
    with pytest.raises(PlatformError) as odd:
        place([str(one)])
    assert odd.value.fields.get("reason") == "response_invalid"
    # too many files, an empty one: refused on this computer before anything is sent
    before = dict(store.commits)
    with pytest.raises(PlatformError) as many:
        place([str(one)] * (attachment.MAX_ATTACHMENTS + 1))
    empty = shot(tmp_path, "empty.png", b"")
    with pytest.raises(PlatformError) as nothing:
        place([str(empty)])
    assert (many.value.fields["reason"], nothing.value.fields["reason"]) == ("too_many_files", "size_exceeded")
    assert store.commits == before
    # once the connection's request ended, the hub takes no follow-up of it any more
    respond(hub, root, {"step": "done", "reason": "closed"}, final=True)
    with pytest.raises(PlatformError) as ended:
        place([str(one)])
    assert ended.value.code != "device_request_failed"


def test_a_final_answer_to_a_follow_up_ends_the_whole_chain_at_the_hub_double(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """Why the device never answers a follow-up `final`: the hub ends the whole chain on it, the connection with it."""
    _org, _wg, device = assign_device(tool, hub, account)
    account_ = account_of(tool)
    target = target_of(account_, device)
    relay(hub).script["terminal.attach"] = [[], [({"step": "files", "paths": ["/a"]}, True)]]
    root = _root(account_, target)
    follow = devicereq.submit(account_, target, "terminal.attach", {"session": SESSION, "files": []}, root)
    assert opened(hub, str(follow["id"])) == {"session": SESSION, "files": []}
    assert relay(hub).requests[root]["state"] == "answered"
    with pytest.raises(PlatformError):
        devicereq.submit(account_, target, "terminal.attach", {"session": SESSION, "files": []}, str(follow["id"]))


def test_the_paths_of_the_device_are_checked() -> None:
    good = {"step": "files", "paths": [f"{VM}/1-a.png"]}
    assert devicereq.response_body("terminal.attach", good) == good
    wrong: tuple[object, ...] = (
        [],
        ["/a b.png"],
        ["relative.png"],
        ["/a\x1b[2J"],
        ["/a'"],
        "/a",
        ["/a"] * 11,
        [7],
        ["/" + "a" * 1024],
    )
    for paths in wrong:
        assert devicereq.response_body("terminal.attach", {"step": "files", "paths": paths}) is None, paths
    assert devicereq.response_body("terminal.attach", {**good, "extra": 1}) is None


# --- terminal.attach with the filter ---


class Pty:
    """The pseudo terminal of the window, stood in for: the `ssh` it was given and its filter of the keys."""

    def __init__(self, ssh: Ssh) -> None:
        self.ssh = ssh
        self.feed: Callable[[bytes], bytes] | None = None
        self.lines: list[str] = []

    def __call__(self, argv: Sequence[str], feed: Callable[[bytes], bytes]) -> Pty:
        self.feed = feed
        self.ssh(list(argv))
        return self

    def say(self, line: str) -> None:
        self.lines.append(line)

    def wait(self, timeout: float | None = None) -> int:
        return self.ssh.wait(timeout)

    def terminate(self) -> None:
        self.ssh.terminate()


def test_a_connection_with_the_workgroup_filters_the_keys_through_its_own_pseudo_terminal(
    tool: Tool, hub: HubFake, account: User, store: Store, *, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _org, wg, device = assign_device(tool, hub, account)
    account_ = account_of(tool)
    target = target_of(account_, device)
    relay(hub).script["terminal.attach"] = [[(OFFER, False)]]
    ssh = Ssh()
    made = Pty(ssh)
    found = terminal.attach(account_, SESSION, uuid7(), target, start=ssh, connect=Device(hub).connect, wg=wg, pty=made)
    assert found.status == 0
    assert made.feed is not None
    assert ssh.argv[:4] == [terminal.SSH, "-F", "/dev/null", "-tt"]
    # the filter belongs to this connection: a drop is named in a follow-up of its request, and the window says so
    one = shot(tmp_path)
    relay(hub).script["terminal.attach"] = [[({"step": "files", "paths": [f"{VM}/1-a.png"]}, False)]]
    relay(hub).requests[found.request_id]["state"] = "delivered"  # (the device's final answer ended it above)
    out = made.feed(windowfiles.PASTE_START + escaped(one).encode() + windowfiles.PASTE_END)
    assert out == windowfiles.PASTE_START + f"{VM}/1-a.png".encode() + windowfiles.PASTE_END
    assert made.lines[-1] == f"Put {one.name} into the session."
    (follow,) = [item for item in relay(hub).requests.values() if item["follows"] == found.request_id]
    assert opened(hub, follow["request_id"])["session"] == SESSION  # type: ignore[index]

    # without `pty`: the window's own pseudo terminal (`ptyrelay.Relay`) around the same `ssh`
    made_with: list[tuple[Any, ...]] = []

    class Relay:
        def __init__(self, argv: list[str], feed: Callable[[bytes], bytes], *, popen: Any) -> None:
            made_with.append((argv[0], feed, popen))
            popen(argv)
            self.say = print

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(terminal, "Relay", Relay)
    relay(hub).script["terminal.attach"] = [[(OFFER, False)]]
    terminal.attach(account_, SESSION, uuid7(), target, start=ssh, connect=Device(hub).connect, wg=wg)
    ((program, _feed, popen),) = made_with
    assert (program, popen) == (terminal.SSH, ssh)


def test_ctrl_c_during_a_connection_ends_ssh_and_gives_the_terminal_back(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """The bridge ends with an exception it does not catch (Ctrl-C while connecting): `ssh` is ended all the same, and
    with it the window's pseudo terminal, which gives this terminal back (raw mode, threads, the resize handler)."""
    _org, wg, device = assign_device(tool, hub, account)
    account_ = account_of(tool)
    target = target_of(account_, device)

    def interrupted(url: str, headers: Any) -> Any:
        raise KeyboardInterrupt

    for files in (wg, None):
        relay(hub).script["terminal.attach"] = [[(OFFER, False)]]
        ssh = Ssh(status=130, hangs=True)
        made = Pty(ssh)
        with pytest.raises(KeyboardInterrupt):
            terminal.attach(account_, SESSION, uuid7(), target, start=ssh, connect=interrupted, wg=files, pty=made)
        assert ssh.terminated  # waited for, then ended
        assert (made.feed is not None) == (files is not None)


# --- the pseudo terminal between this terminal and ssh ---

CHILD = r"""
import os, signal, struct, fcntl, termios, sys, tty
if os.environ.get("CHILD_RAW", "1") == "1":
    tty.setraw(0)  # as ssh does once the session is up
def size(*_):
    rows, cols = struct.unpack("HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8))[:2]
    os.write(1, f"<size {cols}x{rows}>".encode())
signal.signal(signal.SIGWINCH, size)
size()
while True:
    try:
        data = os.read(0, 1024)
    except InterruptedError:
        continue
    if not data or data == b"q":
        break
    os.write(1, b"<got " + data + b">")
sys.exit(int(os.environ.get("CHILD_STATUS", "3")))
"""


class Terminal:
    """This terminal, as the person's Terminal app holds it: a real pseudo terminal whose far end the test types into
    and reads from, of `rows` x `cols`."""

    def __init__(self, rows: int = 24, cols: int = 80) -> None:
        self.far, self.near = pty.openpty()
        self.size(rows, cols)
        self.seen = bytearray()

    def size(self, rows: int, cols: int) -> None:
        fcntl.ioctl(self.near, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def type(self, data: bytes) -> None:
        os.write(self.far, data)

    def read_until(self, wanted: bytes, seconds: float = 10) -> bytes:
        end = time.monotonic() + seconds
        while wanted not in self.seen and time.monotonic() < end:
            ready, _, _ = select.select([self.far], [], [], 0.05)
            if ready:
                self.seen += os.read(self.far, 65536)
        assert wanted in self.seen, bytes(self.seen)
        return bytes(self.seen)

    def close(self) -> None:
        for fd in (self.far, self.near):
            os.close(fd)


def child() -> list[str]:
    """A program in the place of `ssh`: it reports its terminal's size and echoes the keys it gets."""
    return [sys.executable, "-c", CHILD]


def started(argv: list[str], feed: Callable[[bytes], bytes], term: Terminal, **env: str) -> ptyrelay.Relay:
    def popen(line: list[str], **streams: Any) -> subprocess.Popen[bytes]:
        return subprocess.Popen(line, env={**os.environ, **env}, **streams)

    return ptyrelay.Relay(argv, feed, stdin=term.near, stdout=term.near, popen=popen)


def test_keys_go_through_the_filter_and_the_screen_comes_back_unchanged() -> None:
    term = Terminal(30, 100)
    before = termios.tcgetattr(term.near)
    fed: list[bytes] = []

    def feed(data: bytes) -> bytes:
        fed.append(data)
        return data.replace(b"x", b"Y")

    relay = started(child(), feed, term, CHILD_STATUS="0")
    try:
        term.read_until(b"<size 100x30>")  # the pseudo terminal has this terminal's size
        settled(lambda: relay.raw)
        assert termios.tcgetattr(term.near) != before  # raw once ssh's own terminal is raw
        term.type(b"axb")
        term.read_until(b"<got aYb>")
        term.size(40, 120)
        relay.resized()
        term.read_until(b"<size 120x40>")  # a resize reaches the program
        relay.say("Putting a.png into the session\x1b[2J ...")
        term.read_until(b"\x1b7\x1b[40;1H\x1b[2KPutting a.png into the session[2J ...\x1b8")
        term.type(b"q")
        assert relay.wait(10) == 0
    finally:
        relay.close()
        term.close()
    assert b"".join(fed) == b"axbq"


def settled(done: Callable[[], bool], seconds: float = 5) -> None:
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        time.sleep(0.01)
    assert done()


def test_this_terminal_stays_as_it_is_until_ssh_goes_raw() -> None:
    """While `ssh` still connects (its terminal not raw yet), this terminal keeps its mode: Ctrl-C makes its signal and
    interrupts the window as without files, and the keys go on line by line."""
    term = Terminal()
    before = termios.tcgetattr(term.near)
    relay = started(child(), lambda data: data, term, CHILD_RAW="0")
    term.read_until(b"<size")
    time.sleep(5 * ptyrelay.MODE_POLL_S)
    assert not relay.raw
    assert termios.tcgetattr(term.near) == before
    assert termios.tcgetattr(term.near)[3] & termios.ISIG  # Ctrl-C still makes SIGINT here
    term.type(b"ab\n")
    term.read_until(b"<got ab")  # the whole line, once it was ended (the terminals translate its end)
    relay.terminate()
    assert relay.wait(10) == -signal.SIGTERM
    term.close()


def test_a_long_line_is_cut_to_the_terminals_width() -> None:
    """A line wider than the terminal would wrap on the last row and scroll the screen: it is cut, the start kept."""
    term = Terminal(24, 20)
    relay = started(child(), lambda data: data, term)
    term.read_until(b"<size")
    relay.say("Nothing was put into the session. agent.dfx.swiss is not reachable.")
    term.read_until(b"\x1b7\x1b[24;1H\x1b[2KNothing was put int\x1b8")
    relay.terminate()
    relay.wait(10)
    term.close()


def test_a_line_is_cut_by_the_columns_it_takes() -> None:
    """Wide characters (a Japanese file name, an emoji) take two columns, combining marks none: the cut counts columns,
    so no line wraps on the last row."""
    assert ptyrelay.fit("Put a.png", 20) == "Put a.png"
    assert ptyrelay.fit("Put 画像.png into", 8) == "Put 画像"  # 4 + 2 + 2 columns
    assert ptyrelay.fit("Put 画像.png into", 7) == "Put 画"
    accented = "e\u0301" * 3  # each an e and a combining accent: one column
    assert ptyrelay.fit(accented + "x", 3) == accented
    assert ptyrelay.fit("\U0001f4f7 shot", 2) == "\U0001f4f7"  # a camera emoji: two columns
    assert ptyrelay.fit("\U0001f4f7 shot", 1) == ""


def test_a_filter_that_fails_unexpectedly_lets_the_keys_go_on() -> None:
    def broken(_data: bytes) -> bytes:
        raise RuntimeError("a defect of the filter")

    term = Terminal()
    relay = started(child(), broken, term)
    term.read_until(b"<size")
    settled(lambda: relay.raw)
    term.type(b"k")
    term.read_until(b"<got k>")  # as typed, and the next keys still arrive
    term.type(b"q")
    assert relay.wait(10) == 3
    term.close()


def test_the_terminal_is_given_back_as_it_was() -> None:
    term = Terminal()
    before = termios.tcgetattr(term.near)
    relay = started(child(), lambda data: data, term, CHILD_STATUS="5")
    term.read_until(b"<size")
    settled(lambda: relay.raw)
    term.type(b"q")
    assert relay.wait(10) == 5
    assert termios.tcgetattr(term.near) == before
    relay.close()  # once only
    relay.say("after the end")  # nothing is written after the end
    term.close()


def test_a_program_that_does_not_end_is_waited_for_and_terminated() -> None:
    term = Terminal()
    relay = started(child(), lambda data: data, term)
    term.read_until(b"<size")
    with pytest.raises(subprocess.TimeoutExpired):
        relay.wait(0.1)
    relay.terminate()
    assert relay.wait(10) == -signal.SIGTERM
    term.close()


def test_without_a_terminal_the_window_still_passes_the_bytes(tmp_path: Path) -> None:
    """Standard input and output that are no terminal (a pipe): no raw mode, no size, the window's line as a line."""
    keys_read, keys_write = os.pipe()
    out_read, out_write = os.pipe()
    relay = ptyrelay.Relay(child(), lambda data: data, stdin=keys_read, stdout=out_write)
    assert relay.saved is None
    relay.resized()  # nothing to take over
    relay.say("Put a.png into the session.")
    seen = b""
    while b"<size" not in seen:  # the program is ready for keys (its raw mode would drop earlier ones)
        seen += os.read(out_read, 4096)
    os.write(keys_write, b"hi")
    while b"<got hi>" not in seen:
        seen += os.read(out_read, 4096)
    assert b"Put a.png into the session.\r\n" in seen
    os.close(keys_write)  # this terminal closed: the keys end, the program goes on until it is ended
    relay.terminate()
    assert relay.wait(10) == -signal.SIGTERM
    for fd in (keys_read, out_read, out_write):
        os.close(fd)


def test_keys_typed_while_the_window_ends_go_nowhere() -> None:
    """The window ends while a file is being put into the session: the keys of that moment go to no `ssh`."""
    term = Terminal()
    entered, release = threading.Event(), threading.Event()

    def slow(data: bytes) -> bytes:
        entered.set()
        release.wait(10)
        return data

    relay = started(child(), slow, term)
    term.read_until(b"<size")
    settled(lambda: relay.raw)
    term.type(b"z")
    assert entered.wait(10)

    def let_go() -> None:
        while not relay.ended:
            time.sleep(0.01)
        release.set()

    helper = threading.Thread(target=let_go)
    helper.start()
    relay.terminate()
    assert relay.wait(10) == -signal.SIGTERM  # in the main thread, as the window does
    helper.join(10)
    relay.threads[1].join(10)
    assert not relay.threads[1].is_alive()
    term.close()


def test_a_closed_ssh_side_ends_the_keys() -> None:
    """`ssh` is gone (its pseudo terminal closed) while keys come: the keys stop, nothing fails."""
    term = Terminal()
    relay: ptyrelay.Relay | None = None

    def gone(data: bytes) -> bytes:
        assert relay is not None
        os.close(relay.master)  # ssh's side is gone
        return data

    relay = started(child(), gone, term)
    term.read_until(b"<size")
    settled(lambda: relay.raw)
    term.type(b"k")
    relay.threads[1].join(10)
    assert not relay.threads[1].is_alive()
    relay.terminate()
    assert relay.wait(10) == -signal.SIGTERM
    term.close()


def test_a_terminal_that_cannot_be_read_ends_the_keys(tmp_path: Path) -> None:
    folder = os.open(tmp_path, os.O_RDONLY)  # always ready, and reading it fails
    out_read, out_write = os.pipe()
    relay = ptyrelay.Relay(child(), lambda data: data, stdin=folder, stdout=out_write)
    relay.threads[1].join(10)
    assert not relay.threads[1].is_alive()
    relay.terminate()
    relay.wait(10)
    for fd in (folder, out_read, out_write):
        os.close(fd)


def test_a_program_that_cannot_start_leaves_nothing_open() -> None:
    def broken(_argv: list[str], **_streams: Any) -> Any:
        raise FileNotFoundError("ssh")

    before = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
    with pytest.raises(FileNotFoundError):
        ptyrelay.Relay(["/nowhere/ssh"], lambda data: data, stdin=0, stdout=1, popen=broken)
    if before is not None:
        assert len(os.listdir("/proc/self/fd")) == before


def test_outside_the_main_thread_the_size_is_not_followed() -> None:
    term = Terminal()
    made: list[ptyrelay.Relay] = []
    thread = threading.Thread(target=lambda: made.append(started(child(), lambda data: data, term)))
    thread.start()
    thread.join(10)
    (relay,) = made
    assert relay.previous is None
    term.read_until(b"<size")
    settled(lambda: relay.raw)
    term.type(b"q")
    relay.wait(10)
    term.close()


def test_the_size_of_a_file_that_is_no_terminal_is_none(tmp_path: Path) -> None:
    with open(tmp_path / "f", "wb") as handle:
        assert ptyrelay.size_of(handle.fileno()) is None
