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
only drives the browser of its mailbox automation - a device-code login has no browser part, so the program's command
runs the same way, never with the device's own home or settings. The root body is `{kind:
"openai_subscription"}`, optionally with the record it logs in (`subscription_id`): a person's own stored one, or one of
the organization, then also with that record's `name` and `note` (ADR-1882 as amended on 2026-12-24 and 2026-12-27,
`_asked`); any other body, and a person's ID that names no record of that person, fails `upstream_error` before anything
starts. `program_login`:

1. **Start.** `config.PROGRAM_LOGIN_ARGV` (fixed in the code, no device setting: `<payload>/host/bin/codex -c
   cli_auth_credentials_store="file" login --device-auth`, the absolute path of the pinned build the installation puts
   on the host, `install.hosttools.ensure_program`; the program's device-code login: openai/codex tag
   `rust-v0.166.0`, `codex-rs/cli/src/main.rs` line 544,
   `codex-rs/login/src/device_code_auth.rs` lines 150-212) runs in a PTY in `$AGENT_RUNNER_HOME/tmp/login-<request
   id>` (0700) with an environment built from scratch (`relay.login_env`) and its own `CODEX_HOME` below it, so no
   other login of the device is read or written. Within `url_wait` it shows the verification address and a one-time
   code (read from the screen below `LINK_LABEL` and `CODE_LABEL`); the answer is `{step: "authorize", url,
   user_code}`. The person confirms there; nothing is typed into the program.
2. **Finish.** The program must end with status 0 before the request expires (less `code_margin`); it then holds its
   tokens in `$CODEX_HOME/auth.json` (`codex-rs/login/src/server.rs` lines 835-890: `tokens.{access_token,
   refresh_token, account_id}`). The record body is `{token, refresh_token, account_id, expires_at, kind:
   "oauth_login"}` (`login_body`): `expires_at` is the access token's `exp`, else the program's own renewal age after
   the login (`PROGRAM_REFRESH_AGE`, `codex-rs/login/src/auth/manager.rs` lines 221 and 3349).
3. **Store.** The body is written as the owner's `openai_subscription` record under the owner's key - the user's
   `CK`, or the organization's credential key for a request naming the organization (`flow.user`) -
   (`credentials.program_records.store_login` with the request: as the record `subscription_id`, without it as
   the one the form without an ID means; lost transports sent again after `RESPOND_DELAYS` like `claude.login`),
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
import json
import os
import re
import shutil
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_runner import config as runner_config
from agent_runner.credentials import addresses, program_records, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.crypto.subaddress import token_address
from agent_runner.identity import ensure_private_dir
from agent_runner.login.pty import PtyProcess, SpawnFailed
from agent_runner.login.relay import URL_POLL, LoginFailed, login_env, options, resolve
from agent_runner.model.provision import ACCOUNT_FIELD, CREDENTIAL_KINDS, OPENAI
from agent_runner.reconcile import wire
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
NAMED = {"name": 64, "note": 500}
"""The fields of a record a login may name, with their longest text (`program.login.request.json`)."""


class Failed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _line(flow: Flow, text: str) -> None:
    flow.context.log.write(f"runner.login {text} request_id={flow.id}\n")
    flow.context.log.flush()


def wanted(body: Mapping[str, Any]) -> tuple[str | None, dict[str, object]]:
    """`(record ID, named fields)` of a root body (module docstring); `ValueError` for any other form."""
    if body.get("kind") != KIND or not set(body) <= {"kind", "subscription_id", *NAMED}:
        raise ValueError("body")
    fields: dict[str, object] = {}
    for name, longest in NAMED.items():
        if name not in body:
            continue
        text = body[name]
        if not isinstance(text, str) or not 1 <= len(text) <= longest or any(ord(c) < 32 for c in text):
            raise ValueError(name)
        fields[name] = text
    if "subscription_id" not in body:
        return None, fields
    try:
        return wire.uuid_text(body["subscription_id"], "subscription_id"), fields
    except wire.ResponseInvalid:
        raise ValueError("subscription_id") from None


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

    async def finish(self, seconds: float, now: float) -> dict[str, Any]:
        """Wait for the person's confirmation (the program's end); the record body (module docstring, step 2)."""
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
        return body

    def close(self) -> None:
        """Kill the program and remove the temporary directory with the program's stored login (idempotent)."""
        if self.process is not None:
            self.process.kill()
            self.process = None
        shutil.rmtree(self.workdir, ignore_errors=True)
        if self.workdir.exists():
            self.left = True


async def _store(flow: Flow, body: dict[str, Any], record_id: str | None = None) -> None:
    try:
        await program_records.store_login(
            flow.context, flow.user, record_id, body, flow.id, delays=RESPOND_DELAYS, sleep=flow.sleep
        )
    except CredentialUnavailable as unavailable:
        _line(flow, f"store_failed reason={unavailable.reason} code={unavailable.code}")
        raise Failed(addresses.failure_code(unavailable.reason)) from None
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


async def _asked(flow: Flow) -> tuple[str | None, dict[str, object]]:
    """`wanted` of the root body once its record is the owner's: a person's request names only the person's own stored
    record and no label; `Failed` for anything else, before the program starts. What an organization's request names
    the hub checked, and the write checks its owner."""
    try:
        record_id, named = wanted(flow.body)
    except ValueError:
        raise Failed("upstream_error") from None
    if (record_id is None and not named) or await program_records.is_org(flow.context, flow.user):
        return record_id, named
    if record_id is None or named:
        raise Failed("upstream_error")
    try:
        found = await subscriptions.fetch(flow.context, record_id, KIND)
    except HubTransportError:
        raise Failed("upstream_unreachable") from None
    except (RecordRefused, HubRefusal):
        raise Failed("upstream_error") from None
    if found is None or found.owner != flow.user:
        raise Failed("upstream_error")
    return record_id, named


async def program_login(flow: Flow) -> None:
    """`program.login {kind: "openai_subscription"}` (module docstring)."""
    try:
        record_id, named = await _asked(flow)
    except Failed as failed:
        await _fail(flow, failed.code)
        return
    context = flow.context
    config = context.config
    opts = options(context)
    argv = runner_config.PROGRAM_LOGIN_ARGV  # fixed in the code, no device setting
    session = ProgramLogin(config.tmp_dir, flow.id, argv, context.host.env.get("PATH", ""))
    try:
        url, code = await session.start(opts.url_wait)
        _line(flow, "started kind=openai_subscription")
        await flow.respond({"step": "authorize", "url": url, "user_code": code})
        body = await session.finish(flow.remaining() - opts.code_margin, time.time())
        body.update(named)
        await _store(flow, body, record_id)
    except LoginFailed as failed:
        await _fail(flow, failed.code)
        return
    except Failed as failed:
        await _fail(flow, failed.code)
        return
    finally:
        session.close()
        if session.left:
            _line(flow, "cleanup_incomplete")
    _line(flow, "done kind=openai_subscription")
    await flow.respond({"step": "done"}, final=True)
