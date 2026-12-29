"""The subscription login of the second agent program (device request `program.login {kind: "openai_subscription"}`;
owner decision of 2026-12-14, ADR-1027 and ADR-538 as amended: the second program's credentials are handled exactly
like the first program's, `claude.login`).

The hub sends `program.login` to the device that runs logins - the central executor where one exists, else a runner
device, as for `claude.login` - and every such device runs it here, a central executor too: the result is always the
owner's record under the owner's key, never a central record (the central store answers `404` for this kind). An
active admin's request may name an organization (`owner` in the sealed body, ADR-1882 as amended on 2026-12-21,
`requests.service.ORG_KINDS`): the hub sends it to a device that holds the organization's credential key, as the
organization's `claude.login` (ADR-1882 amendment of 2026-12-23, `agent_hub.requests.store.org_device`), the request
service checks the
admin and hands the handler the request as the organization's, without `owner` (`Flow.user` is the organization), and
the login is stored as the organization's `openai_subscription` record under the organization's key. `model.login`
stays only the central executor's (`central_models.handlers.model_login`, the held relay-only family). The login
follows the sandbox rule of `claude.login`: the first program's login command runs as a process of the device in a
directory of its own (`login.relay.LoginSession`), and a login VM (`LOGIN_SANDBOX=vm`, `login.requests._sandbox`)
only drives the browser of its mailbox automation, so the program's command
runs the same way, never with the device's own home or settings. The root body is `{kind:
"openai_subscription"}` with the options of `claude.login`, for a person as for an organization (ADR-1882 as amended on
2026-12-24 and 2026-12-27, `wanted`): `mode` (without it `manual`, as every client before 2026-12-27 asks), the record
it logs in (`subscription_id`), that record's `name` and `note`, and for `automatic` `email`, `account`, `extended`,
`vnc` and `mailbox` - the mailbox a new record brings along, kept in the record. Any other body fails `upstream_error`
before anything starts. `program_login`:

1. **Start.** `config.PROGRAM_LOGIN_ARGV` (fixed in the code, no device setting: `<payload>/host/bin/codex -c
   cli_auth_credentials_store="file" login --device-auth`, the absolute path of the pinned build the installation puts
   on the host, `install.hosttools.ensure_program`; the program's device-code login: openai/codex tag
   `rust-v0.166.0`, `codex-rs/cli/src/main.rs` line 544,
   `codex-rs/login/src/device_code_auth.rs` lines 150-212) runs in a PTY in `$AGENT_RUNNER_HOME/tmp/login-<request
   id>` (0700) with an environment built from scratch (`relay.login_env`) and its own `CODEX_HOME` below it, so no
   other login of the device is read or written. Within `url_wait` it shows the verification address and a one-time
   code (read from the screen below `LINK_LABEL` and `CODE_LABEL`); the answer is `{step: "authorize", url,
   user_code}`. The person confirms there; nothing is typed into the program.
2. **Automatic.** With `mode: "automatic"` the platform confirms in the person's place, as an automatic `claude.login`
   (`login.requests`, the same mailbox rule, sandbox, progress, check for humans and VNC offer): `automation.confirm`
   signs in at the address with a code from the mailbox, registers a new account with the person's `account`, enters
   the one-time code and consents, until the program ends. Where it cannot - the automation is switched off, a page is
   not as expected, the account does not allow the one-time code (`device_code_off`: a setting of the account, which
   only its holder or the workspace's admin turns on) - the person gets the address and the code after all: `{step:
   "authorize", url, user_code, automation: "failed", reason?}`, and the login goes on with step 3. When the program
   ended before that answer, the login was confirmed all the same and is the automation's. A login the automation
   finished is stored only for the address it signed in with (`crypto.subaddress.token_address`); its end is `{step:
   "done", email}`. Every automatic login, also one that ends after that answer, is stored only for the address the
   request names, and without one only over a login of the same account (`program_account.other_account`), else
   `token_invalid`: another account needs a manual login or that address. Without `subscription_id` it signs in with
   the address and the own mailbox of the owner's primary record as well; where that record had a login of an address
   nobody knows and holds no mailbox, it ends `credential_missing` instead of using the general mailbox.
3. **Finish.** The program must end with status 0 before the request expires (less `code_margin`); it then holds its
   tokens in `$CODEX_HOME/auth.json` (`codex-rs/login/src/server.rs` lines 835-890: `tokens.{access_token,
   refresh_token, account_id}`). The record body is `{token, refresh_token, account_id, expires_at, kind:
   "oauth_login"}` and `email`, the address the access token names, when it names one (`login_body`): `expires_at` is
   the access token's `exp`, else the program's own renewal age after the login (`PROGRAM_REFRESH_AGE`,
   `codex-rs/login/src/auth/manager.rs` lines 221 and 3349).
4. **Store.** The body is written as the owner's `openai_subscription` record under the owner's key - the user's
   `CK`, or the organization's credential key for a request naming the organization (`flow.user`) -
   (`credentials.program_records.store_login` with the request: as the record `subscription_id`, a further one or the
   primary one, without it as the primary one; lost transports sent again after `RESPOND_DELAYS` like `claude.login`),
   then `{step: "done"}`. The account's mail address the access token names is stored in the same step, in the record
   and sealed beside it (ADR-1892 section 6e, `credentials.addresses`); a login that names none is not stored.

Failures end with `{step: "failed", code}`: `timeout` (no address in time, or no end of the program before the request
expires), `login_cli_failed` (cannot start, ends early or with a failure), `token_invalid` (no usable tokens, or an
account without a mail address), `credential_missing` (no `CK` on this device), `upstream_error`,
`upstream_unreachable`. The temporary directory is removed on every path. The address, the code and the tokens are
never logged.

The token never reaches the session's VM: the runner provisions it to the guest gateway, which injects it
(`model.provision`); the refresh token never leaves the record (`quota.program_renewal`).
"""

