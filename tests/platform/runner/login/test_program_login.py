"""U-RUN-login: the subscription login of the second agent program (`program.login {kind: "openai_subscription"}`,
`login.program_login`; owner decision of 2026-12-14: like `claude.login`, where the first program's login runs, a
central executor too).

A double of the program's device-code login (a script in a real PTY) prints the prompt of the pinned version and
stores its tokens in `$CODEX_HOME/auth.json`, as `codex login --device-auth` does (openai/codex tag `rust-v0.166.0`,
`codex-rs/login/src/device_code_auth.rs`, `codex-rs/login/src/server.rs`). The flow is a fake of the request service;
the write of the owner's record (`credentials.program_records.store_login`) is recorded. The automatic login, the check
for humans, VNC and the record's own mailbox are tested with the first program's (`conftest.Provider`).
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_cli.account_login import Mailbox
from agent_runner.credentials import program_records
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.login import program_login, slots
from agent_runner.login.automation import AutomationFailed, DeviceCode, Plan
from agent_runner.login.relay import LoginOptions
from agent_runner.quota import after_login
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..credentials.kit import every_place

URL = "https://auth.provider.example/codex/device"
CODE = "ABCD-EFGHJ"
ACCESS = "test-not-a-real-access"
REFRESH = "test-not-a-real-refresh"
ACCOUNT = "acct-1"
EXP = 4_102_444_800  # 2100-01-01


def jwt(payload: dict[str, Any]) -> str:
    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(payload)}.sig"


TOKEN = jwt({"exp": EXP, "sub": ACCESS})
PROMPT = (
    "\nWelcome to Codex [v0.166.0]\nOpenAI's command-line coding agent\n\n"
    "Follow these steps to sign in with ChatGPT using device code authorization:\n\n"
    f"1. Open this link in your browser and sign in to your account\n   {URL}\n\n"
    f"2. Enter this one-time code (expires in 15 minutes)\n   {CODE}\n\n"
)


def program(
    tmp_path: Path,
    *,
    status: int = 0,
    tokens: dict[str, Any] | None = None,
    prompt: bool = True,
    sleep: float = 0.3,
    raw: str | None = None,
) -> Path:
    """A double of the program's device-code login: prints the prompt, waits `sleep` seconds (the person confirms),
    stores the tokens in `$CODEX_HOME/auth.json` (or the text `raw`) and ends with `status`."""
    stored = {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": tokens, "last_refresh": "2026-12-14T00:00:00Z"}
    text = json.dumps(stored) if raw is None else raw
    script = tmp_path / "codex"
    script.write_text(
        f"#!{sys.executable}\n"
        "import os, sys, time\n"
        f"if {prompt!r}:\n"
        f"    sys.stdout.write({PROMPT!r}); sys.stdout.flush()\n"
        f"time.sleep({sleep!r})\n"
        "with open(os.path.join(os.environ['CODEX_HOME'], 'auth.json'), 'w') as f:\n"
        f"    f.write({text!r})\n"
        f"sys.exit({status})\n",
        encoding="utf-8",
    )
    script.chmod(0o700)
    return script


def tokens(**changes: Any) -> dict[str, Any]:
    return {"id_token": "x.y.z", "access_token": TOKEN, "refresh_token": REFRESH, "account_id": ACCOUNT, **changes}


class Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text)

    def flush(self) -> None:
        return None


class Flow:
    """The parts of a request flow `program_login` uses."""

    def __init__(
        self,
        tmp_path: Path,
        script: Path,
        body: dict[str, Any] | None = None,
        *,
        url_wait: float = 10.0,
        remaining: float = 10.0,
    ) -> None:
        self.id = "request-1"
        self.user = "user-1"
        self.body = body if body is not None else {"kind": "openai_subscription"}
        self.argv = (str(script), "login", "--device-auth")
        """The login command of this test: `run` puts it in place of the fixed `config.PROGRAM_LOGIN_ARGV`."""
        config = SimpleNamespace(tmp_dir=tmp_path / "tmp")
        self.context = SimpleNamespace(
            config=config,
            log=Log(),
            host=SimpleNamespace(env={"PATH": ""}),
            login_options=LoginOptions(url_wait=url_wait, code_margin=0.0),
        )
        self.answers: list[tuple[dict[str, Any], bool]] = []
        self.left = remaining

    def remaining(self) -> float:
        return self.left

    def lives_until(self, expires_at: str) -> None:
        raise AssertionError(f"no wait for a place here: {expires_at}")

    async def sleep(self, seconds: float) -> None:
        del seconds

    async def respond(self, body: dict[str, Any], *, final: bool = False, to: Any = None) -> None:
        self.answers.append((dict(body), final))


class Hub:
    """A hub that gives every automatic login its place at once (`login.slots`)."""

    async def request(self, _method: str, _target: str, body: dict[str, Any]) -> dict[str, Any]:
        return every_place(body)[1]


named: list[str | None] = []
"""The record ID of each stored login (`stored`), None for the primary record."""


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict[str, Any], str]]:
    found: list[tuple[str, str, dict[str, Any], str]] = []

    async def store(
        _context: Any, owner: str, record_id: str | None, body: dict[str, Any], request_id: str, **_: Any
    ) -> int:
        named.append(record_id)
        found.append((owner, program_records.KIND, dict(body), request_id))
        return 1

    named.clear()
    monkeypatch.setattr(program_records, "store_login", store)
    return found


@pytest.fixture(autouse=True)
def read(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The owners whose first reading a login asked for (`quota.after_login`)."""
    found: list[str] = []
    monkeypatch.setattr(after_login, "soon", lambda _context, owner: found.append(owner))
    return found


