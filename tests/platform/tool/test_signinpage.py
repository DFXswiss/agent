"""The page of a sign-in as an agent takes it (ADR-4749 section 4, D15; `agent_platform.signinpage`): `github
connect`, `claude login` and `program login` answer the address and the code of the provider's page to the caller that
asks for them, in the answer or in a file only it reads, and nowhere else - no browser, no line on standard error, no
text of the answer, no argument of a program. A session gets no page it did not ask for, a person's computer opens the
browser as before, and every step that has not ended says what it waits for."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import cli, creds, relay, signinpage
from agent_platform.account import Account
from agent_platform.errors import NEXT_FOR_REASON, PlatformError

ADDRESS = "https://provider.example/device?state=s3cr3t-state"
CODE = "WDJB-MJHT"
REQUEST = "01930001-0000-7000-8000-00000000d015"
DEVICE = "01930001-0000-7000-8000-0000000000de"
STEPS: dict[str, dict[str, Any]] = {
    "github connect": {"step": "device_code", "user_code": CODE, "verification_uri": ADDRESS, "expires_in": 900},
    "claude login": {"step": "authorize", "url": ADDRESS},
    "program login": {"step": "authorize", "url": ADDRESS, "user_code": CODE},
}
"""The step each command's device answers with its page."""
START: dict[str, tuple[str, ...]] = {
    "github connect": (),
    "claude login": ("--email", "me@example.com"),
    "program login": (),
}
CONTEXT: Any = SimpleNamespace(environ={}, read_stdin=lambda: "")
SESSION = {relay.RELAY_ENV: "/run/agent-orch/relay.sock"}


