"""The one name of a subscription in the agent tool, and the command that stores the addresses, by the rule of the web
(owner order of 2026-12-23: every subscription shows its e-mail address, a placeholder name is not allowed; ADR-1892
section 6c as amended; the web's twins are `web/src/core/subscriptions/addresses.ts` and `subscriptionNames` of
`web/src/ui/subscriptions/texts.ts`).

Every subscription is named by its e-mail address, never by its owner's member name and never by a placeholder:

- an own record by the address its opened record names (`subscriptions list` opens it);
- the own login of the second program by the address its access token names (`token_address`), read from the opened
  own record (`orgsubs._own_program`), never from an address stored for the members;
- a subscription of another owner - an organization's, a person's share, one of the operator's pool - by the address
  the hub returns with its row (`address`: sealed for one of the reader's organizations,
  `agent_hub.subscriptions.addresses`), opened with that organization's member key (`Opener`;
  `agent_runner.crypto.subaddress`). The hub stores an address only from a writer who may open the record, bound to
  its organization, epoch and record.

Where no address can be shown the entry says exactly that with the subscription's ID and the step that repairs it
(`missing`: the reason of the hub - `admins`, `owner`, `admins_login`, `owner_login`, `outside` - or of the reader -
`unopened`, `unloaded`, `none`, `unverifiable`, `program`, `file`, `gone`) and carries `address_missing` with the
reason. The steps name the tool's own command where the page names a visit of “My subscriptions”.

`subscriptions addresses [--org <org_id>]` (`store`) stores the addresses that are due: without `--org` those of the
caller's own records (`own_addresses` of `GET /v1/me/subscriptions`), opened with the caller's `CK`; with `--org` those
of the organization's records (`addresses` and `records` of `GET /v1/orgs/{org}/subscriptions?records=sealed`), opened
with the organization's credential key, for an admin. Each address is sealed with the member key of the organization's
current epoch and written with one `PUT /v1/subscriptions/{id}/addresses` per record: the one way existing records get
their addresses once, beside the page.
Each write names the version in the signed header of the record the command opened (never the `version` of the entry
beside it, which the hub reads in another statement); a version a login replaced meanwhile is refused
(`409 version_conflict`) and named `stale`, so the next run reads the record again.
A verified record that names no address ends its stored addresses (`sealed` null); a record that does not verify or
open is never written.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable
from typing import Any

from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import ORG
from agent_runner.crypto.subaddress import is_address, open_address, seal_address

__all__ = ["is_address"]

COMMAND = "agent-platform subscriptions addresses"
"""The tool's step that stores the addresses (`store`)."""
CLAUDE_KIND = "claude_subscription"
PROGRAM_KIND = "openai_subscription"
"""The kind of the second program's login (`PROGRAM_KIND` of the web)."""
PROFILE_CLAIM = "https://api.openai.com/profile"
"""The claim of the second program's access token that names the account's profile (`PROFILE_CLAIM` of the web)."""
TOKEN_PART_MAX = 16384
HUB_MISSING = ("admins", "owner", "admins_login", "owner_login", "outside")
"""The reasons the hub names for a row without an address (`agent_hub.subscriptions.addresses.MISSING`)."""

