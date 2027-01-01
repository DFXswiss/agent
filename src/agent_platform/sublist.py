"""The one list of subscriptions as the tool reads it (PR-3381): both providers in one array and one shape, for the user
(`mine`), for an organization (`of_org`) and in the figures (`summary`).

The hub is asked with `list=one`. A hub before that form refuses the unknown parameter with `400 request_invalid` that
names no pointer (03-api.md section 1); it is asked once more without it, and its answer of before is mapped here, the
one place that knows it: `program_records` of an organization become rows and sealed records beside the others, its KAS
login goes into `kas`, the user's own login of the second provider comes from `GET /v1/me/credentials/{kind}`, and the
source `program` of the figures is `record`. What such a hub does not say is null in the same field, never missing.
The rows of both providers stand in the one order, the newest change first (`_newest_first`), by the hub's own time of
the change. That login's stands in `GET /v1/me/credentials` alone (`_own_changed`), an organization's in its item. Where
such a hub names none - its answer cannot be read, or an organization's item is the record alone -, the time the record
was signed stands for it: the nearest one known, which is too early for a record that was stored late. When a login of
the second provider was first stored it names nowhere, so `created_at` is that time as well.
What that login needs, which such a hub names in its figures alone, is taken from there for the callers that show it
(`mine` with `figures`).

A subscription is read, written and removed by its ID (`fetch`, `store`, `discard`). The user's primary record is the
one exception, kept in this module: every hub takes a write of it under `/v1/me/credentials/{kind}` alone, whichever its
provider. The one of the second provider a hub before this form also serves there alone (`BY_KIND` marks such an
answer). That route removes whatever login is there at that moment - it takes no ID and no version and names nothing it
removed -, so such a login is never removed at such a hub (`discard`).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from agent_platform import refusals
from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of
from agent_platform.hub import segment
from agent_platform.subaddresses import CLAUDE_KIND, PROGRAM_KIND
from agent_runner.crypto.encoding import format_time
from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS

LIST = {"list": "one"}
"""The query that asks for the one list."""
KAS = "kas"
FIRST_PROVIDER = "claude"
"""The provider of the records of `CLAUDE_KIND`, for a hub that names none."""
SECOND_PROVIDER = "openai"
"""The provider of the records of `PROGRAM_KIND`, for a hub that names none."""
CREDENTIALS = "/v1/me/credentials"
SECOND_PATH = f"{CREDENTIALS}/{PROGRAM_KIND}"
BY_KIND = "by_kind"
"""The mark of an answer of `fetch` that came from `SECOND_PATH`: this hub knows the record by its kind alone."""
UNREAD = "need_code"
"""In a row of `mine`: why an older hub's word on what the login needs could not be read. Only then is it there."""
REMOVAL_OUTDATED = "removal_hub_outdated"
"""The reason of a refused removal at a hub that would remove whatever login is there (module docstring)."""
UNKNOWN_ID = "unknown"
"""The ID of a record an older hub lists whose header names none: the placeholder of its sentence."""
NOTHING: dict[str, Any] = {
    "use": None,
    "reading": None,
    "state": None,
    "fable_state": None,
    "duplicate": None,
    "need": None,
    "limits": None,
}
"""The fields an older hub may not name, each null."""


def _hub_error(error: PlatformError) -> object:
    return error.fields.get("hub_error")


def older(error: PlatformError) -> bool:
    """Whether a hub before the one list refused its query parameter (module docstring)."""
    return _hub_error(error) == "request_invalid" and not error.detail


def _asked(account: Account, path: str, query: dict[str, str]) -> tuple[dict[str, Any], bool]:
    """The hub's answer and whether it is in the one form; an older hub is asked once more without it."""
    try:
        return account.call("GET", f"{path}?{urlencode({**query, **LIST})}"), True
    except PlatformError as error:
        if not older(error):
            raise
    return account.call("GET", path + (f"?{urlencode(query)}" if query else "")), False


def _header(item: dict[str, Any]) -> dict[str, Any]:
    """The header of a sealed record as the hub sent it, `{}` for a malformed one."""
    record = item.get("record")
    header = record.get("header") if isinstance(record, dict) else None
    return header if isinstance(header, dict) else {}


def _first(row: dict[str, Any]) -> dict[str, Any]:
    """A row of the first provider of an older hub."""
    return {**NOTHING, "kind": CLAUDE_KIND, "provider": FIRST_PROVIDER, **row}