from __future__ import annotations

import base64
import dataclasses
import json
import os
import re
import shutil
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_runner import config as runner_config
from agent_runner.credentials import program_records
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.crypto.subaddress import token_address
from agent_runner.identity import ensure_private_dir
from agent_runner.login.automation import AutomationFailed, DeviceCode, Plan, mailbox_fields
from agent_runner.login.pty import PtyProcess, SpawnFailed
from agent_runner.login.relay import URL_POLL, LoginFailed, LoginOptions, login_env, options, resolve
from agent_runner.model.provision import ACCOUNT_FIELD, CREDENTIAL_KINDS, OPENAI
from agent_runner.requests.service import RESPOND_DELAYS, Flow
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = CREDENTIAL_KINDS[OPENAI]["subscription"]
RECORD_KIND = "oauth_login"
LINK_LABEL = "Open this link"
CODE_LABEL = "one-time code"
"""The labels of the program's device-code prompt (`device_code_auth.rs` lines 152-156 of the pinned tag)."""
URL_RE = re.compile(r"https://[!-~]{1,2000}")
CODE_RE = re.compile(r"\b[A-Z0-9]{3,12}(?:-[A-Z0-9]{3,12}){0,3}\b")
TOKEN_RE = re.compile(r"^[!-~]{1,16384}$")
ACCOUNT_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
PROGRAM_REFRESH_AGE = 8 * 86400
"""The age at which the pinned program renews its own login (`TOKEN_REFRESH_INTERVAL`, 8 days): the expiry assumed for
an access token without `exp`."""
AUTH_FILE = "auth.json"
KEPT = ("name", "note", "mailbox")
"""The fields of a root body the record takes over (`program.login.request.json`)."""


class Failed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _line(flow: Flow, text: str) -> None:
    flow.context.log.write(f"runner.login {text} request_id={flow.id}\n")
    flow.context.log.flush()


def wanted(body: Mapping[str, Any]) -> dict[str, object]:
    """The fields of a root body beside `kind` (module docstring); `Failed("upstream_error")` for any other form."""
    from agent_runner.login import requests  # noqa: PLC0415 - it registers this module's handler

    fields: dict[str, object] = {name: value for name, value in body.items() if name != "kind"}
    if body.get("kind") != KIND or ("subscription_id" in body and body["subscription_id"] is None):
        raise Failed("upstream_error")
    if "email" in fields and fields.get("mode") != "automatic":
        raise Failed("upstream_error")  # a person signs in at the provider, and the token names the address
    return requests._target({"mode": "manual", **fields})  # the options of `claude.login`, checked alike


def prompt(lines: list[str]) -> tuple[str, str] | None:
    """`(address, code)` of the program's device-code prompt once both are on the screen, else None."""
    url = code = None
    for index, line in enumerate(lines):
        if url is None and LINK_LABEL in line:
            for later in lines[index + 1 : index + 4]:
                found = URL_RE.search(later)
                if found is not None:
                    url = found.group(0)
                    break
        if code is None and CODE_LABEL in line:
            for later in lines[index + 1 : index + 4]:
                found = CODE_RE.search(later.strip())
                if found is not None:
                    code = found.group(0)
                    break
    return None if url is None or code is None else (url, code)


