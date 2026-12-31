"""Model-access records that only the central executor opens (ADR-1027; ADR-538 sections 1 to 4, rule E-62): the API
key and the subscription login of the provider family `google`. Twin of `web/src/core/credentials/central.ts` and of
the section "Further model access" of the page "Model access"
(`web/src/ui/settings/sections/credentials/ModelAccess.tsx`), the client of `agent_hub.model_credentials.routes`.

The second agent program's family `openai` is no part of it any more (the owner decision of 2026-12-14): its key and
its subscription login are owner records under `CK` (`credentials set-api-key --family openai`, `credentials
set-subscription --family openai`, `agent_platform.credentials`), and the hub takes no write of them here (`404`). A
row of that family stored here before is still listed and removable, so `list` and `remove` keep every kind.

- `credentials provider list`: `GET /v1/me/model-credentials`: per stored kind its version, times and whether a central
  executor can use it now (`usable`), and the number of central executors; never a key - such a record is sealed to
  the central executors only, so this tool cannot open it either.
- `credentials provider set --kind google_api_key`: the key from stdin (never on the command line),
  sealed to the device key of every central executor the hub lists (`agent_runner.crypto.central_credential.seal`), each
  verified first like the web client does it (zero trust): the central certificate's root signature under the pinned
  platform root key, a valid `device_certify` of the verified platform log made at or before the certificate's `seq`,
  and the X25519 key of that certification equal to the one the hub sent - the record is sealed to the log's key. One
  that fails is `hub_refused` with `device_not_assigned`, none at all `no_device` with `central_unavailable` (nothing
  is sealed). `PUT /v1/me/model-credentials/{kind}` with `expected_version`, signed by this agent (the hub's author of
  a write of the user, ADR-082); an update keeps the listed record ID; `409 version_conflict` and `conflict`
  (`recipients_stale`: the central executors changed) are retried once with a fresh list. A subscription login is not
  offered here, as in the web client (ADR-1027 section 12 b and c).
- `credentials provider remove --kind`: `DELETE /v1/me/model-credentials/{kind}` (the hub hides the record, E-66; `404`
  counts as done); every kind, also a kept row of the family `openai`.
- `credentials provider check --kind google_api_key|google_subscription`: the device request `model.check {kind}` to
  the central executor the hub prefers for the purpose `model_access` - never a runner device; without one
  `no_device` with `central_unavailable`. `--request` continues an earlier check, `--wait` as `credentials check`.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, cast

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.credentials import ReadFirst
from agent_platform.devicereq import finish, preferred_device, resume, submit, wait
from agent_platform.errors import PlatformError
from agent_runner.crypto import central, central_credential
from agent_runner.crypto.encoding import b64u_decode, body_json, format_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7

KINDS = tuple(sorted(central_credential.KINDS))
"""The kinds of `contracts/common.json` `model_credential_kind`: listed and removed (also a kept row of `openai`)."""
CHECK_KINDS = (central_credential.GOOGLE_API_KEY, central_credential.GOOGLE_SUBSCRIPTION)
"""The kinds the central executor checks: the family `google`, whose records the hub still takes here."""
API_KEY_KINDS = (central_credential.GOOGLE_API_KEY,)
"""The kinds this tool stores: the API key of `google`; a subscription login is not offered, and the second program's
key is an owner record under `CK` (module docstring)."""
KEY_RE = re.compile(r"[!-~]{1,4096}")
"""An API key as the web client takes it (`KEY_RE` of `core/credentials/central.ts`)."""
CHECK_KIND = "model.check"
PURPOSE = "model_access"
"""The purpose of `GET /v1/me/devices` for the central executor of a model check (`agent_hub.requests.purposes`)."""
CENTRAL_UNAVAILABLE = "central_unavailable"
DEVICE_NOT_ASSIGNED = "device_not_assigned"
RETRIED = ("version_conflict", "conflict")
DEFAULT_WAIT_S = 60
LIST_PATH = "/v1/me/model-credentials"


def _rows(answer: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """The list `name` of an answer whose every item is an object, else `response_invalid` (nothing is left out)."""
    items = answer.get(name)
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise unverified("response_invalid")
    return items


def _credential(item: dict[str, Any]) -> bool:
    """An item of `credentials` as the web client's `isListed` takes it."""
    version = item.get("version")
    return (
        isinstance(item.get("id"), str)
        and item.get("kind") in KINDS
        and isinstance(version, int)
        and not isinstance(version, bool)
        and version >= 1
        and isinstance(item.get("usable"), bool)
    )


