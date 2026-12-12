"""The owner's own gate of the laptop bridge (ADR-904 section 4, stage S4a; `agent_platform.hostgate`): the settings
on the laptop (confirmation on by default, standing permissions per task and category for a limited time), the
question to the owner through a confirmer program (Allow, Deny, no answer in time, switched off meanwhile), and the
best-effort refusal list of credential tools and stores."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import threading
import time
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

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
    # the agent tool's state directory, wherever AGENT_PLATFORM_HOME puts it (Review 1 of #998, defect 7)
    state = tmp_path / "elsewhere" / "state"
    assert hostgate.refused_path(state, user, state)
    assert hostgate.refused_path(state / "host.json", user, state)
    assert not hostgate.refused_path(tmp_path / "elsewhere" / "other", user, state)


def test_the_chrome_profile_and_its_devtools_port_file_are_refused(tmp_path: Path) -> None:
    """`host.file` never reads `DevToolsActivePort` (the port of the browser's developer endpoint) or anything else of a
    Chrome profile (its cookies): Review 1 of #1044 at c68142f, defect 1."""
    user = tmp_path / "user"
    profile = user / "Library" / "Application Support" / "Google" / "Chrome"
    for path in (profile / "DevToolsActivePort", profile / "Default" / "Cookies", profile):
        assert hostgate.refused_path(path, user)
    assert hostgate.refused_path(user / "Library" / "Application Support" / "Chromium" / "DevToolsActivePort", user)
    assert not hostgate.refused_path(user / "Library" / "Application Support" / "Notes", user)
    home_of_x = "/" + "Users" + "/x"  # assembled at run time: `test_hygiene`
    assert hostgate.refused_script(
        f'read POSIX file "{home_of_x}/Library/Application Support/Google/Chrome/Default/Cookies"'
    )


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
    assert entry == {
        "task": TASK,
        "category": "shell",
        "granted": "2026-12-12T08:00:00.000Z",
        "until": "2026-12-12T08:30:00.000Z",
    }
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
    unreadable = {"task": TASK, "category": "files", "granted": "2026-12-12T08:00:00.000Z", "until": "soon"}
    settings.permissions = [unreadable, *(settings.permissions or [])]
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


def _ended(pid_file: Path) -> bool:
    """The process whose number a confirmer wrote ended (gone or a zombie), waiting up to two seconds."""
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        time.sleep(0.02)
    pid = int(pid_file.read_text())
    for _ in range(100):
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except FileNotFoundError:
            return True
        if state in ("Z", "X"):
            return True
        time.sleep(0.02)
    return False


def test_a_question_ends_when_the_bridge_is_switched_off_or_nobody_answers(home: Home, tmp_path: Path) -> None:
    """The question ends and its confirmer is stopped at once - with its process group (`stop`), not when it would end
    by itself (Review 1 pass 5 of #998, defect 2b: the time and the confirmer's end are asserted, not only the
    outcome)."""
    home.ensure_dir()
    slow = program(tmp_path, "slow", f"echo $$ > '{tmp_path}/pid'\nexec sleep 30\n")
    switch = threading.Timer(0.5, lambda: hostgate.off_marker(home).touch())
    switch.start()
    started = time.monotonic()
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: slow}, "run ls?") == hostgate.OFF
    switch.join()
    assert time.monotonic() - started < 3
    assert _ended(tmp_path / "pid")
    hostgate.off_marker(home).unlink()
    (tmp_path / "pid").unlink()
    ticks = iter([0.0, 0.0, hostgate.CONFIRM_SECONDS + 10.0])
    started = time.monotonic()
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: slow}, "run ls?", clock=lambda: next(ticks)) == hostgate.DENY
    assert time.monotonic() - started < 3
    assert _ended(tmp_path / "pid")


def test_stop_ends_a_process_that_ended_already() -> None:
    done = subprocess.Popen(["/bin/true"], start_new_session=True)
    done.wait()
    hostgate.stop(done)  # no such process group any more: nothing to do
    assert done.returncode == 0
    assert os.path.exists("/bin/true")


