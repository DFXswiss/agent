"""GitHub identities (ADR-078, key model KM-35; 03-api.md section 4.8, 11-agent-access.md section 8.4; twin of
`web/src/core/github/identities.ts`, `screens/github-accounts`, `settings/sections/github`,
`screens/wg-settings/GithubDefault.tsx` and `screens/task/TaskIdentity.tsx`).

An identity is one `github` credential record, named by its record ID; its owner is the user (a personal account) or
an organization (a company account, sealed to the organization's devices only, which no browser and no agent can
open).

- `github accounts`: `GET /v1/me/github-identities` (metadata and the defaults of organizations and workgroups), then
  every own record (`GET /v1/github-identities/{id}`), checked like `github status` checks the primary one: the answer
  names the user as owner (`owner_kind` `user`), the header names the record (`id`), the user and the kind `github`; the
  author is the user, the user's own-identity agent running the tool (ADR-082 section 9.5) or a device the verified logs
  entitle to the user's `CK`; signature; the user's `CK` of the record's epoch; the body exactly as
  `contracts/credentials/github.json` allows. Only login, display name, source, scopes, whether it holds a signing key,
  the connection time and whether the platform minted the token are printed, never the token or the key seed. A record
  that does not open is `unverifiable` with its code; a company record is `company` with its organization and times
  (KM-35), and - when a revoked agent wrote its newest version (a new pairing superseded the admin's agent; the
  devices no longer use it, ADR-082 section 9.14) - with `code` `author_not_writer` and the reconnect into the same
  record as `next`, since only a device can open it: `github connect --org --app-id --private-key --identity` for a
  GitHub App (ADR-681), `github connect --org --identity` for any other company record (the operator's account).
- `github primary --identity`: `PUT /v1/github-identities/{id}/primary`; `github remove --identity`:
  `DELETE /v1/github-identities/{id}` (`404` counts as done); for an own record the result says, as `github
  disconnect` does, whether the devices revoke the token at GitHub (a token the platform minted) or where to revoke it.
- `github default set (--org | --wg) (--identity | --none)`: `PUT /v1/github-defaults/{scope}/{scope_id}`.
- `github enable --identity (--wg ... | --none)`: `PUT /v1/github-identities/{id}/workgroups`, the complete list of
  the workgroups a company account is enabled for (ADR-113; admins of its organization). `github accounts` prints the
  enablement (null from a hub before ADR-113) and, per workgroup, the records a task there may choose and the one
  "Automatic" acts with (`choices`, as the hub computed them, E-58; the tool computes neither).
- `task github-identity --task (--identity | --none)`: `PUT /v1/tasks/{task}/github-identity`. A `409 peer_outdated`
  of a choice or default names the devices to update (`devices`, `agent_platform.hub`).
- Company accounts (`github connect --org`, `store_company`): a company account is a GitHub App (`github connect --org
  --app-id`, ADR-681) or the operator's account. Without `--app-id` the final answer of the device carries the
  credential body for the requesting admin; only a body with `source` `operator` (ADR-078 section 7) is stored, any
  other - a person's token - is `github_app_refused` with reason `token_company` and nothing is stored. A device
  ends the request for an organization that is not the operator's with `flow_unavailable` before any call to GitHub
  (no device flow, no token, no key); the tool reports that as the same `github_app_refused` (`company_failure`),
  and keeps the body check for an older device that still ran the flow. The tool
  writes it into the record being reconnected (same ID, version + 1) or a new UUIDv7 (version 1) under a fresh
  32-byte key of a new epoch of the organization's `cred` scope (the epoch after the newest one the hub lists for
  the organization's records), wrapped (and each wrap signed) for every reader device of the organization (the
  active devices assigned to one of its workgroups, keys from the verified log, decertified platform devices left
  out), the body sealed under it (header owner the organization, author the actor: the user or its
  own-identity agent, ADR-082), all in one `PUT /v1/github-identities/{id}` with `key {epoch, wraps}`; the key is
  dropped afterwards. One retry after `version_conflict` or `epoch_stale` (another admin wrote meanwhile) with a fresh
  list; when the record's version did not change, the conflict was the epoch and the hub's `detail.expected` names it.
  The new epoch seals no other record of the organization again: while the organization holds its KAS login whose
  author left (no reader of the organization's key any more), the hub refuses it with `409 conflict` `org_rotate_first`
  and stores nothing (ADR-418 as amended on 2026-12-23); the tool answers `hub_refused` with reason `org_rotate_first`
  and the organization (`org_id`), whose `next` names the rotation by an admin who stays.
- `rewrap_own` (`github rewrap`, and after every rotation of `CK`, `credkey`): own non-primary records under an epoch
  older than the newest own `CK` are re-sealed under it (same ID, version + 1, author the actor), opened with the
  re-signer's rule (`agent_platform.resign`: also a record an agent of the user wrote before its successor replaced it,
  ADR-082 section 9.14; `github rewrap` itself for every replaced agent of the user, like the automatic steps);
  records that do not open are left alone, a concurrent write (`version_conflict`, `epoch_stale`) waits for
  the next run. After a rotation and for the repair (`credkey`, with the re-signer it passes)
  a record of the current epoch whose newest version such an agent wrote is re-sealed too, and a concurrent write
  fails the step, so that the replaced agent does not count as handled. `github accounts` names the rotation of `CK`
  (`resign.REPAIR`) as `next` of a record whose newest version such an agent wrote (`author_not_writer`,
  `resign.Resigner.hint`).
- `names`: how the operations of a task show their identity (`task operations`): the login of an own account, the
  bot login `<slug>[bot]` of a company account that holds a GitHub App, the organization of any other company account,
  `other` for anything else.
- GitHub App (ADR-681): the hub names the public part of a company record's App (`app {app_id, slug}` of the metadata);
  `github accounts` lists such a record with `kind` `github_app`, its `slug`, `app_id` and the workgroups it is
  enabled for (`wg_ids`). `store_company` sends `app` with every App body it stores, so the hub knows it; an own
  record never holds the App form (`unverifiable`, `params_invalid`). `github connect --org --app-id` builds the body
  (`agent_platform.githubapp`).
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from typing import Any

from agent_platform import refusals, weblinks
from agent_platform.account import Account, unverified
from agent_platform.batch import make_wrap
from agent_platform.commands import Context, Tree
from agent_platform.credentials import SOURCES, revocable, valid_github
from agent_platform.devicereq import REQUEST, Keys, device_keys, for_purpose
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.reader import excluded
from agent_platform.resign import Resigner
from agent_runner.crypto.credential import new_header, open_credential, seal_credential, verify_credential
from agent_runner.crypto.encoding import b64u_decode, body_json, format_time, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import DEVICE
from agent_runner.crypto.log.wraps import CRED, WrapSlot, cred_readers, revoked_agents
from agent_runner.github.app_form import SLUG_RE, app_of, is_app

KIND = "github"
OPERATOR = SOURCES[2]
"""`source` of the operator's account (KOR-47, ADR-078 section 7): the one body a device connect stores for an org."""
APP_KIND = "github_app"
"""The kind `github accounts` and `names` give a company record that holds a GitHub App (ADR-681 section 6)."""
USER, ORG = "user", "org"
SCOPES = ("org", "wg")
GITHUB_SETTINGS_URL = "https://github.com/settings/applications"
CONCURRENT = frozenset({"version_conflict", "epoch_stale"})
ROTATE_FIRST = "org_rotate_first"
"""The hub's reason for a company write refused while the organization's KAS login has an author that left (module
docstring)."""
MAX_EPOCH = 2**31 - 1


