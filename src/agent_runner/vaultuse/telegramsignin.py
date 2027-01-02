"""How a sign-in of the owner's Telegram account ends when Telegram or the connection says no (ADR-904 stage S2b,
ADR-4749 section 4): one mapping for the two places that sign an account in, the agent tool's program on the owner's
computer (`agent_platform.telegramlogin`) and the device request `telegram.signin` (`agent_runner.vaultuse.requests`).

`outcome(error)` answers `(REFUSED, reason)` or `(UNREACHABLE, None)` for an exception of the sign-in client, None for
one that is neither (the caller's own failure):

- Telegram's refusal (`errors.RPCError`): `code` (a wrong or expired code), `password` (a wrong two-step password),
  `phone` (an unknown or banned number), `app` (api_id and api_hash refused), `flood` (Telegram asks to wait) or
  `refused` (anything else);
- the transport (`telegram.TRANSPORT_ERRORS`: a reset, a clean close, a time that ran out): unreachable;
- a transport error code or protocol failure (`telegram.PROTOCOL_ERRORS`): -429 is Telegram asking to wait (`flood`),
  -404 an auth key Telegram does not know (`refused`: sign in again), anything else unreachable.

A reason is a fixed word and never carries what the owner entered or what Telegram answered. This module imports the
client library, so it is imported only where a sign-in runs.
"""

from __future__ import annotations

from telethon import errors

from agent_runner.vaultuse import telegram

REFUSED, UNREACHABLE = "refused", "unreachable"
REFUSALS: tuple[tuple[type[Exception], str], ...] = (
    (errors.PhoneCodeInvalidError, "code"),
    (errors.PhoneCodeExpiredError, "code"),
    (errors.PhoneCodeEmptyError, "code"),
    (errors.PasswordHashInvalidError, "password"),
    (errors.PhoneNumberInvalidError, "phone"),
    (errors.PhoneNumberBannedError, "phone"),
    (errors.PhoneNumberUnoccupiedError, "phone"),
    (errors.ApiIdInvalidError, "app"),
    (errors.ApiIdPublishedFloodError, "app"),
    (errors.FloodWaitError, "flood"),
)
"""Telegram's refusals of a sign-in and the reason each gets (the rest: `refused`)."""


def refusal(error: Exception) -> str:
    """The reason of a refusal of Telegram (`REFUSALS`, else `refused`)."""
    return next((name for kind, name in REFUSALS if isinstance(error, kind)), "refused")


def outcome(error: Exception) -> tuple[str, str | None] | None:
    """How the sign-in ended with this exception of the client (module docstring)."""
    if isinstance(error, errors.RPCError):
        return REFUSED, refusal(error)
    if isinstance(error, telegram.TRANSPORT_ERRORS):
        return UNREACHABLE, None
    if isinstance(error, telegram.PROTOCOL_ERRORS):
        failed = telegram.protocol(error)
        if failed.code == "limit_exceeded":
            return REFUSED, "flood"
        if failed.code == "rights_denied":
            return REFUSED, "refused"
        return UNREACHABLE, None
    return None
