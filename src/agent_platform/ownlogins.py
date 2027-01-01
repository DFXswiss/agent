"""The user's own subscriptions beside the primary one, and which of them holds a login that is about to be stored
(ADR-1882, "Built: a token entered by hand seals whom it serves"); one rule for every provider.

A user without a primary record may hold the login all the same: once its owner chose whom a subscription serves it is
no primary one any more, and it keeps its ID. So before a record is created the user's own ones are opened, also those
the hub does not list (`own_logins`). A login of the same account is written into the record that holds it, by its ID,
and its name, note, use and mailbox stay as they are (`into`). An organization's subscription is never among them.

The record that holds it is the one of the same token, else one of the same address and the same account ID, else one of
the same address alone (`holding`): the members of a team share the account ID, each with an address of their own. The
address alone does not say whose login it is when a side names no account ID, so it counts only while every record it
finds names the same account ID, or none, and serves the same people; and where exactly one side names an account ID,
only for a record that serves nobody else. The same holds while the account of any own record is not known, because that
one may be the record of the login. Else none of them is written, and nobody gets a login their record did not hold: a
login a person asked to store becomes a primary record, and one that is only kept up to date (`claude sync`) is not
stored. A login that names no account ID, as every one of the first provider, still goes into the single record of its
address, whomever that one serves, while the account of every own record is known. What is kept up to date goes on
where the records of its own kind of login agree in their use: they hold the login of this address already. For the same
reason a further record that opens and holds another kind of login does not hold it back from a released one of its own
kind, whatever is known of that record's account; one that does not open, or holds the same kind without a known
address, does (`unknown_accounts`).

The address counts at all only when it is proven to be the one of this very token (`proven` of `holding`): the provider
named the account and the address for the token, the token names it itself, or the person who stores it typed it. An
address read anywhere else, as the one of a local file, may be another account's: then only the same token or the
account ID the token names finds a record, whomever that one serves. A record that serves nobody else is no exception,
because it would keep its address and name the wrong account from then on, also once its owner releases it.
For the same reason such an address is never written into an own record (`into`), whoever asks and also with the token
the record holds already: the next proven login of that address would find the record by it and take the place of
another account's login.
Of several records that hold the same kind of login of one address and serve the same people, one takes a login a person
enters; a login that is kept up to date goes into each of them (`alike`), else the others would keep the former token
for ever. The hub allows it, because it refuses an account twice for a primary record alone (below).

A record whose body names no address is known by the one the hub keeps beside it (`_stored_addresses`). Only
the record in the state that was compared is written; when another write reached it meanwhile the caller compares again,
`COMPARISONS` times at most.

The hub's refusal of an account that already is a subscription of the user's organization
(`subscription_duplicate_account`) is one of the primary record alone, for every provider: that one would come first in
the selection and spend the same quota twice. A further record is no such duplicate, so `into` names no `account_ref`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import replace as replaced
from typing import Any, cast

from agent_platform import refusals, subaddresses, sublist
from agent_platform.account import Account
from agent_platform.credentials import FULL_LOGIN, ReadFirst, Told, lost_renewal, put_record, whom
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7
from agent_runner.quota.program_account import account_of

COMPARISONS = 3
"""How often a login is compared with the own records while the one that holds it changes before the write."""


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class OwnLogin:
    """An own subscription that is not the primary one: the kind of its login (None: a pasted token that names none),
    the address its body names (`email`), the address it is known by - that one, else the one the hub keeps beside it
    (`address`) -, the account ID its login names (`account`), a digest of its token (None: none), whom it serves as
    the tool shows it (`use`) and the state it was read in, the only one a login is written over."""

    id: str
    kind: str | None
    email: str | None
    address: str | None
    account: str | None
    token: str | None
    use: object
    seen: sublist.Seen


class Held(Exception):
    """The own record `login` holds the account of the login to store; `verified`: the provider, or the token itself,
    named the address the login carries for its token; `typed`: the person who stores the login typed it; `others`: the
    further records the login goes into as well (`alike`)."""

    def __init__(
        self, login: OwnLogin, *, verified: bool, typed: bool = False, others: list[OwnLogin] | None = None
    ) -> None:
        super().__init__()
        self.login = login
        self.verified = verified
        self.typed = typed
        self.others = others or []


class Moved(Exception):
    """An own record is not in the state it was opened in any more (`_stored_addresses`): the caller compares again."""


def _stored_addresses(account: Account, nameless: list[OwnLogin]) -> dict[str, str | None]:
    """The address the hub keeps beside each own record whose body names none, by the record's ID. The list names a
    version and no signature, and a record deleted and created again under its ID may hold another account at the same
    version. So the list is read after the records were opened and each record once more after the list: one with the
    same signature both times is the one the list spoke of; any other one is `Moved`."""
    from agent_platform import subscriptions  # noqa: PLC0415 - it reads the modules that import this one

    entries: dict[str, dict[str, Any]] = {}
    subscriptions.listing(account, entries)
    opener, owner = subaddresses.Opener(account), subaddresses.Owner(str(account.user_id), account.cred_keys())
    found: dict[str, str | None] = {}
    for login in nameless:
        answer = subscriptions.fetch(account, login.id)
        if answer is None or sublist.seen(answer.get("record")) != login.seen:
            raise Moved
        found[login.id] = subaddresses.stored_address(opener, owner, entries.get(login.id), login.seen[0])
    return found


def own_logins(account: Account, kind: str) -> tuple[list[OwnLogin], list[str]]:
    """The user's own records of `kind` but the primary one, also those the hub does not list
    (`subscriptions.own_records`), and the IDs of those that do not open. `Moved` when one changed while its stored
    address was read."""
    from agent_platform import subscriptions  # noqa: PLC0415 - it reads the modules that import this one

    found: list[OwnLogin] = []
    closed: list[str] = []
    for record in subscriptions.own_records(account, (kind,)):
        if record.primary:
            continue
        body = record.body
        if body is None or record.seen is None:
            closed.append(record.id)
            continue
        email, token, login_kind = subaddresses.body_address(kind, body), body.get("token"), body.get("kind")
        found.append(
            OwnLogin(
                id=record.id,
                kind=login_kind if isinstance(login_kind, str) else None,
                email=email,
                address=email,
                account=account_of(body),
                token=token_digest(token) if isinstance(token, str) else None,
                use=record.shown(account),
                seen=record.seen,
            )
        )
        (body.pop("mailbox", None) or {}).clear()
        body.clear()
    nameless = [item for item in found if item.address is None]
    if nameless:
        stored = _stored_addresses(account, nameless)
        found = [replaced(item, address=item.address or stored.get(item.id)) for item in found]
    return found, closed


def unknown_accounts(logins: list[OwnLogin], closed: list[str], renews: str | None = None) -> list[str]:
    """The IDs of the own records whose account is not known: those that do not open (`closed`) and those of which
    nothing names the address. With `renews`, the kind of login that is kept up to date, one that opens and holds
    another kind is not among them; one that names no kind is."""
    nameless = [item for item in logins if item.address is None]
    return [*closed, *(item.id for item in nameless if renews is None or item.kind in (None, renews))]


def _audience(login: OwnLogin) -> tuple[bool, frozenset[str], bool]:
    """Whom the record serves: the operator's pool, the organizations, the own sessions."""
    use = cast(dict[str, Any], login.use)  # only the primary record shows none, and it is not among the own logins
    return bool(use["pool"]), frozenset(use["orgs"]), use.get("own") is True


