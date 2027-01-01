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
those of the organizations it is newly released to. A write that brings `address` ends every address stored before and
names at most `MAX_WRITE` organizations: the others follow right after it, and one that did not get the address is never
left out silently while the hub names it due (`store_beyond`). Before a record is replaced
no stored address is written over: a login of the account the hub already keeps an address of only adds the missing ones
(`store_missing`), and the address of any other one goes with the write that stores the login. Whatever fails after a
stored write never hides that it is stored: it ends as `addresses_incomplete` with the fields of the stored result and
an entry `{id, orgs, cause}` for each cause, for a single change as for a move.

**The one name.** Every subscription is named by its address, never by its owner's member name and never by another
text:

- an own record by the address its opened record names (`subscriptions list` opens it), else by the one stored for its
  owner (`stored_address`);
- a record of the second provider by the address its access token names (`token_address`), or, where it names none, the
  one its record keeps (`program_address`);
- a subscription of another owner - an organization's, a person's share, one of the operator's pool - by the address
  the hub returns with its row (`address`: sealed for one of the reader's organizations), opened with that
  organization's member key (`Opener`; `agent_runner.crypto.subaddress`).

A subscription whose address does not open here - a record that does not verify, a key the caller does not hold, one
that left the list - is named by its record ID, and its status says what is wrong with it. A record from before whose
account nobody can name is in no list once its device reported it, and no answer names a need of it; one the hub still
lists is named by its ID as well and needs a login (`needs_login`).

A login of the second provider whose token cannot be decoded is named by the address its record keeps; every answer that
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

from agent_platform import refusals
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
from agent_runner.quota.program_account import address_of
from agent_runner.subscription_address import source_of
from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS

__all__ = ["is_address", "token_address"]

CLAUDE_KIND = "claude_subscription"
PROGRAM_KIND = "openai_subscription"
"""The kind of the second provider's login (`PROGRAM_KIND` of the web)."""
KINDS = SUBSCRIPTION_KINDS
"""The kinds stored only with an address; the hub refuses the fields for every other one."""
KIND_PROVIDERS = {CLAUDE_KIND: "claude", PROGRAM_KIND: "openai"}
"""The provider family of each kind of subscription record (SUB-PROVIDER)."""
REQUIRED = "address_required"
"""The hub's `detail.reason` for a write that lacks an address."""
UNKNOWN = "address_unknown"
"""The reason of a refused change and of a failed item of a transfer: nobody can name the account of the record from
before. Never the cause of a need in an answer of the hub, which lists no such record."""
INCOMPLETE = "addresses_incomplete"
"""The reason of a stored change whose address did not reach every organization of the caller, and the field that names
them, a list of `{id, orgs, cause}` (`store_beyond`)."""
MAX_WRITE = 50
"""The most addresses one request names (`agent_hub.subscriptions.addresses.MAX_WRITE`, `MAX_ADDRESSES` of the web); a
record due in more organizations is written in several requests."""


# --- the address of an opened record -----------------------------------------------------------------------------


def program_address(body: dict[str, Any]) -> str | None:
    """The address of an opened login of the second provider: the one its access token names (`token_address`), else the
    `email` the record keeps, for a token that names no address as for a logged-out login without one (ADR-1882,
    amendment of 2026-12-24; `agent_runner.quota.program_account.address_of`); `address_fallback` names why for a token
    that cannot be decoded."""
    return address_of(body)


def body_address(kind: str, body: dict[str, Any]) -> str | None:
    """The address the opened body of a record of `kind` names, None when it names none."""
    if source_of(kind).token:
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
    from agent_platform import sublist  # noqa: PLC0415 - it names the kinds by this module

    if org is None:
        owner, name = Owner(str(account.user_id), account.cred_keys()), "own_addresses"
        answer = sublist.mine(account)
    else:
        owner, name = Owner(org, account.org_cred_keys(org)), "addresses"
        answer = sublist.of_org(account, org, sealed=True)
    entry = stored_entries(answer, name).get(str(header["id"]))
    return stored_address(Opener(account), owner, entry, int(str(header["version"])))


class OwnAddresses:
    """The addresses of the caller's opened own records for one command that only shows them. `entries` are the stored
    ones by record ID when the command has read the list already; without them the first record that names no address
    reads the list, once for the whole command, also when the hub refuses it."""

    def __init__(self, account: Any, entries: dict[str, dict[str, Any]] | None = None) -> None:
        self.account = account
        self.entries = entries
        self.opener = Opener(account)

    def _stored(self, header: dict[str, Any]) -> str | None:
        """The stored address of the opened version, None also when it cannot be read now: that costs the address alone,
        never the record's row."""
        from agent_platform import sublist  # noqa: PLC0415 - it names the kinds by this module

        try:
            if self.entries is None:
                self.entries = {}
                self.entries = stored_entries(sublist.mine(self.account), "own_addresses")
            owner = Owner(str(self.account.user_id), self.account.cred_keys())
        except PlatformError as error:
            refusals.not_read("address", error, subscription_id=str(header["id"]))
            return None
        return stored_address(self.opener, owner, self.entries.get(str(header["id"])), int(str(header["version"])))

    def shown(self, header: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        """`{email, address_fallback?}` of a record: the address it names, else the stored one, null without any, and
        why the one the record keeps stands in for that of its token (module docstring)."""
        kind = str(header["kind"])
        reason = address_fallback(body) if source_of(kind).token else None
        return {"email": body_address(kind, body) or self._stored(header), **fallback_field(reason)}


def unverifiable(entry: dict[str, Any]) -> bool:
    """An entry of a record that does not verify or open: never named by what it claims (ADR-082 section 9.14)."""
    return "unverifiable" in entry or entry.get("status") == "unverifiable"


def own_title(entry: dict[str, Any]) -> dict[str, Any]:
    """The title of an own record of `subscriptions list`: its opened address, with `address_fallback` when the entry
    names a reason, else its record ID."""
    email = None if unverifiable(entry) else entry.get("email")
    found = title(str(entry.get("id")), email)
    return {**found, **fallback_field(entry.get("address_fallback"))} if is_address(email) else found


def needs_login(entry: dict[str, Any], command: str | None) -> None:
    """Marks an opened record without an address (module docstring) as needing a login: its `status` and the `command`
    that logs it in, unless the entry has another next step. Its `need` stays the hub's."""
    if unverifiable(entry) or is_address(entry.get("email")):
        return
    if entry.get("status") in ("logged_in", "renewing"):
        entry["status"] = "login_needed"
    if command is not None:
        entry.setdefault("next", command)


Read = tuple[int, str, str | None, str | None]
"""What the writer opened of a record: the version of the verified header, the signature of that record (`sig`), the
address the record names (None when it names none) and why that is the stored one of a login of the second provider
(`address_fallback`, None without a fallback and for the first provider)."""


# --- storing the addresses (`subscriptions addresses`) ------------------------------------------------------------


Opened = dict[str, Read]
"""What the writer opened of its records, by record ID. A record that does not verify or open, or whose body does not
pass its contract, is not named: nothing of it is written."""


def _own_emails(account: Any) -> tuple[list[dict[str, Any]], Opened]:
    """The caller's address entries and the `Read` of each own record, of either provider, opened with its `CK`
    (`subscriptions.overview` names only a record whose body its contract admits exactly, and with `versions` only the
    address that body names); a record the list leaves out is opened by the ID its entry names (`_own_unlisted`). The
    entry of a record that names no address is read again after the record was opened: the
    list names a version and no signature, so an earlier entry may keep the address of a record deleted and created
    again under the ID since. A record that changes after it was opened has another signature, and the hub refuses the
    write, which names the opened one. A record that is gone by then has no entry."""
    from agent_platform import sublist, subscriptions  # noqa: PLC0415 - both name subscriptions by this module

    entries = _entries(sublist.mine(account), "own_addresses")
    emails: Opened = {}
    if entries:
        versions: dict[str, tuple[int, str]] = {}
        listed = subscriptions.overview(account, named=False, versions=versions)["subscriptions"]
        entries, emails = _own_unlisted(account, entries, {str(item["id"]) for item in listed})
        for item in listed:
            record_id = str(item["id"])
            # a record that does not verify or open is left out: it is never taken for one without an address
            if unverifiable(item) or record_id not in versions:
                continue
            email = item.get("email") if is_address(item.get("email")) else None
            emails[record_id] = (*versions[record_id], email, item.get("address_fallback"))
    nameless = {record_id for record_id, read in emails.items() if read[2] is None}
    if nameless:
        later = stored_entries(sublist.mine(account), "own_addresses")
        current = [entry if entry["id"] not in nameless else later.get(entry["id"]) for entry in entries]
        entries = [entry for entry in current if entry is not None]
    return entries, emails


def _own_unlisted(account: Any, entries: list[dict[str, Any]], listed: set[str]) -> tuple[list[dict[str, Any]], Opened]:
    """The entries without those whose record is gone, and the `Read` of each own record the list leaves out (`listed`:
    the IDs it names) - one before its first measurement or of an account nobody named -, opened by its ID."""
    from agent_platform import subscriptions  # noqa: PLC0415 - it names subscriptions by this module

    kept: list[dict[str, Any]] = []
    emails: Opened = {}
    keys = account.cred_keys()
    for entry in entries:
        record_id, kind = str(entry["id"]), str(entry.get("kind"))
        if record_id not in listed and kind in KINDS:
            found = subscriptions.fetch(account, record_id)
            if found is None:
                continue
            read = _read_of(account, record_id, found, keys, kind=kind)
            if read is not None:
                emails[record_id] = read
        kept.append(entry)
    return kept, emails


def _read_of(
    account: Any, record_id: str, found: dict[str, Any], keys: dict[int, bytes], *, kind: str, org: str | None = None
) -> Read | None:
    """The `Read` of a record of the caller, or with `org` of that organization, opened as `kind`
    (`subscriptions.open_own` checks the signed owner and kind, the author and the body); None for one that does not
    open or whose body its contract does not allow exactly: it is never taken for one without an address."""
    from agent_platform import subscriptions  # noqa: PLC0415 - it names subscriptions by this module

    try:
        header, body = subscriptions.open_own(account, record_id, found, keys, org=org, kind=kind)
    except subscriptions.Unverifiable:
        return None
    # an admitted body names an address or none; the opener's `valid_body` makes a `mailbox` a dict, whose password is
    # cleared with the body
    second = kind == PROGRAM_KIND
    admitted = second or subscriptions.contract_body(body)
    email = body_address(kind, body)
    fallback = address_fallback(body) if second else None
    body.pop("mailbox", {}).clear()
    body.clear()
    # the version of the record the writer verified, never the `version` of its address entry: the hub reads the two in
    # separate statements, so a login may store a new version in between
    return (int(str(header["version"])), str(found["record"]["sig"]), email, fallback) if admitted else None


def _org_emails(account: Any, org: str) -> tuple[list[dict[str, Any]], Opened]:
    """The organization's address entries and the `Read` of each of its records, of either provider, all from one answer
    and opened with the organization's credential key (`_read_of`), as the kind its address entry names: a record signed
    as another kind is not opened. The hub reads the records before the addresses, so an address of a later record meets
    the signature of the opened one, and the hub refuses the write. Also of a record the list does not name yet for want
    of its address (ADR-1892 section 6e). One without a `Read` is left out."""
    from agent_platform import sublist  # noqa: PLC0415 - it names subscriptions by this module

    answer = sublist.of_org(account, org, sealed=True)
    entries = _entries(answer, "addresses")
    keys = account.org_cred_keys(org)
    named = {str(entry["id"]): entry.get("kind") for entry in entries}
    emails: Opened = {}
    for record_id, record in sublist.records_by_id(answer).items():
        found = {"owner_id": org, "record": record}
        kind = named.get(record_id, "")
        if kind not in KINDS:  # no entry, or a kind this version does not know
            kind = sublist.kind_of(found)
        read = _read_of(account, record_id, found, keys, kind=kind, org=org)
        if read is not None:
            emails[record_id] = read
    return entries, emails


STEPS = {
    "unreadable": "its record does not open here: log the subscription in again, then run the command again",
    "needs_login": (
        "neither its login nor the provider names its address: log it in again, which stores it"
        " (`agent-platform subscriptions login --id <id>`)"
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
            refusals.settled(error)  # returned below: every caller writes again, names it or fails with it
            code = _refusal(error)
            rest = [item["org_id"] for item in items[start:]]
            if code == "version_conflict":
                return stored, _skip(record_id, "stale", orgs=rest)
            return stored, _skip(record_id, "failed", code=code, orgs=rest)
        stored.setdefault("orgs", []).extend(item["org_id"] for item in batch)
        if "address" in body:
            stored["own"] = True
    return stored, None


def store_missing(
    account: Any, record: SealedFor, opened: tuple[int, str], email: str, entry: dict[str, Any]
) -> list[str]:
    """Stores the address `email`, the one the hub keeps beside the caller's own record in the state `opened`, where it
    is still missing by its `entry`: for the owner (`owner_due`, or none stored) and for each organization of the caller
    without a current one: none is stored, or the hub names it due because the stored one is of an older epoch. A
    current one is never written over, so a login that is refused afterwards leaves the record as it was. Returned are
    the organizations left out (`store_sealed`)."""
    due = entry.get("owner_due") is True or not isinstance(entry.get("address"), dict)
    held = {str(item["org_id"]) for item in entry["sealed"] if isinstance(item, dict) and "org_id" in item}
    held -= {str(org) for org in entry["due"]}
    own = owner_field(record, email) if due else None
    return store_sealed(account, record.record_id, opened, email, own, held=held)


def store_sealed(
    account: Any,
    record_id: str,
    opened: tuple[int, str],
    email: str,
    own: dict[str, Any] | None,
    *,
    held: Iterable[str] = (),
) -> list[str]:
    """Stores the address `email` of the caller's own record in the state `opened` (its version and signature) for its
    owner (`own`, `owner_field`; None: stored already) and for every organization of the caller whose member key it
    holds, but those in `held`, in as many requests as that takes (`_put`). The hub answers `request_invalid` when the
    caller left an organization meanwhile or its epoch was raised: then the organizations, their logs and their keys
    are read again and the write is repeated once. Any other refusal is raised, so the caller does not go on to replace
    the record: `version_conflict` when the record is in another state by now, else the code of the refusal.
    Returned are the organizations left out because their member key is not here or their log cannot be read: the
    caller names them after its write when the hub still finds them due (`store_beyond`)."""
    done = set(held)
    orgs = [org for org in own_orgs(account) if org not in done]
    items, _unread = _sealed(account, Opener(account), record_id, email, orgs)
    if not items and own is None:
        return orgs
    _stored, refused = _put(account, record_id, opened, items, own)
    if refused is not None and refused.get("code") == "request_invalid":
        orgs = [org for org in own_orgs(account) if org not in done]
        for org in orgs:
            account.forget(org)
        account.refresh_wraps()
        items, _unread = _sealed(account, Opener(account), record_id, email, orgs)
        if not items and own is None:
            return orgs
        _stored, refused = _put(account, record_id, opened, items, own)
    if refused is not None:
        raise PlatformError("hub_refused", hub_error=_put_code(refused))
    named = {item["org_id"] for item in items}
    return [org for org in orgs if org not in named]


def _put_code(refused: dict[str, Any]) -> str:
    """The code of a refusal `_put` names."""
    return "version_conflict" if refused["reason"] == "stale" else str(refused["code"])


def store_beyond(
    account: Any,
    record_id: str,
    opened: tuple[int, str],
    email: object,
    *,
    orgs: Iterable[str],
    named: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    """Completes a write that is stored (`opened`: the new version and signature of its record) and returns its
    `result`. `orgs` are the caller's organizations the address `email` still has to reach, all read before the write:
    for a write that brings `address`, which ends every address stored before, every one of the caller; for one that
    leaves the stored addresses, those the step before it left out (`store_missing`); else none. Those the write did
    not name itself (`named`, its fields: it names at most `MAX_WRITE` and leaves out each one whose member key is not
    here or whose log cannot be read) get it now.

    One that did not get it is compared with what the hub names due of the record by then (`_still_due`), also when
    another write replaced the record since; a record that is gone, or whose later write stored it, is complete, and an
    answer that does not say what is due is no word that nothing is. What is due is `addresses_incomplete` with the
    `result`, since the write is stored whatever fails here, and with an entry `{id, orgs, cause}` for each cause in the
    field of that name. A write that reached every organization asks the hub nothing more."""
    done = {item["org_id"] for item in named.get("addresses", [])}
    rest = [org for org in orgs if org not in done]
    left = _left_out(account, record_id, opened, str(email), rest) if rest else {}
    due = _still_due(account, record_id) if left else None
    causes: dict[str, list[str]] = {}
    for org, cause in left.items():
        if due is None or org in due:
            causes.setdefault(cause, []).append(org)
    if not causes:
        return result
    entries = [{"id": record_id, "orgs": found, "cause": cause} for cause, found in causes.items()]
    raise PlatformError("hub_refused", **{**result, "reason": INCOMPLETE, INCOMPLETE: entries})


def add_stored(error: PlatformError, **fields: Any) -> bool:
    """Whether `error` is the `addresses_incomplete` of a write that is stored (`store_beyond`); it names `fields` then,
    what the caller's own answer says of the stored result."""
    stored = error.fields.get("reason") == INCOMPLETE
    if stored:
        error.fields.update(fields)
    return stored


def _left_out(account: Any, record_id: str, opened: tuple[int, str], email: str, orgs: list[str]) -> dict[str, str]:
    """Stores the address for `orgs` (`_put`) and returns each one that did not get it with its own cause: the code of
    the refused request that named it, of the log that cannot be read, of the address that cannot be sealed, or
    `no_key`. The address is sealed for each on its own, so one it cannot be sealed for never costs another one its
    address or its cause. Nothing is raised, because the record itself is stored."""
    opener = Opener(account)
    items: list[dict[str, Any]] = []
    causes: dict[str, str] = {}
    for org in orgs:
        try:
            found, unread = _sealed(account, opener, record_id, email, [org])
        except CryptoError as error:
            causes[org] = error.code
            continue
        items += found
        causes.update(unread)
    stored, refused = _put(account, record_id, opened, items, None) if items else ({}, None)
    if refused is not None:
        causes.update(dict.fromkeys(refused["orgs"], _put_code(refused)))
    done = set(stored.get("orgs", []))
    return {org: causes.get(org, "no_key") for org in orgs if org not in done}


def _still_due(account: Any, record_id: str) -> set[str] | None:
    """The organizations the caller's own record, in the state the hub holds now, still lacks a current address for
    (`due` of its entry); none for a record that is gone, None when the hub does not say it."""
    from agent_platform import sublist  # noqa: PLC0415 - it names the kinds by this module

    try:
        answer = sublist.mine(account)
        entry = stored_entries(answer, "own_addresses").get(record_id)
    except PlatformError:
        return None
    if entry is None:
        return set() if "own_addresses" in answer else None
    return {str(org) for org in entry["due"]}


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


REFUSED_FIELDS = {"code": "cause", "org": "org_id", "orgs": "orgs"}
"""What an entry of `skipped` names beside its reason, and the field of `refused` that says the same."""


def store(account: Any, args: Any, _context: Any) -> dict[str, Any]:
    """`subscriptions addresses [--org <org_id>]` (module docstring): `written` names each record with the
    organizations it stored the address in (`orgs`) and whether it stored the owner's own one (`own`), `skipped` each
    record whose address it could not store, with the reason and the next step (`STEPS`: `unreadable` its record does
    not open, `needs_login` nothing names its address, `no_key` the caller holds no current member key of an
    organization it is due in, `no_log` the log of an organization it is due in cannot be read or verified here - one
    entry per such organization (`org`) with the `code` (`_epoch`), its other organizations written -, `unsealed` its
    address could not be sealed (`code`), `stale` a login stored a newer version, `failed` the hub refused or did not
    answer (`code`, `_refusal`)); a refused record or organization never stops the others, and each one stands in
    `refused` as well (step `address`).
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
    for item in skipped:
        named = {name: item[key] for key, name in REFUSED_FIELDS.items() if key in item}
        refusal = PlatformError("hub_refused", reason=item["reason"], next=item["next"], **named)
        (refusals.refuse if written else refusals.not_done)("address", refusal, subscription_id=item["id"])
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
