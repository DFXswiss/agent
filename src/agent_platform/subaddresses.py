"""The e-mail address of a subscription in the agent tool: the one name of every subscription, what each write of a
record brings of it, and the command that stores the ones still due (owner order of 2026-12-23; ADR-1892 sections 6c
and 6e; the web's twins are `web/src/core/credentials/address.ts`, `web/src/core/subscriptions/addresses.ts` and
`subscriptionNames` of `web/src/ui/subscriptions/texts.ts`).

**No subscription is stored without its address** (`address_fields`, `org_fields`). The request that creates, uploads or
moves a record carries, beside the sealed record,

- `address`: the address sealed under the owner's credential key of the record's own epoch, for the owner;
- `addresses`: the address sealed with the member key of each organization whose members may see the record. The owning
  organization and one the record is newly released to are required; the other organizations of a person are named where
  the caller holds their key, else the measuring device stores theirs with its next round.

Without an address nothing is sent (`email_required`), nor without the current member key of a required organization
(`address_key_missing`). The hub refuses such a write as well (`address_required`, `explain_required`). A change of a
stored record - name, note, mailbox, use, logout - keeps its account and with it the stored addresses, and brings only
those of the organizations it is newly released to.

**The one name.** Every subscription is named by its address, never by its owner's member name and never by another
text:

- an own record by the address its opened record names (`subscriptions list` opens it), else by the one stored for its
  owner (`stored_address`);
- a login of the second program by the address its access token names (`token_address`), or, where it names none, the
  one its record keeps (`program_address`);
- a subscription of another owner - an organization's, a person's share, one of the operator's pool - by the address
  the hub returns with its row (`address`: sealed for one of the reader's organizations), opened with that
  organization's member key (`Opener`; `agent_runner.crypto.subaddress`).

A subscription whose address does not open here - a record that does not verify, a key the caller does not hold, one
that left the list - is named by its record ID, and its status says what is wrong with it. A record from before whose
account nobody can name is in no list once its device reported it, and no answer names a need of it; one the hub still
lists is named by its ID as well and needs a login (`needs_login`).

A login of the second program whose token cannot be decoded is named by the address its record keeps; every answer that
shows, stores or compares that address carries `address_fallback` with the reason (`token_unreadable`), never a part of
the token. A logged-out login has no token, so its record is the only source and no fallback happens.

`subscriptions addresses [--org <org_id>]` (`store`) stores the addresses that are due: without `--org` those of the
caller's own records (`own_addresses` of `GET /v1/me/subscriptions`), opened with the caller's `CK`; with `--org` those
of the organization's records (`addresses` and `records` of `GET /v1/orgs/{org}/subscriptions?records=sealed`), opened
with the organization's credential key, for an admin. They are written with `PUT /v1/subscriptions/{id}/addresses`, in
requests of at most `MAX_WRITE` addresses: the way of an organization whose own devices keep the
platform out; everywhere else the device that measures a subscription stores what is due by itself.
Each write names the version in the signed header of the record the command opened and that record's signature
(`sig`; never the `version` of the entry beside it, which the hub reads in another statement); a version a login
replaced meanwhile, or the same version of a record deleted and created again under the same ID, is refused
(`409 version_conflict`) and named `stale`, so the next run reads the record again.
A record that names no address and has none stored is skipped (`needs_login`); one that does not verify or open, or
whose signed kind or body does not pass, is never written.
A refused record is named in `skipped` with its reason and next step (`STEPS`) and never stops the others; so is an
organization whose log cannot be read or verified (`no_log`), whose epoch is never guessed.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, NamedTuple

from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import ORG
from agent_runner.crypto.subaddress import (
    is_address,
    open_address,
    open_owner_address,
    seal_address,
    seal_owner_address,
    token_address,
    token_claims,
)

__all__ = ["is_address", "token_address"]

CLAUDE_KIND = "claude_subscription"
PROGRAM_KIND = "openai_subscription"
"""The kind of the second program's login (`PROGRAM_KIND` of the web)."""
KINDS = frozenset({CLAUDE_KIND, PROGRAM_KIND})
"""The kinds stored only with an address; the hub refuses the fields for every other one."""
KIND_PROVIDERS = {CLAUDE_KIND: "claude", PROGRAM_KIND: "openai"}
"""The provider family of each kind of subscription record (SUB-PROVIDER)."""
REQUIRED = "address_required"
"""The hub's `detail.reason` for a write that lacks an address."""
UNKNOWN = "address_unknown"
"""The reason of a refused change and of a failed item of a transfer: nobody can name the account of the record from
before. Never the cause of a need in an answer of the hub, which lists no such record."""
MAX_WRITE = 50
"""The most addresses one request names (`agent_hub.subscriptions.addresses.MAX_WRITE`, `MAX_ADDRESSES` of the web); a
record due in more organizations is written in several requests."""