def _released(login: OwnLogin) -> bool:
    """Whether sessions of others may run on the record."""
    pool, orgs, _own = _audience(login)
    return pool or bool(orgs)


def of_token(logins: list[OwnLogin], token: str) -> OwnLogin | None:
    """The record that holds this very token."""
    digest = token_digest(token)
    return next((item for item in logins if item.token == digest), None)


def _of_address(logins: list[OwnLogin], email: str | None) -> list[OwnLogin]:
    return [item for item in logins if email and item.address is not None and item.address.lower() == email.lower()]


def waiting(logins: list[OwnLogin], email: str | None, renews: str, *, private: bool = False) -> list[str]:
    """The IDs of the released records of the address `email`, with `private` of every one, that hold the kind of login
    that is kept up to date: they go stale while `holding` finds none that may take the login."""
    return [item.id for item in _of_address(logins, email) if item.kind == renews and (private or _released(item))]


def alike(logins: list[OwnLogin], held: OwnLogin, email: str | None, *, token: str, renews: str) -> list[OwnLogin]:
    """The records beside `held` that go stale when `held` alone gets the login `token`, of the kind `renews` that is
    kept up to date: they hold another token of that kind, have the address `email`, name the same account ID, or none,
    and serve the same people as `held`. So the login reaches nobody new through them. One without a token is not among
    them: its owner logged it out."""
    if held.kind != renews:
        return []
    digest = token_digest(token)
    return [
        item
        for item in _of_address(logins, email)
        if item.id != held.id
        and item.token not in (None, digest)
        and (item.kind, item.account, _audience(item)) == (held.kind, held.account, _audience(held))
    ]


