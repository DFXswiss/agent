"""One vault item for one use of one session (ADR-101 decisions 2 and 4, ADR-904 stage S1b; 03-api.md section 4.8).

`use(context, session, item_id, tool, kinds)` asks the hub for the item (`POST /v1/device/vault/items/{id}/use` with
the session and the tool, `device:session`). The hub decides every use and audits it as `vault.use` (rule E-76): it
answers the sealed record only to the device rule E-62 names - for a session on a platform device the central executor
that serves its workgroup, never the runner device the session runs on; for a session on a device of an organization
that device, and the target of a placed test run of it while that one runs - and only while the item's policy names the
session's workgroup, task and tool. Its refusals reach the session in plain words (E-05), each with what the owner can
do:

- `403 forbidden` with `detail.reason` (`revoked`, `expired`, `workgroup`, `task`, `tool`, `owner`) -> `rights_denied`
  with the sentence of the reason (`REASONS`);
- `403 forbidden` without a reason: this device may not use items for the session (`CENTRAL`; on a platform device the
  central executor of ADR-538 is not live for the workgroup yet) -> `rights_denied`;
- `404 not_found`: no such item, the session ended, or this device does not hold the key of the item's collection
  (`NOT_FOUND`) -> `not_found`;
- a hub that cannot be reached, `429` or `5xx` -> `hub_unreachable` (retried; `Unreachable` carries the hub's
  `Retry-After` seconds when it sent them); any other refusal -> `upstream_error`.

An item of a kind the tool cannot use is refused before anything is opened (`params_invalid`, `KIND`). The record is
then opened on this device only (`opened`): the answer names the item asked for and its header the same item,
collection and kind; the author is a writer of the collection - for a personal item (`cred`) the owner or an active
agent of the owner, never a device (04-crypto.md section 4.4a); for a workgroup's item a user with write access and for
an organization's item an admin, in a state of the verified log in which the collection's key epoch was the record's
epoch (the reader's rule of `agent_platform.vault`); the signature verifies, this device holds the collection's key of
that epoch and the body has the kind's fields (`FIELDS`). A record that fails any of these is `not_found` with
`UNUSABLE` - it is never used. The opened fields live only in the returned `Opened` (left out of its `repr`), are
never logged and never leave the device.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.crypto import vault as vault_format
from agent_runner.crypto.encoding import b64u_decode, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import WRITE
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.book import OrgBook, book_for
from agent_runner.orgs.db import session as store_session
from agent_runner.orgs.keys import load_scope_key
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

CRED, WG, ORG = vault_format.SCOPES
TARGET = "/v1/device/vault/items/{id}/use"
MAX_FIELD = 16384
"""A field of an item body (`contracts/vault/<kind>.json`)."""
FIELDS: Mapping[str, tuple[frozenset[str], frozenset[str]]] = {
    "api_key": (frozenset({"key"}), frozenset({"header", "url", "query", "prefix"})),
    "login": (frozenset({"password"}), frozenset({"username", "url"})),
    "secure_note": (frozenset({"text"}), frozenset()),
    "ssh_key": (frozenset({"private_key"}), frozenset({"public_key", "user", "hosts"})),
    "telegram_account": (frozenset({"api_id", "api_hash", "session"}), frozenset()),
}
"""The required and optional fields of the kinds a tool of this area uses (`contracts/vault/<kind>.json`)."""
REASONS: Mapping[str, str] = {
    "revoked": "The vault item is revoked; nothing was sent. The owner adds a new item.",
    "expired": "The vault item has expired; nothing was sent. The owner renews it (agent-platform vault rotate).",
    "workgroup": (
        "The vault item's policy does not name this workgroup; nothing was sent. The owner releases it with"
        " agent-platform vault policy --wg."
    ),
    "task": (
        "The vault item's policy does not name this task; nothing was sent. The owner releases it with"
        " agent-platform vault policy --task (or --any-task)."
    ),
    "tool": (
        "The vault item's policy does not allow web requests; nothing was sent. The owner allows them with"
        " agent-platform vault policy --tool web_request (or --any-tool)."
    ),
    "owner": (
        "This personal vault item serves only its owner's tasks in a workgroup of the owner's private organization in"
        " which the owner alone writes (ADR-904 decision 13); nothing was sent."
    ),
}
"""The hub's refusals of a use (`agent_hub.vault.store.REASONS`), each with the owner's remedy (E-05)."""
CENTRAL = (
    "This device may not use vault items for this session; nothing was sent. For a session on a platform device only"
    " the central executor of the platform uses them (rule E-62, ADR-538), and none serves this workgroup yet."
)
NOT_FOUND = (
    "The vault item is not known, or the device that executes the request does not hold the key of its collection;"
    " nothing was sent. Check the item's ID with agent-platform vault list."
)
UNUSABLE = (
    "The vault item cannot be used: its record does not verify or open on this device, or its fields do not match its"
    " kind; nothing was sent. The owner stores it again with agent-platform vault rotate."
)
KIND = "A vault item of kind {kind} cannot be used for a web request; use an item of kind api_key or login."
UNREACHABLE = "The platform could not reach the hub for the vault item; try again."
REFUSED = "The hub refused the vault item for this device ({code}); nothing was sent."


@dataclass(frozen=True)
class Words:
    """The sentences of the refusals of one tool (the hub's reasons, the device that may not ask, a kind the tool
    cannot use with `{kind}`); `WEB` those of the web request, `agent_runner.vaultuse.vm.WORDS` those of the VMs.
    `codes` names a reason whose code is not `rights_denied` (the tool `telegram`'s `rate`: `limit_exceeded`)."""

    reasons: Mapping[str, str]
    central: str
    kind: str
    codes: Mapping[str, str] = field(default_factory=dict)


WEB = Words(REASONS, CENTRAL, KIND)


@dataclass(frozen=True)
class Opened:
    """One opened item: its ID, collection scope and kind, and its fields (never printed)."""

    item_id: str
    scope: str
    kind: str
    fields: Mapping[str, str] = field(repr=False)


class Unreachable(CheckFailed):
    """`hub_unreachable`, with the hub's `Retry-After` seconds of a `429` or `5xx` when it sent one (None otherwise)."""

    def __init__(self, retry_after: int | None = None) -> None:
        super().__init__("hub_unreachable", message=UNREACHABLE)
        self.retry_after = retry_after


def _refusal(refused: HubRefusal, words: Words = WEB) -> CheckFailed:
    """The failure of a refusal of the hub (module docstring)."""
    if refused.status == 429 or refused.status >= 500:
        return Unreachable(refused.retry_after)
    if refused.status == 404:
        return CheckFailed("not_found", message=NOT_FOUND)
    if refused.status == 403:
        reason = refused.detail.get("reason")
        if isinstance(reason, str) and reason in words.reasons:
            return CheckFailed(words.codes.get(reason, "rights_denied"), message=words.reasons[reason])
        return CheckFailed("rights_denied", message=words.central)
    return CheckFailed("upstream_error", message=REFUSED.format(code=refused.code))


async def ask(
    context: Any, session_id: str, item_id: str, tool: str, words: Words = WEB, *, operation_id: str | None = None
) -> dict[str, Any]:
    """The hub's answer to the use of the item for the session and the tool (module docstring); the tool `telegram`
    names its operation (`operation_id`, ADR-904 stage S2b)."""
    sync = runtime(context)
    if sync is None:
        raise Unreachable
    body = {"session_id": session_id, "tool": tool}
    if operation_id is not None:
        body["operation_id"] = operation_id
    try:
        answer = await sync.client.request("POST", TARGET.format(id=item_id), body)
    except HubTransportError:
        raise Unreachable from None
    except HubRefusal as refused:
        raise _refusal(refused, words) from None
    return dict(answer)


def _personal_key(book: OrgBook, owner: str, author: str) -> bytes | None:
    """The owner or an active agent of the owner in a verified log of an acting organization (never a device)."""
    for org in book.acting_orgs():
        log = book.log(org)
        state = None if log is None else log.state
        found = None if state is None else state.member(author)
        if found is not None and owner in {author, found.parent}:
            return b64u_decode(found.sig, 32)
    return None


def _writer_key(book: OrgBook, org: str | None, scope: str, scope_id: str, *, author: str, epoch: int) -> bytes | None:
    """The key of `author` from the newest state of the organization's verified log in which it was a writer of the
    collection (workgroup: `write` access; organization: an admin) while the collection's epoch was `epoch`."""
    log = None if org is None else book.log(org)
    for state in reversed(() if log is None else log.states):
        principal = state.principals.get(author)
        if principal is None or state.epoch(scope, scope_id) != epoch:
            continue
        if state.wg_access(author, scope_id) == WRITE if scope == WG else state.is_admin(author):
            return b64u_decode(principal.sig, 32)
    return None


def author_key(book: OrgBook, scope: str, scope_id: str, author: str, epoch: int) -> bytes | None:
    """The key of a writer of the collection (module docstring), None for anybody else."""
    if scope == CRED:
        return _personal_key(book, scope_id, author)
    org = book.org_of_wg(scope_id) if scope == WG else scope_id
    return _writer_key(book, org, scope, scope_id, author=author, epoch=epoch)


def valid_fields(kind: str, fields: object) -> bool:
    """The kind's required and some of its optional fields, each a text of 1 to `MAX_FIELD` characters."""
    required, optional = FIELDS[kind]
    return (
        isinstance(fields, dict)
        and required <= set(fields) <= required | optional
        and all(isinstance(value, str) and 0 < len(value) <= MAX_FIELD for value in fields.values())
    )


async def opened(context: Any, item_id: str, answer: Mapping[str, Any]) -> Opened:
    """The checked and opened item of the hub's answer (module docstring); `CheckFailed` `not_found` otherwise."""
    record = answer.get("record")
    header = record.get("header") if isinstance(record, dict) else None
    kind, scope, scope_id = answer.get("kind"), answer.get("scope"), answer.get("scope_id")
    if (
        not isinstance(header, dict)
        or answer.get("id") != item_id
        or (header.get("id"), header.get("scope"), header.get("scope_id"), header.get("kind"))
        != (item_id, scope, scope_id, kind)
        or kind not in FIELDS
    ):
        raise CheckFailed("not_found", message=UNUSABLE)
    book = book_for(context)
    sync = runtime(context)
    try:
        async with store_session(context.pool) as conn:
            await book.ensure_loaded(conn)
        checked = vault_format.check_header(header)
        epoch = int(str(checked["epoch"]))
        key = author_key(book, str(scope), str(scope_id), str(checked["author"]), epoch)
        if key is None or sync is None:
            raise CheckFailed("not_found", message=UNUSABLE)
        async with store_session(context.pool) as conn:
            scope_key = await load_scope_key(conn, sync.storage_key, str(scope), str(scope_id), epoch)
        if scope_key is None:
            raise CheckFailed("not_found", message=UNUSABLE)
        body = parse_json(vault_format.open_item(scope_key, record, key))
    except CryptoError:
        raise CheckFailed("not_found", message=UNUSABLE) from None
    fields = body.get("fields") if isinstance(body, dict) else None
    if not valid_fields(str(kind), fields):
        raise CheckFailed("not_found", message=UNUSABLE)
    return Opened(item_id, str(scope), str(kind), dict(cast(dict[str, str], fields)))


async def use(
    context: Any, session_id: str, item_id: str, tool: str, kinds: frozenset[str], *, words: Words = WEB
) -> Opened:
    """The opened item for one use of the session with the tool, of one of `kinds` (module docstring)."""
    found, _answer = await use_answer(context, session_id, item_id, tool, kinds, words=words)
    return found


async def use_answer(
    context: Any,
    session_id: str,
    item_id: str,
    tool: str,
    kinds: frozenset[str],
    *,
    words: Words = WEB,
    operation_id: str | None = None,
) -> tuple[Opened, dict[str, Any]]:
    """`use` with the hub's answer, for a tool that carries out a further decision of the hub in it (the SSH key's
    `session_vm_only`, ADR-904 stage S1d; the hold of a `telegram.send`, stage S2b)."""
    answer = await ask(context, session_id, item_id, tool, words, operation_id=operation_id)
    kind = answer.get("kind")
    if kind in vault_format.KINDS and kind not in kinds:
        raise CheckFailed("params_invalid", message=words.kind.format(kind=kind))
    return await opened(context, item_id, answer), answer