class Unverifiable(Exception):
    """An own record that does not open, with its code (a crypto code or `params_invalid`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Meta:
    """What the hub lists of an identity (`github_identity_meta`)."""

    id: str
    owner_id: str
    owner_kind: str
    primary: bool
    version: int
    epoch: int
    created_at: str
    updated_at: str
    app: dict[str, Any] | None = None
    """`{app_id, slug}` of the GitHub App a company record holds (ADR-681); None without, or from a hub before."""


# --- reading ---


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _app(value: object) -> dict[str, Any] | None:
    """The `app` of `github_identity_meta` (None for null or a hub before ADR-681); `response_invalid` otherwise."""
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or set(value) != {"app_id", "slug"}
        or not _count(value["app_id"])
        or not isinstance(value["slug"], str)
        or not SLUG_RE.fullmatch(value["slug"])
    ):
        raise unverified("response_invalid")
    return {"app_id": value["app_id"], "slug": value["slug"]}


def _meta(item: dict[str, Any]) -> Meta:
    texts = ("id", "owner_id", "created_at", "updated_at")
    if (
        not all(isinstance(item.get(name), str) for name in texts)
        or item.get("owner_kind") not in (USER, ORG)
        or not isinstance(item.get("primary"), bool)
        or not _count(item.get("version"))
        or not _count(item.get("epoch"))
    ):
        raise unverified("response_invalid")
    return Meta(
        item["id"],
        item["owner_id"],
        item["owner_kind"],
        item["primary"],
        item["version"],
        item["epoch"],
        item["created_at"],
        item["updated_at"],
        _app(item.get("app")),
    )


def _default(item: dict[str, Any]) -> dict[str, Any]:
    texts = ("scope_id", "identity_id", "set_by", "set_at")
    if item.get("scope") not in SCOPES or not all(isinstance(item.get(name), str) for name in texts):
        raise unverified("response_invalid")
    return {name: item[name] for name in ("scope", *texts)}


def _enabled(item: object) -> dict[str, Any]:
    if not isinstance(item, dict) or not all(isinstance(item.get(name), str) for name in ("identity_id", "wg_id")):
        raise unverified("response_invalid")
    return {"identity_id": item["identity_id"], "wg_id": item["wg_id"]}


def _workgroup_choice(item: object) -> dict[str, Any]:
    """One `github_choice` of the hub as it is printed (`response_invalid` when malformed)."""
    if (
        not isinstance(item, dict)
        or not isinstance(item.get("wg_id"), str)
        or not isinstance(item.get("usable"), list)
        or not all(isinstance(value, str) for value in item["usable"])
        or not isinstance(item.get("automatic", 0), str | None)
        or not isinstance(item.get("usable_others", []), list)
        or not all(isinstance(value, str) for value in item.get("usable_others", []))
    ):
        raise unverified("response_invalid")
    choice = {"wg_id": item["wg_id"], "usable": item["usable"], "automatic": item["automatic"]}
    if "usable_others" in item:  # what a task of another owner may choose (ADR-628; absent from an older hub)
        choice["usable_others"] = item["usable_others"]
    return choice


@dataclass(frozen=True)
class Listed:
    """`GET /v1/me/github-identities` as the tool reads it."""

    identities: list[Meta]
    defaults: list[dict[str, Any]]
    enablement: list[dict[str, Any]] | None
    """None from a hub before ADR-113."""
    choices: list[dict[str, Any]]
    """Per workgroup the records a task may choose and the one "Automatic" acts with, as the hub computed them
    (E-58)."""


def _listed(account: Account) -> Listed:
    """`GET /v1/me/github-identities` (`response_invalid` when malformed)."""
    answer = account.call("GET", "/v1/me/github-identities")
    if (
        not isinstance(answer.get("identities"), list)
        or not isinstance(answer.get("defaults"), list)
        or not isinstance(answer.get("choices"), list)
    ):
        raise unverified("response_invalid")
    identities = [_meta(item if isinstance(item, dict) else {}) for item in answer["identities"]]
    defaults = [_default(item if isinstance(item, dict) else {}) for item in answer["defaults"]]
    choices = [_workgroup_choice(item) for item in answer["choices"]]
    if "enablement" not in answer:
        return Listed(identities, defaults, None, choices)
    if not isinstance(answer["enablement"], list):
        raise unverified("response_invalid")
    return Listed(identities, defaults, [_enabled(item) for item in answer["enablement"]], choices)


def list_identities(account: Account) -> tuple[list[Meta], list[dict[str, Any]]]:
    """`GET /v1/me/github-identities`: the identities and the defaults (`response_invalid` when malformed)."""
    listed = _listed(account)
    return listed.identities, listed.defaults


def fetch_identity(account: Account, identity: str) -> dict[str, Any] | None:
    """`GET /v1/github-identities/{id}`: the hub's answer, None when the record is gone."""
    try:
        return account.call("GET", f"/v1/github-identities/{segment(identity)}")
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            return None
        raise


