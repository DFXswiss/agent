"""The owner's own gate of the laptop bridge (ADR-904 section 4, stage S4a; `agent_platform.hostgate`): the settings
on the laptop (confirmation on by default, standing permissions per task and category for a limited time), the
question to the owner through a confirmer program (Allow, Deny, no answer in time, switched off meanwhile), and the
best-effort refusal list of credential tools and stores."""

from __future__ import annotations

import os
import stat
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_platform import hostgate
from agent_platform.errors import PlatformError
from agent_platform.state import Home

NOW = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)
TASK = "0193002d-0000-7000-8000-0000000000d6"


@pytest.fixture
def home(tmp_path: Path) -> Home:
    return Home(tmp_path / "home", "/nonexistent/security", keychain=False)


def program(tmp_path: Path, name: str, script: str) -> str:
    path = tmp_path / name
    path.write_text("#!/bin/sh\n" + script)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@pytest.mark.parametrize(
    "command",
    [
        "gh auth token",
        "GH_TOKEN=x gh api user",
        "/opt/homebrew/bin/gh pr list",
        "echo hi && ssh host",
        "scp a b:",
        "ssh-add -l",
        "security find-generic-password -s x",
        "claude -p hi",
        "codex exec x",
        "gemini",
        "op read op://x",
        "agent-platform status",
        "git push origin main",
        "git -C repo push",
        "cd x; git  credential fill",
        "git credential-osxkeychain get",
        "$(gh auth token)",
        "`ssh x`",
    ],
)
def test_the_credential_tools_are_refused(command: str) -> None:
    assert hostgate.refused_command(command)


@pytest.mark.parametrize(
    "command",
    ["ls -la", "git status", "git log --oneline", "echo pushing", "cat ghost.txt", "make", "python3 -c 'print(1)'"],
)
def test_ordinary_commands_pass(command: str) -> None:
    assert not hostgate.refused_command(command)


def test_the_credential_stores_are_refused(tmp_path: Path) -> None:
    user = tmp_path / "user"
    for name in hostgate.REFUSED_PATHS:
        assert hostgate.refused_path(user / name, user)
        assert hostgate.refused_path(user / name / "inner", user)
    assert not hostgate.refused_path(user / "Documents" / "a.txt", user)
    assert not hostgate.refused_path(Path("/tmp/.ssh"), user)


def test_the_settings_default_to_a_confirmation_and_live_on_the_laptop(home: Home) -> None:
    assert hostgate.load(home).to_json() == {"confirm": True, "permissions": []}
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)
    assert hostgate.load(home).to_json() == {"confirm": False, "permissions": []}
    path = home.path / hostgate.SETTINGS_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    (home.path / (hostgate.SETTINGS_FILE + ".tmp")).write_text("left over")
    hostgate.save(home, settings)  # a left-over temporary file is replaced
    for broken in ("{", "[]", '{"confirm": 1, "permissions": []}', '{"confirm": true, "permissions": {}}'):
        path.write_text(broken)
        with pytest.raises(PlatformError) as refused:
            hostgate.load(home)
        assert refused.value.code == "state_damaged"
    path.write_text('{"confirm": true, "permissions": [1, {"task": "t"}]}')
    assert hostgate.load(home).permissions == [{"task": "t"}]


