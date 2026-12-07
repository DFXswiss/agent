"""The App form of a `github` record and the App JWT (ADR-681 section 2), as a leaf: what the runner and the agent tool
share. The agent tool in the image imports this module, not `agent_runner.github.app` (whose operation scopes read the
comment rules and with them legacy modules the image does not carry;
`tests/platform/images/test_provisioning.py::test_the_agent_tool_wheels_cover_its_third_party_imports`).
`agent_runner.github.app` describes both in its module docstring and offers the names of this module as its own.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

JWT_BACK_S = 60
JWT_AHEAD_S = 540
SOURCE = "app"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,33}$")
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9.]{1,64}$")
ACCOUNT_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")
PEM_RE = re.compile(r"^-----BEGIN (RSA )?PRIVATE KEY-----\n[A-Za-z0-9+/=\n]+-----END (RSA )?PRIVATE KEY-----\n?$")


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def app_jwt(issuer: str, key_pem: bytes, now: float) -> str:
    """The App JWT (`agent_runner.github.app`, "JWT"); the key must be an RSA private key in PEM (`ValueError`
    otherwise)."""
    key = serialization.load_pem_private_key(key_pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("the app key is not an RSA key")
    header = b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = {"iat": int(now) - JWT_BACK_S, "exp": int(now) + JWT_AHEAD_S, "iss": issuer}
    payload = b64(json.dumps(claims, separators=(",", ":")).encode())
    signature = key.sign(f"{header}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{b64(signature)}"


@dataclass(frozen=True)
class App:
    """The App form of a record (`agent_runner.github.app`), without the token fields of the token form."""

    app_id: int
    slug: str
    private_key: str
    installations: tuple[tuple[int, str], ...]
    login: str
    user_id: int
    client_id: str | None = None

    @property
    def issuer(self) -> str:
        """The JWT's `iss`: the client ID when present, else the App ID."""
        return self.client_id if self.client_id is not None else str(self.app_id)

    def installation_of(self, owner: str) -> int | None:
        """The listed installation of a GitHub account (case-insensitive), None when the record names none."""
        for number, account in self.installations:
            if account.lower() == owner.lower():
                return number
        return None


ID_MAX = 2**53 - 1
"""The largest ID of the contract (`common.json#/$defs/positive`: an integer JSON numbers keep exactly)."""
APP_KEYS = frozenset({"app_id", "client_id", "slug", "private_key", "installations"})
"""The fields of the record's `app` object (`contracts/credentials/github.json`, `app_form`); no other is taken."""
BODY_KEYS = frozenset({"source", "login", "user_id", "scopes", "created_at", "name", "app"})
"""The top-level fields of the App form; no other is taken (a `token` or `signing_key` makes no App)."""
TIME_RE = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
)
"""`created_at`: `common.json#/$defs/time`."""
NAME_RE = re.compile(r"^[ -;=?-~]{1,255}$")
"""`name`: the App's display name, printable ASCII without angle brackets."""


def positive(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= ID_MAX


def _installations(value: object) -> tuple[tuple[int, str], ...] | None:
    if not isinstance(value, list) or len(value) > 100:
        return None
    found: list[tuple[int, str]] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"id", "account"}:
            return None
        number, account = item["id"], item["account"]
        if not positive(number) or not isinstance(account, str) or not ACCOUNT_RE.fullmatch(account):
            return None
        found.append((number, account))
    return tuple(found)


def is_app(body: Mapping[str, Any]) -> bool:
    """The body claims the App form (`source: "app"`), whether or not it fits."""
    return body.get("source") == SOURCE


def _top_fits(body: Mapping[str, Any]) -> bool:
    """The top level of the App form apart from `login`, `user_id` and `app`: only its fields, `scopes` exactly `[]`,
    `created_at` a contract time, `name` (optional) a display name."""
    created, name = body.get("created_at"), body.get("name", "-")
    return (
        is_app(body)
        and set(body) <= BODY_KEYS
        and isinstance(body.get("scopes"), list)
        and body["scopes"] == []
        and isinstance(created, str)
        and TIME_RE.fullmatch(created) is not None
        and isinstance(name, str)
        and NAME_RE.fullmatch(name) is not None
    )


def app_of(body: Mapping[str, Any]) -> App | None:
    """The App of a body in the App form, None for any other body and for every body the schema's `app_form` refuses
    (`contracts/credentials/github.json`; also a `login` that is not the bot of `app.slug`)."""
    if not _top_fits(body):
        return None
    raw, login, user = body.get("app"), body.get("login"), body.get("user_id")
    if not isinstance(raw, dict) or not set(raw) <= APP_KEYS or not isinstance(login, str):
        return None
    if not isinstance(user, int) or not positive(user):
        return None
    app_id, slug, key, client_id = raw.get("app_id"), raw.get("slug"), raw.get("private_key"), raw.get("client_id")
    installations = _installations(raw.get("installations"))
    if (
        not isinstance(app_id, int)
        or not positive(app_id)
        or not isinstance(slug, str)
        or not SLUG_RE.fullmatch(slug)
        or login != f"{slug}[bot]"
        or not isinstance(key, str)
        or not 64 <= len(key) <= 8192
        or not PEM_RE.fullmatch(key)
        or installations is None
        or ("client_id" in raw and (not isinstance(client_id, str) or not CLIENT_ID_RE.fullmatch(client_id)))
    ):
        return None
    return App(app_id, slug, key, installations, login, user, client_id)