def run(flow: Flow) -> None:
    """`program_login` with the test's double in place of the fixed login command (no device setting names it)."""
    from agent_runner import config  # noqa: PLC0415

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config, "PROGRAM_LOGIN_ARGV", flow.argv)
        asyncio.run(program_login.program_login(flow))  # type: ignore[arg-type]


def test_the_login_command_is_the_installed_pinned_build() -> None:
    """The login runs the fixed absolute path the installation creates (`install.hosttools.ensure_program`), never a
    command of a device setting or of the device's `PATH`."""
    from agent_runner import config  # noqa: PLC0415
    from agent_runner.install.layout import Layout  # noqa: PLC0415

    assert config.PROGRAM_LOGIN_ARGV[0] == str(Layout().program_login())
    assert Path(config.PROGRAM_LOGIN_ARGV[0]).is_absolute()
    assert config.PROGRAM_LOGIN_ARGV[1:] == ("-c", 'cli_auth_credentials_store="file"', "login", "--device-auth")
    assert "OPENAI_LOGIN_ARGV" not in config.NAMES  # no device setting (E-76)


def test_the_login_answers_the_address_and_code_and_stores_the_owners_record(
    tmp_path: Path, stored: list[tuple[str, str, dict[str, Any], str]], read: list[str]
) -> None:
    flow = Flow(tmp_path, program(tmp_path, tokens=tokens()))
    run(flow)
    assert read == ["user-1"]  # the login brings the first reading with it
    assert flow.answers == [
        ({"step": "authorize", "url": URL, "user_code": CODE}, False),
        ({"step": "done"}, True),
    ]
    [(owner, kind, body, request_id)] = stored
    assert (owner, kind, request_id) == ("user-1", "openai_subscription", "request-1")
    assert body == {
        "token": TOKEN,
        "refresh_token": REFRESH,
        "account_id": ACCOUNT,
        "expires_at": "2100-01-01T00:00:00.000Z",
        "kind": "oauth_login",
    }
    assert not (tmp_path / "tmp" / "login-request-1").exists()  # the program's stored login is gone with it
    text = "".join(flow.context.log.lines)
    for secret in (TOKEN, REFRESH, CODE, URL):
        assert secret not in text
    # the request's responses (the operation's result the person reads) carry neither token, as `claude.login`'s
    # (`login/conftest.Run.secrets_absent`)
    answered = json.dumps(flow.answers)
    for secret in (TOKEN, REFRESH, ACCESS, ACCOUNT):
        assert secret not in answered


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({"status": 1, "tokens": tokens()}, "login_cli_failed"),
        ({"tokens": tokens(account_id=None)}, "token_invalid"),
        ({"tokens": tokens(refresh_token="two words")}, "token_invalid"),
        ({"tokens": None}, "token_invalid"),
        ({"prompt": False, "tokens": tokens()}, "login_cli_failed"),
    ],
)
def test_a_failed_login_stores_nothing(tmp_path: Path, stored: list[Any], options: dict[str, Any], code: str) -> None:
    flow = Flow(tmp_path, program(tmp_path, **options))
    run(flow)
    assert flow.answers[-1] == ({"step": "failed", "code": code}, True)
    assert stored == []
    assert not (tmp_path / "tmp" / "login-request-1").exists()