def test_a_standing_permission_covers_one_task_and_category_for_a_limited_time(home: Home) -> None:
    entry = hostgate.permit(home, TASK, "shell", 30, NOW)
    assert entry == {"task": TASK, "category": "shell", "until": "2026-12-12T08:30:00.000Z"}
    settings = hostgate.load(home)
    assert hostgate.permitted(settings, TASK, "host.exec", NOW + timedelta(minutes=29))
    assert not hostgate.permitted(settings, TASK, "host.exec", NOW + timedelta(minutes=30))
    assert not hostgate.permitted(settings, TASK, "host.file", NOW)
    assert not hostgate.permitted(settings, "0193002d-0000-7000-8000-0000000000d7", "host.exec", NOW)
    hostgate.permit(home, TASK, "shell", 60, NOW)  # replaces the earlier one
    hostgate.permit(home, TASK, "files", 5, NOW)
    assert len(hostgate.load(home).permissions or []) == 2
    settings = hostgate.load(home)
    # an entry whose time does not read covers nothing; the valid one after it still does
    settings.permissions = [{"task": TASK, "category": "files", "until": "soon"}, *(settings.permissions or [])]
    assert hostgate.permitted(settings, TASK, "host.file", NOW)
    for category, minutes, reason in (("keychain", 5, "category"), ("shell", 0, "minutes"), ("files", 481, "minutes")):
        with pytest.raises(PlatformError) as refused:
            hostgate.permit(home, TASK, category, minutes, NOW)
        assert (refused.value.code, refused.value.fields.get("reason")) == ("invalid_argument", reason)
    assert hostgate.revoke(home, "0193002d-0000-7000-8000-0000000000d7") == 0
    assert hostgate.revoke(home, TASK) == 2
    hostgate.permit(home, TASK, "files", 5, NOW)
    assert hostgate.revoke(home, None) == 1


def test_the_confirmer_is_the_named_program_or_the_macos_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    assert hostgate.confirmer({hostgate.CONFIRMER_ENV: "/bin/ask"}) == ["/bin/ask"]
    assert hostgate.confirmer({}, platform="linux") is None
    monkeypatch.setattr(hostgate, "OSASCRIPT", "/nonexistent/osascript")
    assert hostgate.confirmer({}, platform="darwin") is None
    monkeypatch.setattr(hostgate, "OSASCRIPT", "/bin/sh")
    found = hostgate.confirmer({}, platform="darwin")
    assert found is not None
    assert found[0] == "/bin/sh"
    assert "display dialog (item 1 of argv)" in found[2]  # the text is an argument, never script code


def test_the_owner_is_asked_and_answers(home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home.ensure_dir()
    log = tmp_path / "question.txt"
    allow = program(tmp_path, "allow", f"cat > '{log}'\nexit 0\n")
    deny = program(tmp_path, "deny", "exit 1\n")
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: allow}, "run ls?") == hostgate.ALLOW
    assert log.read_text() == "run ls?"
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: deny}, "run ls?") == hostgate.DENY
    gone = program(tmp_path, "gone", "exec 0<&-\nexit 0\n")  # closes its input before reading it
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: gone}, "x" * 300000) == hostgate.ALLOW
    monkeypatch.setattr(hostgate, "confirmer", lambda environ: None)
    assert hostgate.ask(home, {}, "run ls?") == hostgate.DENY  # nobody to ask: the gate fails closed


def test_the_macos_dialog_answers_with_its_button(home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The dialog prints `allow` or `deny`; anything else, or a failure, is a deny."""
    home.ensure_dir()
    for said, code, expected in (("allow", 0, "allow"), ("deny", 0, "deny"), ("allow", 1, "deny")):
        fake = program(tmp_path, f"osascript-{said}-{code}", f'echo "{said}"\nexit {code}\n')
        monkeypatch.setattr(hostgate, "OSASCRIPT", fake)
        monkeypatch.setattr(hostgate, "confirmer", lambda environ, fake=fake: [fake, "-e", "script", "--"])
        assert hostgate.ask(home, {}, "run ls?") == expected


def test_a_question_ends_when_the_bridge_is_switched_off_or_nobody_answers(home: Home, tmp_path: Path) -> None:
    home.ensure_dir()
    slow = program(tmp_path, "slow", "sleep 30\n")
    hostgate.off_marker(home).touch()
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: slow}, "run ls?") == hostgate.OFF
    hostgate.off_marker(home).unlink()
    ticks = iter([0.0, 0.0, hostgate.CONFIRM_SECONDS + 10.0])
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: slow}, "run ls?", clock=lambda: next(ticks)) == hostgate.DENY


def test_stop_ends_a_process_that_ended_already() -> None:
    done = subprocess.Popen(["/bin/true"], start_new_session=True)
    done.wait()
    hostgate.stop(done)  # no such process group any more: nothing to do
    assert done.returncode == 0
    assert os.path.exists("/bin/true")
