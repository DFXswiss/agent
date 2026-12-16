"""Revoke at GitHub what "GitHub trennen" deletes (KOR-40; 03-api.md section 4.8, ADR-015).

When the user disconnects GitHub, the hub deletes the `github` credential record and the devices purge their cached
copy (`credentials.cache.fetch`: `404`). Just before the purge this module gets the decrypted body
(`cache.subscribe_before_purge`) and revokes its token at GitHub with the unauthenticated credential revocation
(`POST /credentials/revoke {"credentials": [token]}`, answered `202`) - but only a token this device minted itself
through the device flow (`remember`, table `runner.github_minted`: owner and SHA-256 of the token, never the token),
and only while this device is still an eligible reader of the owner's credential key in the verified logs (a device
that lost its eligibility also gets `404` and purges, but the user did not disconnect). Never revoked:

* the operator's token (ADR-053), which approved users share: it is stored by the operator path, which remembers
  nothing; on a platform device a token equal to the operator's current token is skipped as well;
* a token the user transferred from elsewhere (for example the GitHub CLI's token): revoking it would sign the user
  out there;
* nothing of a body in the App form (ADR-681): it holds no long-lived token, its installation tokens expire within an
  hour, and the App's key is revoked by an admin at GitHub (`reason=app`).

The outcome is a fact line `github_revoke outcome=<revoked|skipped|failed> reason=<...>`; the token is never logged.
A failure changes nothing else: the record is purged anyway, and the remembered hash is forgotten.

Hand-over to the central executor (ADR-538 section 6, step P4; `agent_runner.central.minted`): a runner device of the
platform hands every remembered hash (`minted`) sealed to the central executors and forgets it once one of them kept
it (`drop_digest`); a central executor notes every hash handed to it (`keep_digest`), so a disconnect of the owner
revokes the token there exactly as above.
"""

from __future__ import annotations

import hashlib
from typing import Any

from agent_runner.credentials import cache
from agent_runner.github import app, operator
from agent_runner.github.client import GitHubError, settings_for
from agent_runner.orgs.db import session

PATH = "/credentials/revoke"
KIND = "github"
ATTRIBUTE = "github_revoke_subscribed"


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.github {text}\n")
    context.log.flush()


async def _operator_token(context: Any) -> str | None:
    path = context.config.operator_github_token_file
    if path is None:
        return None
    try:
        return await operator.token(path, operator.state_for(context), lambda text: _line(context, text))
    except operator.Unusable:
        return None


def digest(token: str) -> str:
    """The SHA-256 of a token as `runner.github_minted` keeps it (also how a central executor finds a handed token's
    record, `agent_runner.central.minted`)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def remember(context: Any, owner: str, token: str) -> None:
    """Note that this device minted `token` for `owner` through the device flow."""
    async with session(context.pool) as conn:
        await conn.execute(
            "INSERT INTO runner.github_minted (owner_id, token_sha256) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (owner, digest(token)),
        )


async def minted(context: Any) -> list[tuple[str, str]]:
    """Every remembered token as `(owner, SHA-256)`, by owner and hash: the rows a runner device hands to the central
    executors (`agent_runner.central.minted`, ADR-538 step P4)."""
    async with session(context.pool) as conn:
        cur = await conn.execute(
            "SELECT owner_id::text, token_sha256 FROM runner.github_minted ORDER BY owner_id, token_sha256"
        )
        rows = await cur.fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


async def keep_digest(context: Any, owner: str, digest: str) -> None:
    """Note the SHA-256 of a token a runner device minted and handed to this central executor (ADR-538 step P4): a
    disconnect of the owner then revokes it here like a token this device minted itself."""
    async with session(context.pool) as conn:
        await conn.execute(
            "INSERT INTO runner.github_minted (owner_id, token_sha256) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (owner, digest),
        )


async def drop_digest(context: Any, owner: str, digest: str) -> bool:
    """Forget a remembered token by its hash once a central executor kept it (ADR-538 step P4); True when it was
    remembered."""
    async with session(context.pool) as conn:
        cur = await conn.execute(
            "DELETE FROM runner.github_minted WHERE owner_id = %s AND token_sha256 = %s", (owner, digest)
        )
    return cur.rowcount > 0


async def _forget(context: Any, owner: str, token: str) -> bool:
    """Forget a minted token; True when this device had minted it."""
    async with session(context.pool) as conn:
        cur = await conn.execute(
            "DELETE FROM runner.github_minted WHERE owner_id = %s AND token_sha256 = %s", (owner, digest(token))
        )
    return cur.rowcount > 0


async def _skipped(context: Any, owner: str, body: dict[str, Any]) -> str | None:
    """Why the body's token is not revoked (module docstring), None when it is; a minted token is forgotten here."""
    if app.is_app(body):  # a GitHub App holds no token of its own; an admin revokes its key at GitHub (ADR-681)
        return "app"
    token = body.get("token")
    if not isinstance(token, str) or not await _forget(context, owner, token):
        return "not_minted"
    if not cache.eligible(context, owner):
        return "not_eligible"
    if token == await _operator_token(context):
        return "operator"
    return None


async def revoke(context: Any, owner: str, kind: str, body: dict[str, Any]) -> str:
    """Revoke the token of a purged `github` record (module docstring); the outcome."""
    if kind != KIND:
        return "ignored"
    token = body.get("token")
    reason = await _skipped(context, owner, body)
    if reason is not None:
        _line(context, f"github_revoke outcome=skipped reason={reason} owner={owner}")
        return "skipped"
    try:
        async with settings_for(context).client(None) as client:
            await client.request("POST", PATH, body={"credentials": [token]})
    except GitHubError as error:
        _line(context, f"github_revoke outcome=failed reason={error.kind} owner={owner}")
        return "failed"
    _line(context, f"github_revoke outcome=revoked owner={owner}")
    return "revoked"


def subscribe(context: Any) -> None:
    """Register the revocation once per daemon."""
    if getattr(context, ATTRIBUTE, False):
        return

    async def listener(owner: str, kind: str, body: dict[str, Any]) -> None:
        await revoke(context, owner, kind, body)

    cache.subscribe_before_purge(context, frozenset({KIND}), listener)
    setattr(context, ATTRIBUTE, True)
