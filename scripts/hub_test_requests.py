"""Device-request answers of the device double of the web suite (WEB-09).

The runner (RUN-09: request service, GitHub device flow, credential cache) is not part of the web Playwright suite.
`scripts/hub_test_director.py` plays the addressed device through the hub's device API, signed with the device key:

- `POST /requests/answer {"device", "steps": [{"body", "final"?, "store"?}]}`: the newest open request of the device
  (`pending`/`delivered`) is fetched (`GET /v1/device/requests/{id}`), its envelope verified and opened with the
  device's X25519 key (so the browser's sealing is proven), then every step is answered in order
  (`POST /v1/device/requests/{id}/responses`, sealed to the user's identity, signed by the device, `seq` from 1).
  A step with `"store": {"login", "source"?, "scopes"?}` first writes the `github` credential as this device
  (`PUT /v1/device/credentials/{owner}/github`, CK-encrypted with the user's `CK` the browser wrapped for the device,
  token not real) - what RUN-09 does before answering `done`; `"store": {"kind": "claude_subscription", "email"}`
  writes the subscription credential of a Claude login the same way (RUN-12/13, WEB-10), `"openai_subscription"` that of
  the second program's login; a login that names a further
  subscription (`subscription_id` of its request) writes exactly that one (`PUT /v1/device/subscriptions/{id}`) and
  keeps its name, note, use and mailbox, as the runner does; the hub lists it once its measurement has an outcome,
  which the device reports then (`measured`, `scripts/hub_test_metrics.py`). When the answered request is a follow-up
  (the pasted code), the login is the one of the root request it `follows`: that one names the subscription, and the
  credential is written while answering it, as the runner does. Answers
  `{"request_id", "kind", "body"}` (the opened request body). With `"request_id"` that open request is answered
  instead of the newest, with `"skip": [request_id, ...]` the newest open one not named there (logins side by side,
  KOR-73). A step `{"picture": {"frame", "image"}}` posts the picture of a check for humans to the hub's relay instead
  of a response (`POST /v1/device/requests/{id}/picture`, ADR-100 amendment of 2026-12-12: the hub stores no
  pictures), as the runner does before its `verify {frame}` response.

Frames reach the browsers as the hub publishes them (`device_response`). Only loopback, only for tests.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto import request as request_format
from agent_hub.crypto import subaddress
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from agent_hub.crypto.wrap import unwrap_key
from agent_hub.wraps.rules import wraps_for

Json = dict[str, Any]
Pool = ConnectionPool[psycopg.Connection[Any]]
Signed = Callable[[str, str, str, Json | None], httpx.Response]
"""`(device_id, method, path, body)` → the hub's answer to a device-signed request."""
Measured = Callable[[str, str, str, str | None], None]
"""`(device_id, owner_id, subscription_id, family)`: the device reports the outcome of the subscription's first
measurement; `family` as in `FAMILIES`."""
FAMILIES: dict[str, str | None] = {"claude_subscription": None, "openai_subscription": "openai"}
"""Every kind of subscription with the `family` its measurement names (`agent_hub.outbox.bodies.QuotaBody`: none for the
first program)."""
ENC_ALG = "HPKE-X25519-A256GCM"
KEPT = ("name", "note", "use", "mailbox")
"""What a login keeps of the body of the subscription it names (`agent_runner.credentials.subscriptions.KEPT`)."""


def now() -> datetime:
    return datetime.now(UTC)


def _open_request(
    pool: Pool, device_id: str, request_id: str | None = None, skip: Sequence[str] = ()
) -> tuple[str, str, str]:
    """`(request_id, user_id, kind)` of the device's newest open request (not in `skip`), or of the named one."""
    with pool.connection() as connection:
        row = connection.execute(
            "SELECT id, user_id, kind FROM hub.device_request"
            " WHERE device_id = %s AND state IN ('pending', 'delivered') AND (%s::uuid IS NULL OR id = %s::uuid)"
            " AND NOT (id = ANY(%s::uuid[])) ORDER BY created_at DESC, id DESC LIMIT 1",
            (device_id, request_id, request_id, list(skip)),
        ).fetchone()
    if row is None:
        raise RuntimeError("the device has no open request")
    return str(row[0]), str(row[1]), str(row[2])