@pytest.mark.parametrize(
    ("options", "waits", "code"),
    [
        ({"prompt": False, "sleep": 3.0}, {"url_wait": 0.2}, "timeout"),  # no prompt in time
        ({"sleep": 3.0}, {"remaining": 0.2}, "timeout"),  # the person did not confirm in time
        ({"raw": "not json"}, {}, "token_invalid"),  # the program's stored login does not read
        ({"raw": "[1]"}, {}, "token_invalid"),  # nor is it an object
    ],
)
def test_a_login_that_does_not_end_well_in_time_stores_nothing(
    tmp_path: Path, stored: list[Any], options: dict[str, Any], waits: dict[str, float], code: str
) -> None:
    flow = Flow(tmp_path, program(tmp_path, tokens=tokens(), **options), None, **waits)
    run(flow)
    assert flow.answers[-1] == ({"step": "failed", "code": code}, True)
    assert stored == []
    assert not (tmp_path / "tmp" / "login-request-1").exists()


def test_a_program_that_cannot_start_and_a_directory_left_behind_are_reported(
    tmp_path: Path, stored: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil  # noqa: PLC0415

    from agent_runner.login.pty import PtyProcess, SpawnFailed  # noqa: PLC0415

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise SpawnFailed("spawn")

    monkeypatch.setattr(PtyProcess, "spawn", refuse)
    monkeypatch.setattr(shutil, "rmtree", lambda *_args, **_kwargs: None)  # the removal fails
    flow = Flow(tmp_path, program(tmp_path, tokens=tokens()))
    run(flow)
    assert flow.answers == [({"step": "failed", "code": "login_cli_failed"}, True)]
    assert stored == []
    assert "runner.login cleanup_incomplete" in "".join(flow.context.log.lines)


def test_a_missing_program_fails_at_once(tmp_path: Path, stored: list[Any]) -> None:
    flow = Flow(tmp_path, tmp_path / "missing")
    run(flow)
    assert flow.answers == [({"step": "failed", "code": "login_cli_failed"}, True)]
    assert stored == []


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (CredentialUnavailable("key_missing"), "credential_missing"),
        (CredentialUnavailable("refused", "forbidden"), "upstream_error"),
        (CredentialUnavailable("no_address"), "token_invalid"),  # an account without a mail address
        (HubRefusal(403, "forbidden"), "upstream_error"),
        (HubTransportError("hub_unreachable"), "upstream_unreachable"),
    ],
)
def test_a_failed_write_is_answered_with_its_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: list[str], error: Exception, code: str
) -> None:
    async def put(*_args: Any, **_kwargs: Any) -> int:
        raise error

    monkeypatch.setattr(program_records, "store_login", put)
    flow = Flow(tmp_path, program(tmp_path, tokens=tokens()))
    run(flow)
    assert flow.answers[-1] == ({"step": "failed", "code": code}, True)
    assert read == []


