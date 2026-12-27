"""The one name of a subscription in the agent tool, and the command that stores the addresses, by the rule of the web
(owner order of 2026-12-23: every subscription shows its e-mail address, a placeholder name is not allowed; ADR-1892
section 6c as amended; the web's twins are `web/src/core/subscriptions/addresses.ts` and `subscriptionNames` of
`web/src/ui/subscriptions/texts.ts`).

Every subscription is named by its e-mail address, never by its owner's member name and never by a placeholder:

- an own record by the address its opened record names (`subscriptions list` opens it), else by the one stored for it
  (`stored_address`);
- a login of the second program by the address its access token names (`token_address`), or, where it names none, the
  one its record keeps (`program_address`), read from the opened record, never from an address stored for the members;
- a subscription of another owner - an organization's, a person's share, one of the operator's pool - by the address
  the hub returns with its row (`address`: sealed for one of the reader's organizations,
  `agent_hub.subscriptions.addresses`), opened with that organization's member key (`Opener`;
  `agent_runner.crypto.subaddress`). The hub stores an address only from a writer who may open the record, bound to
  its organization, epoch and record.

Where no address can be shown the entry says exactly that with the subscription's ID and the step that repairs it
(`missing`: the reason of the hub - `admins`, `owner`, `admins_login`, `owner_login`, `outside`, `absent` - or of the
reader - `unopened`, `unloaded`, `none`, `unverifiable`, `program`, `file`, `gone`) and carries `address_missing` with
the reason. The steps name the tool's own command where the page names a visit of “All subscriptions” or, for an
organization's subscription, of “Organization subscriptions that need action”.

A login of the second program whose token cannot be decoded is named by the address its record keeps; every answer that
shows, stores or compares that address carries `address_fallback` with the reason (`token_unreadable`), never a part of
the token. A logged-out login has no token, so its record is the only source and no fallback happens.

`subscriptions addresses [--org <org_id>]` (`store`) stores the addresses that are due: without `--org` those of the
caller's own records (`own_addresses` of `GET /v1/me/subscriptions`), opened with the caller's `CK`; with `--org` those
of the organization's records (`addresses` and `records` of `GET /v1/orgs/{org}/subscriptions?records=sealed`), opened
with the organization's credential key, for an admin. Each address is sealed with the member key of the organization's
current epoch and written with `PUT /v1/subscriptions/{id}/addresses`, in requests of at most `MAX_WRITE` addresses:
beside the page the way of an organization whose own devices keep the platform out; everywhere else the device that
measures a subscription stores its address by itself (ADR-1892 section 6c).
Each write names the version in the signed header of the record the command opened and that record's signature
(`sig`; never the `version` of the entry beside it, which the hub reads in another statement); a version a login
replaced meanwhile, or the same version of a record deleted and created again under the same ID, is refused
(`409 version_conflict`) and named `stale`, so the next run reads the record again.
A verified record whose body passes its contract and names no address keeps the stored one that opens (the measuring
device asked the provider for it) and ends one that does not (`sealed` null); a
record that does not verify or open, or whose signed kind or body does not pass, is never written.
A refused record is named in `skipped` with its reason and next step (`STEPS`) and never stops the others; so is an
organization whose log cannot be read or verified (`no_log`), whose epoch is never guessed.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import ORG
from agent_runner.crypto.subaddress import is_address, open_address, seal_address, token_address, token_claims

__all__ = ["is_address", "token_address"]

COMMAND = "agent-platform subscriptions addresses"
"""The tool's step that stores the addresses (`store`)."""
CLAUDE_KIND = "claude_subscription"
PROGRAM_KIND = "openai_subscription"
"""The kind of the second program's login (`PROGRAM_KIND` of the web)."""
HUB_MISSING = ("admins", "owner", "admins_login", "owner_login", "outside", "absent")
"""The reasons the hub names for a row without an address (`agent_hub.subscriptions.addresses.MISSING`)."""