def _opened_request(
    signed: Signed, identity: Identity, sig_pub: bytes, *, device: str, request_id: str
) -> tuple[str, Json]:
    """`(root_id, body)` of a request the device fetches and opens: the root of its chain - the request a follow-up
    names in `follows`, else the request itself - and its own body."""
    fetched = signed(device, "GET", f"/v1/device/requests/{request_id}", None)
    if fetched.status_code != 200:
        raise RuntimeError(f"request fetch refused: {fetched.text}")
    envelope = fetched.json()["envelope"]
    body: Json = json.loads(request_format.open_request(identity.kem, envelope, sig_pub))
    return str(envelope["header"]["follows"]) or request_id, body


def _user_keys(pool: Pool, user_id: str) -> tuple[bytes, bytes]:
    with pool.connection() as connection:
        row = connection.execute(
            "SELECT kem_pub, sig_pub FROM hub.user_identity WHERE user_id = %s", (user_id,)
        ).fetchone()
    if row is None:
        raise RuntimeError("unknown user")
    return bytes(row[0]), bytes(row[1])


def _body(store: Json) -> tuple[str, Json]:
    """The kind and body of a `store` step (module docstring); tokens are not real."""
    if store.get("kind") == "claude_subscription":
        return "claude_subscription", {
            "token": "setup-token-not-real",
            "email": store.get("email"),
            "kind": "setup_token",
        }
    if store.get("kind") == "openai_subscription":
        return "openai_subscription", {
            "token": "access-token-not-real",
            "refresh_token": "refresh-token-not-real",
            "account_id": f"account-of-{str(store['email']).partition('@')[0]}",
            "expires_at": format_time(now() + timedelta(days=10)),
            "kind": "oauth_login",
            "email": store["email"],
        }
    body: Json = {
        "token": "gho_not_a_real_token",
        "login": str(store["login"]),
        "user_id": 4242,
        "scopes": [str(scope) for scope in store.get("scopes", [])],
        "created_at": format_time(now()),
    }
    if "source" in store:
        body["source"] = str(store["source"])
    return "github", body


def _credential_keys(pool: Pool, identity: Identity, device: str, user: str) -> dict[int, bytes]:
    """The user's `CK` the browser wrapped for `device`, by epoch."""
    with pool.connection() as connection:
        wraps = wraps_for(connection, device, scope="cred", scope_id=user)
    if not wraps:
        raise RuntimeError("the device holds no CK of the user")
    return {
        int(wrap["epoch"]): unwrap_key(
            identity.kem, scope="cred", scope_id=user, epoch=int(wrap["epoch"]), recipient=device, wrap=wrap["wrap"]
        )
        for wrap in wraps
    }


def _named_subscription(
    pool: Pool, signed: Signed, identity: Identity, keys: dict[int, bytes], *, device: str, user: str, record_id: str
) -> tuple[int, Json]:
    """`(version, kept)` of the further subscription a login names (0 and nothing when it is not stored yet): what the
    login keeps of its body, as the runner does (`agent_runner.credentials.subscriptions.store_login`)."""
    answer = signed(device, "GET", f"/v1/device/subscriptions/{record_id}", None)
    if answer.status_code == 404:
        return 0, {}
    if answer.status_code != 200:
        raise RuntimeError(f"subscription fetch refused: {answer.text}")
    record = answer.json()["record"]
    header = record["header"]
    author = identity.sig_public() if header["author"] == device else _user_keys(pool, user)[1]
    body = json.loads(credential_format.open_credential(keys[int(header["epoch"])], record, author))
    return int(header["version"]), {name: body[name] for name in KEPT if name in body}


def _store_credential(
    pool: Pool,
    signed: Signed,
    identity: Identity,
    *,
    device: str,
    user: str,
    request_id: str,
    store: Json,
    subscription_id: str | None,
) -> None:
    """Writes the credential of a `store` step for `user` as `device` (module docstring)."""
    kind, body = _body(store)
    keys = _credential_keys(pool, identity, device, user)
    epoch = max(keys)
    key = keys[epoch]
    owner: Json = {}
    if subscription_id is not None and kind in FAMILIES:
        record_id, target = subscription_id, f"/v1/device/subscriptions/{subscription_id}"
        version, kept = _named_subscription(
            pool, signed, identity, keys, device=device, user=user, record_id=subscription_id
        )
        body, owner = {**kept, **body}, {"owner_id": user}
    else:
        with pool.connection() as connection:
            found = connection.execute(
                "SELECT version, header_text FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary",
                (user, kind),
            ).fetchone()
        record_id = str(uuid7()) if found is None else str(json.loads(found[1])["id"])
        version, target = 0 if found is None else int(found[0]), f"/v1/device/credentials/{user}/{kind}"
    header = credential_format.new_header(
        id=record_id,
        owner=user,
        kind=kind,
        version=version + 1,
        epoch=epoch,
        author=device,
        ts=format_time(now()),
    )
    record = credential_format.seal_credential(
        key, header, json.dumps(body, separators=(",", ":")).encode(), identity.sig
    )
    written: Json = {**owner, "record": record, "expected_version": version, "request_id": request_id}
    if kind in FAMILIES:  # no subscription is stored without its account's address (ADR-1892 section 6e)
        sealed = subaddress.seal_owner_address(
            key, owner_id=user, epoch=epoch, record_id=record_id, email=str(body["email"])
        )
        written["address"] = {"epoch": epoch, "sealed": sealed}
    answer = signed(device, "PUT", target, written)
    if answer.status_code != 200:
        raise RuntimeError(f"credential refused: {answer.text}")


