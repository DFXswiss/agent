"""The agent vault from the agent tool (ADR-101 decisions 1, 4 and 5; ADR-904 decisions 2 and 13; 03-api.md section
4.8, 11-agent-access.md section 8.4; rules E-04, E-11).

An item is a vault item record (04-crypto.md section 4.4a) sealed on this computer under the key of its collection and
signed by the actor: the personal collection (no option; the user's newest `CK`), a workgroup's (`--wg`; its `WK` from
the wraps of its organization's verified log) or an organization's (`--org`; its `OK`). The hub sees only ciphertext
and routing metadata. The body is `{name, purpose?, tags?, fields}` (`contracts/vault/<kind>.json`); `fields` holds
the kind's values (`FIELDS`), read as one JSON object from stdin and never printed - no command of this module puts a
plain value into its output, a log or an error (ADR-101 decision 5).

- `vault add --kind --name [--purpose] [--tag]... [--wg|--org] [--expires]`: a new item (UUIDv7, version 1). With
  `--generate [--username] [--url] [--length] [--without]... [--symbols]` a `login` whose password is made here
  (ADR-5285): stdin is not read and the answer is the item's ID alone. `browser type --item` types it on that site.
- `vault list [--wg|--org]`: every item of the collection (`listed`: page by page along the hub's cursor), opened
  and checked (the header names the item, its collection and kind; the author is a writer of the collection - for
  a personal item the user, the actor or another active agent of the user, never a device (04-crypto.md section
  4.4a); for a workgroup's a writer of it and for an organization's an admin in a state of the verified log in which
  the collection's epoch was the record's epoch, so an item stays readable after its author lost the right or was
  replaced; the signature; the scope key of the record's epoch; a body of the contract): `name`, `purpose`, `tags`,
  kind, version, expiry, revocation and policy. One that does not open is `unverifiable` with its code.
- `vault rotate --id [--expires] [--merge]`: the item opened, its `fields` replaced by stdin (with `--merge` only the
  fields stdin names, the others keep their stored values - the change of the web view, ADR-904 stage S1e) and sealed
  again as version + 1 under the collection's newest key; one retry after `version_conflict`/`epoch_stale`.
- `vault revoke --id`: the revocation (a mark at the hub; no device gets the item again).
- `vault policy --id [--wg]... [--no-wg] [--task]... [--any-task] [--tool]... [--any-tool]`: the workgroups, tasks
  and tools that may use the item (ADR-101 decision 4); what is not given stays. A personal item is released only to
  workgroups of the user's private organization - private, created by the user, no other user a member - in which
  the user is the only member with write access (ADR-904
  decision 13, E-72 point 1B; the hub refuses others and checks it again at each use).
- `vault vm --id --task [--minutes] | --off`: release an item into the work and test VMs of one of the user's tasks for
  at most 8 hours (default 480 minutes), or end the release (ADR-904 decision 3, stage S1c). Only one task per item; a
  new release replaces the old one. The hub allows it only for a task of a workgroup in which the user is the only
  writer and no write release to support exists (a personal item only in the user's private organization) and checks
  that again at each use; sessions then name the item in `workvm_exec` or `test.run` (`vault`) and
  get it as a masked environment variable or a file - the policy must allow the tool (`work_env`, `test_env`,
  `vm_file`). An `ssh_key` item under the same release reaches a `workvm_exec` job as an SSH agent connection, never
  as a file (`ssh_keys`, tool `ssh`, ADR-904 stage S1d); its optional field `hosts` (known_hosts lines) limits the hosts
  it signs in to. `--confirm` switches on the optional confirmation per session of that forwarding (ADR-904 decision 9;
  never on by itself, E-11).
- `vault confirm --id --session`: confirm one session of the released task for SSH forwarding while the release asks
  for it (the hub keeps the newest 16 confirmations of a release; a new release starts without any).
- `vault telegram --name [--purpose] [--tag]... [--wg|--org] | --id` (ADR-904 stage S2b): the one-time sign-in of the
  owner's Telegram account on this computer (the program `agent_platform.telegramlogin`, which `telegram_sign_in`
  starts as a process of its own, so the tool never imports the Telegram client library: api_id, api_hash, phone
  number, then the code Telegram sends and the two-step password where the account has one, one per line on stdin),
  stored as a new
  item of kind `telegram_account` or as the new fields of one (`--id`, sign in again); sessions then use it with
  `telegram.find` and `telegram.send` once its policy allows the tool `telegram`. In phases through a device
  (`telegram_in_phases`: always in a session, else with `--request`, `--code-stdin`, `--password-stdin` or `--device`;
  ADR-4749 section 4) it is the device request `telegram.signin`, every phase one call with its value on stdin: the
  first sends api_id, api_hash and the phone number (one per line; a prompt only at a terminal) and the device asks
  Telegram for the code; `--request <id> --code-stdin` sends the code, and for an account with a two-step password
  `--request <id> --password-stdin` the password; the fields the device answers are sealed as above (`_phase_sealed`).
  The hub stores such a request only for the person's own sign-in or the person's agent with active full access; that
  Telegram sends the code to the account's own devices and asks its password stays Telegram's condition.
- `vault send --id [--confirm]`: the owner's confirmation per message of `telegram.send` with the item, on or off
  (ADR-904 decision 8; `PUT /v1/vault/items/{id}/send`); `vault held` lists the sends the hub holds for the user -
  Telegram messages with their chat and text, and (stage S2a) mails with their recipients, subject and body (subject
  `mailbox`) - opened from the operation's sealed parameters and verified (`null` when none opens); `vault decide
  --operation [--id] [--deny]` sends or declines one (`PUT /v1/vault/items/{id}/confirmations/{operation}`, `{id}` the
  item or mailbox; `--id` only where one operation is held for more than one of them).

After a rotation of the user's `CK` (`credentials rotate`, `credkey.FURTHER`) `reseal_personal` seals every personal
item again under the new epoch (`vault_resealed`, `vault_rewrap_error`), and re-signs every personal item a replaced
agent of the user wrote (`resign.Resigner`, ADR-082 section 9.14, "never orphan"); `vault list` names such an item
`author_not_writer` with the repair in `next`.

No command asks for a confirmation (E-11).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import string
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from agent_platform import devicereq, refusals, relay
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import seal_epoch
from agent_platform.resign import Resigner
from agent_runner.crypto import vault as vault_format
from agent_runner.crypto.encoding import b64u_decode, body_json, format_time, parse_json, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WRITE
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.vaultuse import telegramform

CRED, WG, ORG = vault_format.SCOPES
KINDS = vault_format.KINDS
TOOLS = ("browser", "mail", "web_request", "ssh", "totp", "test_env", "work_env", "vm_file", "telegram")
MAX_VM_MINUTES = 480
"""The longest release of an item into the VMs of a task (ADR-904 decision 3; `agent_hub.vault.store`)."""
FIELDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "login": (frozenset({"password"}), frozenset({"username", "url"})),
    "api_key": (frozenset({"key"}), frozenset({"header", "url", "query", "prefix"})),
    "mailbox": (
        frozenset({"imap_host", "imap_user", "imap_password", "email"}),
        frozenset({"imap_port", "smtp_host", "smtp_port"}),
    ),
    "ssh_key": (frozenset({"private_key"}), frozenset({"public_key", "user", "hosts"})),
    "totp": (frozenset({"seed"}), frozenset({"digits", "period", "algorithm"})),
    "certificate": (frozenset({"certificate"}), frozenset({"private_key", "chain"})),
    "secure_note": (frozenset({"text"}), frozenset()),
    "telegram_account": (frozenset({"api_id", "api_hash", "session"}), frozenset()),
}
"""The required and the optional fields of each kind (`contracts/vault/<kind>.json`)."""
NUMBERS = {"imap_port": (1, 65535), "smtp_port": (1, 65535), "digits": (6, 8), "period": (1, 3600)}
"""The fields that are integers, with their bounds; every other field is a text of 1 to `MAX_FIELD` characters."""
PATTERNS = {
    "api_id": telegramform.API_ID_RE,
    "api_hash": telegramform.API_HASH_RE,
    "session": telegramform.SESSION_RE,
}
"""The text fields of a fixed form (`telegram_account`, ADR-904 stage S2b): their patterns of the contract."""
MAX_FIELD = 16384
NAME_RE = re.compile(r"[ -~]{1,120}")
TAG_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
MAX_TAGS = 20
MAX_PURPOSE = 500
MAX_POLICY_WGS = 50
MAX_POLICY_TASKS = 100
CONCURRENT = frozenset({"version_conflict", "epoch_stale"})
PAGE = 200
"""Items per page of `GET /v1/vault/items` (its largest `limit`; ADR-086 section 2)."""


class Unverifiable(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# --- bodies ---


def _field(name: str, value: object) -> bool:
    if name in NUMBERS:
        low, high = NUMBERS[name]
        return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
    if name in PATTERNS:
        return isinstance(value, str) and PATTERNS[name].fullmatch(value) is not None
    return isinstance(value, str) and 0 < len(value) <= MAX_FIELD


def valid_fields(kind: str, fields: object) -> bool:
    """`fields` is an object of exactly the kind's required and some of its optional fields, each of its form."""
    required, optional = FIELDS[kind]
    return (
        isinstance(fields, dict)
        and required <= set(fields) <= required | optional
        and all(_field(name, value) for name, value in fields.items())
    )


