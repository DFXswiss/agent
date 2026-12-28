"""What a new login of a subscription keeps from the sealed body it replaces (ADR-1882, amendment of 2026-12-27): the
fields the person set on the record, which no login names itself. Every writer of a login uses it - the device
(`credentials.subscriptions`), and the agent tool, which imports this module without the device's database
(`agent_platform.credentials`); the web client has its twin (`core/credentials/records.ts`). One rule holds for every
kind (ADR-3383): a body holds only the fields its contract names."""

from __future__ import annotations

from collections.abc import Mapping

KEPT = ("name", "note", "use", "own_sessions", "mailbox")
"""Body fields a new login keeps from the record it replaces (`kept_fields`)."""


def kept_fields(previous: Mapping[str, object], fields: Mapping[str, object]) -> dict[str, object]:
    """What a login with `fields` keeps from the body it replaces: `KEPT`, and the account's address while both bodies
    name the same account (`account_id`)."""
    kept = {name: previous[name] for name in KEPT if name in previous}
    account = previous.get("account_id")
    if "email" in previous and account is not None and account == fields.get("account_id"):
        kept["email"] = previous["email"]
    return kept