def test_a_central_executor_runs_the_login_itself_and_stores_under_ck(
    tmp_path: Path, stored: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`program.login` runs `program_login` like `claude.login`, on a relay-configured central executor
    (`central_models.records.central`) too: the result is the owner's record under `CK`
    (`PUT /v1/device/credentials/{owner}/openai_subscription`), never the central store, which answers `404` for this
    kind; the central `model.login` handler is never reached."""
    from agent_runner.central_models import handlers, records  # noqa: PLC0415

    routed: list[dict[str, Any]] = []

    async def central_login(flow: Any) -> None:
        routed.append(dict(flow.body))

    monkeypatch.setattr(records, "central", lambda _context: True)
    monkeypatch.setattr(handlers, "model_login", central_login)
    flow = Flow(tmp_path, program(tmp_path, tokens=tokens()))
    flow.context.config.relay_url = "https://relay.example/relay/v1"
    flow.context.config.relay_listen = ("127.0.0.1", 9)
    run(flow)
    assert routed == []
    assert flow.answers[-1] == ({"step": "done"}, True)
    [(owner, kind, _body, request_id)] = stored
    assert (owner, kind, request_id) == ("user-1", "openai_subscription", "request-1")


FURTHER = "01a269d0-0000-7000-8000-0000000000f1"
BOX = {
    "imap_host": "imap.example.test",
    "imap_port": 993,
    "imap_user": "team",
    "imap_password": "mailbox-password",
    "email": "team@example.test",
}


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"subscription_id": FURTHER, "name": "Two", "note": "Second"}, (FURTHER, {"name": "Two", "note": "Second"})),
        ({"subscription_id": FURTHER}, (FURTHER, {})),
        ({"name": "Team"}, (None, {"name": "Team"})),
        ({}, (None, {})),
    ],
)
def test_a_login_is_stored_as_the_named_record(
    tmp_path: Path,
    stored: list[Any],
    extra: dict[str, Any],
    expected: tuple[str | None, dict[str, Any]],
) -> None:
    """ADR-1882 as amended on 2026-12-24 and 2026-12-27: `subscription_id`, `name` and `note` of a request, a person's
    and an organization's alike (nothing asks whose it is); without `subscription_id` the login is the primary
    record's, as before. `expected`: the record and its fields."""
    flow = Flow(tmp_path, program(tmp_path, tokens=tokens()), {"kind": "openai_subscription", **extra})
    run(flow)
    assert flow.answers[-1] == ({"step": "done"}, True)
    [(_owner, _kind, body, _request_id)] = stored
    assert (named, {name: body[name] for name in ("name", "note") if name in body}) == ([expected[0]], expected[1])
    assert body["account_id"]


@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize("ended", [True, False])
@pytest.mark.parametrize("address", ["Team@example.test", "other@example.test"])
def test_a_program_that_ends_although_its_page_failed_is_checked_like_the_automations_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: bool, ended: bool, address: str
) -> None:
    """The confirmation went through, but the page after it could not be read. While the program still waits the person
    is asked, and the program may end just then: whoever confirmed, the login is only of the address the request names,
    or without one of the record's account (`same_account`, compared where it is stored)."""
    from agent_runner.login import requests  # noqa: PLC0415

    choices: list[bool] = []

    async def plan(*_args: Any) -> Plan:
        return Plan(Mailbox(host="imap.example.test", user="team", password="mailbox-password"), "team@example.test")

    async def automate(*_args: Any, device: DeviceCode, **_options: Any) -> str:
        while ended and not device.ended():
            await asyncio.sleep(0.01)
        raise AutomationFailed("unknown_page")

    async def store(*_args: Any, same_account: bool, **_options: Any) -> int:
        choices.append(same_account)
        return 1

    monkeypatch.setattr(program_login, "_plan", plan)
    monkeypatch.setattr(requests, "_automate", automate)
    monkeypatch.setattr(slots, "runtime", lambda _context: SimpleNamespace(client=Hub()))
    monkeypatch.setattr(program_records, "store_login", store)
    token = jwt({"exp": EXP, "https://api.openai.com/profile": {"email": address}})
    body: dict[str, Any] = {"kind": "openai_subscription", "mode": "automatic", "extended": True}
    if named:
        body["email"] = "team@example.test"
    flow = Flow(tmp_path, program(tmp_path, tokens=tokens(access_token=token)), body)
    run(flow)
    asked = {"step": "authorize", "url": URL, "user_code": CODE, "automation": "failed", "reason": "unknown_page"}
    last: dict[str, Any] = {"step": "done", **({"email": "team@example.test"} if ended else {})}
    # without a named address the login after the answer reaches the store, which compares it with the record
    stored = address.casefold() == "team@example.test" or not (ended or named)
    if not stored:
        last = {"step": "failed", "code": "token_invalid"}
    assert flow.answers == [*([] if ended else [(asked, False)]), (last, True)]
    assert choices == ([not named] if stored else [])