def _executor(item: dict[str, Any]) -> bool:
    """An item of `executors` as the web client's `isListedExecutor` takes it: `device` and `kem` texts and a
    `certificate` object (verified later, `executor_key`)."""
    return (
        isinstance(item.get("device"), str)
        and isinstance(item.get("kem"), str)
        and isinstance(item.get("certificate"), dict)
    )


def listed(account: Account) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`(credentials, executors)` of `GET /v1/me/model-credentials`; `response_invalid` for a malformed answer (the
    web client's `unavailable`): a list missing or not a list, or any item of it not of its shape."""
    answer = account.call("GET", LIST_PATH)
    credentials, executors = _rows(answer, "credentials"), _rows(answer, "executors")
    if not all(_credential(item) for item in credentials) or not all(_executor(item) for item in executors):
        raise unverified("response_invalid")
    return credentials, executors


def model_list(account: Account) -> dict[str, Any]:
    """`credentials provider list` (module docstring): the metadata the hub holds, never a key."""
    credentials, executors = listed(account)
    rows = [
        {
            "kind": item["kind"],
            "version": item["version"],
            "usable": item["usable"],
            "created_at": item.get("created_at"),
            "updated_at": item.get("updated_at"),
        }
        for item in credentials
    ]
    return {"credentials": sorted(rows, key=lambda row: str(row["kind"])), "central_executors": len(executors)}


def executor_key(account: Account, item: dict[str, Any]) -> bytes:
    """The verified X25519 key of one listed central executor (module docstring), else `device_not_assigned`."""
    device, kem = item.get("device"), item.get("kem")
    platform = account.platform()  # the platform log verified against the pinned root key (`platform_root`)
    try:
        body = central.verify_certificate(b64u_decode(account.platform_root, 32), item.get("certificate"))
    except CryptoError:
        raise unverified(DEVICE_NOT_ASSIGNED) from None
    since = platform.devices.get(str(device))
    found = None if since is None else platform.certification(since)
    if (
        body["device"] != device
        or found is None
        or not platform.valid(found.seq)
        or found.seq > cast(int, body["seq"])
        or found.kem != kem
    ):
        raise unverified(DEVICE_NOT_ASSIGNED)
    return b64u_decode(found.kem, 32)


def executor_keys(account: Account, executors: list[dict[str, Any]]) -> dict[str, bytes]:
    """Every listed central executor verified (module docstring); `central_unavailable` without one."""
    if not executors:
        raise PlatformError("no_device", reason=CENTRAL_UNAVAILABLE)
    return {str(item["device"]): executor_key(account, item) for item in executors}


def _put_once(account: Account, kind: str, key: str, first: ReadFirst) -> int:
    credentials, executors = listed(account)
    stored = next((item for item in credentials if item["kind"] == kind), None)
    first.hold(None if stored is None else {"header": stored})
    expected = 0 if stored is None else int(stored["version"])
    record = central_credential.seal(
        id=uuid7() if stored is None else str(stored["id"]),
        owner=account.user_id,
        kind=kind,
        version=expected + 1,
        author=account.actor,
        ts=format_time(datetime.now(UTC)),
        recipients=executor_keys(account, executors),
        body=body_json({"key": key}),
        signer=account.signer.sig,
    )
    answer = account.call("PUT", f"{LIST_PATH}/{kind}", {"record": record, "expected_version": expected})
    if answer.get("version") != expected + 1:
        raise unverified("response_invalid")
    return expected + 1


def model_set(account: Account, kind: str, text: str) -> dict[str, Any]:
    """`credentials provider set` (module docstring): the key of `kind` sealed to the central executors; its version."""
    key = text.strip()
    if kind not in API_KEY_KINDS or not KEY_RE.fullmatch(key):
        raise PlatformError("invalid_argument")
    first = ReadFirst()  # the retry never replaces another key stored meanwhile
    try:
        version = _put_once(account, kind, key, first)
    except PlatformError as error:
        if error.fields.get("hub_error") not in RETRIED:
            raise
        version = _put_once(account, kind, key, first)
    return {"stored": True, "kind": kind, "version": version}


def model_remove(account: Account, kind: str) -> dict[str, Any]:
    """`credentials provider remove` (module docstring); nothing was removed when the hub holds no such key
    (`not_found`)."""
    try:
        account.call("DELETE", f"{LIST_PATH}/{kind}")
    except PlatformError as error:
        if error.fields.get("hub_error") != "not_found":
            raise
        raise PlatformError("not_found", reason="provider_key", kind=kind) from None
    return {"removed": True, "kind": kind}


def model_check(account: Account, kind: str | None, request: str | None, seconds: int) -> dict[str, Any]:
    """`credentials provider check` (module docstring): `model.check` on the central executor the hub prefers."""
    if request is not None:
        prepared = resume(account, request, (CHECK_KIND,))
    elif kind not in CHECK_KINDS:
        raise PlatformError("invalid_argument")
    else:
        target = preferred_device(account, PURPOSE)
        if target is None:
            raise PlatformError("no_device", reason=CENTRAL_UNAVAILABLE)
        prepared = submit(account, target, CHECK_KIND, {"kind": kind})
    return finish(prepared, wait(account, prepared, seconds, frozenset({"done", "failed"})))


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return model_list(account)


def _set(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return model_set(account, args.kind, context.read_stdin())


def _remove(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return model_remove(account, args.kind)


def _check(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return model_check(account, args.kind, args.request, args.wait)


def register(tree: Tree) -> None:
    parent = tree.group("credentials", "credential records")
    group = tree.group("provider", "model access of the provider family google (central executor)", parent)
    tree.command(
        group,
        "list",
        _list,
        "the stored model access of the family google, and kept rows of openai: version, usable now (never a key)",
        example="agent-platform credentials provider list",
        words="openai google gemini codex zugang schlüssel gespeichert access stored key",
    )
    sub = tree.command(
        group,
        "set",
        _set,
        "store a Gemini API key (stdin), sealed to the central executors only",
        writes=True,
        example="printf '%s' \"$KEY\" | agent-platform credentials provider set --kind google_api_key",
        words="gemini google api-schlüssel hinterlegen speichern agy api key store",
        then="agent-platform credentials provider check --kind google_api_key",
    )
    sub.add_argument("--kind", required=True, choices=API_KEY_KINDS)
    sub = tree.command(
        group,
        "remove",
        _remove,
        "remove the stored model access of a kind (also a kept row of openai)",
        writes=True,
        example="agent-platform credentials provider remove --kind google_api_key",
        words="openai google gemini zugang entfernen löschen access remove delete",
    )
    sub.add_argument("--kind", required=True, choices=KINDS)
    sub = tree.command(
        group,
        "check",
        _check,
        "let the central executor check the stored model access of a kind with the provider",
        example="agent-platform credentials provider check --kind google_api_key",
        words="google gemini zugang prüfen testen gültig access check verify valid",
    )
    sub.add_argument("--kind", choices=CHECK_KINDS)
    sub.add_argument("--request", help="request_id of an earlier call: continue that check")
    sub.add_argument("--wait", type=int, default=DEFAULT_WAIT_S, help="seconds to wait for the executor (0-600)")