STORING = "the platform stores it with the next measurement"
MISSING = {
    "admins": (
        "Address not stored yet (subscription {id}) - " + STORING + "; an organization with devices of its own keeps"
        " the platform out, there an admin runs `" + COMMAND + " --org {org}` or opens “My subscriptions”."
    ),
    "owner": (
        "Address not stored yet (subscription {id}) - " + STORING + "; an organization with devices of its own keeps"
        " the platform out, there the subscription's owner runs `" + COMMAND + "` or opens “My subscriptions”."
    ),
    "admins_login": (
        "New account logged in (subscription {id}) - " + STORING + "; an organization with devices of its own keeps the"
        " platform out, there an admin runs `" + COMMAND + " --org {org}` or opens “My subscriptions”."
    ),
    "owner_login": (
        "New account logged in (subscription {id}) - " + STORING + "; an organization with devices of its own keeps the"
        " platform out, there the subscription's owner runs `" + COMMAND + "` or opens “My subscriptions”."
    ),
    "outside": (
        "Address not stored yet (pool subscription {id}) - " + STORING + "; an organization with devices of its own"
        " keeps the platform out, there the platform operator who owns it must be a member and run `" + COMMAND + "`."
    ),
    "absent": (
        "No address (subscription {id}) - neither its login nor the provider names one, for example for a setup token;"
        " its owner logs it in again with the account's login."
    ),
    "unopened": (
        "Address cannot be opened (subscription {id}) - run the command again; if it stays, whoever stores it (an admin"
        " of the organization with `" + COMMAND + " --org {org}` for an organization's subscription, else its owner"
        " with `" + COMMAND + "`) stores it anew."
    ),
    "unloaded": "Address not loaded (subscription {id}) - run the command again.",
    "none": (
        "No address stored (subscription {id}) - log the subscription in again, which stores its account's address."
    ),
    "unverifiable": "Address cannot be read: the subscription does not verify (subscription {id}) - log it in again.",
    "program": (
        "No address known (subscription {id}) - its ChatGPT login names no address; log it in again under “Model"
        " access”, then it shows its account's address."
    ),
    "file": (
        "Token file {label} (subscription {id}) - it has no address; add the subscription under “Add subscription” to"
        " show its address."
    ),
    "gone": "Subscription {id} is no longer in your list - it was removed or is no longer shared with you.",
}
"""`STORING`: the measuring device stores the addresses itself (ADR-1892 section 6c).
The sentence of each reason no address can be shown (the web's `subscriptions.address.missing.*`, English), with
the tool's command beside the page's step."""


def missing(reason: str, record_id: str, *, org: str | None = None, label: str | None = None) -> dict[str, Any]:
    """The title of a subscription without an address to show: the sentence with its ID and repair, and the reason;
    `org` names the organization in the step of an admin (`<org_id>` without one), `label` a token file."""
    text = MISSING[reason].format(id=record_id, org=org or "<org_id>", label=label or record_id)
    return {"title": text, "address_missing": reason}


def program_address(body: dict[str, Any]) -> str | None:
    """The address of an opened login of the second program: the one its access token names (`token_address`), else the
    `email` the record keeps, for a token that names no address as for a logged-out login without one (ADR-1882,
    amendment of 2026-12-24); `address_fallback` names why for a token that cannot be decoded."""
    kept = body.get("email")
    return token_address(body.get("token")) or (kept if is_address(kept) else None)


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


def hub_address(value: object) -> tuple[dict[str, Any] | None, str | None] | None:
    """The hub's `address` of a row as `(sealed, None)` or `(None, reason)`; None for an answer without one (an older
    hub) or a malformed one."""
    if not isinstance(value, dict):
        return None
    sealed, reason = value.get("sealed"), value.get("missing")
    if sealed is None and reason in HUB_MISSING:
        return None, str(reason)
    if (
        reason is None
        and isinstance(sealed, dict)
        and isinstance(sealed.get("org_id"), str)
        and isinstance(sealed.get("epoch"), int)
        and isinstance(sealed.get("sealed"), str)
    ):
        return sealed, None
    return None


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

    def open(self, record_id: str, sealed: dict[str, Any]) -> str | bool | None:
        """The address, False when it does not open with the key, None without the key."""
        key = self.key(str(sealed["org_id"]), int(sealed["epoch"]))
        if key is None:
            return None
        try:
            return open_address(
                key,
                org_id=str(sealed["org_id"]),
                epoch=int(sealed["epoch"]),
                record_id=record_id,
                sealed=sealed["sealed"],
            )
        except CryptoError:
            return False


def named(opener: Opener, record_id: str, address: object, owner: str | None = None) -> dict[str, Any]:
    """The title of a subscription of another owner by the hub's `address` of its row (module docstring): `{title,
    email}` with its address, else `missing` with the reason - the hub's, `unloaded` for an answer without one or a key
    the reader does not hold, `unopened` for one that does not open; `owner` names the organization in an admin's
    step."""
    parsed = hub_address(address)
    if parsed is None:
        return missing("unloaded", record_id)
    sealed, reason = parsed
    if sealed is None:
        return missing(str(reason), record_id, org=owner)
    email = opener.open(record_id, sealed)
    if email is None:
        return missing("unloaded", record_id)
    if email is False or not is_address(email):
        return missing("unopened", record_id, org=owner)
    return {"title": email, "email": email}