def _second(item: dict[str, Any], owner: str) -> dict[str, Any]:
    """A record of the second provider of an older hub as a row; what the row does not name is its header's. A hub that
    names no `primary` lists the primary one alone; without the hub's time of the change it is the header's (module
    docstring)."""
    header = _header(item)
    signed = header.get("ts")
    row = {
        **NOTHING,
        "id": header["id"] if isinstance(header.get("id"), str) else UNKNOWN_ID,
        "kind": PROGRAM_KIND,
        "provider": SECOND_PROVIDER,
        "owner_id": owner,
        "primary": True,
        "version": header.get("version"),
        "epoch": header.get("epoch"),
        "created_at": signed,
        "updated_at": signed,
    }
    return {**row, **{name: value for name, value in item.items() if name not in ("record", "kind")}}


def _newest_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows of both providers in the order of the one list: the newest change first, then the ID descending."""
    return sorted(rows, key=lambda row: (str(row.get("updated_at") or ""), str(row.get("id"))), reverse=True)


def _own_second(account: Account) -> dict[str, Any] | None:
    """`{record}` of the user's own login of the second provider by its kind, None without one."""
    try:
        return account.call("GET", SECOND_PATH)
    except PlatformError as error:
        if _hub_error(error) != "not_found":
            raise
        return None


def holds_primary(account: Account, kind: str) -> bool:
    """The user has a primary record of `kind`, also one no list names yet (before its first measurement)."""
    try:
        account.call("GET", f"{CREDENTIALS}/{kind}")
    except PlatformError as error:
        if _hub_error(error) != "not_found":
            raise
        return False
    return True


def _own_changed(account: Account) -> dict[str, Any]:
    """`updated_at` of the user's own login of the second provider as an older hub names it in its list of the user's
    records; nothing when it cannot be read, which only costs the place in the order (module docstring)."""
    try:
        listed = rows_of(account.call("GET", CREDENTIALS), "credentials")
    except PlatformError:
        return {}
    changed = next((item.get("updated_at") for item in listed if item.get("kind") == PROGRAM_KIND), None)
    return {"updated_at": changed} if isinstance(changed, str) else {}


def _need_in(figures: Callable[[], dict[str, Any]], record_id: str) -> dict[str, Any]:
    """What the own login of the second provider needs, as an older hub's figures name it: `need`, or `UNREAD` with the
    code when they cannot be read, so a refused login never passes for one that needs nothing."""
    try:
        general = figures().get("general")
        rows = rows_of(general if isinstance(general, dict) else {}, "subscriptions")
    except PlatformError as error:
        return {UNREAD: str(_hub_error(error) or error.fields.get("reason") or error.code)}
    own = next((row for row in rows if row.get("source") == "program" and row.get("key") == record_id), {})
    program = own.get("program")
    return {"need": program.get("need") if isinstance(program, dict) else None}


def mine(account: Account, figures: Callable[[], dict[str, Any]] | None = None) -> dict[str, Any]:
    """`GET /v1/me/subscriptions` with every own subscription in `subscriptions`. `figures` reads the summary in the
    form of before, for a caller that shows what each needs: called only at an older hub with a login of the second
    provider."""
    answer, one = _asked(account, "/v1/me/subscriptions", {})
    if one:
        return answer
    rows = [_first(row) for row in rows_of(answer, "subscriptions")]
    found = _own_second(account)
    if found is not None:
        second = _second({**found, **_own_changed(account)}, account.user_id)
        if figures is not None:
            second.update(_need_in(figures, second["id"]))
        rows = _newest_first([*rows, second])
    return {**answer, "subscriptions": rows}


