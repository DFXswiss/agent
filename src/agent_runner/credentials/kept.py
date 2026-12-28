"""What a new login of a subscription keeps from the sealed body it replaces (ADR-1882, amendment of 2026-12-27): the
fields the person set on the record, which no login names itself. Every writer of a login uses it - the device
(`credentials.subscriptions`), and the agent tool, which imports this module without the device's database
(`agent_platform.credentials`); the web client has its twin (`core/credentials/records.ts`)."""

from __future__ import annotations

from collections.abc import Mapping

KIND = "claude_subscription"
PROGRAM_KIND = "openai_subscription"
"""The second agent program's subscription kind."""
KEPT = {
    KIND: ("name", "note", "use", "own_sessions", "mailbox"),
    PROGRAM_KIND: ("name", "note", "use", "own_sessions"),
}
"""Body fields a new login keeps from the record it replaces, by kind (`kept_fields`)."""


def kept_fields(kind: str, previous: Mapping[str, object], fields: Mapping[str, object]) -> dict[str, object]:
    """What a login with `fields` keeps from the body it replaces: `KEPT`, and for the second program the account's
    address while the login is of the same account."""
    kept = {name: previous[name] for name in KEPT[kind] if name in previous}
    account = previous.get("account_id")
    if kind == PROGRAM_KIND and "email" in previous and account is not None and account == fields.get("account_id"):
        kept["email"] = previous["email"]
    return kept
