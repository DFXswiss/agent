"""The provider's account behind a login of the second agent program (owner order of 2026-12-27, ADR-081 section 8,
ADR-1882).

The twin of `quota.account` for `openai_subscription`: the hub never sees a token, so whoever holds one names the
account to the hub only as `account_ref`, and the hub compares it with records of the same program alone.

- `ref_of(body)`: the reference of an opened record: the lower-case hex SHA-256 of `openai-account:`, the login's
  account (`account_id`; for a pasted token the one the token names), `:` and the lower-case e-mail address of the
  person who signed in. Both parts are needed: the members of a team share one account ID, and each member has a quota
  of its own. None for a record that names no account or no address, which is then never compared. Nothing is asked of
  the provider: both parts are in the record.
- `account_of(body)`: that account ID alone, which the clients that open two records compare as well
  (`agent_platform.orgsubs`).
- `address_of(body)`: that address: the one the access token names (`token_address`), else the `email` the record keeps
  (a token that names none, a logged-out login).
- `token_address(token)`: the address in the payload of the token, a JWT that is only read - the record holding it was
  verified and opened before.
- `plan_of(body)`: the plan the access token names (`chatgpt_plan_type` of `AUTH_CLAIM`), as the provider writes it
  (`plus`, `pro`, `team`; the list is open). It is the plan as of the token's last renewal. None for a record whose
  token names none.

These hold for a record of either program (the first one's token names nothing, its record keeps the `email`), and so
do the two checks before the platform itself writes a login over a record, without a person who chose the account
(`login.unattended`, an automatic login of `login.requests` and `login.program_login`):

- `was_logged_in(body)`: the record holds a login or held one. Where such a record names no address, nobody can say
  which account it is of, so only its own mailbox may sign it in, never the owner's general one.
- `other_account(previous, fields)`: the new login is of another account than the record's former one: another address
  than a known one, or another account ID. Such a login is never stored over it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from agent_runner.crypto.subaddress import is_address

PREFIX = "openai-account:"
AUTH_CLAIM = "https://api.openai.com/auth"
"""The claim of the access token that names the account it is for (`chatgpt_account_id`) and its plan
(`chatgpt_plan_type`)."""
PROFILE_CLAIM = "https://api.openai.com/profile"
"""The claim of the access token that names the account's profile (`PROFILE_CLAIM` of the web)."""
TOKEN_PART_MAX = 16384
PLAN = re.compile(r"[!-~]{1,64}")
"""The form of a plan's name; anything else names none."""


def claims(token: object) -> dict[str, Any] | None:
    """The claims in the payload of a JWT, only read; None for a token that is no JWT or whose payload cannot be
    decoded."""
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or len(parts[1]) > TOKEN_PART_MAX:
        return None
    try:
        payload = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        found = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def token_address(token: object) -> str | None:
    """The address the access token names (`tokenAddress` of the web): its `PROFILE_CLAIM`.`email`, else a plain `email`
    claim; None for a token that is no JWT or names no address in the form of the record."""
    found = claims(token)
    if found is None:
        return None
    profile = found.get(PROFILE_CLAIM)
    email = profile.get("email") if isinstance(profile, dict) else None
    if not is_address(email):
        email = found.get("email")
    return str(email) if is_address(email) else None


def address_of(body: Mapping[str, object]) -> str | None:
    """The address of an opened login (module docstring)."""
    kept = body.get("email")
    return token_address(body.get("token")) or (str(kept) if is_address(kept) else None)


def _named(body: Mapping[str, object], name: str) -> object:
    """What the access token of an opened login says about its account (`AUTH_CLAIM`), None when it says nothing."""
    auth = (claims(body.get("token")) or {}).get(AUTH_CLAIM)
    return auth.get(name) if isinstance(auth, dict) else None


def plan_of(body: Mapping[str, object]) -> str | None:
    """The plan of an opened login (module docstring)."""
    plan = _named(body, "chatgpt_plan_type")
    return plan if isinstance(plan, str) and PLAN.fullmatch(plan) else None


def account_of(body: Mapping[str, object]) -> str | None:
    """The account ID of an opened login (module docstring), None for one that names none."""
    account = body.get("account_id")
    if account is None:  # a token pasted by its owner: the record names no account
        account = _named(body, "chatgpt_account_id")
    return account if isinstance(account, str) and account else None


def was_logged_in(body: Mapping[str, object]) -> bool:
    """The record holds a login or held one (module docstring); not one written before its first login."""
    return any(body.get(name) is not None for name in ("token", "refresh_token", "account_id", "relogin"))


def other_account(previous: Mapping[str, object], fields: Mapping[str, object]) -> bool:
    """The login `fields` is of another account than the one the record `previous` held (module docstring)."""
    address, account, new = address_of(previous), account_of(previous), account_of(fields)
    if address is not None and address.casefold() != (address_of(fields) or "").casefold():
        return True
    return account is not None and new is not None and account != new


def ref_of(body: Mapping[str, object]) -> str | None:
    """The account's reference of an opened login (module docstring), None without an account or an address."""
    account, address = account_of(body), address_of(body)
    if account is None or address is None:
        return None
    return hashlib.sha256(f"{PREFIX}{account}:{address.lower()}".encode()).hexdigest()