def _post_picture(
    signed: Signed,
    identity: Identity,
    kem_pub: bytes,
    *,
    device: str,
    user: str,
    kind: str,
    request_id: str,
    picture: Json,
) -> None:
    """A `picture` step: the picture of a check for humans into the hub's relay, as the runner sends it before its
    `verify` response (`POST /v1/device/requests/{id}/picture`, header `seq` = its `frame`, never final)."""
    header = {
        "v": 1,
        "id": str(uuid7()),
        "user": user,
        "device": device,
        "kind": kind,
        "in_reply_to": request_id,
        "seq": int(picture["frame"]),
        "final": False,
        "ts": format_time(now()),
        "enc_alg": ENC_ALG,
    }
    plaintext = json.dumps(picture, separators=(",", ":")).encode("utf-8")
    sealed = request_format.seal_response(header, kem_pub, plaintext, identity.sig)
    posted = signed(device, "POST", f"/v1/device/requests/{request_id}/picture", {"envelope": sealed})
    if posted.status_code != 200:
        raise RuntimeError(f"picture refused: {posted.text}")


def answer(
    pool: Pool,
    signed: Signed,
    identity_of: Callable[[str], Identity],
    device: str,
    steps: Sequence[Json],
    *,
    measured: Measured,
    request_id: str | None = None,
    skip: Sequence[str] = (),
) -> Json:
    """Answers the device's newest open request (or `request_id`) with `steps` (module docstring)."""
    identity = identity_of(device)
    request_id, user, kind = _open_request(pool, device, request_id, skip)
    kem_pub, sig_pub = _user_keys(pool, user)
    root_id, opened = _opened_request(signed, identity, sig_pub, device=device, request_id=request_id)
    with pool.connection() as connection:
        last = connection.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM hub.device_response WHERE request_id = %s", (request_id,)
        ).fetchone()
    seq = int(last[0]) if last is not None else 0
    for step in steps:
        if "picture" in step:
            _post_picture(signed, identity, kem_pub, device=device, user=user, kind=kind, request_id=request_id, **step)
            continue
        if "store" in step:
            # a follow-up (the pasted code) names no subscription: the login is the one of its root request
            _root, login = (
                (root_id, opened)
                if root_id == request_id
                else _opened_request(signed, identity, sig_pub, device=device, request_id=root_id)
            )
            store = dict(step["store"])
            subscription_id = login.get("subscription_id")
            _store_credential(
                pool,
                signed,
                identity,
                device=device,
                user=user,
                request_id=root_id,
                store=store,
                subscription_id=subscription_id,
            )
            if store.get("kind") in FAMILIES and subscription_id is not None:
                measured(device, user, str(subscription_id), FAMILIES[store["kind"]])
        seq += 1
        header = {
            "v": 1,
            "id": str(uuid7()),
            "user": user,
            "device": device,
            "kind": kind,
            "in_reply_to": request_id,
            "seq": seq,
            "final": bool(step.get("final", False)),
            "ts": format_time(now()),
            "enc_alg": ENC_ALG,
        }
        plaintext = json.dumps(step["body"], separators=(",", ":")).encode("utf-8")
        sealed = request_format.seal_response(header, kem_pub, plaintext, identity.sig)
        posted = signed(device, "POST", f"/v1/device/requests/{request_id}/responses", {"envelope": sealed})
        if posted.status_code != 200:
            raise RuntimeError(f"response refused: {posted.text}")
    return {"request_id": request_id, "kind": kind, "body": opened}