def valid_body(kind: str, body: object) -> bool:
    """A body of `contracts/vault/<kind>.json`."""
    if not isinstance(body, dict) or not {"name", "fields"} <= set(body) <= {"name", "purpose", "tags", "fields"}:
        return False
    name, purpose, tags = body["name"], body.get("purpose", "-"), body.get("tags", [])
    return (
        isinstance(name, str)
        and NAME_RE.fullmatch(name) is not None
        and name.strip() != ""
        and isinstance(purpose, str)
        and 0 < len(purpose) <= MAX_PURPOSE
        and isinstance(tags, list)
        and len(tags) <= MAX_TAGS
        and all(isinstance(tag, str) and TAG_RE.fullmatch(tag) for tag in tags)
        and len(set(tags)) == len(tags)
        and valid_fields(kind, body["fields"])
    )


def _fields(context: Context) -> object:
    """The kind's fields: one JSON object on stdin (`invalid_argument` with reason `fields`, never its text)."""
    try:
        return json.loads(context.read_stdin())
    except ValueError:
        raise PlatformError("invalid_argument", reason="fields") from None


# --- collections and keys ---


@dataclass(frozen=True)
class Collection:
    """A collection: `cred` and the user, `wg` and a workgroup or `org` and an organization, with its organization."""

    scope: str
    scope_id: str
    org: str | None


def _org_of(account: Account, wg: str) -> str:
    """The organization of a workgroup of the user (its verified log names it), `not_found` otherwise."""
    for item in account.me().get("orgs", []):
        org = str(item["org_id"])
        if wg in account.org_log(org).state.workgroups:
            return org
    raise PlatformError("not_found", reason="wg")


def collection(account: Account, args: Any) -> Collection:
    """The collection of `--wg`, `--org` or, without either, the personal one."""
    if args.wg is not None and args.org is not None:
        raise PlatformError("invalid_argument", reason="collection")
    if args.wg is not None:
        wg = uuid_argument(args.wg)
        return Collection(WG, wg, _org_of(account, wg))
    if args.org is not None:
        org = uuid_argument(args.org)
        return Collection(ORG, org, org)
    return Collection(CRED, account.user_id, None)


def _sealing_key(account: Account, found: Collection) -> tuple[int, bytes]:
    """The newest key epoch of the collection and its key."""
    if found.org is None:
        return account.cred_key()
    epoch = seal_epoch(account.org_log(found.org).state, found.scope, found.scope_id)
    key = account.keys(found.org).get((found.scope, found.scope_id, epoch))
    if key is None:
        raise PlatformError("hub_refused", reason="epoch_stale")
    return epoch, key


def _opening_key(account: Account, found: Collection, epoch: int) -> bytes | None:
    if found.org is None:
        return account.cred_keys().get(epoch)
    return account.keys(found.org).get((found.scope, found.scope_id, epoch))


def _author_key(
    account: Account, found: Collection, header: Mapping[str, Any], resigner: Resigner | None = None
) -> bytes:
    """The key of a writer of the collection (module docstring), `author_not_writer` otherwise.

    A personal item (04-crypto.md section 4.4a): the user, the actor or another active agent of the user (ADR-432) -
    never a device, also not one entitled to the user's `CK`; with `resigner` also a replaced agent of the user within
    its history (`agent_platform.resign`, ADR-082 section 9.14). A workgroup's or organization's item: a writer of the
    collection (`_writer_key`)."""
    author = header.get("author")
    if found.org is None:
        key = _own_key(account, author)
        if key is None and resigner is not None:
            key = resigner.key(author, header.get("ts"), header.get("epoch"))
    else:
        key = _writer_key(account.org_log(found.org), found, author, header.get("epoch"))
    if key is None:
        raise Unverifiable("author_not_writer")
    return key


def _own_key(account: Account, author: object) -> bytes | None:
    """The user, the actor or another active agent of the user (the rule of `credentials._reader_key` without its
    device branch)."""
    if isinstance(author, str) and author in (account.user_id, account.actor):
        return account.key_of(author)
    return account.sibling_key(author)