class Scene:
    """The device's answers to the three commands, and what left the tool besides its answer."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.opened: list[tuple[str, str]] = []
        self.step: dict[str, Any] | None = None

        def submit(_account: Any, target: Any, kind: str, body: dict[str, Any], *_rest: Any, **_options: Any) -> Any:
            self.sent.append((kind, dict(body)))
            return {"id": REQUEST, "kind": kind, "device": target[0], "keys": target[1]}

        def resume(_account: Any, request: str, kinds: tuple[str, ...], **_options: Any) -> Any:
            return {"id": request, "kind": kinds[0], "device": DEVICE, "keys": ("kem", "sig"), "org": None}

        monkeypatch.setattr(creds, "submit", submit)
        monkeypatch.setattr(creds, "resume", resume)
        monkeypatch.setattr(creds, "wait", lambda *_args: self.step)
        monkeypatch.setattr(creds, "choose_device", lambda *_args: (DEVICE, ("kem", "sig")))
        monkeypatch.setattr(creds, "serving_device", lambda *_args, **_options: (DEVICE, ("kem", "sig"), []))
        monkeypatch.setattr(creds, "multi_agent_on", lambda _account: True)
        monkeypatch.setattr(creds, "left_out", lambda *_args: {})  # what a stored login adds; not the page's subject
        monkeypatch.setattr(signinpage, "show_in_browser", lambda _environ, url, what: self.opened.append((url, what)))

    def run(self, command: str, *argv: str) -> dict[str, Any]:
        self.step = self.step or STEPS[command]
        args = cli.build_parser().parse_args([*command.split(), *argv])
        work = {"github connect": creds.github_connect, "claude login": creds.claude_login}
        account = cast(Account, SimpleNamespace())  # every call that would use it is replaced above
        return dict(work.get(command, creds.program_login)(account, args, CONTEXT))


@pytest.fixture
def scene(monkeypatch: pytest.MonkeyPatch) -> Scene:
    return Scene(monkeypatch)


def elsewhere(answer: dict[str, Any], *keep: str) -> str:
    """Every text of the answer outside the fields `keep`."""
    return json.dumps({name: value for name, value in answer.items() if name not in keep})


COMMANDS = pytest.mark.parametrize("command", sorted(STEPS))


@COMMANDS
def test_the_agent_gets_address_and_code_in_the_answer_it_asked_for(
    scene: Scene, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    coded = "user_code" in STEPS[command]
    answer = scene.run(command, *START[command], "--show-page")
    assert (answer["request_id"], answer["device_id"], answer["step"]) == (REQUEST, DEVICE, STEPS[command]["step"])
    assert (answer["address"], answer.get("code")) == (ADDRESS, CODE if coded else None)
    assert answer["secret_fields"] == (["address", "code"] if coded else ["address"])
    assert answer["waiting_for"] == signinpage.WAITING[answer["step"]]
    # in no other field and in no text: the fields of the device's step are gone, and `next` names fields, not values
    assert not set(answer) & set(signinpage.PAGE_FIELDS)
    rest = elsewhere(answer, "address", "code")
    assert ADDRESS not in rest
    assert CODE not in rest
    assert f"--request {REQUEST}" in answer["next"]
    # no browser of the tool, nothing on standard error
    assert scene.opened == []
    assert capsys.readouterr().err == ""
    assert len(scene.sent) == 1


@COMMANDS
def test_the_agent_gets_address_and_code_in_a_file_only_it_reads(
    scene: Scene, command: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    coded = "user_code" in STEPS[command]
    out = tmp_path / "page.json"
    out.write_text("an older file, readable by everybody", encoding="utf-8")
    out.chmod(0o644)
    answer = scene.run(command, *START[command], "--out", str(out))
    page = {"address": ADDRESS, "code": CODE} if coded else {"address": ADDRESS}
    assert json.loads(out.read_text(encoding="utf-8")) == page
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert answer["page"] == {"path": str(out), "fields": sorted(page)}
    whole = json.dumps(answer)
    assert ADDRESS not in whole
    assert CODE not in whole
    assert "secret_fields" not in answer
    assert answer["waiting_for"] == signinpage.WAITING[answer["step"]]
    assert scene.opened == []
    assert capsys.readouterr().err == ""


@COMMANDS
def test_a_session_gets_no_page_it_did_not_ask_for_and_learns_how_to_ask(
    scene: Scene, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """In a session the tool has no browser and its standard error is nobody's terminal: without an option the answer
    carries neither address nor code, says what the sign-in waits for and names the command that answers the page."""
    with relay.session_mode(SESSION):
        answer = scene.run(command, *START[command])
        whole = json.dumps(answer)
        assert ADDRESS not in whole
        assert CODE not in whole
        assert answer["waiting_for"] == signinpage.WAITING[answer["step"]]
        assert f"--request {REQUEST} --wait 0 --show-page" in answer["next"]
        assert scene.opened == []
        assert capsys.readouterr().err == ""
        # the command `next` names answers the page of the same request, and sends nothing again
        again = scene.run(command, "--request", REQUEST, "--wait", "0", "--show-page")
        assert (again["request_id"], again["address"]) == (REQUEST, ADDRESS)
        assert len(scene.sent) == 1
        assert scene.opened == []


@COMMANDS
def test_a_persons_computer_opens_the_page_in_its_browser_as_before(scene: Scene, command: str) -> None:
    answer = scene.run(command, *START[command])
    step = STEPS[command]
    assert {name: answer[name] for name in step} == step
    assert "waiting_for" not in answer
    assert [url for url, _what in scene.opened] == [ADDRESS]
    # following the request opens no second window
    scene.run(command, "--request", REQUEST, "--wait", "0")
    assert len(scene.opened) == 1


@COMMANDS
@pytest.mark.parametrize(
    "step",
    [{"step": "waiting"}, {"step": "progress", "stage": "signing_in"}, {"step": "needs_human"}, {"step": "done"}],
)
def test_a_step_that_has_not_ended_says_what_it_waits_for(scene: Scene, command: str, step: dict[str, Any]) -> None:
    scene.step = {**step, "vnc_available": False} if step["step"] == "needs_human" else step
    answer = scene.run(command, "--request", REQUEST, "--wait", "0", "--show-page")
    assert answer["step"] == step["step"]
    assert answer.get("waiting_for") == signinpage.WAITING.get(step["step"])
    assert "address" not in answer
    assert "secret_fields" not in answer


@COMMANDS
def test_a_sign_in_the_device_ended_fails_with_its_code(scene: Scene, command: str) -> None:
    scene.step = {"step": "failed", "code": "access_denied"}
    with pytest.raises(PlatformError) as failed:
        scene.run(command, "--request", REQUEST, "--wait", "0", "--show-page")
    assert (failed.value.code, failed.value.fields["failure"]) == ("device_request_failed", "access_denied")
    assert failed.value.fields["request_id"] == REQUEST


@COMMANDS
def test_both_forms_at_once_are_refused_before_anything_is_sent(scene: Scene, command: str, tmp_path: Path) -> None:
    with pytest.raises(PlatformError) as refused:
        scene.run(command, *START[command], "--show-page", "--out", str(tmp_path / "page.json"))
    assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "page")
    assert ("invalid_argument", "page") in NEXT_FOR_REASON
    assert scene.sent == []
    assert not (tmp_path / "page.json").exists()


def test_the_file_is_never_written_through_a_link(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("kept", encoding="utf-8")
    link = tmp_path / "link"
    os.symlink(target, link)
    for path in (link, tmp_path / "missing" / "page.json"):
        with pytest.raises(PlatformError) as refused:
            signinpage.write(str(path), {"address": ADDRESS}, REQUEST)
        assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "page_not_written")
        assert refused.value.fields["request_id"] == REQUEST
    assert target.read_text(encoding="utf-8") == "kept"


def unwritable(tmp_path: Path) -> list[Path]:
    """Paths `--out` cannot write: through a link, in a directory that is not there, a directory."""
    target = tmp_path / "target"
    target.write_text("kept", encoding="utf-8")
    link = tmp_path / "link"
    os.symlink(target, link)
    return [link, tmp_path / "missing" / "page.json", tmp_path]


@COMMANDS
def test_a_file_that_cannot_be_written_is_refused_before_the_sign_in_is_sent(
    scene: Scene, command: str, tmp_path: Path
) -> None:
    """Noticed before anything is sent, at the start and when following a request: the answer "nothing was sent" is
    true, and no sign-in runs whose page nobody was given."""
    for path in unwritable(tmp_path):
        for argv in (START[command], ("--request", REQUEST, "--wait", "0")):
            with pytest.raises(PlatformError) as refused:
                scene.run(command, *argv, "--out", str(path))
            assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "page"), path
    assert scene.sent == []
    assert "Nothing was sent" in NEXT_FOR_REASON[("invalid_argument", "page")]
    assert (tmp_path / "target").read_text(encoding="utf-8") == "kept"
    assert sorted(item.name for item in tmp_path.iterdir()) == ["link", "target"]


def test_trying_the_file_leaves_what_is_there_and_makes_none(tmp_path: Path) -> None:
    kept = tmp_path / "kept.json"
    kept.write_text("an older file", encoding="utf-8")
    signinpage.writable(str(kept))
    assert kept.read_text(encoding="utf-8") == "an older file"
    signinpage.writable(str(tmp_path / "new.json"))
    assert not (tmp_path / "new.json").exists()


@COMMANDS
def test_a_file_that_cannot_be_written_once_the_page_is_there_names_the_running_sign_in(
    scene: Scene, command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The path was writable when the sign-in was sent and is not when its page comes: the answer never says that
    nothing was sent; it names the request that runs and gives out nothing of the page."""
    out = tmp_path / "page.json"
    sent = scene.sent

    def submit(_account: Any, target: Any, kind: str, body: dict[str, Any], *_rest: Any, **_options: Any) -> Any:
        sent.append((kind, dict(body)))
        os.symlink(tmp_path / "elsewhere", out)  # from now on the path is a link, which is never written through
        return {"id": REQUEST, "kind": kind, "device": target[0], "keys": target[1]}

    monkeypatch.setattr(creds, "submit", submit)
    with pytest.raises(PlatformError) as failed:
        scene.run(command, *START[command], "--out", str(out))
    assert (failed.value.code, failed.value.fields["reason"]) == ("invalid_argument", "page_not_written")
    assert failed.value.fields["request_id"] == REQUEST
    assert len(sent) == 1
    text = NEXT_FOR_REASON[("invalid_argument", "page_not_written")]
    assert "was sent" in text
    assert "Nothing was sent" not in text
    whole = json.dumps(failed.value.fields)
    assert ADDRESS not in whole
    assert CODE not in whole
    assert not (tmp_path / "elsewhere").exists()


def test_the_commands_that_show_a_page_take_both_options(tmp_path: Path) -> None:
    parser = cli.build_parser()
    out = str(tmp_path / "page.json")
    for command in (*STEPS, "subscriptions add", "subscriptions login"):
        args = parser.parse_args([*command.split(), "--show-page"])
        assert signinpage.ask(args) == signinpage.Ask(show=True), command
        args = parser.parse_args([*command.split(), "--out", out])
        assert signinpage.ask(args) == signinpage.Ask(out=out), command


def test_the_file_of_a_session_is_a_staged_output() -> None:
    """A path the model names is never opened in a session: `--out` takes only a path the MCP server staged for the
    call (`relay.STAGED_OUTPUTS`), as for every file the tool writes there."""
    assert "--out" in relay.STAGED_OUTPUTS
    for command in STEPS:
        assert relay.refused_in_session([*command.split(), "--show-page"]) is False, command
        assert relay.refused_in_session([*command.split(), "--out", "/var/lib/agent-orch/state/page"]) is True, command