def test_a_permission_counts_only_within_its_bound_whatever_the_file_says(home: Home) -> None:
    """Review 1 of #998, defect 7: a permission written into `host.json` by hand (or by a command) with a far `until`,
    a grant in the future or no grant at all covers nothing."""
    settings = hostgate.Settings(True, [])
    base = {"task": TASK, "category": "shell"}
    cases = [
        ({**base, "granted": "2026-12-12T08:00:00.000Z", "until": "2027-12-12T08:00:00.000Z"}, False),
        ({**base, "granted": "2026-12-12T09:00:00.000Z", "until": "2026-12-12T10:00:00.000Z"}, False),
        ({**base, "until": "2026-12-12T09:00:00.000Z"}, False),
        ({**base, "granted": "2026-12-12T00:00:00.002Z", "until": "2026-12-12T08:00:00.001Z"}, True),
        ({**base, "granted": "2026-12-11T23:59:59.000Z", "until": "2026-12-12T08:00:00.001Z"}, False),
    ]
    for entry, expected in cases:
        settings.permissions = [entry]
        assert hostgate.permitted(settings, TASK, "host.exec", NOW) is expected, entry


def test_each_operation_is_handed_over_once(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #998, defect 3, and pass 2, defect 1: the record of handed operations is durable; an ID is kept as
    long as its request could be accepted (`HANDLED_KEEP`), a young ID is never evicted - at the cap a new request is
    refused - and only older IDs are dropped."""
    assert hostgate.first_hand_over(home, "a", NOW)
    assert not hostgate.first_hand_over(home, "a", NOW)
    assert hostgate.first_hand_over(home, "b", NOW + timedelta(milliseconds=500))
    monkeypatch.setattr(hostgate, "MAX_HANDLED", 2)
    # the cap reached with young IDs: the new one is refused and nothing young is dropped
    assert not hostgate.first_hand_over(home, "c", NOW + timedelta(seconds=1))
    assert set(json.loads((home.path / hostgate.HANDLED_FILE).read_text())) == {"a", "b"}
    assert not hostgate.first_hand_over(home, "a", NOW + hostgate.HANDLED_KEEP)  # still young: never twice
    # once older than HANDLED_KEEP an ID is dropped (its request can no longer be accepted), which makes room
    later = NOW + hostgate.HANDLED_KEEP + timedelta(milliseconds=1)
    assert hostgate.first_hand_over(home, "c", later)
    assert set(json.loads((home.path / hostgate.HANDLED_FILE).read_text())) == {"b", "c"}
    # a time that does not read never counts as old
    (home.path / hostgate.HANDLED_FILE).write_text(json.dumps({"x": "never", "y": "2020-01-01T00:00:00.000Z"}))
    (home.path / (hostgate.HANDLED_FILE + ".tmp")).write_text("left over")
    assert hostgate.first_hand_over(home, "d", NOW)
    assert set(json.loads((home.path / hostgate.HANDLED_FILE).read_text())) == {"x", "d"}
    for broken in ("{", "[]"):
        (home.path / hostgate.HANDLED_FILE).write_text(broken)
        with pytest.raises(PlatformError) as refused:
            hostgate.first_hand_over(home, "e")
        assert refused.value.code == "state_damaged"
    (home.path / hostgate.HANDLED_FILE).unlink()
    assert hostgate.first_hand_over(home, "f")  # this computer's clock by default


def test_the_off_watch_asks_the_hub_now_and_then(home: Home) -> None:
    """Review 1 of #998, defect 4: the local marker at every look, the hub every `HUB_CHECK_SECONDS`; an off at the hub
    is written to the local marker."""
    ticks = [0.0]
    answers: list[bool] = []

    def hub_on() -> bool:
        answers.append(True)
        return len(answers) < 3

    watch = hostgate.OffWatch(home, hub_on, clock=lambda: ticks[0])
    assert not watch.off()  # too early to ask
    assert watch.asking is None
    assert not watch.off(now=True)  # asked at once, and waited for
    assert answers == [True]
    ticks[0] = hostgate.HUB_CHECK_SECONDS - 0.1
    assert not watch.off()
    ticks[0] = hostgate.HUB_CHECK_SECONDS + 0.1
    watch.off()  # asked in the background
    cast(Any, watch.asking).join()
    ticks[0] = 3 * hostgate.HUB_CHECK_SECONDS
    watch.off()
    cast(Any, watch.asking).join()
    assert watch.off()  # the hub's last answer: off
    assert hostgate.is_off(home)
    assert len(answers) == 3
    assert hostgate.OffWatch(home).off()  # the marker alone
    hostgate.off_marker(home).unlink()
    assert not hostgate.OffWatch(home).off(now=True)  # no hub to ask


def test_a_question_ends_when_the_hub_switches_the_bridge_off(home: Home, tmp_path: Path) -> None:
    home.ensure_dir()
    slow = program(tmp_path, "slow-hub", f"echo $$ > '{tmp_path}/pid'\nexec sleep 30\n")

    def hub_on() -> bool:  # off - once the confirmer runs (its number written)
        for _ in range(200):
            if (tmp_path / "pid").exists() and (tmp_path / "pid").read_text().strip():
                break
            time.sleep(0.01)
        return False

    watch = hostgate.OffWatch(home, hub_on, clock=lambda: 1000.0)
    watch.asked = 0.0
    started = time.monotonic()
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: slow}, "run ls?", watch=watch) == hostgate.OFF
    assert time.monotonic() - started < 3  # the confirmer is stopped with its group, not waited for
    assert _ended(tmp_path / "pid")
    assert hostgate.is_off(home)


# --- Review 1 pass 5 of #998 -----------------------------------------------------------------------------------------


def _hanging_hub(release: threading.Event) -> Any:
    """A hub that answers only when released (at most after six seconds): the bridge is on."""

    def hub_on() -> bool:
        release.wait(6)
        return True

    return hub_on


def test_a_hanging_hub_never_delays_the_question(home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect 1: the hub is asked in the background; while it hangs, the local `host off` and the question's own time
    still end the question at once (the probe: hub hangs 6 s, local off at 1 s - it ended at 6.8 s)."""
    home.ensure_dir()
    monkeypatch.setattr(hostgate, "STEP", 0.01)
    monkeypatch.setattr(hostgate, "HUB_CHECK_SECONDS", 0.05)
    slow = program(tmp_path, "slow-q", "exec sleep 30\n")
    release = threading.Event()
    try:
        calls: list[float] = []
        hub = _hanging_hub(release)

        def counted() -> bool:
            calls.append(time.monotonic())
            return bool(hub())

        switch = threading.Timer(1.0, lambda: hostgate.off_marker(home).touch())
        switch.start()
        started = time.monotonic()
        watch = hostgate.OffWatch(home, counted)
        assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: slow}, "run ls?", watch=watch) == hostgate.OFF
        switch.join()
        assert time.monotonic() - started < 3
        assert len(calls) == 1  # one question to the hub at a time, never a second while it hangs
        hostgate.off_marker(home).unlink()
        # the question's own time ends it while the hub hangs
        monkeypatch.setattr(hostgate, "CONFIRM_SECONDS", -4.5)  # 0.5 s
        started = time.monotonic()
        watch = hostgate.OffWatch(home, _hanging_hub(release))
        assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: slow}, "run ls?", watch=watch) == hostgate.DENY
        assert time.monotonic() - started < 3
    finally:
        release.set()