# --- the address of an opened record -----------------------------------------------------------------------------


def program_address(body: dict[str, Any]) -> str | None:
    """The address of an opened login of the second program: the one its access token names (`token_address`), else the
    `email` the record keeps, for a token that names no address as for a logged-out login without one (ADR-1882,
    amendment of 2026-12-24); `address_fallback` names why for a token that cannot be decoded."""
    kept = body.get("email")
    return token_address(body.get("token")) or (kept if is_address(kept) else None)


def body_address(kind: str, body: dict[str, Any]) -> str | None:
    """The address the opened body of a record of `kind` names, None when it names none."""
    if kind == PROGRAM_KIND:
        return program_address(body)
    email = body.get("email")
    return email if is_address(email) else None


TOKEN_UNREADABLE = "token_unreadable"
"""The reason of `address_fallback`: the login holds a token whose payload cannot be decoded."""


def address_fallback(body: dict[str, Any]) -> str | None:
    """Why `program_address` takes the address the record keeps although the login holds a token: `TOKEN_UNREADABLE`;
    None for a token that can be decoded, for a logged-out login (no token: the record is the only source) and for a
    record that keeps no address. The reason holds nothing of the token."""
    if not body.get("token") or token_claims(body["token"]) is not None or not is_address(body.get("email")):
        return None
    return TOKEN_UNREADABLE


def fallback_field(reason: str | None) -> dict[str, str]:
    """The field that names the reason beside the address, none without a fallback."""
    return {} if reason is None else {"address_fallback": reason}


def fallback_mark(name: str, reason: str | None) -> str:
    """The name of a subscription inside a line, with the reason of a stored address behind it, since a line has no
    field for it; the name alone without a fallback."""
    return name if reason is None else f"{name} [address_fallback: {reason}]"


# --- the member keys of the organizations ------------------------------------------------------------------------


class Opener:
    """Opens the sealed addresses of the reader's organizations with their member keys, each organization's keys read
    once (`Account.keys`); an organization whose keys cannot be read opens nothing."""

    def __init__(self, account: Any) -> None:
        self.account = account
        self.rings: dict[str, dict[Any, bytes] | None] = {}

    def key(self, org: str, epoch: int) -> bytes | None:
        if org not in self.rings:
            try:
                self.rings[org] = self.account.keys(org)
            except (PlatformError, CryptoError, KeyError):
                self.rings[org] = None
        ring = self.rings[org]
        return None if ring is None else ring.get((ORG, org, epoch))

    def open(self, record_id: str, sealed: dict[str, Any]) -> str | None:
        """The address, None without the key or when it does not open with it."""
        org, epoch = str(sealed["org_id"]), int(sealed["epoch"])
        key = self.key(org, epoch)
        if key is None:
            return None
        try:
            return open_address(key, org_id=org, epoch=epoch, record_id=record_id, sealed=sealed["sealed"])
        except CryptoError:
            return None


def _refusal(error: PlatformError) -> str:
    """The code that says why a request or a log read failed: the hub's code (`hub_error`) where the hub answered with
    one, else the error's reason - a crypto code, `log_genesis`, `log_chain`, `founder_untrusted` or `response_invalid`
    for a log or an answer that does not verify (`LogUnverifiable`, `unverified`, the hub client), or
    `platform_root_key_missing` - and only without either the error's own code (for example `hub_unreachable`)."""
    return str(error.fields.get("hub_error") or error.fields.get("reason") or error.code)