def of_org(account: Account, org: str, *, sealed: bool = False) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/subscriptions` with every subscription of the organization in `subscriptions`, its KAS login
    in `kas` (None without one) and with `sealed` the sealed records of all of them in `records`."""
    query = {"records": "sealed"} if sealed else {}
    answer, one = _asked(account, f"/v1/orgs/{segment(org)}/subscriptions", query)
    if one:
        return answer
    # absent in the answer of a hub before ADR-1882 as amended, which holds no record of either kind
    others = rows_of(answer, "program_records") if "program_records" in answer else []
    second = [(item, _second(item, org)) for item in others if item.get("kind") == PROGRAM_KIND]
    listed: dict[str, Any] = {name: value for name, value in answer.items() if name != "program_records"}
    first = map(_first, rows_of(answer, "subscriptions"))
    listed["subscriptions"] = _newest_first([*first, *(row for _item, row in second)])
    listed[KAS] = next((item for item in others if item.get("kind") == KAS), None)
    if sealed:
        named = [{"id": row["id"], "record": item.get("record")} for item, row in second]
        records = answer.get("records")  # one out of form names every row as gone (`records_by_id`)
        listed["records"] = [*(records if isinstance(records, list) else []), *named]
    return listed


def records_by_id(answer: dict[str, Any]) -> dict[str, Any]:
    """The sealed records of an answer of `of_org` with `sealed`, by ID."""
    records = answer.get("records")
    return {
        str(item.get("id")): item.get("record")
        for item in (records if isinstance(records, list) else [])
        if isinstance(item, dict)
    }


def summary(account: Account, path: str, query: dict[str, str]) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/summary` whose rows name their source by what the record is to the user: an own one is
    `record`, whatever its provider."""
    answer, one = _asked(account, path, query)
    if one:
        return answer
    for name in ("general", "fable"):
        variant = answer.get(name)
        rows = variant.get("subscriptions") if isinstance(variant, dict) else None
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get("source") == "program":
                row["source"] = "record"
                row.pop("program", None)
    return answer


# --- one subscription by its ID ---


def fetch(account: Account, record_id: str) -> dict[str, Any] | None:
    """`GET /v1/subscriptions/{id}`, None when the record is gone; the own login of the second provider of an older hub
    comes from `SECOND_PATH` when it has this ID, marked `BY_KIND`."""
    try:
        return account.call("GET", f"/v1/subscriptions/{segment(record_id)}")
    except PlatformError as error:
        if _hub_error(error) != "not_found":
            raise
    found = _own_second(account)
    if found is None or _header(found).get("id") != record_id:
        return None
    return {"owner_id": account.user_id, "primary": True, "record": found.get("record"), BY_KIND: True}


def store(
    account: Account,
    record_id: str,
    put: dict[str, Any],
    *,
    own_kind: str | None = None,
    same_login: bool = False,
    logout: bool = False,
) -> dict[str, Any]:
    """`PUT /v1/subscriptions/{id}`; the user's own primary login of either provider by its kind (`own_kind`). The hub
    cannot open the record, so the write says `same_login` when its login is the stored one: only the owner's words or
    the use changed, and `logout` when the login ended; every other version is a new login to the hub. `put_over` leaves
    out what an older hub does not know, never the signature."""
    said = {**put, "same_login": True} if same_login and "address" not in put else put
    if logout and not same_login:
        said = {**put, "logout": True}
    if own_kind is not None:
        return put_over(account, f"{CREDENTIALS}/{segment(own_kind)}", said)
    return put_over(account, f"/v1/subscriptions/{segment(record_id)}", said, NEWER_BY_ID)


NEWER = ("logout", "compared", "same_login")
"""The fields of a write by the record's kind an older hub may not know, the newest one first. `expected_sig` is none of
them (`put_over`)."""
NEWER_BY_ID = ("logout", "same_login", "compared")
"""The same of a write by the record's ID, which took `same_login` after `compared` (PR-4098) and `logout` last
(SUBSCRIPTION-LOGOUT-BY-ID-SAID): a hub that knows the others keeps comparing by them."""
SIGNATURE_OUTDATED = "signature_hub_outdated"
"""The reason of a refused write over a stored record at a hub that does not compare its signature (`put_over`)."""


def unknown_field(error: PlatformError) -> bool:
    """Whether a hub does not know a field of the request: it points at the object that holds the field, here the whole
    body (`""`), and at nothing else."""
    return _hub_error(error) == "request_invalid" and error.detail.get("pointers") == [""]


def put_over(account: Account, path: str, put: dict[str, Any], newer: tuple[str, ...] = NEWER) -> dict[str, Any]:
    """`PUT` with every field of `newer` the hub knows: one that does not know a field refuses the write, points at the
    body and is asked once more without it, the newest field first. A write over a stored record names the record's
    signature (`expected_sig`) and never goes without it: a record deleted and created again under the same ID has the
    same version, so the write could replace the login of another account. A hub that does not know that field stores
    nothing and is refused with `SIGNATURE_OUTDATED`."""
    left_out = [name for name in newer if name in put]
    while True:
        try:
            return account.call("PUT", path, put)
        except PlatformError as error:
            if not unknown_field(error) or not (left_out or "expected_sig" in put):
                raise
            refusals.settled(error)  # the same write goes again without the field, or fails as a whole
        if not left_out:
            raise PlatformError("hub_refused", reason=SIGNATURE_OUTDATED)
        without = left_out.pop(0)
        put = {field: value for field, value in put.items() if field != without}


def signed_at(kind: str, replaced: object) -> str:
    """The `ts` a version of a record of `kind` is signed with: the own time, and for a subscription never one before
    `replaced`, the `ts` of the verified header it replaces (None for a new record). A device refuses every version
    signed before the login that was stored again (05-runner.md section 10.6), so after a version of a clock that ran
    ahead the own time alone would keep this one, for example a withdrawn release, from the devices."""
    now = format_time(datetime.now(UTC))
    if kind not in SUBSCRIPTION_KINDS or not isinstance(replaced, str):
        return now
    return max(now, replaced)  # one fixed form in UTC: the order of the texts is the order of the times


Seen = tuple[int, str]
"""Exactly one stored state of a record: the version of its signed header and its signature."""


def seen(record: object) -> Seen | None:
    """The `Seen` of a sealed record as the hub sent it, None for a malformed one."""
    version, sig = _header({"record": record}).get("version"), record.get("sig") if isinstance(record, dict) else None
    return (version, sig) if isinstance(version, int) and isinstance(sig, str) else None


Compared = tuple[str, Seen]
"""The ID and the state of another record of the same owner a record was compared with (one account, one record)."""


def discard(
    account: Account,
    record_id: str,
    *,
    by_kind: bool = False,
    only: Seen | None = None,
    compared: Compared | None = None,
    known: bool = True,
) -> object:
    """Remove a record; the kind the hub names of it, None from an older hub or for one that is gone (no failure while
    it was `known`: another one removed it meanwhile; else there was nothing to remove and `not_found` is raised).
    `by_kind`: the record `fetch` marked `BY_KIND`; a hub that does not remove it by its ID either is refused with
    `REMOVAL_OUTDATED`, and nothing is removed (module docstring). `only`: the hub removes the record in this state
    alone (`version_conflict` for any other); an older hub refuses that (`older`) and removes nothing. `compared` (with
    `only`): and only while that record is in the state compared as well; a hub that does not know it is asked once more
    without it."""
    state = {} if only is None else {"version": only[0], "sig": only[1]}
    if compared is not None:
        other, (version, sig) = compared
        both = {**state, "compared_id": other, "compared_version": version, "compared_sig": sig}
        try:
            return account.call("DELETE", f"/v1/subscriptions/{segment(record_id)}?{urlencode(both)}").get("kind")
        except PlatformError as error:
            if not older(error):
                raise
            refusals.settled(error)  # asked again without the compared record, as an older hub takes it
    query = f"?{urlencode(state)}" if state else ""
    try:
        return account.call("DELETE", f"/v1/subscriptions/{segment(record_id)}{query}").get("kind")
    except PlatformError as error:
        if _hub_error(error) != "not_found":
            raise
        if not known:
            raise PlatformError("not_found", reason="subscription", subscription_id=record_id) from error
        refusals.settled(error)  # gone already, as the caller wants it
    if by_kind:
        raise PlatformError("hub_refused", reason=REMOVAL_OUTDATED)
    return None


def named_kind(answer: dict[str, Any]) -> object:
    """The kind the header of a record of `fetch` names as the hub sent it, whatever it is; None without one."""
    return _header(answer).get("kind")


def kind_of(answer: dict[str, Any]) -> str:
    """The kind a record of `fetch` is opened as (`named_kind`): `subscriptions.open_own` checks it against the record's
    signature, so a record of any other kind is refused there (`header_invalid`), never taken for the first one's."""
    return PROGRAM_KIND if named_kind(answer) == PROGRAM_KIND else CLAUDE_KIND


def checked(row: dict[str, Any]) -> dict[str, Any]:
    """A row of the one list with the fields every command reads (`response_invalid` when malformed)."""
    texts = ("id", "owner_id", "created_at", "updated_at")
    if (
        not all(isinstance(row.get(name), str) for name in texts)
        or row.get("kind") not in (CLAUDE_KIND, PROGRAM_KIND)
        or not isinstance(row.get("provider"), str)
        or not isinstance(row.get("primary"), bool)
        or not isinstance(row.get("version"), int)
        or not isinstance(row.get("epoch"), int)
        or not (row.get("reading") is None or isinstance(row.get("reading"), dict))
        or not (row.get("use") is None or isinstance(row.get("use"), dict))
    ):
        raise unverified("response_invalid")
    return row