# --- Review 2 of #998 ------------------------------------------------------------------------------------------------


def test_a_store_in_another_case_or_normalization_is_refused(tmp_path: Path) -> None:
    """Defect 2: on a case-insensitive volume (the default on macOS) `~/.SSH` is `~/.ssh` and `~/.AGENT-PLATFORM` the
    state directory: compared case-folded and normalized, whether the store exists or not."""
    user = tmp_path / "user"
    assert hostgate.refused_path(user / ".SSH" / "id_ed25519", user)
    assert hostgate.refused_path(user / ".Config" / "GH" / "hosts.yml", user)
    assert hostgate.refused_path(user / "library" / "keychains" / "login.keychain-db", user)
    state = user / ".agent-platform"
    assert hostgate.refused_path(user / ".AGENT-PLATFORM" / "host.json", user, state)
    decomposed = tmp_path / unicodedata.normalize("NFD", "Z\u00fcrich")  # as HFS+ writes it
    assert hostgate.refused_path(decomposed / "host.json", user, tmp_path / unicodedata.normalize("NFC", "Z\u00fcrich"))
    assert not hostgate.refused_path(user / ".sshx" / "a", user)  # a name that only starts like a store
    assert not hostgate.refused_path(user / "Documents" / ".ssh-notes.txt", user)


