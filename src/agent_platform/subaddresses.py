"""The one name of a subscription in the agent tool, by the rule of the web (owner order of 2026-12-23: "bei all diesen
abos muss die email addresse des abos stehen. 'name nocht nicht bekannt' ist nicht erlaubt"; ADR-1892 amendment of
2026-12-23, section 6b; the web's twin is `web/src/core/subscriptions/addresses.ts` with `subscriptionNames` of
`web/src/ui/subscriptions/texts.ts`).

Every subscription is named by its e-mail address, never by its owner's member name and never by a placeholder:

- an own record by the address its opened record names (`subscriptions list` opens it);
- a subscription of another owner - an organization's, a person's share or own one, one of the operator's pool - by
  the address sealed for the organization's members as the org-scope event `subscription.address` (`ref` the record
  ID, body `{email}`), read and opened with the organization's key (`Account.subscription_addresses`). The hub takes
  the kind only from an author who may open the record (`agent_hub.events.addresses`); a reader checks it once more
  (`trusted`): the newest such event of a `ref` only from an active admin of the scope's organization for a
  subscription the organization owns, the owner or an agent of the owner for a person's, a holder of the platform role
  `operator` by the verified platform log for one of the pool. Whether a subscription is an organization's, a
  person's or the pool's the reader takes from the hub's `owner_id` (an organization the reader knows, a person, none
  for the pool), as the grouping of ADR-754 does. Every other author is ignored.

Where no address can be shown the entry says exactly that with the subscription's ID and the step that repairs it
(`missing`, the English texts of the web's catalog) and carries `address_missing` with the reason - also `outside`
for one of the pool where the operator is a member of none of the reader's organizations (nobody can store it there:
an organization's scope has no key a non-member could seal to), and `unloaded` when the organization it would stand
in could not be read.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from agent_platform.errors import PlatformError
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.platform import PlatformState
from agent_runner.crypto.log.state import OrgState

OPERATOR = "operator"
EMAIL_RE = re.compile(r"^[!-?A-~]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}$")

MISSING = {
    "admins": (
        "Address not stored yet (subscription {id}) - an admin of the organization opens “My subscriptions”, which"
        " stores it for every member."
    ),
    "person": (
        "Address not stored yet (subscription {id}) - the person who owns the subscription opens “My subscriptions”,"
        " which stores it for the members."
    ),
    "operators": (
        "Address not stored yet (subscription {id}) - the operator opens “My subscriptions”, which stores it for the"
        " members."
    ),
    "outside": (
        "Address not stored (pool subscription {id}) - its address reaches only organizations with a platform operator"
        " as a member; an admin of this organization adds a platform operator as a member, then the operator's next"
        " visit to “My subscriptions” stores it."
    ),
    "none": (
        "No address stored (subscription {id}) - log the subscription in again, which stores its account's address."
    ),
    "unverifiable": "Address cannot be read: the subscription does not verify (subscription {id}) - log it in again.",
    "gone": "Subscription {id} is no longer in your list - it was removed or is no longer shared with you.",
    "program": (
        "No address known (subscription {id}) - its ChatGPT login names no address; log it in again under “Model"
        " access”, then it shows its account's address."
    ),
}
"""The sentence of each reason no address can be shown (the web's `subscriptions.address.missing.*`, English)."""
TOOL_MISSING = {"unloaded": "Address not loaded (subscription {id}) - run the command again."}
"""The tool's own sentence where the web's names a step of the page (its reload)."""


def is_address(value: object) -> bool:
    """An address in the form of `body_subscription_address` (the pattern of the subscription record)."""
    return isinstance(value, str) and len(value) <= 254 and EMAIL_RE.fullmatch(value) is not None


def writer_of(owner: str | None, orgs: Iterable[str]) -> tuple[str, str | None]:
    """Who may write the address (module docstring): `("admins", org)` for a subscription of an organization the
    reader belongs to, `("person", owner)`, or `("operators", None)` for one of the pool whose owner the hub names
    nobody."""
    if owner is None:
        return "operators", None
    return ("admins", owner) if owner in set(orgs) else ("person", owner)


def trusted(author: str, writer: tuple[str, str | None], log: OrgState, platform: PlatformState | None) -> bool:
    """Whether `author` may write the address for `writer` by the verified log of the scope's organization and the
    verified platform log; an agent writes as its user (ADR-082)."""
    kind, who = writer
    if kind == "admins":
        return log.is_admin(author)
    user = log.acting(author)
    if kind == "person":
        return user == who
    return platform is not None and platform.has_role(user, OPERATOR)


@dataclass
class Book:
    """The addresses of the organizations the reader opens: per organization its events oldest first and its log."""

    orgs: list[str] = field(default_factory=list)
    events: dict[str, list[tuple[str, str, str]]] = field(default_factory=dict)
    logs: dict[str, OrgState] = field(default_factory=dict)
    platform: PlatformState | None = None
    failed: list[str] = field(default_factory=list)
    """The reader's organizations whose addresses could not be read (not in `orgs`)."""

    @property
    def known(self) -> list[str]:
        """Every organization of the reader, read or not: an owner among them is an organization (`writer_of`)."""
        return sorted({*self.orgs, *self.failed})

    def operator_reachable(self) -> bool:
        """Whether a holder of the platform role `operator` is an active member of one of the read organizations by
        the verified platform log (none read: no); else nobody can store a pool's address for the reader."""
        platform = self.platform
        if platform is None:
            return False
        return any(
            log.member(principal) is not None and platform.has_role(principal, OPERATOR)
            for log in self.logs.values()
            for principal in log.principals
        )

    def address(self, ref: str, owner: str | None) -> str | None:
        """The newest trusted address of `ref` (module docstring): in the organization that owns it, else in every
        organization the reader opens, sorted - the first one found."""
        writer = writer_of(owner, self.known)
        scopes = [writer[1]] if writer[0] == "admins" else self.orgs
        for org in scopes:
            log = self.logs.get(str(org))
            for found_ref, email, author in reversed(self.events.get(str(org), [])):
                if (
                    log is not None
                    and found_ref == ref
                    and is_address(email)
                    and trusted(author, writer, log, self.platform)
                ):
                    return email
        return None

    def own_keys(self, user: str) -> list[str]:
        """The record IDs whose address `user` sealed (its own records published where a row of them is visible, also
        its login of the second program, which only the owner's browser opens), sorted."""
        found = set()
        for org in self.orgs:
            log = self.logs.get(org)
            for ref, email, author in self.events.get(org, []):
                if log is not None and is_address(email) and log.acting(author) == user:
                    found.add(ref)
        return sorted(found)


def read_book(account: Any) -> Book:
    """Reads the addresses of every organization of the reader (one paged read per organization); an organization
    whose log, keys or events cannot be read is left out - its subscriptions then say their address is missing."""
    book = Book()
    try:
        book.platform = account.platform()
    except (PlatformError, CryptoError):
        book.platform = None
    for item in account.me().get("orgs", []):
        org = str(item.get("org_id")) if isinstance(item, dict) else ""
        try:
            book.events[org] = account.subscription_addresses(org)
            book.logs[org] = account.org_log(org).state
        except (PlatformError, CryptoError, KeyError):
            book.events.pop(org, None)
            book.failed.append(org)
            continue
        book.orgs.append(org)
    book.orgs.sort()
    return book


def missing(reason: str, record_id: str) -> dict[str, Any]:
    """The title of a subscription without an address to show: the sentence with its ID and repair, and the reason."""
    text = MISSING.get(reason) or TOOL_MISSING[reason]
    return {"title": text.format(id=record_id), "address_missing": reason}


def named(book: Book, record_id: str, owner: str | None) -> dict[str, Any]:
    """The title of a subscription of another owner known by its ID and owner (module docstring): `{title}` with its
    address, else `missing` with who stores it - `unloaded` while an organization it would stand in could not be
    read, `outside` for one of the pool the operator cannot reach."""
    email = book.address(record_id, owner)
    if email is not None:
        return {"title": email, "email": email}
    kind, org = writer_of(owner, book.known)
    if (org in book.failed) if kind == "admins" else bool(book.failed):
        return missing("unloaded", record_id)
    # a pool's writer is known only by the verified platform log: without it the address is not loaded either
    if kind == "operators" and book.platform is None:
        return missing("unloaded", record_id)
    if kind == "operators" and not book.operator_reachable():
        return missing("outside", record_id)
    return missing(kind, record_id)


def own_title(entry: dict[str, Any]) -> dict[str, Any]:
    """The title of an own record of `subscriptions list` (its opened address), else why there is none."""
    record_id = str(entry.get("id"))
    if "unverifiable" in entry or entry.get("status") == "unverifiable":
        return missing("unverifiable", record_id)
    email = entry.get("email")
    return {"title": email} if is_address(email) else missing("none", record_id)