def holding(
    logins: list[OwnLogin],
    login: Mapping[str, Any],
    email: str | None,
    *,
    closed: list[str],
    proven: bool,
    renews: str | None = None,
) -> tuple[OwnLogin | None, bool]:
    """The record that holds the token of `login`, else one of the address `email` and of the account ID `login` names,
    else one of that address alone, where one side or both name no account ID; and whether the address alone names
    records of which none may take the login, because it leaves open whose it is and a write could give it to somebody
    new (module docstring). `closed`: the own records that do not open (`own_logins`). `proven`: `email` is the address
    of this very token, by the word of the provider, of the token or of the person who typed it; without that no record
    takes the login by the address alone, whomever it serves (module docstring). `renews`: the kind of login the
    caller keeps up to date unasked; of several records of one account ID, or none, with different uses those of this
    kind decide alone, and one of this kind waits for no other kind of login of an unknown account
    (`unknown_accounts`).

    Of several the one of the same kind of login comes first, a full login, which renews itself, last, and among equal
    ones the one that serves nobody else, then the one its owner did not log out, so the order of
    the list never decides who gets the login."""
    same = of_token(logins, str(login["token"]))
    if same is not None:
        return same, False
    account, kind = account_of(login), login.get("kind")
    named = _of_address(logins, email)
    named.sort(key=lambda item: (item.kind != kind, item.kind == FULL_LOGIN, _released(item), item.token is None))
    exact = [item for item in named if account is not None and item.account == account]
    if exact:
        return exact[0], False
    alone = [item for item in named if None in (item.account, account)]
    if not alone or not proven:
        return None, bool(alone)
    if renews is not None and len({item.account for item in alone}) == 1:
        alone = [item for item in alone if item.kind == renews] or alone
    if len({(item.account, _audience(item)) for item in alone}) != 1:
        return None, True  # they may be of different accounts, or serve somebody else
    found = alone[0]
    one_side = (found.account is None) != (account is None)
    # only a record that holds the kind kept up to date holds this login already: any other one waits for every account
    unknown = unknown_accounts(logins, closed, renews if found.kind == renews else None)
    return (None, True) if _released(found) and (one_side or unknown) else (found, False)


def into(
    account: Account, kind: str, held: OwnLogin, login: Mapping[str, Any], *, verified: bool, typed: bool = False
) -> dict[str, Any] | None:
    """Write `login` into the own record `held` of `kind` by its ID, with everything its owner set on it and nothing
    more: one that seals no use stays without, since a further record is released only by its owner's choice. None when
    the record is not in the state it was compared in any more, or gone: nothing is written then. `verified`: the
    provider, or the token itself, named the login's address for this token; `typed`: the person who stores the login
    typed it. An address of neither kind is never written (module docstring): a record that names none and beside which
    the hub keeps none stays as it is, and the answer is `unchanged`, because without a proof only the same token finds
    such a record (`holding`). The answer names whom the record serves and that it held a login that renewed itself
    (`credentials.lost_renewal`), by the body the last attempt replaced; so does the `addresses_incomplete` of a login
    that is stored."""
    from agent_platform import subscriptions  # noqa: PLC0415 - it reads the modules that import this one

    # the address as the record names it, which this write leaves; for a record that names none the one the provider
    # named for the token, else the one the hub keeps beside the record (stored by a login or by the provider's word),
    # else the one a person typed
    known = subaddresses.body_address(kind, dict(login))
    email = held.email or (known if verified else None) or held.address or (known if typed else None)
    if email is None:
        return {"stored": False, "reason": "unchanged", "email": None, **whom(held.id, held.use)}
    use: dict[str, Any] = {}
    lost: dict[str, str] = {}

    def edit(body: dict[str, Any]) -> None:
        kept = {name: body[name] for name in subscriptions.KEPT if name in body}
        lost.clear()
        lost.update(lost_renewal(body))
        body.clear()
        body.update({**login, **kept})
        if "email" in login:  # else the token itself names the address
            body["email"] = email
        # a further record that seals no use serves nobody, and the write tells the hub so (`subscriptions.change`)
        use.clear()
        use.update(subscriptions.shown_use(account, body.get("use", {"pool": False, "orgs": []})))

    try:
        stored = subscriptions.change(account, held.id, edit, only=held.seen)
    except PlatformError as error:
        if error.code == "not_found" or error.fields.get("hub_error") in ("version_conflict", "not_found"):
            refusals.settled(error)  # the caller compares again, names the record as waiting or fails
            return None
        # its `next` stays the command that stores the addresses still due
        said = {name: value for name, value in whom(held.id, use).items() if name != "next"}
        subaddresses.add_stored(error, stored=True, email=email, **lost, **said)
        raise
    return {"stored": True, **stored, "email": email, **lost, **whom(held.id, use)}