def _epoch(account: Any, org: str) -> int | str:
    """The current epoch of `org`'s member key from its verified log, else why there is none: the code of a log that
    cannot be read or verified (`PlatformError`, also `LogUnverifiable`, named by `_refusal` as `_put` names a refused
    write), the code of a `CryptoError`, `log_missing` for a log the account does not hold (`KeyError`, as
    `Opener.key`), `epoch_unknown` for a verified log that names no epoch of at least 1 (the log state answers 0 for a
    scope it does not know). Never an epoch of a log that did not verify."""
    try:
        epoch = account.org_log(org).state.epoch(ORG, org)
    except PlatformError as error:
        return _refusal(error)
    except CryptoError as error:
        return error.code
    except KeyError:
        return "log_missing"
    return epoch if type(epoch) is int and epoch >= 1 else "epoch_unknown"


# --- what a write of a record brings (module docstring) ----------------------------------------------------------


class SealedFor(NamedTuple):
    """What a write seals its record with: the record's ID, its owner (a user or an organization) and the owner's
    credential key of the epoch in the record's header."""

    record_id: str
    owner: str
    epoch: int
    key: bytes


def own_orgs(account: Any) -> list[str]:
    """The organizations the caller is a member of: their members may see a record of the caller."""
    return sorted(str(item["org_id"]) for item in account.me().get("orgs") or [] if isinstance(item, dict))


def org_fields(
    account: Any, record_id: str, email: object, required: Iterable[str], further: Iterable[str] = ()
) -> dict[str, Any]:
    """`addresses` of a write of the record `record_id` of the account `email`: `required` the organizations whose
    members see the record from this write on, `further` ones that may see it as well (left out without their key); no
    field without one."""
    if not is_address(email):
        raise PlatformError("invalid_argument", reason="email_required")
    needed = list(required)
    opener = Opener(account)
    found: list[dict[str, Any]] = []
    for org in dict.fromkeys([*needed, *further]):
        epoch = _epoch(account, org)
        key = None if isinstance(epoch, str) else opener.key(org, epoch)
        if key is None:
            if org in needed:
                raise PlatformError("hub_refused", reason="address_key_missing", org_id=org)
            continue
        if len(found) == MAX_WRITE:
            break
        sealed = seal_address(key, org_id=org, epoch=int(epoch), record_id=record_id, email=str(email))
        found.append({"org_id": org, "epoch": epoch, "sealed": sealed})
    return {"addresses": found} if found else {}


def owner_field(record: SealedFor, email: str) -> dict[str, Any]:
    """The address sealed for the record's owner, `{epoch, sealed}`."""
    sealed = seal_owner_address(
        record.key, owner_id=record.owner, epoch=record.epoch, record_id=record.record_id, email=email
    )
    return {"epoch": record.epoch, "sealed": sealed}


def address_fields(
    account: Any, record: SealedFor, email: object, required: Iterable[str] = (), further: Iterable[str] = ()
) -> dict[str, Any]:
    """`address` and `addresses` of a write that names the account of `record` (module docstring)."""
    orgs = org_fields(account, record.record_id, email, required, further)  # refuses a missing address
    return {"address": owner_field(record, str(email)), **orgs}


def explain_required(error: PlatformError) -> None:
    """Names the hub's refusal of a write without an address in the failure, so its `next` says what to do."""
    if error.fields.get("hub_error") == "request_invalid" and error.detail.get("reason") == REQUIRED:
        error.fields["reason"] = REQUIRED


# --- the one name of a subscription (module docstring) -----------------------------------------------------------


def hub_address(value: object) -> dict[str, Any] | None:
    """The sealed address of the hub's `address` of a row; None for a malformed or missing one."""
    sealed = value.get("sealed") if isinstance(value, dict) else None
    if (
        isinstance(sealed, dict)
        and isinstance(sealed.get("org_id"), str)
        and isinstance(sealed.get("epoch"), int)
        and isinstance(sealed.get("sealed"), str)
    ):
        return sealed
    return None