def test_a_store_under_another_spelling_is_refused_by_its_identity(tmp_path: Path) -> None:
    """Defect 2: a path that names an existing store differently - here a link the caller did not resolve, on a
    case-insensitive volume the same directory in another case - is the store by its device and inode."""
    user = tmp_path / "user"
    (user / ".ssh").mkdir(parents=True)
    (user / ".ssh" / "id").write_text("secret")
    (user / "alias").symlink_to(user / ".ssh")
    state = tmp_path / "state"
    state.mkdir()
    (user / "tool").symlink_to(state)
    assert hostgate.refused_path(user / "alias" / "id", user)
    assert hostgate.refused_path(user / "alias", user)
    assert hostgate.refused_path(user / "tool" / "host.json", user, state)
    (user / "docs").mkdir()
    assert not hostgate.refused_path(user / "docs" / "a.txt", user, state)  # stores that do not exist count nothing


def test_a_confirmer_that_does_not_start_is_a_deny(home: Home, tmp_path: Path) -> None:
    """Defect 8: a named confirmer that is missing or cannot be run asks nobody - denied, never an error."""
    home.ensure_dir()
    plain = tmp_path / "not-executable"
    plain.write_text("#!/bin/sh\nexit 0\n")
    for named in (str(tmp_path / "missing"), str(plain), str(tmp_path)):
        assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: named}, "run ls?") == hostgate.DENY, named


# --- Review 1 of #998 at b02d17f -------------------------------------------------------------------------------------


def test_a_confirmer_that_reads_part_of_a_large_question_never_holds_the_gate(
    home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 2: a question larger than a pipe takes (64 KiB) and a confirmer that reads only its first 4 KiB: the
    question is fed as the pipe takes it, never blocking, so the local `host off` and the question's own time still end
    it at once and the confirmer is stopped (the probe: off at 1 s, the deny came at 15 s)."""
    home.ensure_dir()
    monkeypatch.setattr(hostgate, "STEP", 0.01)
    partial = program(tmp_path, "partial", f"echo $$ > '{tmp_path}/pid'\nhead -c 4096 > /dev/null\nexec sleep 8\n")
    question = "x" * 300000
    switch = threading.Timer(0.5, lambda: hostgate.off_marker(home).touch())
    switch.start()
    started = time.monotonic()
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: partial}, question) == hostgate.OFF
    switch.join()
    assert time.monotonic() - started < 3
    assert _ended(tmp_path / "pid")
    hostgate.off_marker(home).unlink()
    (tmp_path / "pid").unlink()
    monkeypatch.setattr(hostgate, "CONFIRM_SECONDS", -4.5)  # 0.5 s
    started = time.monotonic()
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: partial}, question) == hostgate.DENY
    assert time.monotonic() - started < 3
    assert _ended(tmp_path / "pid")


def test_a_confirmer_gets_the_whole_large_question(home: Home, tmp_path: Path) -> None:
    """Defect 2: fed in parts, a question larger than a pipe still reaches a confirmer that reads it whole; one that
    stops reading and answers is not waited for."""
    home.ensure_dir()
    log = tmp_path / "question.txt"
    reader = program(tmp_path, "reader", f"cat > '{log}'\nexit 0\n")
    question = "a" * 200000 + "Allow it?"
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: reader}, question) == hostgate.ALLOW
    assert log.read_text() == question
    early = program(tmp_path, "early", "head -c 10 > /dev/null\nexit 1\n")
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: early}, question) == hostgate.DENY
    closed = program(tmp_path, "closed", "exec 0<&-\nsleep 1\nexit 0\n")  # closes its input while it still runs
    assert hostgate.ask(home, {hostgate.CONFIRMER_ENV: closed}, question) == hostgate.ALLOW


def test_an_unexpected_error_of_the_hubs_check_counts_as_off(home: Home) -> None:
    """Defect 1: a check of the hub that fails with an error that is no answer of the hub and no transport failure
    (those come as the agent tool's errors, `hostbridge.hub_on`) counts as off - fail closed - instead of ending the
    check's thread and leaving the bridge on."""

    def broken() -> bool:
        raise RuntimeError("This event loop is already running")

    watch = hostgate.OffWatch(home, broken)
    assert watch.off(now=True)
    assert hostgate.is_off(home)
