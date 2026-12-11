"""`github connect --org <org> --app-id <id> --private-key <file>`: a GitHub App as the company account of a team
organization (ADR-681 sections 1 and 6; 11-agent-access.md section 8.4).

An admin of the organization runs it on a computer that holds the App's private key file. The tool

1. reads the key file (at most `MAX_KEY_BYTES`, an RSA private key in PEM; line ends `\\r\\n` become `\\n`) - a file
   that cannot be read is `invalid_argument` with reason `key_unreadable`, one that is no RSA key in PEM
   `key_invalid`; the key is never printed;
2. signs the App JWT with it (`agent_runner.github.app.app_jwt`, `iss` the `--client-id` when given, else the App ID)
   and asks GitHub (`AGENT_PLATFORM_GITHUB_API_URL`, default `API_URL`):
   - `GET /app` (JWT): the App's `id`, `slug`, `name` and `owner`. The `id` must be `--app-id` (`app_mismatch`), the
     owner a GitHub organization (`owner.type` `Organization`; an App of a user account is `owner_not_organization`);
   - `GET /users/<slug>[bot]` (no credential: a public page): the bot user's account ID (`bot_unknown` for `404`);
   - the installations: `GET /app/installations/<id>` (JWT) for each `--installation` (`installation_unknown` for
     `404`), else the first page of `GET /app/installations` (JWT, at most 100; an installation not listed is looked up
     per repository by the runner);
   each refusal is `github_app_refused` with its `reason`: `jwt_refused` (`401`/`403` of a JWT request: the key does
   not belong to the App), the ones above, `response_invalid` for any other answer and `unreachable` without one;
3. builds the body exactly as `contracts/credentials/github.json#/$defs/app_form` asks (`source` `app`, `login`
   `<slug>[bot]`, the bot's `user_id`, `scopes` `[]`, `created_at` now, `name` when GitHub names one that fits,
   `app {app_id, client_id?, slug, private_key, installations[{id, account}]}`) and checks it
   (`credentials.valid_github`);
4. stores it as a company record of the organization (`identities.store_company`: a fresh epoch of the
   organization's `cred` key for its devices only; with `--identity` into that company record), which sends the App's
   public part `app {app_id, slug}` to the hub;
5. prints `{status, identity_id, owner, org_id, version, login, source, app_id, slug, installations}` - never the key,
   the JWT or a token.

Nothing is stored before every answer of GitHub is read and checked. The option goes with `--org` and
`--private-key` and with none of the device flow's options (`--token`, `--from-gh`, `--app`, `--signing-key`,
`--device`, `--request`): `invalid_argument`.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from agent_platform import identities
from agent_platform.account import Account
from agent_platform.credentials import NAME_RE, valid_github
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_runner.crypto.encoding import format_time
from agent_runner.github.app_form import ACCOUNT_RE, CLIENT_ID_RE, PEM_RE, SLUG_RE, SOURCE, app_jwt

API_ENV = "AGENT_PLATFORM_GITHUB_API_URL"
API_URL = "https://api.github.com"
TIMEOUT_S = 30.0
MAX_KEY_BYTES = 8192
"""The `private_key` bound of `contracts/credentials/github.json`."""
MAX_INSTALLATIONS = 100
ORGANIZATION = "Organization"
HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "agent-platform",
}
DEVICE_FLOW_OPTIONS = ("token", "from_gh", "app", "device", "request", "release_wg")
"""Options of the own connection's device flow; `release_wg` too, since a company account is never released
(ADR-636)."""


def refused(reason: str) -> PlatformError:
    return PlatformError("github_app_refused", reason=reason)


def read_key(path: str) -> str:
    """The App's private key from the file (module docstring, step 1)."""
    try:
        file = Path(path)
        if file.stat().st_size > MAX_KEY_BYTES:
            raise PlatformError("invalid_argument", reason="key_invalid")
        text = file.read_bytes().decode("ascii")
    except (OSError, UnicodeDecodeError):
        raise PlatformError("invalid_argument", reason="key_unreadable") from None
    key = text.replace("\r\n", "\n")
    if not 64 <= len(key) <= MAX_KEY_BYTES or not PEM_RE.fullmatch(key):
        raise PlatformError("invalid_argument", reason="key_invalid")
    return key


def signed_jwt(issuer: str, key: str, now: float) -> str:
    """The App JWT; `invalid_argument` (`key_invalid`) when the key is no RSA private key."""
    try:
        return app_jwt(issuer, key.encode("ascii"), now)
    except (ValueError, TypeError):
        raise PlatformError("invalid_argument", reason="key_invalid") from None


def client(environ: Mapping[str, str]) -> httpx.Client:
    """The HTTP client of the GitHub API (`AGENT_PLATFORM_GITHUB_API_URL`, the GitHub double in tests)."""
    base = (environ.get(API_ENV) or API_URL).rstrip("/")
    return httpx.Client(base_url=base, timeout=TIMEOUT_S, follow_redirects=False, trust_env=False, headers=HEADERS)