def stored_entries(answer: dict[str, Any], name: str) -> dict[str, dict[str, Any]]:
    """The address entries of an answer (`_entries`) by their record's ID."""
    return {str(entry["id"]): entry for entry in _entries(answer, name)}


def stored_address(opener: Opener, entry: dict[str, Any] | None, version: object) -> str | None:
    """The address the hub stores sealed for a record of the reader (`entry` of `own_addresses` or `addresses`): the
    first one that opens. It names a record that carries no address itself - a setup token, whose account's address the
    measuring device asked the provider for (ADR-1892 section 6c) -; a login with a new account ends it at the hub, so
    an entry of another version than the opened one (`version`) names nothing."""
    for sealed in [] if entry is None or entry["version"] != version else entry["sealed"]:
        parsed = hub_address({"sealed": sealed, "missing": None})
        if parsed is None or parsed[0] is None:
            continue
        email = opener.open(str(entry["id"]) if entry else "", parsed[0])
        if isinstance(email, str) and is_address(email):
            return email
    return None


def fill(opener: Opener, entry: dict[str, Any], stored: dict[str, dict[str, Any]], version: int | None) -> None:
    """Gives an opened record without an address the one stored for it and its opened `version`
    (`stored_address`); a record that does not verify or open is never named by it."""
    if "unverifiable" in entry or entry.get("status") == "unverifiable" or is_address(entry.get("email")):
        return
    email = stored_address(opener, stored.get(str(entry.get("id"))), version)
    if email is not None:
        entry["email"] = email


def own_title(entry: dict[str, Any]) -> dict[str, Any]:
    """The title of an own record of `subscriptions list` (its opened address), else why there is none."""
    record_id = str(entry.get("id"))
    if "unverifiable" in entry or entry.get("status") == "unverifiable":
        return missing("unverifiable", record_id)
    email = entry.get("email")
    return {"title": email} if is_address(email) else missing("none", record_id)


Program = tuple[str, str | None, str | None]
"""An opened login of the second program: its record ID, its address (`program_address`) and why that is the stored
one (`address_fallback`)."""


def program_title(found: Program | str | None, record_id: str) -> dict[str, Any]:
    """The title of the own login of the second program (`programAddress` of the web) from `own_program`: its
    address (`program_address`), with `address_fallback` when it names a reason, `program` for a record that names
    none, `unopened` for a login that does not open, `unloaded` for another or no login."""
    if found == "unopened":
        return missing("unopened", record_id)
    if not isinstance(found, tuple) or found[0] != record_id:
        return missing("unloaded", record_id)
    _id, email, fallback = found
    if email is None:
        return missing("program", record_id)
    return {"title": email, "email": email, **fallback_field(fallback)}


def own_program(account: Any) -> Program | str | None:
    """`(record ID, address, why it is the stored one)` of the caller's own login of the second program, opened with
    its `CK` (`orgsubs._own_program`); None without one, `unopened` when it does not open."""
    found = _own_program_opened(account)
    return found if not isinstance(found, tuple) else (found[0], found[1][2], found[1][3])


def _own_program_opened(account: Any) -> tuple[str, tuple[int, str, str | None, str | None]] | str | None:
    """`(record ID, (version of its verified header, its signature, address, why it is the stored one))` of the
    caller's own login of the second program (`own_program`); None without one, `unopened` when it does not open or its
    body does not pass `contracts/credentials/openai_subscription.json` (`valid_program_subscription`)."""
    from agent_platform import orgsubs, subscriptions  # noqa: PLC0415 - both name subscriptions by this module
    from agent_platform.credentials import valid_program_subscription  # noqa: PLC0415

    try:
        found = orgsubs._own_program_record(account)  # the one opening of the program login
    except (subscriptions.Unverifiable, PlatformError):
        return "unopened"
    if found is None:
        return None
    record_id, version, sig, body = found
    try:
        if not valid_program_subscription(body):
            return "unopened"
        return record_id, (version, sig, program_address(body), address_fallback(body))
    finally:
        body.clear()


# --- storing the addresses (`subscriptions addresses`) ------------------------------------------------------------


MAX_WRITE = 50
"""The most addresses one request names (`agent_hub.subscriptions.addresses.MAX_WRITE`, `MAX_WRITE` of the web); a
record due in more organizations is written in several requests."""