MISSING = {
    "admins": (
        "Address not stored yet (subscription {id}) - an admin of the organization runs `" + COMMAND + " --org {org}`"
        " or opens “My subscriptions”, which stores it for every member."
    ),
    "owner": (
        "Address not stored yet (subscription {id}) - the person who owns the subscription runs `" + COMMAND + "` or"
        " opens “My subscriptions”, which stores it for the members."
    ),
    "admins_login": (
        "Address cleared by a login with a new account (subscription {id}) - an admin of the organization runs `"
        + COMMAND
        + " --org {org}` or opens “My subscriptions”, which stores the new one for every member."
    ),
    "owner_login": (
        "Address cleared by a login with a new account (subscription {id}) - the person who owns the subscription runs"
        " `" + COMMAND + "` or opens “My subscriptions”, which stores the new one for the members."
    ),
    "outside": (
        "Address not stored (pool subscription {id}) - nobody can store it for an organization without a platform"
        " operator as a member; an admin of this organization adds a platform operator as a member, whose next `"
        + COMMAND
        + "` or visit to “My subscriptions” stores it."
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
"""The sentence of each reason no address can be shown (the web's `subscriptions.address.missing.*`, English), with
the tool's command beside the page's step."""


def missing(reason: str, record_id: str, *, org: str | None = None, label: str | None = None) -> dict[str, Any]:
    """The title of a subscription without an address to show: the sentence with its ID and repair, and the reason;
    `org` names the organization in the step of an admin (`<org_id>` without one), `label` a token file."""
    text = MISSING[reason].format(id=record_id, org=org or "<org_id>", label=label or record_id)
    return {"title": text, "address_missing": reason}


def token_address(token: object) -> str | None:
    """The address the access token of the second program's login names (`tokenAddress` of the web): the payload of a
    JWT, only read - the record holding it was verified and opened before -, its `PROFILE_CLAIM`.`email`, else a plain
    `email` claim; None for a token that is no JWT or names no address in the form of the record."""
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or len(parts[1]) > TOKEN_PART_MAX:
        return None
    try:
        payload = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        claims = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(claims, dict):
        return None
    profile = claims.get(PROFILE_CLAIM)
    email = (
        profile.get("email") if isinstance(profile, dict) and is_address(profile.get("email")) else claims.get("email")
    )
    return email if is_address(email) else None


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


def own_title(entry: dict[str, Any]) -> dict[str, Any]:
    """The title of an own record of `subscriptions list` (its opened address), else why there is none."""
    record_id = str(entry.get("id"))
    if "unverifiable" in entry or entry.get("status") == "unverifiable":
        return missing("unverifiable", record_id)
    email = entry.get("email")
    return {"title": email} if is_address(email) else missing("none", record_id)


def program_title(found: tuple[str, str | None] | str | None, record_id: str) -> dict[str, Any]:
    """The title of the own login of the second program (`programAddress` of the web) from `own_program`: its token's
    address, `program` for a token that names none, `unopened` for a login that does not open, `unloaded` for another
    or no login."""
    if found == "unopened":
        return missing("unopened", record_id)
    if not isinstance(found, tuple) or found[0] != record_id:
        return missing("unloaded", record_id)
    return missing("program", record_id) if found[1] is None else {"title": found[1], "email": found[1]}


def own_program(account: Any) -> tuple[str, str | None] | str | None:
    """`(record ID, address)` of the caller's own login of the second program, opened with its `CK`
    (`orgsubs._own_program`); None without one, `unopened` when it does not open."""
    found = _own_program_opened(account)
    return found if not isinstance(found, tuple) else (found[0], found[2])


def _own_program_opened(account: Any) -> tuple[str, int, str | None] | str | None:
    """`(record ID, version of its verified header, address)` of the caller's own login of the second program
    (`own_program`); None without one, `unopened` when it does not open."""
    from agent_platform import orgsubs, subscriptions  # noqa: PLC0415 - both name subscriptions by this module

    try:
        found = orgsubs._own_program(account)  # the one opening of the program login
    except (subscriptions.Unverifiable, PlatformError):
        return "unopened"
    if found is None:
        return None
    record_id, version, body = found
    try:
        return record_id, version, token_address(body.get("token"))
    finally:
        body.clear()


# --- storing the addresses (`subscriptions addresses`) ------------------------------------------------------------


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


def _targets(opener: Opener, entry: dict[str, Any], email: str) -> list[str]:
    """The organizations whose address of `entry` is to be written: every one the hub names due, and every stored one
    that does not open to `email` (`addressWrites` of the web)."""
    orgs = {str(org) for org in entry["due"] if isinstance(org, str)}
    for sealed in entry["sealed"]:
        parsed = hub_address({"sealed": sealed, "missing": None})
        if parsed is not None and parsed[0] is not None and opener.open(entry["id"], parsed[0]) != email:
            orgs.add(str(sealed["org_id"]))
    return sorted(orgs)


def _sealed(account: Any, opener: Opener, record_id: str, email: str, orgs: Iterable[str]) -> list[dict[str, Any]]:
    """The address sealed for each organization under its current epoch; one whose current member key the caller does
    not hold is left out."""
    found = []
    for org in orgs:
        epoch = account.org_log(org).state.epoch(ORG, org)
        key = opener.key(org, epoch)
        if key is None:
            continue
        sealed = seal_address(key, org_id=org, epoch=epoch, record_id=record_id, email=email)
        found.append({"org_id": org, "epoch": epoch, "sealed": sealed})
    return found


Opened = dict[str, tuple[int, str | None]]
"""What the writer opened of its records, by record ID: the version of the verified header and the address the record
names (None when it names none). A record that does not verify or open is not named: nothing of it is written."""


def _own_emails(account: Any) -> tuple[list[dict[str, Any]], Opened]:
    """The caller's address entries and the version and address of each own record opened with its `CK`."""
    from agent_platform import subscriptions  # noqa: PLC0415 - subscriptions names its rows by this module

    entries = _entries(account.call("GET", "/v1/me/subscriptions"), "own_addresses")
    emails: Opened = {}
    if any(entry.get("kind") == CLAUDE_KIND for entry in entries):
        versions: dict[str, int] = {}
        for item in subscriptions.overview(account, named=False, versions=versions)["subscriptions"]:
            record_id = str(item["id"])
            # a record that does not verify or open is left out: it is never taken for one without an address
            if item.get("status") == "unverifiable" or "unverifiable" in item or record_id not in versions:
                continue
            emails[record_id] = (versions[record_id], item.get("email") if is_address(item.get("email")) else None)
    if any(entry.get("kind") == PROGRAM_KIND for entry in entries):
        program = _own_program_opened(account)
        if isinstance(program, tuple):
            emails[program[0]] = (program[1], program[2])
    return entries, emails


def _org_emails(account: Any, org: str) -> tuple[list[dict[str, Any]], Opened]:
    """The organization's address entries and the version and address of each of its records, all from one answer and
    opened with the organization's credential key; a record that does not open is left out."""
    from agent_platform import orgsubs, subscriptions  # noqa: PLC0415 - both name subscriptions by this module
    from agent_platform.reader import excluded  # noqa: PLC0415
    from agent_runner.crypto.log.wraps import cred_readers  # noqa: PLC0415

    answer = account.call("GET", f"/v1/orgs/{segment(org)}/subscriptions?records=sealed")
    entries = _entries(answer, "addresses")
    keys = account.org_cred_keys(org)
    emails: Opened = {}
    for item in answer.get("records", []) if isinstance(answer.get("records"), list) else []:
        record_id = str(item.get("id")) if isinstance(item, dict) else ""
        try:
            header, body = subscriptions.open_own(
                account, record_id, {"owner_id": org, "record": item.get("record")}, keys, org=org
            )
        except subscriptions.Unverifiable:
            continue
        email = body.get("email")
        body.pop("mailbox", {}).clear()
        body.clear()
        # the version of the record this answer carried and the writer verified, never the `version` of `addresses`:
        # the hub reads the two in separate statements, so a login may store a new version in between
        emails[record_id] = (int(str(header["version"])), email if is_address(email) else None)
    log = account.org_log(org)
    readers = cred_readers([log.state], org, excluded(account, log))
    for item in orgsubs._program_rows(answer):  # the one reading of the program rows
        record = item.get("record")
        header = record.get("header") if isinstance(record, dict) else None
        if not isinstance(header, dict) or header.get("owner") != org:
            continue
        try:
            version, body = orgsubs._opened_org_record(log, readers, keys, record)
        except subscriptions.Unverifiable:
            continue
        emails[str(header.get("id"))] = (version, token_address(body.get("token")))
        body.clear()
    return entries, emails


def store(account: Any, args: Any, _context: Any) -> dict[str, Any]:
    """`subscriptions addresses [--org <org_id>]` (module docstring): `written` names each record with the
    organizations it stored the address in (`ended` true where its verified record names none, so the stored ones
    ended), `skipped` each record whose address it could not store with the reason (`no_address`: its record names
    none or does not open; `no_key`: the caller holds no current member key of an organization it is due in; `stale`:
    a login stored a newer version since the read, so the next run reads it again). Each write names the version of
    the record the command opened and verified, never the `version` of the entry beside it."""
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
        version, email = emails.get(record_id, (0, None))
        if email is None:
            if entry["due"]:
                skipped.append({"id": record_id, "reason": "no_address"})
            if record_id in emails:
                # opened and verified, and it names no address: the stored ones end (`sealed` null)
                _end(account, entry, version, written, skipped)
            continue
        orgs = _targets(opener, entry, email)
        if not orgs:
            continue
        sealed = _sealed(account, opener, record_id, email, orgs)
        if len(sealed) < len(orgs):
            skipped.append({"id": record_id, "reason": "no_key"})
        if sealed and _put(account, record_id, version, sealed, skipped):
            written.append({"id": record_id, "orgs": [item["org_id"] for item in sealed]})
    return {"org_id": org, "written": written, "skipped": skipped}


def _put(
    account: Any, record_id: str, version: int, items: list[dict[str, Any]], skipped: list[dict[str, Any]]
) -> bool:
    """One write of `items` under `version`, the version of the record the command opened; a version a login replaced
    since (`409 version_conflict`) is named `stale` in `skipped` and writes nothing. Whether it was stored."""
    try:
        account.call(
            "PUT",
            f"/v1/subscriptions/{segment(record_id)}/addresses",
            {"version": version, "addresses": items},
        )
    except PlatformError as error:
        if error.fields.get("hub_error") != "version_conflict":
            raise
        skipped.append({"id": record_id, "reason": "stale"})
        return False
    return True


def _end(
    account: Any, entry: dict[str, Any], version: int, written: list[dict[str, Any]], skipped: list[dict[str, Any]]
) -> None:
    """Ends the stored addresses of a verified record of `version` that names none: `sealed` null for every
    organization that still holds one, under its current epoch."""
    orgs = sorted({str(item["org_id"]) for item in entry["sealed"] if isinstance(item, dict) and "org_id" in item})
    items = [{"org_id": org, "epoch": account.org_log(org).state.epoch(ORG, org), "sealed": None} for org in orgs]
    if items and _put(account, str(entry["id"]), version, items, skipped):
        written.append({"id": str(entry["id"]), "orgs": orgs, "ended": True})