def _get(http: httpx.Client, path: str, jwt: str | None, missing: str) -> object:
    """The JSON answer of `GET path` (with the JWT when given); the refusals of the module docstring."""
    headers = {} if jwt is None else {"Authorization": f"Bearer {jwt}"}
    try:
        response = http.get(path, headers=headers)
    except httpx.HTTPError:
        raise refused("unreachable") from None
    if response.status_code == 404:
        raise refused(missing)
    if jwt is not None and response.status_code in (401, 403):
        raise refused("jwt_refused")
    if response.status_code != 200:
        raise refused("response_invalid")
    try:
        return response.json()
    except ValueError:
        raise refused("response_invalid") from None


def _object(found: object) -> dict[str, Any]:
    if not isinstance(found, dict):
        raise refused("response_invalid")
    return found


def _positive(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _the_app(found: dict[str, Any], app_id: int) -> tuple[str, str | None]:
    """`(slug, name or None)` of `GET /app` (module docstring, step 2)."""
    owner, slug, name = found.get("owner"), found.get("slug"), found.get("name")
    if not _positive(found.get("id")) or not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        raise refused("response_invalid")
    if found["id"] != app_id:
        raise refused("app_mismatch")
    if not isinstance(owner, dict) or owner.get("type") != ORGANIZATION:
        raise refused("owner_not_organization")
    return slug, name if isinstance(name, str) and NAME_RE.fullmatch(name) else None


def _installation(item: object) -> dict[str, Any]:
    """`{id, account}` of an installation of GitHub's answer."""
    account = item.get("account") if isinstance(item, dict) else None
    login = account.get("login") if isinstance(account, dict) else None
    if not isinstance(item, dict) or not _positive(item.get("id")) or not isinstance(login, str):
        raise refused("response_invalid")
    if not ACCOUNT_RE.fullmatch(login):
        raise refused("response_invalid")
    return {"id": item["id"], "account": login}


def _installations(http: httpx.Client, jwt: str, wanted: list[int]) -> list[dict[str, Any]]:
    """The named installations, else the first page of the App's installations (an array at GitHub)."""
    if wanted:
        return [_installation(_get(http, f"/app/installations/{item}", jwt, "installation_unknown")) for item in wanted]
    listed = _get(http, f"/app/installations?per_page={MAX_INSTALLATIONS}", jwt, "response_invalid")
    if not isinstance(listed, list):
        raise refused("response_invalid")
    return [_installation(item) for item in listed[:MAX_INSTALLATIONS]]


def describe(environ: Mapping[str, str], args: Any, key: str, now: float) -> dict[str, Any]:
    """The App body of the module docstring (steps 2 and 3); nothing is stored."""
    issuer = args.client_id if args.client_id is not None else str(args.app_id)
    jwt = signed_jwt(issuer, key, now)
    with client(environ) as http:
        slug, name = _the_app(_object(_get(http, "/app", jwt, "response_invalid")), args.app_id)
        login = f"{slug}[bot]"
        bot = _object(_get(http, f"/users/{quote(login, safe='')}", None, "bot_unknown"))
        installations = _installations(http, jwt, sorted(set(args.installation or [])))
    if not _positive(bot.get("id")) or bot.get("login") != login:
        raise refused("response_invalid")
    app: dict[str, Any] = {"app_id": args.app_id, "slug": slug, "private_key": key, "installations": installations}
    if args.client_id is not None:
        app["client_id"] = args.client_id
    body: dict[str, Any] = {
        "source": SOURCE,
        "login": login,
        "user_id": bot["id"],
        "scopes": [],
        "created_at": format_time(datetime.fromtimestamp(now, UTC)),
        "app": app,
    }
    if name is not None:
        body["name"] = name
    if not valid_github(body):
        raise refused("response_invalid")
    return body


def check_arguments(args: Any) -> None:
    """The options of the App way (module docstring); `invalid_argument` otherwise."""
    if any(getattr(args, option) not in (None, False) for option in DEVICE_FLOW_OPTIONS) or args.signing_key:
        raise PlatformError("invalid_argument", reason="app_options")
    if args.org is None:
        raise PlatformError("invalid_argument", reason="org_missing")
    if args.private_key is None or args.app_id < 1:
        raise PlatformError("invalid_argument", reason="app_options")
    if args.client_id is not None and not CLIENT_ID_RE.fullmatch(args.client_id):
        raise PlatformError("invalid_argument", reason="app_options")
    wanted = args.installation or []
    if len(set(wanted)) > MAX_INSTALLATIONS or any(number < 1 for number in wanted):
        raise PlatformError("invalid_argument", reason="app_options")


def connect_app(account: Account, args: Any, environ: Mapping[str, str]) -> dict[str, Any]:
    """`github connect --org --app-id` (module docstring)."""
    check_arguments(args)
    org = uuid_argument(args.org)
    reconnect = None if args.identity is None else uuid_argument(args.identity)
    key = read_key(args.private_key)
    body = describe(environ, args, key, time.time())
    stored = identities.store_company(account, org, body, reconnect)
    return {
        "status": "connected",
        "identity_id": stored["identity_id"],
        "owner": identities.ORG,
        "org_id": org,
        "version": stored["version"],
        "login": body["login"],
        "source": SOURCE,
        "app_id": args.app_id,
        "slug": body["app"]["slug"],
        "installations": body["app"]["installations"],
    }