def title(record_id: str, email: object) -> dict[str, Any]:
    """The title of a subscription: its address, else its record ID."""
    return {"title": email if is_address(email) else record_id}


def named(opener: Opener, record_id: str, address: object) -> dict[str, Any]:
    """The title of a subscription of another owner by the hub's `address` of its row: `{title, email}`, only the title
    - its ID - when the address does not open here."""
    sealed = hub_address(address)
    email = None if sealed is None else opener.open(record_id, sealed)
    return title(record_id, email) if email is None else {**title(record_id, email), "email": email}


def _entries(answer: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """The address entries `{id, kind, version, address, owner_due, sealed, due}` of an answer (`own_addresses` or
    `addresses`); none from an older hub, malformed ones `response_invalid`."""
    rows = answer.get(name, [])
    if not isinstance(rows, list) or not all(
        isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and type(row.get("version")) is int
        and row["version"] >= 1
        and isinstance(row.get("sealed"), list)
        and isinstance(row.get("due"), list)
        for row in rows
    ):
        raise PlatformError("hub_refused", reason="response_invalid")
    return rows


def stored_entries(answer: dict[str, Any], name: str) -> dict[str, dict[str, Any]]:
    """The address entries of an answer (`_entries`) by their record's ID."""
    return {str(entry["id"]): entry for entry in _entries(answer, name)}


class Owner(NamedTuple):
    """The owner of a record - the caller or an organization - and every epoch of its credential key the caller
    holds."""

    id: str
    keys: dict[int, bytes]


def owner_address(owner: Owner, entry: dict[str, Any]) -> str | None:
    """The address the hub stores for the owner of a record (`address` of its `entry`), opened with the owner's
    credential key; None without one or the key."""
    found = entry.get("address")
    epoch, sealed = (found.get("epoch"), found.get("sealed")) if isinstance(found, dict) else (None, None)
    key = owner.keys.get(epoch) if isinstance(epoch, int) else None
    if key is None or not isinstance(epoch, int):
        return None
    try:
        return open_owner_address(key, owner_id=owner.id, epoch=epoch, record_id=str(entry["id"]), sealed=sealed)
    except CryptoError:
        return None


def stored_address(opener: Opener, owner: Owner, entry: dict[str, Any] | None, version: object) -> str | None:
    """The address the hub stores for a record whose body names none - an earlier setup token, whose account's address
    the measuring device asked the provider for -: the owner's own one, else, for a record from before it was stored
    for its owner, one of an organization the caller reads. An entry of another version than the opened one (`version`)
    may name the account a login replaced meanwhile, so it names nothing."""
    if entry is None or entry["version"] != version:
        return None
    found = owner_address(owner, entry)
    for item in entry["sealed"] if found is None else []:
        sealed = hub_address({"sealed": item})
        found = found or (None if sealed is None else opener.open(str(entry["id"]), sealed))
    return found


def record_address(account: Any, header: dict[str, Any], body: dict[str, Any], org: str | None) -> str | None:
    """The address of an opened record of the caller, or with `org` of that organization, for a write of it: the one it
    names, else the stored one, read from its owner's list only then."""
    email = body_address(str(header["kind"]), body)
    if email is not None:
        return email
    if org is None:
        owner, name = Owner(str(account.user_id), account.cred_keys()), "own_addresses"
        answer = account.call("GET", "/v1/me/subscriptions")
    else:
        owner, name = Owner(org, account.org_cred_keys(org)), "addresses"
        answer = account.call("GET", f"/v1/orgs/{segment(org)}/subscriptions?records=sealed")
    entry = stored_entries(answer, name).get(str(header["id"]))
    return stored_address(Opener(account), owner, entry, int(str(header["version"])))


def unverifiable(entry: dict[str, Any]) -> bool:
    """An entry of a record that does not verify or open: never named by what it claims (ADR-082 section 9.14)."""
    return "unverifiable" in entry or entry.get("status") == "unverifiable"


def own_title(entry: dict[str, Any]) -> dict[str, Any]:
    """The title of an own record of `subscriptions list`: its opened address, else its record ID."""
    return title(str(entry.get("id")), None if unverifiable(entry) else entry.get("email"))


def needs_login(entry: dict[str, Any], command: str | None) -> None:
    """Marks an opened record without an address (module docstring) as needing a login: its `status` and the `command`
    that logs it in, unless the entry has another next step. Its `need` stays the hub's."""
    if unverifiable(entry) or is_address(entry.get("email")):
        return
    if entry.get("status") in ("logged_in", "renewing"):
        entry["status"] = "login_needed"
    if command is not None:
        entry.setdefault("next", command)


Program = tuple[str, str | None, str | None]
"""An opened login of the second program: its record ID, its address (`program_address`) and why that is the stored
one (`address_fallback`)."""


def program_title(found: Program | None, record_id: str) -> dict[str, Any]:
    """The title of the own login of the second program from `own_program`: its address, with `address_fallback` when
    it names a reason; the record ID for a login that does not open or names none."""
    if found is None or found[0] != record_id or found[1] is None:
        return title(record_id, None)
    _id, email, fallback = found
    return {"title": email, "email": email, **fallback_field(fallback)}


def own_program(account: Any) -> Program | None:
    """`(record ID, address, why it is the stored one)` of the caller's own login of the second program, opened with
    its `CK` (`orgsubs._own_program_record`); None without one or when it does not open."""
    found = _own_program_opened(account)
    return None if found is None else (found[0], found[1][2], found[1][3])


Read = tuple[int, str, str | None, str | None]
"""What the writer opened of a record: the version of the verified header, the signature of that record (`sig`), the
address the record names (None when it names none) and why that is the stored one of a login of the second program
(`address_fallback`, None without a fallback and for the first program)."""


def _own_program_opened(account: Any) -> tuple[str, Read] | None:
    """The record ID and the `Read` of the caller's own login of the second program; None without one, and for one that
    does not open or whose body does not pass `contracts/credentials/openai_subscription.json`
    (`valid_program_subscription`)."""
    from agent_platform import orgsubs, subscriptions  # noqa: PLC0415 - both name subscriptions by this module
    from agent_platform.credentials import valid_program_subscription  # noqa: PLC0415

    try:
        found = orgsubs._own_program_record(account)  # the one opening of the program login
    except (subscriptions.Unverifiable, PlatformError):
        return None
    if found is None:
        return None
    record_id, version, sig, body = found
    try:
        if not valid_program_subscription(body):
            return None
        return record_id, (version, sig, program_address(body), address_fallback(body))
    finally:
        body.clear()


# --- storing the addresses (`subscriptions addresses`) ------------------------------------------------------------


Opened = dict[str, Read]
"""What the writer opened of its records, by record ID. A record that does not verify or open, or whose body does not
pass its contract, is not named: nothing of it is written."""


def _own_emails(account: Any) -> tuple[list[dict[str, Any]], Opened]:
    """The caller's address entries and the `Read` of each own record opened with its `CK` (`subscriptions.overview`
    names only a record whose body `subscriptions.contract_body` admits)."""
    from agent_platform import subscriptions  # noqa: PLC0415 - subscriptions names its rows by this module

    entries = _entries(account.call("GET", "/v1/me/subscriptions"), "own_addresses")
    emails: Opened = {}
    if any(entry.get("kind") == CLAUDE_KIND for entry in entries):
        versions: dict[str, tuple[int, str]] = {}
        for item in subscriptions.overview(account, named=False, versions=versions)["subscriptions"]:
            record_id = str(item["id"])
            # a record that does not verify or open is left out: it is never taken for one without an address
            if unverifiable(item) or record_id not in versions:
                continue
            email = item.get("email") if is_address(item.get("email")) else None
            emails[record_id] = (*versions[record_id], email, None)
    if any(entry.get("kind") == PROGRAM_KIND for entry in entries):
        program = _own_program_opened(account)
        if program is not None:
            emails[program[0]] = program[1]
    return entries, emails


def _org_records(account: Any, org: str, answer: dict[str, Any], keys: dict[int, bytes]) -> Opened:
    """The `Read` of each `claude_subscription` record of the organization's answer, opened with its credential key
    (`subscriptions.open_own` checks the signed kind, `subscriptions.contract_body` the body against exactly its
    contract); a record that does not open or whose body the contract does not allow is left out."""
    from agent_platform import subscriptions  # noqa: PLC0415 - subscriptions names its rows by this module

    emails: Opened = {}
    for item in answer.get("records", []) if isinstance(answer.get("records"), list) else []:
        record_id = str(item.get("id")) if isinstance(item, dict) else ""
        record: Any = item.get("record") if isinstance(item, dict) else None
        try:
            header, body = subscriptions.open_own(
                account, record_id, {"owner_id": org, "record": record}, keys, org=org
            )
        except subscriptions.Unverifiable:
            continue
        # an admitted body names an address or none (`email` of the contract); the opener's `valid_body` makes a
        # `mailbox` a dict, whose password is cleared with the body
        admitted = subscriptions.contract_body(body)
        email = body.get("email")
        body.pop("mailbox", {}).clear()
        body.clear()
        if not admitted:
            # a body the contract does not allow exactly is never taken for one without an address (ADR-1892)
            continue
        # the version of the record this answer carried and the writer verified, never the `version` of `addresses`:
        # the hub reads the two in separate statements, so a login may store a new version in between
        emails[record_id] = (int(str(header["version"])), str(record["sig"]), email, None)
    return emails


def _org_program(log: Any, readers: frozenset[str], keys: dict[int, bytes], org: str, record: Any) -> Opened:
    """The `Read` of the organization's login of the second program `record`: only one whose signed header names the
    organization and the kind, whose author the verified log names a reader of the key (`orgsubs.opened_org_record`)
    and whose body passes `contracts/credentials/openai_subscription.json` (`valid_program_subscription`); none
    otherwise."""
    from agent_platform import orgsubs, subscriptions  # noqa: PLC0415 - both name subscriptions by this module
    from agent_platform.credentials import valid_program_subscription  # noqa: PLC0415

    header = record.get("header") if isinstance(record, dict) else None
    if not isinstance(header, dict) or (header.get("owner"), header.get("kind")) != (org, PROGRAM_KIND):
        return {}
    try:
        version, body = orgsubs.opened_org_record(log, readers, keys, record)
    except subscriptions.Unverifiable:
        return {}
    try:
        if not valid_program_subscription(body):
            return {}
        opened = (version, str(record["sig"]), program_address(body), address_fallback(body))
        return {str(header.get("id")): opened}
    finally:
        body.clear()


def _org_emails(account: Any, org: str) -> tuple[list[dict[str, Any]], Opened]:
    """The organization's address entries and the `Read` of each of its records, all from one answer and opened with the
    organization's credential key; a record that does not open is left out."""
    from agent_platform import orgsubs  # noqa: PLC0415 - orgsubs names subscriptions by this module
    from agent_platform.reader import excluded  # noqa: PLC0415
    from agent_runner.crypto.log.wraps import cred_readers  # noqa: PLC0415

    answer = account.call("GET", f"/v1/orgs/{segment(org)}/subscriptions?records=sealed")
    entries = _entries(answer, "addresses")
    keys = account.org_cred_keys(org)
    emails = _org_records(account, org, answer, keys)
    log = account.org_log(org)
    readers = cred_readers([log.state], org, excluded(account, log))
    for item in orgsubs._program_rows(answer):  # the one reading of the program rows
        emails.update(_org_program(log, readers, keys, org, item.get("record")))
    return entries, emails


STEPS = {
    "unreadable": "its record does not open here: log the subscription in again, then run the command again",
    "needs_login": (
        "neither its login nor the provider names its address: log it in again, which stores it"
        " (`agent-platform subscriptions login --id <id>`; your own one of the second agent program:"
        " `agent-platform program login`)"
    ),
    "no_key": "the member key of the organization's current epoch is not here: run the command again once it is",
    "no_log": (
        "the organization's log could not be read or verified here, so its current epoch is unknown: run the command"
        " again; if it stays, the code names why"
    ),
    "unsealed": "its address could not be sealed here: run the command again; if it stays, the code names why",
    "stale": "a login stored a newer version meanwhile: run the command again",
    "failed": "the hub refused or did not answer: run the command again; if it stays, the code names why",
}
"""The next step of each reason a record's address was not stored (`store`)."""


def _skip(record_id: str, reason: str, **fields: Any) -> dict[str, Any]:
    return {"id": record_id, "reason": reason, "next": STEPS[reason], **fields}


def _targets(opener: Opener, entry: dict[str, Any], email: str) -> list[str]:
    """The organizations whose address of `entry` is to be written: every one the hub names due, and every stored one
    that does not open to `email`."""
    orgs = {str(org) for org in entry["due"] if isinstance(org, str)}
    for item in entry["sealed"]:
        sealed = hub_address({"sealed": item})
        if sealed is not None and opener.open(entry["id"], sealed) != email:
            orgs.add(str(sealed["org_id"]))
    return sorted(orgs)


def _sealed(
    account: Any, opener: Opener, record_id: str, email: str, orgs: Iterable[str]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The address sealed for each organization under its current epoch; one whose current member key the caller does
    not hold is left out. An organization whose log cannot be read or verified is left out as well and named with the
    code why (`_epoch`), so the other organizations and records go on."""
    found = []
    unread: dict[str, str] = {}
    for org in orgs:
        epoch = _epoch(account, org)
        if isinstance(epoch, str):
            unread[org] = epoch
            continue
        key = opener.key(org, epoch)
        if key is None:
            continue
        sealed = seal_address(key, org_id=org, epoch=epoch, record_id=record_id, email=email)
        found.append({"org_id": org, "epoch": epoch, "sealed": sealed})
    return found, unread


def _put(
    account: Any,
    record_id: str,
    opened: tuple[int, str],
    items: Sequence[dict[str, Any]],
    own: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Writes the items of one record in requests of at most `MAX_WRITE` naming the record the command opened
    (`opened`: the version of its verified header and its signature), the first one with the owner's `own` address.
    Returns what the hub stored - its organizations (`orgs`) and `own` true for the owner's -, and, when a request was
    refused, why the record's write ended there (`stale` for `409 version_conflict`: a version a login replaced since,
    or the same version of a record created again; else `failed` with the code `_refusal` names), naming the
    organizations not stored (`orgs`).
    Each request commits on its own, so the organizations of the requests before a refusal stay stored."""
    stored: dict[str, Any] = {}
    for start in range(0, max(len(items), 1), MAX_WRITE):
        batch = list(items[start : start + MAX_WRITE])
        body: dict[str, Any] = {"version": opened[0], "sig": opened[1], "addresses": batch}
        if own is not None and start == 0:
            body["address"] = own
        try:
            account.call("PUT", f"/v1/subscriptions/{segment(record_id)}/addresses", body)
        except PlatformError as error:
            code = _refusal(error)
            rest = [item["org_id"] for item in items[start:]]
            if code == "version_conflict":
                return stored, _skip(record_id, "stale", orgs=rest)
            return stored, _skip(record_id, "failed", code=code, orgs=rest)
        stored.setdefault("orgs", []).extend(item["org_id"] for item in batch)
        if "address" in body:
            stored["own"] = True
    return stored, None


def _owner_due(owner: Owner, entry: dict[str, Any], email: str) -> dict[str, Any] | None:
    """The owner's own address of `entry` to write: while the hub names it due (`owner_due`) or the stored one does not
    open to `email`; None when nothing is due or no key is held."""
    if "owner_due" not in entry or not owner.keys:  # an older hub takes none
        return None
    if entry["owner_due"] is not True and owner_address(owner, entry) == email:
        return None
    epoch = max(owner.keys)
    return owner_field(SealedFor(str(entry["id"]), owner.id, epoch, owner.keys[epoch]), email)


def _to_write(
    opener: Opener, owner: Owner, entry: dict[str, Any], emails: Opened
) -> tuple[tuple[int, str, str] | None, str | None]:
    """The version, the signature and the address `store` writes for a record, or None with the reason it is skipped
    (None: nothing is due). A record that names no address has the one the measuring device stored for it; after a
    login between the two reads nothing is known of its address (`stale`), and without either it `needs_login`."""
    record_id = str(entry["id"])
    if record_id not in emails:
        return None, "unreadable" if entry["due"] or entry["sealed"] or entry.get("owner_due") is True else None
    version, sig, email, _fallback = emails[record_id]
    if email is None and entry["version"] != version:
        return None, "stale"
    email = email or stored_address(opener, owner, entry, version)
    return (None, "needs_login") if email is None else ((version, sig, email), None)


def store(account: Any, args: Any, _context: Any) -> dict[str, Any]:
    """`subscriptions addresses [--org <org_id>]` (module docstring): `written` names each record with the
    organizations it stored the address in (`orgs`) and whether it stored the owner's own one (`own`), `skipped` each
    record whose address it could not store, with the reason and the next step (`STEPS`: `unreadable` its record does
    not open, `needs_login` nothing names its address, `no_key` the caller holds no current member key of an
    organization it is due in, `no_log` the log of an organization it is due in cannot be read or verified here - one
    entry per such organization (`org`) with the `code` (`_epoch`), its other organizations written -, `unsealed` its
    address could not be sealed (`code`), `stale` a login stored a newer version, `failed` the hub refused or did not
    answer (`code`, `_refusal`)); a refused record or organization never stops the others.
    Each write names the version and the signature of the record the command opened and verified, never the `version`
    of the entry beside it.
    A record due in more than `MAX_WRITE` organizations is written in several requests: when a later one is refused,
    `written` names the organizations the earlier ones stored and `skipped` the refusal with the others (`orgs`).
    Every entry of both lists names the `provider` of its record by the kind the hub names (`KIND_PROVIDERS`), null for
    a kind the tool does not know.
    An entry of either list whose address is the stored one because the login's token cannot be decoded carries
    `address_fallback` with the reason."""
    from agent_platform.eventio import uuid_argument  # noqa: PLC0415

    org = None if args.org is None else uuid_argument(args.org)
    if org is not None and not account.org_log(org).state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    entries, emails = _own_emails(account) if org is None else _org_emails(account, org)
    owner = Owner(str(account.user_id) if org is None else org, {})
    if entries:
        owner = owner._replace(keys=account.cred_keys() if org is None else account.org_cred_keys(org))
    opener = Opener(account)
    written: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for entry in entries:
        record_id = str(entry["id"])
        wanted, reason = _to_write(opener, owner, entry, emails)
        if wanted is None:
            skipped += [] if reason is None else [_skip(record_id, reason)]
            continue
        stored, refused = _store_one(account, opener, owner, entry, wanted)
        written += [{"id": record_id, **stored}] if stored else []
        skipped += refused
    providers = {str(entry["id"]): KIND_PROVIDERS.get(str(entry.get("kind"))) for entry in entries}
    for item in (*written, *skipped):
        item["provider"] = providers[item["id"]]
        if item["id"] in emails:
            item.update(fallback_field(emails[item["id"]][3]))
    return {"org_id": org, "written": written, "skipped": skipped}


def _store_one(
    account: Any, opener: Opener, owner: Owner, entry: dict[str, Any], wanted: tuple[int, str, str]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Writes what is due of one record (`store`): what the hub stored (`_put`, empty without anything) and why
    something of it was not."""
    record_id = str(entry["id"])
    version, sig, email = wanted
    orgs = _targets(opener, entry, email)
    try:
        own = _owner_due(owner, entry, email)
        items, unread = _sealed(account, opener, record_id, email, orgs)
    except CryptoError as error:
        # an address that cannot be sealed here ends this record, never the others
        return {}, [_skip(record_id, "unsealed", code=error.code)]
    # an organization whose log cannot be read or verified: named with its code, its epoch never guessed
    skipped = [_skip(record_id, "no_log", org=other, code=code) for other, code in sorted(unread.items())]
    if len(items) + len(unread) < len(orgs):
        skipped.append(_skip(record_id, "no_key"))
    if not items and own is None:
        return {}, skipped
    stored, refused = _put(account, record_id, (version, sig), items, own)
    return stored, skipped if refused is None else [*skipped, refused]