def _author_key(account: Account, header: dict[str, Any], resigner: Resigner | None) -> bytes:
    """The key of the user, its own-identity agent (ADR-082 section 9.5), any other active agent of the user (ADR-432)
    or an entitled device; with `resigner` also of a replaced agent of the user within its history
    (`agent_platform.resign`); `author_not_writer` otherwise."""
    author = header.get("author")
    if isinstance(author, str) and author in (account.user_id, account.actor):
        return account.key_of(author)
    sibling = account.sibling_key(author)
    if sibling is not None:  # any other active agent of the user (ADR-432)
        return sibling
    found = device_keys(account, author) if isinstance(author, str) else None
    if found is not None:
        return found[1]
    key = None if resigner is None else resigner.key(author, header.get("ts"), header.get("epoch"))
    if key is None:
        raise Unverifiable("author_not_writer")
    return key


def open_own(
    account: Account,
    identity: str,
    answer: dict[str, Any],
    keys: dict[int, bytes],
    resigner: Resigner | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The checked header and body of the own record `identity` (module docstring); `Unverifiable` otherwise. Only the
    re-seal (`rewrap_own`) passes `resigner`."""
    record = answer.get("record")
    header = record.get("header") if isinstance(record, dict) else None
    if (
        answer.get("owner_id") != account.user_id
        or answer.get("owner_kind") != USER
        or not isinstance(header, dict)
        or header.get("id") != identity
        or header.get("owner") != account.user_id
        or header.get("kind") != KIND
    ):
        raise Unverifiable("header_invalid")
    key = _author_key(account, header, resigner)
    try:
        checked = verify_credential(record, key)
        ck = keys.get(int(str(checked["epoch"])))
        if ck is None:
            raise Unverifiable("epoch_stale")
        body = parse_json(open_credential(ck, record, key))
    except CryptoError as error:
        raise Unverifiable(error.code) from None
    if not isinstance(body, dict) or not valid_github(body) or is_app(body):
        raise Unverifiable("params_invalid")  # a person's own record never holds a GitHub App (ADR-681 section 1)
    return checked, body


def account_of(body: dict[str, Any]) -> dict[str, Any]:
    """What may be shown of an opened body (never the token or the key seed)."""
    return {
        "login": body["login"],
        **({"name": body["name"]} if "name" in body else {}),
        "source": body.get("source", SOURCES[0]),
        "scopes": body["scopes"],
        "signing": "signing_key" in body,
        "created_at": body["created_at"],
        "revocable": revocable(body),
    }


def _company_author(account: Account, meta: Meta, revoked: Callable[[], frozenset[str]]) -> dict[str, Any]:
    """A company record whose newest version a revoked agent wrote (superseded by a new pairing or removed by its
    user, `revoked_agents` over the user's logs): no device uses it any more (the runner's reader rule), and nobody but
    a device can open it to re-sign it, so the next step is to connect it again into the same record - a GitHub App
    with its App ID and key file (ADR-681), any other company record (only the operator's account can still be one)
    through the device; nothing for any other record or when the record cannot be read (named in `not_read`)."""
    try:
        answer = fetch_identity(account, meta.id)
    except PlatformError as error:
        refusals.not_read("company_author", error, identity_id=meta.id)
        return {}
    record = answer.get("record") if answer is not None else None
    header = record.get("header") if isinstance(record, dict) else None
    author = header.get("author") if isinstance(header, dict) else None
    if not isinstance(author, str) or author not in revoked():
        return {}
    connect = f"agent-platform github connect --org {meta.owner_id}"
    if meta.app is not None:  # a person's token is no company account any more: the App with its key (ADR-681)
        connect += f" --app-id {meta.app['app_id']} --private-key <file>"
    return {"code": "author_not_writer", "next": f"{connect} --identity {meta.id}"}


def _company_kind(meta: Meta, enablement: list[dict[str, Any]] | None) -> dict[str, Any]:
    """What `github accounts` names of a company record that holds a GitHub App (ADR-681 section 6): the kind
    `github_app`, its slug and App ID, and the workgroups it is enabled for (when the hub names the enablement);
    nothing for any other record."""
    if meta.app is None:
        return {}
    found = {"kind": APP_KIND, "slug": meta.app["slug"], "app_id": meta.app["app_id"]}
    if enablement is None:
        return found
    return {**found, "wg_ids": sorted(item["wg_id"] for item in enablement if item["identity_id"] == meta.id)}


def _entry(
    account: Account,
    meta: Meta,
    *,
    keys: dict[int, bytes],
    resigner: Resigner,
    revoked: Callable[[], frozenset[str]],
    enablement: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """One identity as `github accounts` prints it; None when an own record is gone meanwhile."""
    listed = {"id": meta.id, "owner_kind": meta.owner_kind, "primary": meta.primary}
    times = {"version": meta.version, "epoch": meta.epoch, "updated_at": meta.updated_at}
    if meta.owner_kind == ORG:
        company = {**listed, "status": "company", "org_id": meta.owner_id, "created_at": meta.created_at, **times}
        return {**company, **_company_kind(meta, enablement), **_company_author(account, meta, revoked)}
    answer = fetch_identity(account, meta.id)
    if answer is None:
        return None
    try:
        _header, body = open_own(account, meta.id, answer, keys)
    except Unverifiable as error:
        # the rotation of `CK` as `next` only when it re-signs this record: a replaced agent wrote it (section 9.14)
        hint = resigner.hint(answer.get("record")) if error.code == "author_not_writer" else {}
        return {**listed, "status": "unverifiable", "code": error.code, **hint, **times}
    return {**listed, "status": "verified", **account_of(body), **times}


def github_accounts(account: Account) -> dict[str, Any]:
    """`github accounts` (module docstring)."""
    listed = _listed(account)
    keys = account.cred_keys() if any(meta.owner_kind == USER for meta in listed.identities) else {}
    resigner = Resigner(account)  # reads the logs only for a record a former author wrote
    revoked = cache(lambda: revoked_agents([log.state for log in account.user_logs()]))
    entries = [
        _entry(account, meta, keys=keys, resigner=resigner, revoked=revoked, enablement=listed.enablement)
        for meta in listed.identities
    ]
    return {
        "identities": [entry for entry in entries if entry is not None],
        "defaults": listed.defaults,
        "enablement": listed.enablement,
        "choices": listed.choices,
    }


def names(account: Account) -> dict[str, dict[str, Any]]:
    """The name of every identity the user can see (module docstring); empty when the list cannot be read
    (named in `not_read`)."""
    try:
        listed = github_accounts(account)["identities"]
    except PlatformError as error:
        refusals.not_read("github_accounts", error)
        return {}
    found: dict[str, dict[str, Any]] = {}
    for entry in listed:
        if entry["status"] == "verified":
            found[entry["id"]] = {"kind": "login", "login": entry["login"]}
        elif entry["status"] == "company" and entry.get("kind") == APP_KIND:
            # a GitHub App acts as its bot user (ADR-681 section 6)
            login = f"{entry['slug']}[bot]"
            found[entry["id"]] = {"kind": APP_KIND, "login": login, "slug": entry["slug"], "org_id": entry["org_id"]}
        elif entry["status"] == "company":
            found[entry["id"]] = {"kind": "company", "org_id": entry["org_id"]}
    return found


def name_of(found: dict[str, dict[str, Any]], identity: object) -> dict[str, Any] | None:
    """The name of `identity` (an operation's `github_identity`), None when the operation names none."""
    if not isinstance(identity, str):
        return None
    return found.get(identity, {"kind": "other"})


# --- changes ---


def make_primary(account: Account, identity: str) -> dict[str, Any]:
    """`github primary --identity`; the release of the own connection follows the primary mark
    (`creds.move_github_release`, KONZEPT E-72 point 1B)."""
    from agent_platform import creds  # noqa: PLC0415 - `creds` imports this module

    checked = uuid_argument(identity)
    creds.move_github_release(
        account,
        checked,
        lambda: account.call("PUT", f"/v1/github-identities/{segment(checked)}/primary", {}),
    )
    return {"identity_id": identity, "primary": True}


def _revocable(account: Account, identity: str) -> bool:
    """Whether the devices revoke the own record's token at GitHub, from the record as it is read now (a record that
    does not open counts as not revocable, so the result names the page)."""
    answer = fetch_identity(account, identity)
    if answer is None:
        return False
    try:
        body = open_own(account, identity, answer, account.cred_keys())[1]
    except Unverifiable:
        return False
    return bool(account_of(body)["revocable"])


def remove(account: Account, identity: str) -> dict[str, Any]:
    """`github remove` (module docstring): for an own record whether the token is revoked at GitHub. Nothing was removed
    when the hub holds no such record (`not_found`)."""
    uuid_argument(identity)
    identities, _defaults = list_identities(account)
    meta = next((item for item in identities if item.id == identity), None)
    revocable = _revocable(account, identity) if meta is not None and meta.owner_kind == USER else None
    try:
        account.call("DELETE", f"/v1/github-identities/{segment(identity)}")
    except PlatformError as error:
        if error.fields.get("hub_error") != "not_found":
            raise
        raise PlatformError("not_found", reason="github_identity", identity_id=identity) from None
    result: dict[str, Any] = {"status": "removed", "identity_id": identity}
    if meta is not None:
        result |= {"owner_kind": meta.owner_kind, "primary": meta.primary}
    if revocable is True:
        return {**result, "revoked_at_github": True}
    if revocable is False:
        return {**result, "revoked_at_github": False, "revoke_at": GITHUB_SETTINGS_URL}
    return result


def _choice(args: Any) -> str | None:
    if args.none:
        return None
    return uuid_argument(args.identity)


def set_default(account: Account, scope: str, scope_id: str, identity: str | None) -> dict[str, Any]:
    target = f"/v1/github-defaults/{scope}/{segment(uuid_argument(scope_id))}"
    account.call("PUT", target, {"identity_id": identity})
    return {"scope": scope, "scope_id": scope_id, "identity_id": identity}


def set_enablement(account: Account, identity: str, workgroups: list[str]) -> dict[str, Any]:
    """`github enable`: `PUT /v1/github-identities/{id}/workgroups` with the complete list (ADR-113)."""
    wg_ids = sorted({uuid_argument(wg) for wg in workgroups})
    account.call("PUT", f"/v1/github-identities/{segment(uuid_argument(identity))}/workgroups", {"wg_ids": wg_ids})
    return {"identity_id": identity, "wg_ids": wg_ids}


def set_task_identity(account: Account, task: str, identity: str | None) -> dict[str, Any]:
    target = f"/v1/tasks/{segment(uuid_argument(task))}/github-identity"
    account.call("PUT", target, {"identity_id": identity})
    return {"task_id": task, "github_identity": identity}


# --- company accounts ---


def org_device(account: Account, org: str, device: str | None, purpose: str = REQUEST) -> tuple[str, Keys]:
    """The device for a company account's `github.connect`: the named one of `GET /v1/me/devices` listed for `org`,
    else the one the hub prefers for the purpose among the devices of `org` (`devicereq.for_purpose`), that the org's
    verified log entitles to the user's `CK` (the tool's zero-trust check); only an admin may ask."""
    log = account.org_log(uuid_argument(org))
    if not log.state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    readers = cred_readers([log.state], account.user_id, excluded(account, log)) - {account.user_id}
    rows, preferred = for_purpose(account, purpose, org=org)
    chosen = preferred if device is None else uuid_argument(device)
    listed = {row.get("device_id") for row in rows}  # the hub lists the devices of `org` only
    if chosen is None or chosen not in listed or chosen not in readers:
        raise PlatformError("no_device")
    found = log.state.principals[chosen]
    return chosen, (b64u_decode(found.kem, 32), b64u_decode(found.sig, 32))


class _Conflict(Exception):
    """A concurrent write of a company record: the version that was sent and the hub's `detail.expected`."""

    def __init__(self, version: int, expected: int | None) -> None:
        super().__init__("conflict")
        self.version = version
        self.expected = expected


def _expected(error: PlatformError) -> int | None:
    value = error.detail.get("expected")
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_EPOCH else None


def _store_once(
    account: Account, org: str, body: dict[str, Any], reconnect: str | None, previous: _Conflict | None
) -> dict[str, Any]:
    log = account.org_log(org)
    if not log.state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    found = cred_readers([log.state], org, excluded(account, log))
    devices = sorted(reader for reader in found if log.state.principals[reader].kind == DEVICE)
    if not devices:
        raise PlatformError("no_device")
    # the admins read the organization's key (ADR-1892): wrapped here while the hub has `org_subscriptions` on, else
    # only its devices, and the admins get it by the runners' catch-up (a hub before ADR-1892 refuses an admin's wrap)
    readers = sorted(found) if org_subscriptions_on(account) else devices
    identities, _defaults = list_identities(account)
    records = [meta for meta in identities if meta.owner_kind == ORG and meta.owner_id == org]
    known = next((meta for meta in records if meta.id == reconnect), None)
    if reconnect is not None and known is None:
        raise PlatformError("not_found")
    expected = 0 if known is None else known.version
    epoch = max([0, *(meta.epoch for meta in records)]) + 1
    if previous is not None and previous.version == expected and previous.expected is not None:
        epoch = max(epoch, previous.expected)  # the version was right: the hub named the epoch it expects
    record_id = uuid7() if known is None else known.id
    key = secrets.token_bytes(32)
    kems = {reader: b64u_decode(log.state.principals[reader].kem, 32) for reader in readers}
    wraps = [make_wrap(account.signer, WrapSlot(CRED, org, epoch, r), kems[r], key) for r in readers]
    fields = new_header(
        id=record_id,
        owner=org,
        kind=KIND,
        version=expected + 1,
        epoch=epoch,
        author=account.actor,
        ts=format_time(datetime.now(UTC)),
    )
    record = seal_credential(key, fields, body_json(body), account.signer.sig)
    del key  # the admin cannot read the record back (module docstring)
    put = {"owner_id": org, "record": record, "expected_version": expected, "key": {"epoch": epoch, "wraps": wraps}}
    app = app_of(body)
    if app is not None:  # the public part of a GitHub App for the hub (ADR-681 section 1)
        put["app"] = {"app_id": app.app_id, "slug": app.slug}
    try:
        answer = account.call("PUT", f"/v1/github-identities/{segment(record_id)}", put)
    except PlatformError as error:
        if error.fields.get("hub_error") in CONCURRENT:
            refusals.settled(error)  # `store_company` stores it again, maybe under a new ID, or fails as a whole
            raise _Conflict(expected, _expected(error)) from None
        if error.fields.get("hub_error") == "conflict" and error.detail.get("reason") == ROTATE_FIRST:
            # the organization's KAS login has an author that left: a new epoch would leave it unreadable (ADR-418 as
            # amended on 2026-12-23), so an admin who stays rotates the key first
            raise PlatformError(
                "hub_refused", hub_error="conflict", status=409, reason=ROTATE_FIRST, org_id=org
            ) from None
        raise
    if answer.get("version") != expected + 1:
        raise unverified("response_invalid")
    return {"identity_id": record_id, "version": expected + 1, "epoch": epoch}


def org_subscriptions_on(account: Account) -> bool:
    """Whether the hub has the feature `org_subscriptions` on (`features` of its signed `GET /v1/config`, ADR-1892);
    anything else is off."""
    features = account.call("GET", "/v1/config").get("features")
    return isinstance(features, dict) and features.get("org_subscriptions") is True


def store_company(account: Account, org: str, body: dict[str, Any], reconnect: str | None) -> dict[str, Any]:
    """Seal and store the body of a company account of `org` (module docstring); one retry after a concurrent write."""
    try:
        return _store_once(account, org, body, reconnect, None)
    except _Conflict as conflict:
        account.forget(org)
        try:
            return _store_once(account, org, body, reconnect, conflict)
        except _Conflict:
            raise PlatformError("hub_refused", hub_error="version_conflict", status=409) from None


# --- re-sealing under the newest own key ---


def _reseal(
    account: Account, meta: Meta, keys: dict[int, bytes], latest: int, resigner: Resigner, *, strict: bool
) -> bool:
    answer = fetch_identity(account, meta.id)
    if answer is None:
        return False
    resigning = False  # a replaced agent of `resigner` wrote it last: only then does a concurrent write fail the step
    try:
        header, body = open_own(account, meta.id, answer, keys)
    except Unverifiable as error:
        if error.code != "author_not_writer":
            return False
        try:
            header, body = open_own(account, meta.id, answer, keys, resigner)
        except Unverifiable:
            return False
        resigning = True
    if meta.epoch >= latest and not resigning:  # current and verified as it is: nothing to re-seal
        return False
    version = int(str(header["version"]))
    fields = new_header(
        id=meta.id,
        owner=account.user_id,
        kind=KIND,
        version=version + 1,
        epoch=latest,
        author=account.actor,
        ts=format_time(datetime.now(UTC)),
    )
    record = seal_credential(keys[latest], fields, body_json(body), account.signer.sig)
    put = {"owner_id": account.user_id, "record": record, "expected_version": version}
    try:
        account.call("PUT", f"/v1/github-identities/{segment(meta.id)}", put)
    except PlatformError as error:
        if error.fields.get("hub_error") in CONCURRENT and not (strict and resigning):
            # another writer stored a newer version meanwhile: it stays under its epoch until the next run
            refusals.refuse("reseal", error, identity_id=meta.id)
            return False
        raise
    return True


def rewrap_own(account: Account, resigner: Resigner | None = None) -> int:
    """Own non-primary records under an older `CK` epoch, re-sealed under the newest (module docstring); the count.
    With `resigner` (after a rotation and for the repair, `credkey`) also a record of the current epoch an agent of
    `resigner` wrote last, and a concurrent write of such a record fails the step (it runs again) instead of waiting;
    a concurrent write of any other record skips it, as without `resigner`. A failing record never stops the others:
    the first failure is raised once every record was tried."""
    identities, _defaults = list_identities(account)
    own = [meta for meta in identities if meta.owner_kind == USER and meta.owner_id == account.user_id]
    further = [meta for meta in own if not meta.primary]
    keys = account.cred_keys() if further else {}
    if not keys:
        return 0
    latest, strict = max(keys), resigner is not None
    # `github rewrap` itself: every replaced agent of the user, as the automatic steps (ADR-082 §9.14)
    chosen = resigner if resigner is not None else Resigner(account)
    count = 0
    failure: PlatformError | None = None
    for meta in further:
        if not (strict or meta.epoch < latest):
            continue
        try:
            count += _reseal(account, meta, keys, latest, chosen, strict=strict)
        except PlatformError as error:
            failure = failure or error
    if failure is not None:
        raise failure
    return count


# --- the connect of a company account (`github connect --org`) ---


def company_failure(found: dict[str, Any]) -> None:
    """A company connect the device ended before any call to GitHub because the organization is not the operator's
    (`flow_unavailable`, ADR-681): `github_app_refused` (`token_company`), as the answer of an older device that still
    ran the flow (`connected_company`)."""
    if found["step"] == "failed" and found["code"] == "flow_unavailable":
        raise PlatformError("github_app_refused", reason="token_company")


def connected_company(account: Account, args: Any, found: dict[str, Any]) -> dict[str, Any]:
    """The result of a finished company connect: the body stored for `args.org`, never printed. Only the operator's
    account (`source` `operator`, ADR-078 section 7) is stored this way; a person's token is no company account
    (ADR-681): any other body is `github_app_refused` (`token_company`) and nothing is stored."""
    body = found.get("body")
    if not isinstance(body, dict):
        raise PlatformError("device_request_failed", failure="params_invalid")
    if body.get("source") != OPERATOR:
        raise PlatformError("github_app_refused", reason="token_company")
    stored = store_company(account, args.org, body, args.identity)
    return {
        "status": "connected",
        "identity_id": stored["identity_id"],
        "owner": ORG,
        "org_id": args.org,
        "version": stored["version"],
        "login": body["login"],
        "source": body.get("source", SOURCES[0]),
        **({"signing": found["signing"]} if "signing" in found else {}),
    }


def connect_body(args: Any) -> dict[str, Any]:
    """The `github.connect` request options: the company account's organization, the own record to reconnect (a
    company record is chosen by this client, not by the device), the signing key and the workgroup the stored own
    connection is released to as well (`release_wg`, ADR-636; not for a company account)."""
    body: dict[str, Any] = {}
    identity = None if args.identity is None else uuid_argument(args.identity)
    release = getattr(args, "release_wg", None)
    if args.org is not None:
        body["org_id"] = uuid_argument(args.org)
    else:
        if identity is not None:
            body["identity_id"] = identity
        if release is not None:
            body["release_wg"] = uuid_argument(release)
    if args.signing_key:
        body["signing_key"] = True
    return body


# --- commands ---


def _accounts(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return github_accounts(account)


def _primary(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return make_primary(account, args.identity)


def _remove(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return remove(account, args.identity)


def _default_set(account: Account, args: Any, context: Context) -> dict[str, Any]:
    scope, scope_id = (ORG, args.org) if args.org is not None else ("wg", args.wg)
    return set_default(account, scope, scope_id, _choice(args))


def _enable(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return set_enablement(account, args.identity, [] if args.none else list(args.wg))


def _rewrap(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return {"resealed": rewrap_own(account)}


def _task_identity(account: Account, args: Any, context: Context) -> dict[str, Any]:
    choice = _choice(args)
    return weblinks.first(account, args.task, lambda: set_task_identity(account, args.task, choice))


def _choice_options(sub: Any) -> None:
    choice = sub.add_mutually_exclusive_group(required=True)
    choice.add_argument("--identity", help="the identity's record ID (from `github accounts`)")
    choice.add_argument("--none", action="store_true", help="clear the choice (automatic)")


def register(tree: Tree) -> None:
    group = tree.group("github", "the GitHub connection")
    tree.command(
        group,
        "accounts",
        _accounts,
        "own and company GitHub accounts and the defaults (never a token)",
        example="agent-platform github accounts",
        words="githubkonten firmenkonto identitäten konten accounts identities company",
        then="agent-platform github primary --identity <identity_id>",
    )
    sub = tree.command(
        group,
        "primary",
        _primary,
        "make an own GitHub account the primary one",
        example="agent-platform github primary --identity <identity_id>",
        words="hauptkonto hauptidentität primär primary main",
    )
    sub.add_argument("--identity", required=True)
    sub = tree.command(
        group,
        "remove",
        _remove,
        "remove a GitHub account (own, or a company one as admin)",
        writes=True,
        example="agent-platform github remove --identity <identity_id>",
        words="kontoentfernen identitätlöschen removeaccount deleteidentity",
    )
    sub.add_argument("--identity", required=True)
    tree.command(
        group,
        "rewrap",
        _rewrap,
        "re-seal own further accounts under the newest credential key",
        writes=True,
        example="agent-platform github rewrap",
        words="neuversiegeln umschlüsseln reseal rewrap",
    )
    defaults = tree.group("default", "default GitHub identities of organizations and workgroups", group)
    sub = tree.command(
        defaults,
        "set",
        _default_set,
        "set or clear the default GitHub identity of an org or workgroup",
        example="agent-platform github default set --org <org_id> --identity <identity_id>",
        words="standardidentität voreinstellung defaultidentity preset",
    )
    scope = sub.add_mutually_exclusive_group(required=True)
    scope.add_argument("--org")
    scope.add_argument("--wg")
    _choice_options(sub)
    sub = tree.command(
        group,
        "enable",
        _enable,
        "enable a company GitHub account for workgroups of its organization (admins; the complete list)",
        writes=True,
        example="agent-platform github enable --identity <identity_id> --wg <wg_id>",
        words="freischalten firmenkontofreischalten arbeitsgruppen enable workgroups companyaccount",
    )
    sub.add_argument("--identity", required=True)
    workgroups = sub.add_mutually_exclusive_group(required=True)
    workgroups.add_argument("--wg", action="append", help="a workgroup ID (repeat for several)")
    workgroups.add_argument("--none", action="store_true", help="enable it for no workgroup")
    tasks = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        tasks,
        "github-identity",
        _task_identity,
        "choose the task's GitHub identity",
        example="agent-platform task github-identity --task <task_id> --identity <identity_id>",
        words="aufgabenidentität taskidentity githubidentität taskaccount",
    )
    sub.add_argument("--task", required=True)
    _choice_options(sub)
