"""Test kit of the RUN-12 model suites: the credential hub of RUN-09 (`credentials/kit.py`: verified logs, owner
records sealed under `CK`, `GET /v1/device/credentials/...`) under the session kit of RUN-04 (`sessions/kit.py`: fake
guest and VMs, a `SessionEnv` with the real sync runtime), so a session start opens real credential records.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from agent_runner.sessions.service import ATTRIBUTE as SERVICE_ATTRIBUTE
from agent_runner.sessions.service import SessionService

from ..credentials.kit import ALICE, Env, kit_env, make_record
from ..sessions.kit import KEY, Kit, kit

ANTHROPIC = "https://api.anthropic.com"
API_KEY = "test-api-key-APIKEYMARKER-0123456789abcdef"
TOKEN = "test-oauth-token-TOKENMARKER-0123456789abcdef"
MARKERS = ("APIKEYMARKER", "TOKENMARKER", "SECRETMARKER")
FLASH = "deepseek/deepseek-v4.1-flash-1017"
OPUS = "claude-opus-5-5"
__all__ = ["ALICE", "KEY", "Env", "Kit"]


def api_key_body(key: str = API_KEY) -> dict[str, Any]:
    return {"key": key}


def subscription_body(token: str = TOKEN) -> dict[str, Any]:
    return {"token": token, "email": None, "kind": "setup_token"}


SECOND = "codex-app-server"
"""The second agent program (provider family `openai`, owner decision of 2026-12-14)."""
PROGRAM_MODEL = "gpt-5.2-codex"
OPENAI_KEY = "test-program-key-APIKEYMARKER-0123456789abcdef"
OPENAI_TOKEN = "test-program-token-TOKENMARKER-0123456789abcdef"
OPENAI_REFRESH = "test-program-refresh-SECRETMARKER-0123456789abcdef"
OPENAI_ACCOUNT = "acct-test-1"
RECORD_KINDS = {
    None: {"api_key": "anthropic_api_key", "subscription": "claude_subscription"},
    SECOND: {"api_key": "openai_api_key", "subscription": "openai_subscription"},
}
"""Per program (None: the first): the owner's record behind each own access kind."""


def openai_key_body(key: str = OPENAI_KEY) -> dict[str, Any]:
    return {"key": key}


def openai_login_body(token: str = OPENAI_TOKEN, refresh: str = OPENAI_REFRESH) -> dict[str, Any]:
    """The owner's subscription login of the second program (`login.program_login.login_body`)."""
    return {
        "token": token,
        "refresh_token": refresh,
        "account_id": OPENAI_ACCOUNT,
        "expires_at": "2100-01-01T00:00:00.000Z",
        "kind": "oauth_login",
    }


def own_records(env: Env, program: str | None, *, version: int = 1, key: str | None = None) -> None:
    """The owner's records of the program's family at the hub: an API key and a subscription login."""
    kinds = RECORD_KINDS[program]
    if program is None:
        store_record(env, kinds["subscription"], subscription_body(), version=version)
        store_record(env, kinds["api_key"], api_key_body(key or API_KEY), version=version)
    else:
        store_record(env, kinds["subscription"], openai_login_body(), version=version)
        store_record(env, kinds["api_key"], openai_key_body(key or OPENAI_KEY), version=version)


def program_fields(program: str | None) -> dict[str, Any]:
    """The fields of a session's desired state that pin it to the program (none for the first program)."""
    if program is None:
        return {}
    from agent_runner.sessions.desired import Program  # noqa: PLC0415

    found = Program(
        model_id=PROGRAM_MODEL, models_allowed=((PROGRAM_MODEL, 400_000),), permitted_kinds=(), disabled_tools=()
    )
    return {"agent_program": program, "program": found}


def own_secrets(program: str | None) -> tuple[str, ...]:
    return (API_KEY, TOKEN) if program is None else (OPENAI_KEY, OPENAI_TOKEN, OPENAI_REFRESH)


def store_record(
    env: Env,
    kind: str,
    body: Mapping[str, Any],
    *,
    version: int = 1,
    owner: str = ALICE,
    record_id: str | None = None,
) -> None:
    """The owner's credential record at the hub (sealed under `CK` epoch 1 by the owner): another one without
    `record_id`."""
    record = make_record(dict(body), kind=kind, version=version, owner=owner, record_id=record_id)
    env.hub.records[(owner, kind)] = record


@asynccontextmanager
async def model_env(dsn: str, **kwargs: Any) -> AsyncIterator[Env]:
    async with kit_env(dsn, **kwargs) as env:
        env.context.config.model_upstream_anthropic = ANTHROPIC
        await env.add_ck()
        yield env


async def model_kit(env: Env, **kwargs: Any) -> Kit:
    found = await kit(env, **kwargs)  # type: ignore[arg-type]
    return found


def attach(found: Kit, service: SessionService | None = None) -> SessionService:
    """A session service over the kit's env, attached to the daemon context as the session area does."""
    created = service or SessionService(found.session_env)
    setattr(found.env.context, SERVICE_ATTRIBUTE, created)
    return created


def credentials(found: Kit) -> list[tuple[str, dict[str, Any]]]:
    return [value for name, value in found.guest.calls if name == "put_credential"]