def claims(token: str) -> dict[str, Any]:
    """The payload of a JWT without checking it (only its `exp` is read, for the time of the renewal)."""
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    try:
        data = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def login_body(stored: object, now: float) -> dict[str, Any] | None:
    """The record body of the program's stored login (module docstring, step 2), None when it holds no usable tokens."""
    tokens = stored.get("tokens") if isinstance(stored, dict) else None
    if not isinstance(tokens, dict):
        return None
    token, refresh, account = tokens.get("access_token"), tokens.get("refresh_token"), tokens.get("account_id")
    if not all(isinstance(value, str) and TOKEN_RE.fullmatch(value) for value in (token, refresh)):
        return None
    if not isinstance(account, str) or not ACCOUNT_RE.fullmatch(account):
        return None
    assert isinstance(token, str)
    expiry = claims(token).get("exp")
    if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or expiry <= now:
        expiry = now + PROGRAM_REFRESH_AGE
    address = token_address(token)  # the record names its account from its first login on (ADR-1892 section 6c)
    return {
        "token": token,
        "refresh_token": refresh,
        ACCOUNT_FIELD: account,
        "expires_at": time_text(float(expiry)),
        "kind": RECORD_KIND,
        **({} if address is None else {"email": address}),
    }


class ProgramLogin:
    """One run of the program's device-code login (module docstring)."""

    def __init__(self, tmp_dir: Path, request_id: str, argv: tuple[str, ...], search_path: str) -> None:
        self.tmp_dir = tmp_dir
        self.workdir = tmp_dir / f"login-{request_id}"
        self.argv = argv
        self.search_path = search_path
        self.process: PtyProcess | None = None
        self.left = False

    @property
    def home(self) -> Path:
        """The program's `CODEX_HOME` of this login."""
        return self.workdir / "codex"

    async def start(self, seconds: float) -> tuple[str, str]:
        """Start the program; the verification address and the one-time code."""
        ensure_private_dir(self.tmp_dir)
        os.mkdir(self.workdir, 0o700)
        for sub in ("home", "config", "tmp", "codex"):
            os.mkdir(self.workdir / sub, 0o700)
        argv = resolve(self.argv, self.search_path)
        env = {**login_env(self.workdir, argv[0]), "CODEX_HOME": str(self.home)}
        env.pop("BROWSER", None)  # the device-code login opens no browser
        try:
            self.process = PtyProcess.spawn(argv, env, self.workdir)
        except SpawnFailed:
            raise LoginFailed("login_cli_failed") from None
        process = self.process
        deadline = process.loop.time() + seconds
        while True:
            found = prompt(process.screen.lines())
            if found is not None:
                return found
            if process.eof or not process.running():
                raise LoginFailed("login_cli_failed")
            remaining = deadline - process.loop.time()
            if remaining <= 0:
                raise LoginFailed("timeout")
            await process.wait_change(min(remaining, URL_POLL))  # the first program's login looks as often

    def ended(self) -> bool:
        """The program has ended (its confirmation is through, or it gave up)."""
        return self.process is None or self.process.eof or not self.process.running()

    async def finish(self, seconds: float, now: float, email: str | None = None) -> dict[str, Any]:
        """Wait for the confirmation (the program's end); the record body (module docstring, step 3). With `email` - the
        address the automation signed in with or the request names - a login of no or another address is
        `token_invalid`."""
        process = self.process
        assert process is not None
        if not await process.wait_eof(max(seconds, 0.0)):
            raise LoginFailed("timeout")
        if await process.reap() != 0:
            raise LoginFailed("login_cli_failed")
        try:
            stored = json.loads((self.home / AUTH_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise LoginFailed("token_invalid") from None
        body = login_body(stored, now)
        if isinstance(stored, dict):
            stored.clear()
        if body is None:
            raise LoginFailed("token_invalid")
        if email is not None and str(body.get("email", "")).casefold() != email.casefold():
            body.clear()
            raise LoginFailed("token_invalid")
        return body

    def close(self) -> None:
        """Kill the program and remove the temporary directory with the program's stored login (idempotent)."""
        if self.process is not None:
            self.process.kill()
            self.process = None
        shutil.rmtree(self.workdir, ignore_errors=True)
        if self.workdir.exists():
            self.left = True


async def _store(flow: Flow, body: dict[str, Any], record_id: str | None, *, same_account: bool) -> None:
    from agent_runner.login import requests  # noqa: PLC0415 - it registers this module's handler

    try:
        await program_records.store_login(
            flow.context,
            flow.user,
            record_id,
            body,
            flow.id,
            same_account=same_account,
            delays=RESPOND_DELAYS,
            sleep=flow.sleep,
        )
    except CredentialUnavailable as unavailable:
        _line(flow, f"store_failed reason={unavailable.reason} code={unavailable.code}")
        raise Failed(requests.store_code(unavailable)) from None
    except HubRefusal as refusal:
        _line(flow, f"store_failed reason=refused code={refusal.code}")
        raise Failed("upstream_error") from None
    except HubTransportError as error:
        _line(flow, f"store_failed {error.describe()}")
        raise Failed("upstream_unreachable") from None
    finally:
        body.clear()
    from agent_runner.quota import after_login  # noqa: PLC0415 - the quota task imports this area

    after_login.soon(flow.context, flow.user)


async def _fail(flow: Flow, code: str) -> None:
    _line(flow, f"failed code={code}")
    await flow.respond({"step": "failed", "code": code}, final=True)


async def _plan(flow: Flow, target: Mapping[str, object]) -> Plan | None:
    """The plan of an `automatic` login (`requests._plan`: the mailbox of the request, else the record's own - without
    an ID the owner's primary record's -, else the owner's single one), None when the automation is switched off."""
    from agent_runner.login import requests  # noqa: PLC0415 - it registers this module's handler

    record_id, kind = target.get("subscription_id"), str(flow.body["kind"])
    stored = await requests._stored(flow, record_id, kind, primary_too=True)
    box = target.get("mailbox")
    if isinstance(box, dict):
        known = requests.Stored(None, None) if stored is None else stored
        stored = dataclasses.replace(known, mailbox=mailbox_fields(box))
    return await requests._plan(flow, target, stored)


async def _confirm(
    flow: Flow,
    login: ProgramLogin,
    shown: tuple[str, str],
    plan: Plan,
    *,
    opts: LoginOptions,
    target: Mapping[str, object],
) -> str | None:
    """Let the automation confirm the login (module docstring, step 2); None, or the reason why the person must."""
    from agent_runner.login import requests  # noqa: PLC0415 - it registers this module's handler

    url, code = shown
    try:
        await requests._automate(
            flow,
            url,
            plan,
            opts,
            login.workdir,
            extended=target.get("extended") is True,
            vnc=target.get("vnc") is True,
            device=DeviceCode(code, login.ended),
        )
    except AutomationFailed as failed:
        _line(flow, f"automation_failed reason={failed.reason}")
        # a program that ended by itself was confirmed: its login is the automation's, for the address it signed in with
        return None if login.ended() else failed.answer
    return None


async def _login(flow: Flow, login: ProgramLogin, target: Mapping[str, object], opts: LoginOptions) -> str | None:
    """The login of a checked root body; the address the automation signed in with, None when a person confirmed."""
    automatic = flow.body.get("mode") == "automatic"
    plan = await _plan(flow, target) if automatic else None
    shown = await login.start(opts.url_wait)
    _line(flow, f"started kind={flow.body['kind']}" + (" mode=automatic" if automatic else ""))
    reason = None if plan is None else await _confirm(flow, login, shown, plan, opts=opts, target=target)
    if plan is None and automatic:
        _line(flow, "automation_failed reason=disabled")
        reason = "disabled"
    email = plan.email if plan is not None and reason is None else None
    if email is None:
        answer: dict[str, object] = {"step": "authorize", "url": shown[0], "user_code": shown[1]}
        if automatic:
            answer["automation"] = "failed"
            if target.get("extended") is True and reason is not None:
                answer["reason"] = reason
        await flow.respond(answer)
    # once the automation ran, nobody can tell the person's confirmation from one of its own that ended late, so that
    # login is checked either way: against the address the request names, else the record's account; without it the
    # person alone confirmed, whose account counts as in a manual login
    ran = plan is not None
    named = target.get("email") if ran else None
    address = email if email is not None or named is None else str(named)
    body = await login.finish(flow.remaining() - opts.code_margin, time.time(), address)
    body.update({name: target[name] for name in KEPT if name in target})
    record_id = None if target.get("subscription_id") is None else str(target["subscription_id"])
    await _store(flow, body, record_id, same_account=ran and named is None)
    return email


async def program_login(flow: Flow) -> None:
    """`program.login {kind: "openai_subscription"}` (module docstring)."""
    try:
        target = wanted(flow.body)
    except Failed as failed:
        await _fail(flow, failed.code)
        return
    context = flow.context
    argv = runner_config.PROGRAM_LOGIN_ARGV  # fixed in the code, no device setting
    login = ProgramLogin(context.config.tmp_dir, flow.id, argv, context.host.env.get("PATH", ""))
    try:
        email = await _login(flow, login, target, options(context))
    except (LoginFailed, Failed) as failed:
        await _fail(flow, failed.code)
        return
    finally:
        login.close()
        if login.left:
            _line(flow, "cleanup_incomplete")
    _line(flow, "done kind=openai_subscription")
    await flow.respond({"step": "done"} if email is None else {"step": "done", "email": email}, final=True)
