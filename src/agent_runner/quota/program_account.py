"""The provider's account behind a login of the second agent program (owner order of 2026-12-27, ADR-081 section 8,
ADR-1882).

The twin of `quota.account` for `openai_subscription`: the hub never sees a token, so whoever holds one names the
account to the hub only as `account_ref`, and the hub compares it with records of the same program alone.

- `ref_of(body)`: the reference of an opened record: the lower-case hex SHA-256 of `openai-account:`, the login's
  account (`account_id`; for a pasted token the one the token names), `:` and the lower-case e-mail address of the
  person who signed in. Both parts are needed: the members of a team share one account ID, and each member has a quota
  of its own. None for a record that names no account or no address, which is then never compared. Nothing is asked of
  the provider: both parts are in the record.
- `address_of(body)`: that address: the one the access token names (`crypto.subaddress.token_address`), else the `email`
  the record keeps (a token that names none, a logged-out login).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping

from agent_runner.crypto.subaddress import is_address, token_address, token_claims

PREFIX = "openai-account:"
AUTH_CLAIM = "https://api.openai.com/auth"
"""The claim of the access token that names the account it is for (`chatgpt_account_id`)."""


def address_of(body: Mapping[str, object]) -> str | None:
    """The address of an opened login (module docstring)."""
    kept = body.get("email")
    return token_address(body.get("token")) or (str(kept) if is_address(kept) else None)


def ref_of(body: Mapping[str, object]) -> str | None:
    """The account's reference of an opened login (module docstring), None without an account or an address."""
    account, address = body.get("account_id"), address_of(body)
    if account is None:  # a token pasted by its owner: the record names no account
        auth = (token_claims(body.get("token")) or {}).get(AUTH_CLAIM)
        account = auth.get("chatgpt_account_id") if isinstance(auth, dict) else None
    if not isinstance(account, str) or not account or address is None:
        return None
    return hashlib.sha256(f"{PREFIX}{account}:{address.lower()}".encode()).hexdigest()