def _entries(answer: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """The address entries `{id, kind, version, sealed, due}` of an answer (`own_addresses` or `addresses`); none from
    an older hub, malformed ones `response_invalid`."""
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


def _targets(opener: Opener, entry: dict[str, Any], email: str | None) -> list[str]:
    """The organizations whose address of `entry` is to be written (`addressWrites` of the web): every one the hub names
    due, and every stored one that does not open to `email` - for a record that names no address (`email` None) every
    stored one, which then ends."""
    orgs = {str(org) for org in entry["due"] if isinstance(org, str)}
    for sealed in entry["sealed"]:
        parsed = hub_address({"sealed": sealed, "missing": None})
        if parsed is None or parsed[0] is None:
            continue
        if email is None or opener.open(entry["id"], parsed[0]) != email:
            orgs.add(str(sealed["org_id"]))
    return sorted(orgs)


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


def _sealed(
    account: Any, opener: Opener, record_id: str, email: str | None, orgs: Iterable[str]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The address sealed for each organization under its current epoch, or `sealed` None for a record that names none;
    one whose current member key the caller does not hold (for an address to seal) is left out. An organization whose
    log cannot be read or verified is left out as well and named with the code why (`_epoch`), so the other
    organizations and records go on."""
    found = []
    unread: dict[str, str] = {}
    for org in orgs:
        epoch = _epoch(account, org)
        if isinstance(epoch, str):
            unread[org] = epoch
            continue
        if email is None:
            found.append({"org_id": org, "epoch": epoch, "sealed": None})
            continue
        key = opener.key(org, epoch)
        if key is None:
            continue
        sealed = seal_address(key, org_id=org, epoch=epoch, record_id=record_id, email=email)
        found.append({"org_id": org, "epoch": epoch, "sealed": sealed})
    return found, unread


Opened = dict[str, tuple[int, str, str | None, str | None]]
"""What the writer opened of its records, by record ID: the version of the verified header, the signature of that
record (`sig`), the address the record names (None when it names none) and why that is the stored one of a login of the
second program (`address_fallback`, None without a fallback and for the first program). A record that does not verify or
open, or whose body does not pass its contract, is not named: nothing of it is written."""


def _own_emails(account: Any) -> tuple[list[dict[str, Any]], Opened]:
    """The caller's address entries and the version, signature and address of each own record opened with its `CK`
    (`subscriptions.overview` names only a record whose body `subscriptions.contract_body` admits)."""
    from agent_platform import subscriptions  # noqa: PLC0415 - subscriptions names its rows by this module

    entries = _entries(account.call("GET", "/v1/me/subscriptions"), "own_addresses")
    emails: Opened = {}
    if any(entry.get("kind") == CLAUDE_KIND for entry in entries):
        versions: dict[str, tuple[int, str]] = {}
        for item in subscriptions.overview(account, named=False, versions=versions)["subscriptions"]:
            record_id = str(item["id"])
            # a record that does not verify or open is left out: it is never taken for one without an address
            if item.get("status") == "unverifiable" or "unverifiable" in item or record_id not in versions:
                continue
            email = item.get("email") if is_address(item.get("email")) else None
            emails[record_id] = (*versions[record_id], email, None)
    if any(entry.get("kind") == PROGRAM_KIND for entry in entries):
        program = _own_program_opened(account)
        if isinstance(program, tuple):
            emails[program[0]] = program[1]
    return entries, emails


def _org_records(account: Any, org: str, answer: dict[str, Any], keys: dict[int, bytes]) -> Opened:
    """The version, signature and address of each `claude_subscription` record of the organization's answer, opened
    with its credential key (`subscriptions.open_own` checks the signed kind, `subscriptions.contract_body` the body
    against exactly its contract); a record that does not open or whose body the contract does not allow is left
    out."""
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
    """The version, signature and address of the organization's login of the second program `record`: only one whose
    signed header names the organization and the kind, whose author the verified log names a reader of the key
    (`orgsubs.opened_org_record`) and whose body passes `contracts/credentials/openai_subscription.json`
    (`valid_program_subscription`); none otherwise."""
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
    """The organization's address entries and the version, signature and address of each of its records, all from one
    answer and opened with the organization's credential key; a record that does not open is left out."""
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


def _put(
    account: Any, record_id: str, opened: tuple[int, str], items: list[dict[str, Any]]
) -> tuple[list[str], dict[str, Any] | None]:
    """Writes the items of one record in requests of at most `MAX_WRITE` naming the record the command opened
    (`opened`: the version of its verified header and its signature). Returns the organizations of the requests the hub
    stored and, when a request was refused, why the record's write ended there (`stale` for `409 version_conflict`: a
    version a login replaced since, or the same version of a record created again; else `failed` with the code
    `_refusal` names), naming the organizations not stored (`orgs`).
    Each request commits on its own, so the organizations of the requests before a refusal stay stored."""
    stored: list[str] = []
    for start in range(0, len(items), MAX_WRITE):
        batch = items[start : start + MAX_WRITE]
        body = {"version": opened[0], "sig": opened[1], "addresses": batch}
        try:
            account.call("PUT", f"/v1/subscriptions/{segment(record_id)}/addresses", body)
        except PlatformError as error:
            code = _refusal(error)
            rest = [item["org_id"] for item in items[start:]]
            if code == "version_conflict":
                return stored, _skip(record_id, "stale", orgs=rest)
            return stored, _skip(record_id, "failed", code=code, orgs=rest)
        stored.extend(item["org_id"] for item in batch)
    return stored, None


def _to_write(
    opener: Opener, entry: dict[str, Any], emails: Opened
) -> tuple[tuple[int, str, str | None] | None, str | None]:
    """The version, the signature and the address `store` writes for a record, or None with the reason it is skipped
    (None: nothing is due). A record that names no address keeps the one the measuring device stored for it; after a
    login between the two reads nothing is known of its address (`stale`)."""
    record_id = str(entry["id"])
    if record_id not in emails:
        return None, "unreadable" if entry["due"] or entry["sealed"] else None
    version, sig, email, _fallback = emails[record_id]
    if email is None and entry["version"] != version:
        return None, "stale"
    return (version, sig, email or stored_address(opener, entry, version)), None


def store(account: Any, args: Any, _context: Any) -> dict[str, Any]:
    """`subscriptions addresses [--org <org_id>]` (module docstring): `written` names each record with the
    organizations it stored the address in (`orgs`), or ended the stored one in because the record names none (`ended`),
    `skipped` each record whose address it could not store, with the reason and the next step (`STEPS`: `unreadable`
    its record does not open, `no_key` the caller holds no current member key of an organization it is due in, `no_log`
    the log of an organization it is due in cannot be read or verified here - one entry per such organization (`org`)
    with the `code` (`_epoch`), its other organizations written -, `unsealed` its address could not be sealed (`code`),
    `stale` a login stored a newer version, `failed` the hub refused or did not answer (`code`, `_refusal`)); a refused
    record or organization never stops the others.
    Each write names the version and the signature of the record the command opened and verified, never the `version`
    of the entry beside it.
    A record due in more than `MAX_WRITE` organizations is written in several requests: when a later one is refused,
    `written` names the organizations the earlier ones stored and `skipped` the refusal with the others (`orgs`).
    An entry of either list whose address is the stored one because the login's token cannot be decoded carries
    `address_fallback` with the reason."""
    from agent_platform.eventio import uuid_argument  # noqa: PLC0415

    org = None if args.org is None else uuid_argument(args.org)
    if org is not None and not account.org_log(org).state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    entries, emails = _own_emails(account) if org is None else _org_emails(account, org)
    opener = Opener(account)
    written: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for entry in entries:
        record_id = str(entry["id"])
        wanted, reason = _to_write(opener, entry, emails)
        if wanted is None:
            skipped += [] if reason is None else [_skip(record_id, reason)]
            continue
        version, sig, email = wanted
        orgs = _targets(opener, entry, email)
        if not orgs:
            continue
        try:
            items, unread = _sealed(account, opener, record_id, email, orgs)
        except CryptoError as error:
            # an address that cannot be sealed here ends this record, never the others
            skipped.append(_skip(record_id, "unsealed", code=error.code))
            continue
        # an organization whose log cannot be read or verified: named with its code, its epoch never guessed
        skipped.extend(_skip(record_id, "no_log", org=other, code=code) for other, code in sorted(unread.items()))
        if len(items) + len(unread) < len(orgs):
            skipped.append(_skip(record_id, "no_key"))
        if not items:
            continue
        stored, refused = _put(account, record_id, (version, sig), items)
        if stored:
            done = {"id": record_id, "orgs": stored}
            written.append(done if email is not None else {**done, "ended": True})
        if refused is not None:
            skipped.append(refused)
    for item in (*written, *skipped):
        if item["id"] in emails:
            item.update(fallback_field(emails[item["id"]][3]))
    return {"org_id": org, "written": written, "skipped": skipped}