def into_others(
    account: Account,
    kind: str,
    others: list[OwnLogin],
    login: Mapping[str, Any],
    stored: dict[str, Any],
    *,
    verified: bool,
) -> dict[str, Any]:
    """Write the proven `login` that `into` just stored into each of `others` (`alike`) as well, each only in the state
    it was compared in and by the same rule (`verified` of `into`). The answer `stored` names in `renewed` those that
    got it and in `waiting` those that did not (also in `refused`, step `renew`): one that changed meanwhile or whose
    write was refused is compared again by the next round, which raises the refusal then, because it writes nothing
    else. Nothing here hides that the login is stored; addresses still due of `others` are `addresses_incomplete` with
    the whole answer."""
    renewed: list[str] = []
    waits: list[str] = []
    due: list[dict[str, Any]] = []
    for item in others:
        try:
            done = (into(account, kind, item, login, verified=verified) or {"stored": False})["stored"] is True
            if not done:  # the record changed since it was compared: the next round compares it again
                changed = PlatformError("hub_refused", hub_error="version_conflict", status=409)
                refusals.refuse("renew", changed, subscription_id=item.id)
        except PlatformError as error:
            done = subaddresses.add_stored(error)
            if not done:
                refusals.refuse("renew", error, subscription_id=item.id)
            due += cast(list[dict[str, Any]], error.fields[subaddresses.INCOMPLETE]) if done else []
        (renewed if done else waits).append(item.id)
    answer = {**stored, **({"renewed": renewed} if renewed else {}), **({"waiting": waits} if waits else {})}
    if due:
        answer.pop("next", None)  # that of the refusal stores the addresses still due
        raise PlatformError(
            "hub_refused", **{**answer, "reason": subaddresses.INCOMPLETE, subaddresses.INCOMPLETE: due}
        )
    return answer


def store_token(
    account: Account, kind: str, login: dict[str, Any], *, account_ref: str | None, verified: bool
) -> dict[str, Any]:
    """Store a token entered by hand whose account the token or its owner names: over the primary record, without one
    into the own record of the same account (`into`), else as a new primary record - also when the account of an own
    record is not known, because a person asked for this login. Its address is always proven (`holding`): the token
    names it (`verified`) or the person typed it with the token; its account ID is the word of the token alone.
    `account_ref` goes with a write of the primary record,
    whose account the hub compares with the subscriptions of the user's organizations; a hub that does not know the
    field gets the write once more without it. The answer names the record that holds the login and whom it serves, by
    the body this write sealed."""
    named = {} if account_ref is None else {"account_ref": account_ref}
    own: list[OwnLogin] = []
    closed: list[str] = []
    # `first`: every comparison writes over the one record the first of them read
    fresh, told, first = uuid7(), Told(), ReadFirst()

    def guard(_new: Mapping[str, Any], record: object, _current: Mapping[str, Any] | None) -> None:
        own[:], closed[:] = ([], []) if record is not None else own_logins(account, kind)

    def fields() -> dict[str, Any]:
        holder, _unclear = holding(own, login, subaddresses.body_address(kind, login), closed=closed, proven=True)
        if holder is not None:
            raise Held(holder, verified=verified, typed=not verified)
        return dict(named)

    def put() -> dict[str, Any]:
        return put_record(account, kind, login, guard, fields, new_id=fresh, first=first, told=told)

    def put_known() -> dict[str, Any]:
        try:
            return put()
        except PlatformError as error:
            if not named or error.fields.get("hub_error") != "params_invalid":
                raise
            refusals.settled(error)  # written once more below without the field, as an older hub takes it
        named.clear()
        return put()

    for _attempt in range(COMPARISONS):
        try:
            result = put_known()
        except Moved:
            continue
        except Held as held:
            written = into(account, kind, held.login, login, verified=held.verified, typed=held.typed)
            if written is None:
                continue
            return written
        except PlatformError as error:
            told.add_incomplete(error)
            raise
        return {**told.answer(), **result}
    raise PlatformError("hub_refused", hub_error="version_conflict")
