"""U-GST-attach (KONZEPT E-56, ADR-544): the guest helper of the person's terminal - the closed forms it takes, the VM's
host key, the configuration of one `sshd -i` with exactly one key and the forced command, and the forced command's
`tmux attach` with the reduced key tables, read-only for a reader. The programs are doubles here; the real `sshd`,
`ssh` and tmux run in `tests/platform/hub/stream/test_terminal_e2e.py`."""

from __future__ import annotations

import os
import runpy
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_guest import attach, tmux

SESSION = "0193a000-0000-7000-8000-000000000001"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIL1zAy4DaGQwe6tcrfvuk1uhNDuVspQa3YsijqpZhV04"


def done(argv: Any, code: int = 0, out: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, code, out, "")


def test_keyed_needs_a_write_client_of_the_pane_that_sent_keys_just_now() -> None:
    """KONZEPT E-58, ADR-680: typed text counts as a person's only when a client of the pane that is not read-only
    sent keys within `KEYED_SECONDS`; a reader, an old key, no client, tmux failing, a line tmux never writes or a
    session that is no UUID is no evidence."""
    asked: list[list[str]] = []

    def server(out: str, code: int = 0) -> tmux.Tmux:
        def run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            asked.append(argv)
            return done(argv, code, out)

        return tmux.Tmux("/sock", run, scope=False)

    now = 1_765_000_000.0
    assert attach.keyed(server(f"1 {int(now)}\n0 {int(now) - 3}\n"), SESSION, now)
    assert asked[-1] == [
        "tmux", "-S", "/sock", "list-clients", "-t", f"=s-{SESSION}", "-F", "#{client_readonly} #{client_activity}"
    ]  # fmt: skip
    assert not attach.keyed(server(f"1 {int(now)}\n"), SESSION, now)  # a reader's keys are not taken
    assert not attach.keyed(server(f"0 {int(now) - 11}\n"), SESSION, now)  # the writer's last key is too old
    assert not attach.keyed(server(f"0 {int(now) + 5}\n"), SESSION, now)  # a time ahead of this clock
    assert not attach.keyed(server(""), SESSION, now)  # nobody attached
    assert not attach.keyed(server("", code=1), SESSION, now)  # no such session, or no server
    assert not attach.keyed(server("0 soon\n"), SESSION, now)
    calls = len(asked)
    assert not attach.keyed(server(f"0 {int(now)}\n"), "s-1", now)
    assert len(asked) == calls  # nothing asked for a name that is no session

    def missing(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(argv[0])

    assert not attach.keyed(tmux.Tmux("/sock", missing, scope=False), SESSION, now)  # no tmux at all


def test_only_the_closed_forms_are_taken() -> None:
    assert attach.check(SESSION, "write") == (f"s-{SESSION}", "write")
    assert attach.check(SESSION, "read") == (f"s-{SESSION}", "read")
    for session, access in (("s-1", "write"), (SESSION, "admin"), (SESSION + "0", "read"), ("", "")):
        with pytest.raises(attach.AttachError):
            attach.check(session, access)
    assert attach.check_key(KEY) == KEY
    for key in (KEY + " comment", "ssh-rsa AAAA", KEY.replace("ssh-ed25519", "ecdsa"), "", KEY + "\nmore"):
        with pytest.raises(attach.AttachError):
            attach.check_key(key)


def test_the_host_key_is_made_once_and_its_public_line_shown(tmp_path: Path) -> None:
    path = tmp_path / "host" / "key"
    calls: list[list[str]] = []

    def run(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if "-y" in argv:
            return done(argv, out=f"{KEY} root@vm\n")
        Path(argv[-1]).write_text("private", encoding="ascii")
        return done(argv)

    assert attach.host_key(run, str(path)) == KEY
    assert calls[0][:3] == [attach.SSH_KEYGEN, "-q", "-t"]
    assert Path(calls[0][-1]).parent.parent == path.parent  # made under a temporary name, then linked into place
    assert path.read_text(encoding="ascii") == "private"
    assert [entry.name for entry in path.parent.iterdir()] == ["key"]  # the temporary name is gone
    assert oct(os.stat(path.parent).st_mode & 0o777) == "0o700"
    calls.clear()
    assert attach.host_key(run, str(path)) == KEY  # made already: only shown
    assert calls == [[attach.SSH_KEYGEN, "-y", "-f", str(path)]]


@pytest.mark.parametrize(
    ("made", "shown", "out"),
    [(1, 0, KEY), (0, 1, KEY), (0, 0, "ssh-rsa AAAA"), (0, 0, "")],
)
def test_a_host_key_that_cannot_be_made_or_read_is_refused(tmp_path: Path, made: int, shown: int, out: str) -> None:
    def run(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        if "-y" not in argv and made == 0:
            Path(argv[-1]).write_text("private", encoding="ascii")
        return done(argv, shown if "-y" in argv else made, out)

    with pytest.raises(attach.AttachError):
        attach.host_key(run, str(tmp_path / "key"))


def test_a_keygen_that_writes_no_key_is_refused(tmp_path: Path) -> None:
    def run(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        return done(argv)  # status 0, but no key file

    with pytest.raises(attach.AttachError, match="keygen"):
        attach.host_key(run, str(tmp_path / "host" / "key"))
    assert list((tmp_path / "host").iterdir()) == []


def test_two_first_connections_at_once_keep_the_key_linked_first(tmp_path: Path) -> None:
    path = tmp_path / "host" / "key"

    def run(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        if "-y" in argv:
            return done(argv, out=f"{KEY} root@vm\n")
        Path(argv[-1]).write_text("second", encoding="ascii")
        path.write_text("first", encoding="ascii")  # the other connection linked its key meanwhile
        return done(argv)

    assert attach.host_key(run, str(path)) == KEY
    assert path.read_text(encoding="ascii") == "first"  # never overwritten
    assert [entry.name for entry in path.parent.iterdir()] == ["key"]


def test_an_unreadable_host_key_is_an_error_and_never_replaced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def stat(_path: str) -> os.stat_result:
        raise PermissionError("unreadable")

    def run(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return done(argv)

    monkeypatch.setattr(os, "stat", stat)
    with pytest.raises(PermissionError):
        attach.host_key(run, str(tmp_path / "key"))
    assert calls == []  # no ssh-keygen over a key that exists but cannot be read


def test_the_configuration_allows_one_key_one_user_and_the_forced_command_only() -> None:
    text = attach.sshd_config("/run/x/c-1", SESSION, "read", host="/h/key", wrapper="/w.sh")
    lines = text.splitlines()
    assert "HostKey /h/key" in lines
    assert "AuthorizedKeysFile /run/x/c-1/authorized_keys" in lines
    for line in (
        "AuthenticationMethods publickey",
        "PasswordAuthentication no",
        "KbdInteractiveAuthentication no",
        "PermitRootLogin forced-commands-only",
        "AllowUsers root",
        "UsePAM no",
        "DisableForwarding yes",
        "PermitTunnel no",
        "PermitUserRC no",
        "PermitUserEnvironment no",
        f"ForceCommand /w.sh run {SESSION} read",
    ):
        assert line in lines
    assert attach.forced(SESSION, "write") == f"{attach.WRAPPER} run {SESSION} write"


def test_one_connection_runs_sshd_with_its_own_directory_which_goes_afterwards(tmp_path: Path) -> None:
    seen: dict[str, str] = {}

    def call(argv: list[str]) -> int:
        config = Path(argv[-1])
        seen["argv"] = " ".join(argv[:3])
        seen["config"] = config.read_text(encoding="ascii")
        seen["keys"] = (config.parent / "authorized_keys").read_text(encoding="ascii")
        seen["mode"] = oct(os.stat(config.parent).st_mode & 0o777)
        return 7

    run_dir, privsep = tmp_path / "run", tmp_path / "privsep"
    code = attach.serve(
        SESSION, "write", KEY, call=call, run_dir=str(run_dir), host="/h", sshd="/s", wrapper="/w", privsep=str(privsep)
    )
    assert code == 7
    assert oct(os.stat(privsep).st_mode & 0o777) == "0o755"  # sshd refuses to start without it
    assert seen["argv"] == "/s -i -f"
    assert seen["keys"] == f'restrict,pty,command="/w run {SESSION} write" {KEY}\n'
    assert f"ForceCommand /w run {SESSION} write" in seen["config"]
    assert seen["mode"] == "0o700"
    assert list(run_dir.iterdir()) == []  # the connection's directory is gone
    with pytest.raises(attach.AttachError):
        attach.serve(SESSION, "write", "ssh-rsa x", call=call, run_dir=str(run_dir))
    with pytest.raises(attach.AttachError):
        attach.serve("nope", "write", KEY, call=call, run_dir=str(run_dir))


class Server:
    """The root tmux server as `tmux.Tmux` sees it: whether the session is there, before and after the attach."""

    def __init__(self, there: list[bool]) -> None:
        self.there = there
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv[3:])
        if argv[3] == "has-session":
            return done(argv, 0 if self.there.pop(0) else 1)
        return done(argv, 1 if argv[3:6] == ["unbind-key", "-a", "-T"] and argv[6] == "copy-mode-vi" else 0)


@pytest.mark.parametrize(
    ("access", "after", "status", "expected"),
    [
        ("write", True, 0, 0),
        ("write", False, 0, attach.GONE),
        ("read", True, 0, 0),
        ("write", True, 1, attach.FAILED),  # the client failed, the pane is there: the window connects again
        ("write", False, 1, attach.GONE),
    ],
)
def test_the_forced_command_attaches_to_the_pane_with_the_reduced_key_tables(
    access: str, after: bool, status: int, expected: int
) -> None:
    server = Server([True, after])
    found = tmux.Tmux("/sock", server.run, scope=False)
    attached: list[tuple[list[str], dict[str, str]]] = []

    def call(argv: list[str], env: dict[str, str]) -> int:
        attached.append((argv, env))
        return status

    assert attach.attach(SESSION, access, server=found, call=call) == expected
    tables = [call for call in server.calls if call[0] in ("set-option", "unbind-key", "bind-key")]
    assert tables == [list(command) for command in attach.KEY_TABLES]  # one by one: a refusal ends nothing
    argv, env = attached[0]
    assert argv[:5] == ["tmux", "-u", "-S", "/sock", "attach-session"]
    if access == "read":
        assert argv[5:] == ["-r", "-f", "read-only,ignore-size", "-t", f"=s-{SESSION}", ";", "display-message", "-d",
                            "8000", attach.READ_ONLY]  # fmt: skip
    else:
        assert argv[5:] == ["-t", f"=s-{SESSION}"]
    assert env == attach.CLIENT_ENV


def test_the_key_tables_leave_no_command_prompt_window_menu_or_shell() -> None:
    bound = [command for command in attach.KEY_TABLES if command[0] == "bind-key"]
    allowed = {"detach-client", "send-prefix", "copy-mode", "if-shell", "send-keys"}
    assert {command[4] for command in bound} <= allowed
    for command in bound:
        if command[4] == "if-shell":
            assert command[5] == "-F"  # a format, never a shell
            assert set(command[7:]) <= {"send-keys -M", "copy-mode -e", "copy-mode -M"}
        if command[4] == "send-keys" and "-X" in command:
            assert command[-1] in {
                "scroll-up", "scroll-down", "begin-selection", "copy-selection-and-cancel", "cursor-up", "cursor-down",
                "cursor-left", "cursor-right", "page-up", "page-down", "history-top", "history-bottom", "cancel",
            }  # fmt: skip
    cleared = {command[3] for command in attach.KEY_TABLES if command[:2] == ("unbind-key", "-a")}
    assert cleared == {"prefix", "root", "copy-mode", "copy-mode-vi"}


def test_without_the_pane_the_forced_command_says_so(capsys: pytest.CaptureFixture[str]) -> None:
    server = Server([False])
    assert attach.attach(SESSION, "write", server=tmux.Tmux("/s", server.run, scope=False)) == attach.GONE
    assert "not there" in capsys.readouterr().err
    with pytest.raises(attach.AttachError):
        attach.attach(SESSION, "admin", server=tmux.Tmux("/s", server.run, scope=False))


def test_main_dispatches_the_three_forms_with_the_modules_paths(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(attach, "HOST_KEY", "/h")
    monkeypatch.setattr(attach, "RUN_DIR", "/r")
    monkeypatch.setattr(attach, "WRAPPER", "/w")
    monkeypatch.setattr(attach, "SOCKET", "/sock")
    monkeypatch.setattr(attach, "PRIVSEP_DIR", "/p")

    def host_key(path: str) -> str:
        calls.append(("hostkey", path))
        return KEY

    def serve(*args: Any, **options: Any) -> int:
        calls.append(("sshd", args, options))
        return 5

    monkeypatch.setattr(attach, "host_key", host_key)
    monkeypatch.setattr(attach, "serve", serve)

    def attached(session: str, access: str, *, server: tmux.Tmux) -> int:
        calls.append(("run", session, access, server.socket))
        return 3

    monkeypatch.setattr(attach, "attach", attached)
    assert attach.main(["hostkey"]) == 0
    assert capsys.readouterr().out == f"{KEY}\n"
    assert attach.main(["sshd", SESSION, "read", KEY]) == 5
    assert attach.main(["run", SESSION, "write"]) == 3
    assert calls == [
        ("hostkey", "/h"),
        (
            "sshd",
            (SESSION, "read", KEY),
            {"run_dir": "/r", "host": "/h", "sshd": attach.SSHD, "wrapper": "/w", "privsep": "/p"},
        ),
        ("run", SESSION, "write", "/sock"),
    ]


def test_main_refuses_everything_else(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.argv", ["attach.py", "shell"])
    assert attach.main() == attach.USAGE
    assert "usage:" in capsys.readouterr().err
    assert attach.main(["run", "nope", "write"]) == attach.USAGE
    assert "refused (request)" in capsys.readouterr().err
    assert attach.main(["sshd", SESSION, "write", "ssh-rsa x"]) == attach.USAGE


def test_the_module_runs_as_the_helpers_program(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`agent-guest-attach.sh` runs `python3 -m agent_guest.attach`: its exit status is the one of `main`."""
    monkeypatch.setattr("sys.argv", ["attach.py", "shell"])
    monkeypatch.delitem(sys.modules, "agent_guest.attach")  # run afresh as `__main__`, as the helper does
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("agent_guest.attach", run_name="__main__")
    assert ended.value.code == attach.USAGE
    assert "usage:" in capsys.readouterr().err