@pytest.mark.parametrize("named", [True, False])
def test_a_login_the_automation_never_ran_for_is_the_persons_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    """No mailbox or no automation on the device (`disabled`): the person alone confirms, with the account that person
    chooses, so neither the named address nor the record's account decides."""
    choices: list[bool] = []

    async def nothing(*_args: Any) -> None:
        return None

    async def store(*_args: Any, same_account: bool, **_options: Any) -> int:
        choices.append(same_account)
        return 1

    monkeypatch.setattr(program_login, "_plan", nothing)
    monkeypatch.setattr(program_records, "store_login", store)
    token = jwt({"exp": EXP, "https://api.openai.com/profile": {"email": "other@example.test"}})
    body: dict[str, Any] = {"kind": "openai_subscription", "mode": "automatic", "extended": True}
    if named:
        body["email"] = "team@example.test"
    flow = Flow(tmp_path, program(tmp_path, tokens=tokens(access_token=token)), body)
    run(flow)
    asked = {"step": "authorize", "url": URL, "user_code": CODE, "automation": "failed", "reason": "disabled"}
    assert flow.answers == [(asked, False), ({"step": "done"}, True)]
    assert choices == [False]


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "google_subscription"},
        {"kind": "openai_api_key"},
        {"kind": "openai_subscription", "x": 1},
        {},
        {"kind": "openai_subscription", "subscription_id": "not-a-uuid"},
        {"kind": "openai_subscription", "subscription_id": None},
        {"kind": "openai_subscription", "name": ""},
        {"kind": "openai_subscription", "name": "x" * 65},
        {"kind": "openai_subscription", "name": "two\nlines"},
        {"kind": "openai_subscription", "note": "x" * 501},
        {"kind": "openai_subscription", "note": 5},
        {"kind": "openai_subscription", "mode": "by-hand"},
        {"kind": "openai_subscription", "email": "x@example.test"},  # an address is an automatic login's
        {"kind": "openai_subscription", "subscription_id": FURTHER, "mailbox": BOX},  # so is a mailbox
        {"kind": "openai_subscription", "mode": "automatic", "mailbox": BOX},  # which belongs to a named record
        {"kind": "openai_subscription", "mode": "automatic", "subscription_id": FURTHER, "mailbox": {**BOX, "x": 1}},
        {"kind": "openai_subscription", "mode": "automatic", "subscription_id": FURTHER, "mailbox": "box"},
    ],
)
def test_any_other_body_fails_before_the_program_starts(tmp_path: Path, stored: list[Any], body: Any) -> None:
    flow = Flow(tmp_path, program(tmp_path, tokens=tokens()), body)
    run(flow)
    assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
    assert stored == []
    assert not (tmp_path / "tmp").exists()  # the program never started


def test_the_prompt_is_read_below_its_labels() -> None:
    lines = PROMPT.splitlines()
    assert program_login.prompt(lines) == (URL, CODE)
    assert program_login.prompt(lines[:6]) is None  # no code yet
    assert program_login.prompt(["https://elsewhere.example", "ABCD-EFGH"]) is None  # no labels: nothing is guessed
    # a label with nothing of its kind in the three lines below it names nothing; a later one does
    late = [
        program_login.LINK_LABEL,
        "",
        "no address",
        "still none",
        "the code below",
        program_login.LINK_LABEL,
        f"   {URL}",
        program_login.CODE_LABEL,
        "",
        "   not-a-code",
        "x",
        "y",
        program_login.CODE_LABEL,
        f"   {CODE}",
    ]
    assert program_login.prompt(late) == (URL, CODE)


def test_the_record_body_of_a_stored_login() -> None:
    now = 1_000.0
    found = program_login.login_body({"tokens": tokens()}, now)
    assert found is not None
    assert found["expires_at"] == "2100-01-01T00:00:00.000Z"
    plain = program_login.login_body({"tokens": tokens(access_token="opaque-token")}, now)
    assert plain is not None
    assert plain["expires_at"] == time_text(now + program_login.PROGRAM_REFRESH_AGE)
    expired = program_login.login_body({"tokens": tokens(access_token=jwt({"exp": 10}))}, now)
    assert expired is not None
    assert expired["expires_at"] == plain["expires_at"]
    assert program_login.login_body([], now) is None
    assert program_login.login_body({"tokens": tokens(account_id="bad account")}, now) is None
    assert program_login.claims("a.!!!.c") == {}
    assert program_login.claims("only-one-part") == {}