def _writer_key(log: VerifiedLog, found: Collection, author: object, epoch: object) -> bytes | None:
    """The key of `author` from the newest state of the verified log in which it was a writer of the collection
    (workgroup: `write` access; organization: an admin) while the collection's key epoch was the record's `epoch` - so
    an item stays readable after its author lost the right or a new pairing replaced the agent that wrote it, as an
    event is checked at its log position, and an author can never sign under an epoch it did not hold as a writer."""
    for state in reversed(log.states):
        principal = state.principals.get(str(author))
        if principal is None or state.epoch(found.scope, found.scope_id) != epoch:
            continue
        if (
            state.wg_access(principal.id, found.scope_id) == WRITE
            if found.scope == WG
            else state.is_admin(principal.id)
        ):
            return b64u_decode(principal.sig, 32)
    return None


def _from_meta(meta: Mapping[str, Any]) -> Collection:
    org = meta.get("org_id")
    return Collection(str(meta.get("scope")), str(meta.get("scope_id")), None if org is None else str(org))


def open_item(
    account: Account, meta: Mapping[str, Any], resigner: Resigner | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The checked header and body of an item of the hub's answer (module docstring), `Unverifiable` otherwise. Only
    the re-seal after a rotation (`reseal_personal`) passes `resigner`."""
    record = meta.get("record")
    header = record.get("header") if isinstance(record, dict) else None
    found = _from_meta(meta)
    if (
        not isinstance(header, dict)
        or (header.get("id"), header.get("scope"), header.get("scope_id"), header.get("kind"))
        != (meta.get("id"), found.scope, found.scope_id, meta.get("kind"))
        or (found.scope == CRED) != (found.org is None)
        or (found.scope == CRED and found.scope_id != account.user_id)
    ):
        raise Unverifiable("header_invalid")
    key = _author_key(account, found, header, resigner)
    try:
        checked = vault_format.verify_item(record, key)
        scope_key = _opening_key(account, found, int(str(checked["epoch"])))
        if scope_key is None:
            raise Unverifiable("epoch_stale")
        body = parse_json(vault_format.open_item(scope_key, record, key))
    except CryptoError as error:
        raise Unverifiable(error.code) from None
    if not isinstance(body, dict) or not valid_body(str(checked["kind"]), body):
        raise Unverifiable("params_invalid")
    return checked, body


# --- the hub ---


def _meta(item: object) -> dict[str, Any]:
    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("policy"), dict):
        raise unverified("response_invalid")
    return item


def listed(account: Account, scope: str, scope_id: str) -> list[dict[str, Any]]:
    """Every item of a collection: `GET /v1/vault/items` page by page (`PAGE` items each) along `next_before` until
    the hub names none; a cursor that is no text or repeats is `response_invalid` (a hub cannot keep the tool
    looping)."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    query = {"scope": scope, "scope_id": scope_id, "limit": str(PAGE)}
    while True:
        answer = account.call("GET", f"/v1/vault/items?{urlencode(query)}")
        items.extend(_meta(item) for item in rows_of(answer, "items"))
        cursor = answer.get("next_before")
        if cursor is None:
            return items
        if not isinstance(cursor, str) or cursor in seen:
            raise unverified("response_invalid")
        seen.add(cursor)
        query["before"] = cursor


def fetch(account: Account, item_id: str) -> dict[str, Any]:
    """`GET /v1/vault/items/{id}`."""
    return _meta(account.call("GET", f"/v1/vault/items/{segment(item_id)}"))


def _expiry(text: str | None) -> str | None:
    if text is None:
        return None
    try:
        return format_time(parse_time(text))
    except CryptoError:
        raise PlatformError("invalid_argument", reason="expires") from None


def _seal_put(
    account: Account,
    found: Collection,
    item: tuple[str, str],
    body: dict[str, Any],
    *,
    version: int,
    expires: str | None,
) -> dict[str, Any] | None:
    """Seal `body` as version + 1 of the item `(id, kind)` and store it at `version`; None after a concurrent write."""
    item_id, kind = item
    epoch, key = _sealing_key(account, found)
    fields = vault_format.new_header(
        id=item_id,
        scope=found.scope,
        scope_id=found.scope_id,
        kind=kind,
        version=version + 1,
        epoch=epoch,
        author=account.actor,
        ts=format_time(datetime.now(UTC)),
    )
    record = vault_format.seal_item(key, fields, body_json(body), account.signer.sig)
    put: dict[str, Any] = {"record": record, "expected_version": version}
    if expires is not None:
        put["expires_at"] = expires
    try:
        stored = account.call("PUT", f"/v1/vault/items/{segment(item_id)}", put)
    except PlatformError as error:
        if error.fields.get("hub_error") in CONCURRENT:
            refusals.settled(error)  # the caller reads again or fails; a reseal finds the item stored anew meanwhile
            return None
        raise
    return {"item_id": item_id, "version": stored.get("version")}


# --- commands ---


CLASSES = {
    "lower": string.ascii_lowercase,
    "upper": string.ascii_uppercase,
    "digits": string.digits,
    "symbols": "!#$%&*+-.:;<=>?@_~",
}
"""The kinds of characters of a generated password; the symbols are those most sites accept (`--symbols` names others).
"""
LENGTH_DEFAULT, LENGTH_MIN, LENGTH_MAX = 24, 12, 256


def generated(length: int, without: Sequence[str], symbols: str | None) -> str:
    """A random password of `length` characters that holds at least one of every kind not left out. Every password of
    that form is equally likely: one that misses a kind is drawn again."""
    kinds = {name: text for name, text in CLASSES.items() if name not in without}
    if symbols is not None:
        special = "".join(sorted(set(symbols)))
        if "symbols" not in kinds or not special or any(not "!" <= char <= "~" or char.isalnum() for char in special):
            raise PlatformError("invalid_argument", reason="generate")
        kinds["symbols"] = special
    if not kinds or not LENGTH_MIN <= length <= LENGTH_MAX:
        raise PlatformError("invalid_argument", reason="generate")
    alphabet = "".join(kinds.values())
    while True:
        found = "".join(secrets.choice(alphabet) for _ in range(length))
        if all(set(found) & set(text) for text in kinds.values()):
            return found


def _new_fields(args: Any, context: Context) -> object:
    """The fields of a new item: of stdin, or with `--generate` a password made here with the username and address of
    the options; stdin is not read then, and the password is never shown."""
    named = {name: value for name, value in (("username", args.username), ("url", args.url)) if value is not None}
    ruled = args.length is not None or args.without or args.symbols is not None
    if not args.generate:
        if named or ruled:
            raise PlatformError("invalid_argument", reason="generate")
        return _fields(context)
    if args.kind != "login":
        raise PlatformError("invalid_argument", reason="generate")
    length = LENGTH_DEFAULT if args.length is None else args.length
    return {**named, "password": generated(length, args.without or (), args.symbols)}


def add(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`vault add`: a new item; with `--generate` the answer is its ID alone."""
    found = collection(account, args)
    expires = _expiry(args.expires)
    body: dict[str, Any] = {"name": args.name, "fields": _new_fields(args, context)}
    if args.purpose is not None:
        body["purpose"] = args.purpose
    if args.tag:
        body["tags"] = list(args.tag)
    if not valid_body(args.kind, body):
        raise PlatformError("invalid_argument", reason="item")
    item = (uuid7(), args.kind)
    stored = _seal_put(account, found, item, body, version=0, expires=expires)
    body.clear()
    if stored is None:
        raise PlatformError("hub_refused", hub_error="version_conflict")
    if args.generate:
        return {"item_id": stored["item_id"]}
    return {**stored, "kind": args.kind, "name": args.name, "scope": found.scope, "scope_id": found.scope_id}


def _entry(account: Account, meta: dict[str, Any], resigner: Resigner) -> dict[str, Any]:
    entry = {
        key: meta.get(key)
        for key in ("id", "kind", "version", "scope", "scope_id", "expires_at", "revoked_at", "policy", "vm")
    }
    try:
        _header, body = open_item(account, meta)
    except Unverifiable as error:
        personal = meta.get("scope") == CRED and error.code == "author_not_writer"
        hint = resigner.hint(meta.get("record")) if personal else {}
        return {**entry, "status": "unverifiable", "code": error.code, **hint}
    shown = {"name": body["name"], "purpose": body.get("purpose"), "tags": body.get("tags", [])}
    body.clear()
    return {**entry, "status": "verified", **shown}


def list_items(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    found = collection(account, args)
    items = listed(account, found.scope, found.scope_id)
    resigner = Resigner(account)  # reads the logs only for a personal item a former author wrote
    entries = [_entry(account, item, resigner) for item in items]
    return {"scope": found.scope, "scope_id": found.scope_id, "items": entries}


def rotate(account: Account, args: Any, context: Context) -> dict[str, Any]:
    item_id = uuid_argument(args.id)
    given = _expiry(args.expires)
    new_fields = _fields(context)
    for _attempt in range(2):
        meta = fetch(account, item_id)
        try:
            header, body = open_item(account, meta)
        except Unverifiable as error:
            raise unverified(error.code) from None
        kind = str(header["kind"])
        if args.merge and isinstance(new_fields, dict):
            body["fields"] = {**body["fields"], **new_fields}
        else:
            body["fields"] = new_fields
        if not valid_body(kind, body):
            raise PlatformError("invalid_argument", reason="item")
        expires = given if given is not None else meta.get("expires_at")
        version = int(str(header["version"]))
        stored = _seal_put(account, _from_meta(meta), (item_id, kind), body, version=version, expires=expires)
        body.clear()
        if stored is not None:
            return stored
    raise PlatformError("hub_refused", hub_error="version_conflict")


def _resealable(
    account: Account, meta: Mapping[str, Any], resigner: Resigner | None
) -> tuple[dict[str, Any], dict[str, Any], bool] | None:
    """The header and body of a personal item and whether it opens only through `resigner` (a replaced agent of the
    user wrote it, ADR-082 section 9.14); None for one that does not open."""
    try:
        return (*open_item(account, meta), False)
    except Unverifiable as error:
        if resigner is None or error.code != "author_not_writer":
            return None
    try:
        return (*open_item(account, meta, resigner), True)
    except Unverifiable:
        return None


def reseal_personal(account: Account, resigner: Resigner | None) -> int:
    """After a rotation of `CK` (`credkey.FURTHER`): every personal item that is not revoked and is sealed under an
    older epoch than the user's newest `CK` - or that opens only through `resigner` because a replaced agent of the
    user wrote it, also under the newest epoch (ADR-082 section 9.14, "never orphan") - is sealed again by the actor
    under the newest `CK`, as version + 1 with the same ID, kind, body and expiry; the count. An item that does not
    open is left as it is (`vault list` names it), and so is one a concurrent write changed
    (`version_conflict`/`epoch_stale`: the next run sees it again); another refusal of the hub fails the step, which
    runs again - raised once every other item was tried. The newest sealable epoch comes from `cred_epochs` and the
    key is asked for only when an item needs sealing (`_seal_put`), as `mailboxes.resign_replaced` does: an account
    without a sealable `CK` and nothing to re-seal counts 0."""
    epoch = max((found for found, (_key, sealable) in account.cred_epochs().items() if sealable), default=None)
    done = 0
    failure: PlatformError | None = None
    for meta in listed(account, CRED, account.user_id):
        if meta.get("revoked_at") is not None:
            continue
        found = _resealable(account, meta, resigner)
        if found is None:
            continue
        header, body, resigned = found
        if header["epoch"] == epoch and not resigned:
            body.clear()
            continue
        item = (str(header["id"]), str(header["kind"]))
        try:
            stored = _seal_put(
                account,
                _from_meta(meta),
                item,
                body,
                version=int(str(header["version"])),
                expires=meta.get("expires_at"),
            )
        except PlatformError as error:
            failure = failure or error
            continue
        finally:
            body.clear()
        if stored is not None:
            done += 1
    if failure is not None:
        raise failure
    return done


def revoke(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    item_id = uuid_argument(args.id)
    answer = account.call("POST", f"/v1/vault/items/{segment(item_id)}/revoke", {})
    return {"item_id": item_id, "revoked_at": answer.get("revoked_at")}


def _ids(values: list[str] | None, bound: int, reason: str) -> list[str] | None:
    if not values:
        return None
    found = sorted({uuid_argument(value) for value in values})
    if len(found) > bound:
        raise PlatformError("invalid_argument", reason=reason)
    return found


def policy(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    item_id = uuid_argument(args.id)
    wgs, tasks = _ids(args.wg, MAX_POLICY_WGS, "wg"), _ids(args.task, MAX_POLICY_TASKS, "task")
    tools = sorted(set(args.tool)) if args.tool else None
    if (args.no_wg and wgs) or (args.any_task and tasks) or (args.any_tool and tools):
        raise PlatformError("invalid_argument", reason="policy")
    if not (wgs or tasks or tools or args.no_wg or args.any_task or args.any_tool):
        raise PlatformError("invalid_argument", reason="nothing_to_change")
    current = fetch(account, item_id)["policy"]
    changed = {
        "wgs": [] if args.no_wg else wgs if wgs is not None else current.get("wgs"),
        "tasks": None if args.any_task else tasks if tasks is not None else current.get("tasks"),
        "tools": None if args.any_tool else tools if tools is not None else current.get("tools"),
    }
    answer = account.call("PUT", f"/v1/vault/items/{segment(item_id)}/policy", {"policy": changed})
    return {"item_id": item_id, "policy": answer.get("policy")}


def vm(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """The release of an item into the VMs of one task, or its end (module docstring)."""
    item_id = uuid_argument(args.id)
    if args.off == (args.task is not None) or (args.off and args.confirm):
        raise PlatformError("invalid_argument", reason="vm")
    if not 1 <= args.minutes <= MAX_VM_MINUTES:
        raise PlatformError("invalid_argument", reason="minutes")
    body: dict[str, Any] = {"task_id": None}
    if not args.off:
        body = {"task_id": uuid_argument(args.task), "minutes": args.minutes, "confirm": bool(args.confirm)}
    answer = account.call("PUT", f"/v1/vault/items/{segment(item_id)}/vm", body)
    return {"item_id": item_id, "vm": answer.get("vm")}


def confirm(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """The owner's confirmation of one session of the released task for SSH forwarding (module docstring)."""
    item_id, session_id = uuid_argument(args.id), uuid_argument(args.session)
    answer = account.call("PUT", f"/v1/vault/items/{segment(item_id)}/vm/sessions/{segment(session_id)}", {})
    return {"item_id": item_id, "vm": answer.get("vm")}


# --- the owner's Telegram account (ADR-904 stage S2b) ---

MESSAGE_FIELDS = ("chat", "text", "reply_to")
SIGN_IN_PROGRAM = (sys.executable, "-m", "agent_platform.telegramlogin")
"""The sign-in program (`agent_platform.telegramlogin`): a process of its own on the owner's computer, so neither it nor
the Telegram client library is in the agent tool's import closure (ADR-904 stage S2b, key-model.md KM-37)."""
SIGN_IN_REASONS = frozenset({"api_id", "api_hash", "phone", "code", "password", "dc", "app", "flood", "refused"})
SIGN_IN_ERRORS = frozenset({"invalid_argument", "telegram_refused", "telegram_unreachable"})


def telegram_sign_in(context: Context) -> dict[str, str]:
    """The fields of the owner's sign-in (`SIGN_IN_PROGRAM`, its module docstring): the program reads this command's
    standard input - the terminal itself, or the text a caller gave - and asks on its standard error; its one answer
    line comes back here and is never printed. A failure keeps the program's code and reason; an answer of another
    form (the program did not run: the client library is missing) is `internal`."""
    environ = {**os.environ, **context.environ}
    try:
        descriptor = context.stdin.fileno()
    except (AttributeError, OSError, ValueError):  # a text stream without a descriptor (a caller's own input)
        done = subprocess.run(
            SIGN_IN_PROGRAM, input=context.stdin.read(), stdout=subprocess.PIPE, text=True, env=environ, check=False
        )
    else:
        done = subprocess.run(
            SIGN_IN_PROGRAM, stdin=descriptor, stdout=subprocess.PIPE, text=True, env=environ, check=False
        )
    lines = done.stdout.strip().splitlines()
    try:
        answer = json.loads(lines[-1]) if lines else None
    except ValueError:
        answer = None
    if isinstance(answer, dict) and done.returncode == 0 and isinstance(answer.get("fields"), dict):
        return {str(key): str(value) for key, value in answer["fields"].items()}
    if isinstance(answer, dict) and answer.get("error") in SIGN_IN_ERRORS:
        reason = answer.get("reason")
        raise PlatformError(str(answer["error"]), **({"reason": reason} if reason in SIGN_IN_REASONS else {}))
    raise PlatformError("internal")


PHASE_REFUSALS = frozenset({"code", "password", "phone", "app", "flood", "refused"})
"""The device's reasons of a `telegram.signin` Telegram refused: `telegram_refused` with the reason, as the sign-in in
one process names them; `unreachable` is `telegram_unreachable`, every other failure `device_request_failed`."""
PHASE_PROMPTS = {
    "api_id": "api_id (my.telegram.org): ",
    "api_hash": "api_hash: ",
    "phone": "phone number (+<country><number>): ",
}
PHASE_WAITING: Mapping[str, str] = {
    "waiting": "the device's first answer",
    "code": "the code Telegram sends to the account's own devices: Telegram's condition of every sign-in",
    "password": "the account's two-step password: Telegram's condition for an account that has one",
}
"""What a step of the sign-in in phases that has not ended waits for (`waiting_for` of the answer)."""
PHASE_WAIT_S = 60


def telegram_in_phases(args: Any) -> bool:
    """Whether `vault telegram` runs through a device in phases (module docstring): in a session always - the
    sign-in program needs a terminal that stays open -, else when an option of that form is given."""
    if relay.relay_path() is not None or args.code_stdin or args.password_stdin:
        return True
    return args.request is not None or args.device is not None


def _phase_lines(context: Context, names: Sequence[str]) -> list[str]:
    """One line of standard input per name; a prompt on standard error only at a terminal. Fewer or more lines are
    `invalid_argument` (`stdin`); nothing read is printed or put into an error."""
    stream = context.stdin
    lines: list[str] = []
    if getattr(stream, "isatty", lambda: False)():
        for name in names:
            sys.stderr.write(PHASE_PROMPTS[name])
            sys.stderr.flush()
            lines.append(stream.readline().removesuffix("\n").removesuffix("\r"))
        return lines
    lines = [line.removesuffix("\r") for line in context.read_stdin().split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    if len(lines) != len(names):
        raise PlatformError("invalid_argument", reason="stdin")
    return lines


def _phase_failed(prepared: dict[str, Any], found: dict[str, Any]) -> PlatformError:
    """The failure of a `telegram.signin` the device ended (`PHASE_REFUSALS`)."""
    reason = found.get("reason")
    if reason in PHASE_REFUSALS:
        return PlatformError("telegram_refused", reason=reason, request_id=prepared["id"])
    if reason == "unreachable":
        return PlatformError("telegram_unreachable", request_id=prepared["id"])
    why = {} if reason is None else {"reason": reason}
    return PlatformError("device_request_failed", failure=found["code"], request_id=prepared["id"], **why)


def _phase_sealed(account: Account, found: dict[str, Any]) -> dict[str, Any]:
    """Seal the fields of a finished `telegram.signin` into its item, as the sign-in in one process does: as the new
    fields of the item the tool's note names, or as the new item it describes. A note out of form is an answer
    that does not verify (`response_invalid`) and fields out of form `invalid_argument` (`item`): nothing is stored."""
    fields = {str(name): str(value) for name, value in found["fields"].items()}
    forms = (
        ("api_id", telegramform.API_ID_RE),
        ("api_hash", telegramform.API_HASH_RE),
        ("session", telegramform.SESSION_RE),
    )
    if any(pattern.fullmatch(fields.get(name, "")) is None for name, pattern in forms):
        raise PlatformError("invalid_argument", reason="item")
    note = found["item"]
    if set(note) == {"id"} and isinstance(note["id"], str):
        return _replaced(account, uuid_argument(note["id"]), fields)
    new = note.get("new") if set(note) == {"new"} else None
    known = {"name", "purpose", "tags", "scope", "scope_id", "org"}
    if not isinstance(new, dict) or not {"name", "scope", "scope_id"} <= set(new) <= known:
        raise unverified("response_invalid")
    org = new.get("org")
    where = Collection(str(new["scope"]), str(new["scope_id"]), None if org is None else str(org))
    body: dict[str, Any] = {"name": new["name"], "fields": fields}
    body |= {name: new[name] for name in ("purpose", "tags") if name in new}
    if not valid_body(telegramform.KIND, body):
        raise PlatformError("invalid_argument", reason="item")
    stored = _seal_put(account, where, (uuid7(), telegramform.KIND), body, version=0, expires=None)
    body.clear()
    if stored is None:
        raise PlatformError("hub_refused", hub_error="version_conflict")
    return {**stored, "kind": telegramform.KIND, "name": new["name"], "scope": where.scope, "scope_id": where.scope_id}


def _phase_step(prepared: dict[str, Any], root: str | None, found: dict[str, Any]) -> dict[str, Any]:
    """The answer of a step of the sign-in in phases that has not ended: what it waits for and the command that
    answers it. `root` is the request phase one answered, None when this call only read a request again: the one that
    answers `code` is the first request itself, and of any other one the tool knows its own ID alone."""
    step = str(found["step"])
    first = root or (str(prepared["id"]) if step == "code" else "<the request_id of the first call>")
    command = f"agent-platform vault telegram --request {first}"
    then = {
        "code": f"{command} --code-stdin (the code on stdin)",
        "password": f"{command} --password-stdin (the password on stdin)",
    }.get(step, f"agent-platform vault telegram --request {prepared['id']} --wait {PHASE_WAIT_S}")
    result = {"request_id": root or prepared["id"], "device_id": prepared["device"], "step": step}
    if root is not None and prepared["id"] != root:
        result["follow_up_id"] = prepared["id"]
    return {**result, "waiting_for": PHASE_WAITING.get(step, PHASE_WAITING["waiting"]), "next": then}


def _phase_start(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """Phase one of `vault telegram` through a device: the root of `telegram.signin` with the app and the phone number
    from stdin; the device asks Telegram for the code."""
    devicereq.check_wait(args.wait)
    if (args.id is None) == (args.name is None) or (args.id is not None and (args.wg or args.org or args.tag)):
        raise PlatformError("invalid_argument", reason="telegram")
    note: dict[str, Any]
    if args.id is not None:
        item_id = uuid_argument(args.id)
        header, stored_body = _verified(account, fetch(account, item_id))
        stored_body.clear()
        if str(header["kind"]) != telegramform.KIND:
            raise PlatformError("invalid_argument", reason="kind")
        note = {"id": item_id}
    else:
        where = collection(account, args)
        new: dict[str, Any] = {"name": args.name, "scope": where.scope, "scope_id": where.scope_id}
        new |= {} if where.org is None else {"org": where.org}
        new |= {} if args.purpose is None else {"purpose": args.purpose}
        new |= {"tags": list(args.tag)} if args.tag else {}
        shown: dict[str, Any] = {name: new[name] for name in ("name", "purpose", "tags") if name in new}
        # the name, purpose and tags are checked before Telegram sends a code; the fields are placeholders of the form
        form: dict[str, Any] = {**shown, "fields": {"api_id": "1", "api_hash": "0" * 32, "session": "1" + "A" * 352}}
        if not valid_body(telegramform.KIND, form):
            raise PlatformError("invalid_argument", reason="item")
        note = {"new": new}
    api_id, api_hash, phone = _phase_lines(context, ("api_id", "api_hash", "phone"))
    forms = (("api_id", api_id, telegramform.API_ID_RE), ("api_hash", api_hash, telegramform.API_HASH_RE))
    for name, value, pattern in (*forms, ("phone", phone, telegramform.PHONE_RE)):
        if pattern.fullmatch(value) is None:
            raise PlatformError("invalid_argument", reason=name)
    body = {"api_id": api_id, "api_hash": api_hash, "phone": phone, "item": note}
    target = devicereq.choose_device(account, args.device)
    prepared = devicereq.submit(account, target, devicereq.TELEGRAM_SIGNIN, body)
    body.clear()
    found = devicereq.wait(account, prepared, args.wait, frozenset({"code", "failed"}))
    if found["step"] == "failed":
        raise _phase_failed(prepared, found)
    return _phase_step(prepared, prepared["id"], found)


def _phase_resume(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """A later phase of `vault telegram` through a device: the code (`--code-stdin`) or the two-step password
    (`--password-stdin`) from stdin goes to the device as a follow-up of the request, and the fields of a sign-in that
    finished are sealed (`_phase_sealed`). With neither option the request is only read again."""
    devicereq.check_wait(args.wait)
    if args.code_stdin and args.password_stdin:
        raise PlatformError("invalid_argument", reason="telegram")
    prepared = devicereq.resume(account, args.request, (devicereq.TELEGRAM_SIGNIN,))
    root: str | None = None
    steps = frozenset({"code", "password", "done", "failed"})
    if args.code_stdin or args.password_stdin:
        name = "code" if args.code_stdin else "password"
        text = context.read_stdin().removesuffix("\n").removesuffix("\r")
        valid = (
            telegramform.CODE_RE.fullmatch(text) is not None
            if name == "code"
            else 1 <= len(text) <= telegramform.MAX_PASSWORD and "\n" not in text
        )
        if not valid:
            raise PlatformError("invalid_argument", reason=name)
        root = prepared["id"]
        target = (prepared["device"], prepared["keys"])
        prepared = devicereq.submit(account, target, devicereq.TELEGRAM_SIGNIN, {name: text}, root)
        steps = frozenset({"password", "done", "failed"})
    found = devicereq.wait(account, prepared, args.wait, steps)
    if found["step"] == "failed":
        raise _phase_failed(prepared, found)
    if found["step"] == "done":
        stored = _phase_sealed(account, found)
        found.clear()
        return {"request_id": root or prepared["id"], **stored}
    return _phase_step(prepared, root, found)


def telegram(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`vault telegram`: sign in to the owner's Telegram account on this computer (`agent_platform.telegramlogin`) and
    store it as a new `telegram_account` item (`--name`, as `vault add`) or as the new fields of one (`--id`, as
    `vault rotate`); the fields are never printed. In phases through a device (`telegram_in_phases`; ADR-4749 section
    4) every phase is one call: the app and the phone number, then the code, then the two-step password where the
    account has one, each from stdin."""
    if args.request is not None:
        return _phase_resume(account, args, context)
    if telegram_in_phases(args):
        if args.code_stdin or args.password_stdin:
            raise PlatformError("invalid_argument", reason="telegram")  # a code or password belongs to a request
        return _phase_start(account, args, context)
    if (args.id is None) == (args.name is None) or (args.id is not None and (args.wg or args.org or args.tag)):
        raise PlatformError("invalid_argument", reason="telegram")
    if args.id is not None:
        item_id = uuid_argument(args.id)
        header, stored_body = _verified(account, fetch(account, item_id))
        stored_body.clear()
        if str(header["kind"]) != telegramform.KIND:
            raise PlatformError("invalid_argument", reason="kind")
    else:
        found = collection(account, args)
    fields = telegram_sign_in(context)
    if args.id is not None:
        return _replaced(account, item_id, fields)
    body: dict[str, Any] = {"name": args.name, "fields": fields}
    if args.purpose is not None:
        body["purpose"] = args.purpose
    if args.tag:
        body["tags"] = list(args.tag)
    if not valid_body(telegramform.KIND, body):
        raise PlatformError("invalid_argument", reason="item")
    stored = _seal_put(account, found, (uuid7(), telegramform.KIND), body, version=0, expires=None)
    body.clear()
    if stored is None:
        raise PlatformError("hub_refused", hub_error="version_conflict")
    return {**stored, "kind": telegramform.KIND, "name": args.name, "scope": found.scope, "scope_id": found.scope_id}


def _verified(account: Account, meta: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The header and body of an item that opens, `unverified` with its code otherwise (as `rotate`)."""
    try:
        return open_item(account, meta)
    except Unverifiable as error:
        raise unverified(error.code) from None


def _replaced(account: Account, item_id: str, fields: dict[str, str]) -> dict[str, Any]:
    """The item's fields replaced and sealed as version + 1 (as `rotate`; one retry after a concurrent write)."""
    for _attempt in range(2):
        meta = fetch(account, item_id)
        header, body = _verified(account, meta)
        body["fields"] = dict(fields)
        version = int(str(header["version"]))
        item = (item_id, telegramform.KIND)
        stored = _seal_put(account, _from_meta(meta), item, body, version=version, expires=meta.get("expires_at"))
        body.clear()
        if stored is not None:
            return stored
    raise PlatformError("hub_refused", hub_error="version_conflict")


def send(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`vault send --id [--confirm]`: the owner's confirmation per message of `telegram.send` with the item, on (every
    send then waits for this user) or off (ADR-904 decision 8; optional, never on by itself, E-11)."""
    item_id = uuid_argument(args.id)
    answer = account.call("PUT", f"/v1/vault/items/{segment(item_id)}/send", {"confirm": bool(args.confirm)})
    return {"item_id": item_id, "send": answer.get("send")}


MAIL_FIELDS = ("to", "cc", "bcc", "subject", "body")
"""The fields of a held `mail.send` that `vault held` shows (ADR-904 stage S2a)."""
MAILBOX = "mailbox"
"""The subject of a held `mail.send` (`agent_hub.vault.hold`); a hold without a subject is a vault item's."""


def _message(account: Account, held: Mapping[str, Any]) -> dict[str, Any] | None:
    """The message of a held send, opened from its operation's sealed parameters in the task's events and verified
    (`tasks.open_verified`): chat, text and reply of a `telegram.send` with the held item, or recipients, subject and
    body of a `mail.send` (subject `mailbox`); None when none opens."""
    from agent_platform.reader import scope_events  # noqa: PLC0415 - only the held sends read the events
    from agent_platform.tasks import open_verified  # noqa: PLC0415

    mail = held.get("subject") == MAILBOX
    kind, fields = ("mail.send", MAIL_FIELDS) if mail else ("telegram.send", MESSAGE_FIELDS)
    org, wg, task, ref = (str(held[key]) for key in ("org_id", "wg_id", "task_id", "operation_id"))
    for event in scope_events(account, wg, {"kinds": "operation.params", "task": task, "ref": ref}):
        opened = open_verified(account, org, wg, event)
        body = None if opened is None or opened.get("task") != task else opened.get("body")
        if not isinstance(body, dict) or body.get("operation_id") != ref or body.get("type") != kind:
            continue
        params = body.get("params")
        if isinstance(params, dict) and (mail or params.get("item") == held.get("item_id")):
            return {name: params[name] for name in fields if name in params}
    return None


def _held(account: Account) -> list[dict[str, Any]]:
    answer = account.call("GET", "/v1/me/vault-confirmations")
    return [entry for entry in rows_of(answer, "confirmations") if isinstance(entry, dict)]


def held(account: Account, _args: Any, _context: Context) -> dict[str, Any]:
    """`vault held`: the sends the hub holds for the user's confirmation - Telegram messages and mails - each with its
    message."""
    return {"confirmations": [{**entry, "message": _message(account, entry)} for entry in _held(account)]}


def decide(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`vault decide --operation [--id] [--deny]`: send (or decline) one held message or mail; `--id` names the item or
    mailbox when the operation is held for more than one of the user's (`invalid_argument` `id` otherwise); the answer
    names the message again."""
    operation = uuid_argument(args.operation)
    wanted = None if args.id is None else uuid_argument(args.id)
    found = [
        entry
        for entry in _held(account)
        if entry.get("operation_id") == operation and wanted in (None, entry.get("item_id"))
    ]
    if not found:
        raise PlatformError("not_found")
    if len(found) > 1:
        raise PlatformError("invalid_argument", reason="id")
    message = _message(account, found[0])
    path = f"/v1/vault/items/{segment(str(found[0]['item_id']))}/confirmations/{segment(operation)}"
    answer = account.call("PUT", path, {"allow": not args.deny})
    return {"confirmation": answer.get("confirmation"), "message": message}


def _collection_options(sub: Any) -> None:
    sub.add_argument("--wg", help="the collection of this workgroup (default: your personal collection)")
    sub.add_argument("--org", help="the collection of this organization")


def _register_add(tree: Tree, group: Any) -> None:
    sub = tree.command(
        group,
        "add",
        add,
        "add an item; its fields as one JSON object on stdin, or a login whose password is made here and never shown",
        writes=True,
        example="printf '%s' \"$FIELDS_JSON\" | agent-platform vault add --kind api_key --name tracker --wg <wg_id>",
        words="tresor geheimnis hinzufügen speichern zugang passwort erzeugen generieren vault add secret item store "
        "password generate random",
        then="agent-platform browser type --session <session_id> --target <ref> --item <item_id>",
    )
    sub.add_argument("--generate", action="store_true", help="make the password of a login; prints only the item's ID")
    sub.add_argument("--username", help="with --generate: the login's user name")
    sub.add_argument("--url", help="with --generate: the site (https); the browser types the password only there")
    sub.add_argument(
        "--length", type=int, help=f"with --generate: {LENGTH_MIN}-{LENGTH_MAX} characters (default {LENGTH_DEFAULT})"
    )
    sub.add_argument(
        "--without", action="append", choices=tuple(CLASSES), help="with --generate: none of this kind (repeatable)"
    )
    sub.add_argument("--symbols", help="with --generate: only these symbols")
    sub.add_argument("--kind", required=True, choices=KINDS)
    sub.add_argument("--name", required=True, help="1 to 120 printable characters")
    sub.add_argument("--purpose", help="what it is for (up to 500 characters)")
    sub.add_argument("--tag", action="append", help="a tag [a-z0-9][a-z0-9_-]{0,31} (repeatable, up to 20)")
    sub.add_argument("--expires", help="when it expires (YYYY-MM-DDTHH:MM:SS.mmmZ)")
    _collection_options(sub)


def register(tree: Tree) -> None:
    group = tree.group("vault", "the agent vault: items sessions use without seeing them (never a plain value)")
    sub = tree.command(
        group,
        "list",
        list_items,
        "the items of a collection: name, purpose, tags, kind, expiry, revocation, policy (never a value)",
        example="agent-platform vault list --wg <wg_id>",
        words="tresor geheimnisse zugänge auflisten vault secrets items list overview",
    )
    _collection_options(sub)
    _register_add(tree, group)
    sub = tree.command(
        group,
        "rotate",
        rotate,
        "replace the fields of an item (new values as one JSON object on stdin)",
        writes=True,
        example="printf '%s' \"$FIELDS_JSON\" | agent-platform vault rotate --id <item_id>",
        words="tresor rotieren erneuern geheimnis ersetzen vault rotate renew secret replace",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--expires", help="the new expiry (default: the item's expiry stays)")
    sub.add_argument(
        "--merge", action="store_true", help="replace only the fields on stdin; the others keep their stored values"
    )
    sub = tree.command(
        group,
        "revoke",
        revoke,
        "revoke an item at once: no session or device uses it again",
        writes=True,
        example="agent-platform vault revoke --id <item_id>",
        words="tresor widerrufen sperren geheimnis vault revoke disable secret",
    )
    sub.add_argument("--id", required=True)
    sub = tree.command(
        group,
        "policy",
        policy,
        "which workgroups, tasks and tools may use an item; what is not given stays",
        writes=True,
        example="agent-platform vault policy --id <item_id> --wg <wg_id> --tool web_request",
        words="tresor freigeben richtlinie arbeitsgruppe werkzeug vault policy release workgroup tool task",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--wg", action="append", help="a workgroup whose tasks may use it (repeatable; replaces)")
    sub.add_argument("--no-wg", action="store_true", help="no workgroup may use it")
    sub.add_argument("--task", action="append", help="a task that may use it (repeatable; replaces)")
    sub.add_argument("--any-task", action="store_true", help="every task of those workgroups")
    sub.add_argument("--tool", action="append", choices=TOOLS, help="a tool that may use it (repeatable; replaces)")
    sub.add_argument("--any-tool", action="store_true", help="every tool")
    sub = tree.command(
        group,
        "vm",
        vm,
        "release an item into the work and test VMs of one task for at most 8 hours, or end the release",
        writes=True,
        example="agent-platform vault vm --id <item_id> --task <task_id> --minutes 120",
        words="tresor arbeits vm test umgebung datei freigeben vault vm work test environment file release task",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--task", help="the task whose work and test VMs get the item (one of yours)")
    sub.add_argument("--minutes", type=int, default=MAX_VM_MINUTES, help="how long, 1 to 480 (default 480: 8 hours)")
    sub.add_argument("--off", action="store_true", help="end the release")
    sub.add_argument(
        "--confirm", action="store_true", help="SSH forwarding only for sessions you confirm (vault confirm; optional)"
    )
    sub = tree.command(
        group,
        "confirm",
        confirm,
        "confirm one session of the released task for SSH forwarding of an item (when its release asks for it)",
        writes=True,
        example="agent-platform vault confirm --id <item_id> --session <session_id>",
        words="tresor ssh schlüssel sitzung bestätigen vault ssh key session confirm",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--session", required=True, help="a session of the task the item is released for")
    sub = tree.command(
        group,
        "telegram",
        telegram,
        "sign in to your Telegram account once and store it as an item (api_id, api_hash, phone, code on stdin)",
        writes=True,
        example="agent-platform vault telegram --name telegram",
        words="tresor telegram konto anmelden code nachrichten vault telegram account sign in login messages",
        then="agent-platform vault policy --id <item_id> --wg <wg_id> --tool telegram",
    )
    sub.add_argument("--id", help="sign in again into this telegram_account item (instead of --name)")
    sub.add_argument("--name", help="a new item of this name, 1 to 120 printable characters")
    sub.add_argument("--purpose", help="what it is for (up to 500 characters)")
    sub.add_argument("--tag", action="append", help="a tag [a-z0-9][a-z0-9_-]{0,31} (repeatable, up to 20)")
    _collection_options(sub)
    sub.add_argument("--request", help="continue the sign-in of this request (the ID an earlier call answered)")
    sub.add_argument("--code-stdin", action="store_true", help="with --request: the code Telegram sent, from stdin")
    sub.add_argument("--password-stdin", action="store_true", help="with --request: the two-step password, from stdin")
    sub.add_argument("--device", help="the execution device that signs in (default: an online one of the user)")
    sub.add_argument("--wait", type=int, default=PHASE_WAIT_S, help="seconds to wait for the device (0-600)")
    sub = tree.command(
        group,
        "send",
        send,
        "every Telegram message sent with an account item waits for your confirmation (--confirm), or not",
        writes=True,
        example="agent-platform vault send --id <item_id> --confirm",
        words="tresor telegram senden bestätigen nachricht vault telegram send confirm message",
    )
    sub.add_argument("--id", required=True)
    sub.add_argument("--confirm", action="store_true", help="each telegram.send waits for you (without: off)")
    tree.command(
        group,
        "held",
        held,
        "the Telegram messages and mails sessions want to send that wait for your confirmation, with their content",
        example="agent-platform vault held",
        words="tresor telegram postfach offene nachrichten mails bestätigungen vault held pending confirmations",
        then="agent-platform vault decide --operation <operation_id>",
    )
    sub = tree.command(
        group,
        "decide",
        decide,
        "send a held Telegram message or mail (or --deny: do not send it)",
        writes=True,
        example="agent-platform vault decide --operation <operation_id>",
        words="tresor telegram postfach nachricht mail senden ablehnen vault decide send deny message mail",
    )
    sub.add_argument("--operation", required=True, help="the telegram.send or mail.send operation of vault held")
    sub.add_argument("--id", help="the item or mailbox of vault held, when the operation is held for more than one")
    sub.add_argument("--deny", action="store_true", help="decline the message: it is not sent")
