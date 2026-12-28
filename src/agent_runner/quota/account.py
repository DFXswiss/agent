"""The Claude account behind a subscription token (HOT-39, ADR-081 section 8).

The provider's profile endpoint (`profile_url`: the usage URL with its last segment replaced by `profile`) answers
for an OAuth token with the account it belongs to (`{"account": {"uuid": ...}, ...}`). The hub never sees a token, so
whoever holds one - the agent tool before it uploads the local login, the device that measures a subscription - reads
the profile with the same headers as the usage endpoint and names the account to the hub only as `account_ref`: the
lower-case hex SHA-256 of `claude-account:` and the lower-case account UUID. Two records of the same account have the
same reference; the reference reveals neither the provider's account ID nor its address.

`ref_of(document)` is the reference of a profile document, None when the document names no account UUID.
`read_ref(client, usage_url, token)` reads the profile with the runner's HTTP client (`quota.reader`): the reference,
or None for anything else (another status, a malformed document, a transport error). The token is used for this
request only and never logged, stored or put into an error.
`read_address(client, usage_url, token)` reads the account's e-mail address from the same profile, for a login or a
record that does not name it itself (`credentials.addresses`, `quota.addresses`; ADR-1892 section 6e).

The quota pollers (`quota.subscription`, `quota.further`) read the reference once per record version, after a
successful reading, and send it with the windows (`quota.account_ref`) only to a hub whose device state carries
`subscriptions.api >= 3` (`api`); an older hub would refuse the field. Beside it they and the second program's poller
(`quota.program_quota`) name the record version they measured (`naming`), to a hub that takes it (`takes_version`).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

import httpx

from agent_runner.crypto.subaddress import is_address
from agent_runner.quota.reader import ClientFactory, headers

PREFIX = "claude-account:"
API = 3
"""`subscriptions.api` from which the hub accepts `quota.account_ref`."""
REF_RE = re.compile(r"^[0-9a-f]{64}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def api(desired: Mapping[str, Any] | None) -> bool:
    """The hub announces `subscriptions.api >= API` in its device state."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= API


def takes_version(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `quota.record_version` beside `account_ref` (`subscriptions.quota_version` of the device state)."""
    found = None if desired is None else desired.get("subscriptions")
    return isinstance(found, Mapping) and found.get("quota_version") is True


def naming(desired: Mapping[str, Any] | None, ref: str, version: int) -> dict[str, Any]:
    """The fields of a reading that name its account: `ref`, and the version of the record whose token was measured for
    a hub that takes it, so a late reading of a replaced login never names the account of the new version."""
    return {"account_ref": ref, **({"record_version": version} if takes_version(desired) else {})}


def profile_url(usage_url: str) -> str:
    """The profile endpoint beside the usage endpoint."""
    base = usage_url.rstrip("/").rpartition("/")[0]
    return f"{base}/profile"


def account_ref(account_id: str) -> str:
    """The reference of an account UUID (module docstring)."""
    return hashlib.sha256((PREFIX + account_id.lower()).encode("ascii")).hexdigest()


def ref_of(document: object) -> str | None:
    """The reference of the account a profile document names, None without a well-formed account UUID."""
    account = document.get("account") if isinstance(document, dict) else None
    found = account.get("uuid") if isinstance(account, dict) else None
    if not isinstance(found, str) or not _UUID_RE.fullmatch(found.lower()):
        return None
    return account_ref(found)


async def read_ref(client: ClientFactory, usage_url: str, token: str) -> str | None:
    """The reference of the account behind `token` (module docstring), None when it cannot be read."""
    sent = headers(token)
    try:
        async with client() as http:
            response = await http.get(profile_url(usage_url), headers=sent)
    except httpx.HTTPError:
        return None
    finally:
        sent.clear()
    if response.status_code != 200:
        return None
    try:
        return ref_of(response.json())
    except ValueError:
        return None


async def read_address(client: ClientFactory, usage_url: str, token: str) -> tuple[bool, str | None]:
    """Whether the provider told the address of the account behind `token` now, and that address: `(True, None)` for a
    token without the right to the profile (`401`, `403`) and for a profile that names none, `(False, None)` without an
    answer (a transport error, `429`, `5xx`, any other status, a malformed document). A refusal says nothing about the
    login itself: the provider refuses the profile also to setup tokens that work (`quota.need`)."""
    sent = headers(token)
    try:
        async with client() as http:
            response = await http.get(profile_url(usage_url), headers=sent)
    except httpx.HTTPError:
        return False, None
    finally:
        sent.clear()
    if response.status_code in (401, 403):
        return True, None
    if response.status_code != 200:
        return False, None
    try:
        document = response.json()
    except ValueError:
        return False, None
    account = document.get("account") if isinstance(document, dict) else None
    found = account.get("email") if isinstance(account, dict) else None
    return True, str(found) if is_address(found) else None
