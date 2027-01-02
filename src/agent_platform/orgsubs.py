"""Subscriptions owned by an organization (ADR-1892): list them, move the own ones to the organization and back, and
rotate the organization's credential key.

Every active admin of an organization reads its credential key (KM-35 as amended) and so every one of its
subscriptions, the own mailbox included; the other `subscriptions` commands (`login`, `check --org`, `logout`,
`rename`, `note`, `use`, `mailbox`, `remove`) take an organization's subscription by its ID like an own one
(`agent_platform.subscriptions.owner_keys`).

- `subscriptions org --org <org>`: `GET /v1/orgs/{org}/subscriptions?records=sealed` (one request: every record sealed
  as stored comes with the rows, `agent_platform.sublist`), `providers` (how many subscriptions each provider has),
  `subscriptions` with every one of both providers, each with the same fields: its `provider` (`claude` or `openai`),
  `primary`, version, state and need as the hub names them, its name, note, address and status opened with the
  organization's key and its one name `title` (`subaddresses.own_title`: its address, else its ID - of
  one that does not open, or of one from before whose account nobody names, which is `login_needed` with its login as
  `next`) and, where its newest measurement gave no reading, `failure` with why; a second login of one account of a
  provider names the other one (`same_account_as`), `rotation_due`,
  `unchecked` (only while the hub has not checked the signature of some of them yet: their IDs; it makes the checks
  right after the answer, ADR-1882 "Built: a limit per program" point 7), and - only while the
  organization holds a KAS login (ADR-418 as amended on 2026-12-23) - that login apart (`kas`: ID and version only,
  also while `org_kas` or `org_subscriptions` is off, when no command shows it); without one the answer is that of
  before.
- `subscriptions addresses [--org <org>]` (ADR-1892 section 6c as amended): stores the addresses that are due for the
  members - of the caller's own records, or with `--org` of the organization's records for an admin
  (`subaddresses.store`).
- `subscriptions transfer --org <org> --domain <domain> [--dry-run]`: the caller's own further subscriptions whose
  address ends in `@<domain>` (ignoring case) move to the organization without a new login. The tool opens each with
  the caller's `CK`, records the job (`POST /v1/orgs/{org}/subscription-transfers`) and seals each record again under
  the organization's newest epoch with the same ID and the next version (`PUT .../items/{id}`), with its address for the
  new owner and its members (ADR-1892 section 6e), one short request per
  record; a record that does not open, or whose account nobody names (`address_unknown`), ends `failed` with its
  reason. `--job <id>` goes on with the pending items of an
  earlier job (after an interruption). The hub shows the job to every admin. More than `JOB_MAX` matches move in
  several jobs, all named in `transfers` (`_in_jobs`).
  Before any job every match is compared with the organization's subscriptions of its provider and with the matches
  before it (`_compare`, one account, one record): one of an account that is there already stays (`same_account_as`),
  and so does one whose access token is renewed soon (`renewal_due` with `retry_after`); the others move. The dry run
  names this in its entries, the answer in `left_out`, and both name in `not_compared` the organization's records that
  do not open here or name no address. A record that holds no login, on either side, is compared with none.
- `subscriptions transfer --org <org> --program [--dry-run]` (ADR-1882 amendment of 2026-12-23): the caller's own
  subscription login of the second agent program (`openai_subscription`, its one primary record) moves to the
  organization without a new login - as its primary record, or as a further one beside it (amendment of 2026-12-25) -,
  by the same job; a login of an account the organization already holds is refused (`same_account`), and the
  organization's records that were not compared are named (`not_compared`), as for `--id` of either program. It is
  opened with the caller's `CK` (a device entitled to it logged it in), sealed again under the organization's newest
  epoch with the same ID and the next version, one record - never two live copies of the login. A login whose access
  token is renewed within `RENEW_BEFORE_S` plus `MOVE_MARGIN_S` is not moved (`renewal_due` with `retry_after`; the dry
  run names it), and a renewal stored before the item's write is opened and sealed again (`version_conflict`,
  `_move`). `--job <id>` goes on with it, `--back --job <id>` moves it back to the caller.
- `subscriptions transfer --org <org> --id <subscription> [--dry-run]` (ADR-1882 amendment of 2026-12-25): exactly this
  one of the caller's own subscriptions moves, of either program, the login of the own sessions or a further one
  (amendment of 2026-12-29), with the same comparison and the same wait for a renewal. `--back --id <subscription>`
  moves one of the organization's back that the caller moved there, whatever job or client moved it
  (`not_moved_by_you` for any other).
- `subscriptions transfer --org <org> --back --job <id>`: the rollback - the records the caller moved with that job go
  back under the caller's own `CK`, as a job of the direction `to_user`.
- A hub that does not compare the signature of the record a move read moves nothing (`signature_hub_outdated`): it could
  take the record of another account that was created again under the same ID.
- An entry of a way back says `own_sessions: false` when the hub left the caller's own sessions without a login of its
  program: the record serves others, or it has a name or a note and a device of the caller runs an older runner.
- `subscriptions org-rotate --org <org>`: a new epoch of the organization's credential key, wrapped for every reader
  of the verified log (assigned devices, active admins, their agents), with every record of the organization sealed
  again under it - its subscriptions, its subscription of the second program, its KAS login and its company GitHub
  records, all or nothing, more than `ROTATED_AT_ONCE` of them or `PART_BYTES` of ciphertext uploaded in parts first
  (`_rotate`); only when the KAS login is among them does the answer count them by kind (`kinds`). Run it
  when `subscriptions org` says `rotation_due` (an admin was removed or demoted). In a session the hub sends no KAS
  login of the organization (the owner's order "never to a session", `agent_platform.orgkas`) and refuses a rotation
  of an organization that holds one (`403 forbidden` `human_only`): the command answers `not_in_session`, nothing
  changes, and the person rotates; without a KAS login it runs in a session as before.

A key epoch the caller does not hold (ADR-1892, open questions): a wrap of the organization's key counts only while the
admin who made its epoch is an admin, so when that admin is removed or demoted the remaining admins lose that epoch,
and with it every newer record. Whenever an epoch the organization has - the verified epoch of one of its records, or
the hub's current epoch named by a refused write (`epoch_stale`) or rotation (`version_conflict`) - is above every
epoch the caller holds, the caller's wraps are read once more (an epoch an admin who stays made meanwhile reaches the
caller then, which is a real concurrent change and keeps its answer), and if it is still above, the answer is
`hub_refused` `org_key_missing`: in `org-rotate` before anything is sent, in `credentials show-kas`, `reveal-kas`,
`set-kas`, `move-kas` and `subscriptions mailbox --from-kas` (`agent_platform.orgkas`). The same holds when the caller
holds no epoch at all. A record counts so also when its author left and is no reader now, checked with the key the
author had (`above_held`): the admin who made the epoch sealed every record again under it.

The changes of the answers of existing commands whatever the switches `org_kas` and `org_subscriptions` say ("the
switch" below means both; everything else is as before):

1. The key case: `subscriptions org-rotate` answers `hub_refused` `org_key_missing` instead of `epoch_stale` or
   `author_not_writer` (a record it opens) or `version_conflict` (the hub's current epoch), and an organization's
   subscription is named `org_key_missing` instead of `epoch_stale` or `author_not_writer`, without the second read, by
   `subscriptions org` (the row's `unverifiable`), by `subscriptions login`, `mailbox`, `rename`, `note`, `logout` and
   `use` with `--id` of such a subscription (`hub_refused`) and by `subscriptions transfer --back` (the item's `failed`
   reason). `subscriptions transfer` to the organization keeps the hub's `epoch_stale` for an item written under an
   epoch the caller lacks.
2. The `next` of `not_in_session` (`relay.not_in_session_next`) also names the new commands a session refuses and ends
   with `relay.ORG_KAS_IN_SESSION`, also while the switch is off: the text is built without an account, so it cannot
   read the switch without a call to the hub in the refusal's path.
3. With the switch off, `credentials set-kas` and `subscriptions mailbox --from-kas` read the switch (`GET /v1/config`)
   after their own checks of the arguments - `set-kas` checks its login and password first (`orgkas._check_login`), so
   for an invalid one it answers `invalid_argument` `kas` without a switch or credential request, as before (the
   account preparation of every writing command, `upkeep.around`, runs as before): a failure of that read is answered
   where before their next call to the hub failed.
   `credentials list` keeps its answer when it fails, and with the switch on also when its one read of `GET /v1/me`
   fails (`orgkas.mark_own`), and `subscriptions mailbox --org` without
   `--from-kas` is `invalid_argument` `kas_org_option` (before, the parser refused the unknown option).

`subscriptions org-rotate` names its organization (`org_id`) only in `org_key_missing` and `not_in_session`
(`NAMED_FAILURES`); every other failure of it is field for field the one of before.

A further answer exists only once an organization holds its KAS login, which a hub stores only while the switch is on:
`github connect --org` is `hub_refused` `org_rotate_first` while that login's author left (`agent_platform.identities`).
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any, cast

from agent_platform import devicereq, refusals, relay, subaddresses, sublist, subscriptions, subsummary
from agent_platform.account import Account, unverified
from agent_platform.batch import make_wrap
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import may_have_taken_effect, segment
from agent_platform.identities import fetch_identity, list_identities
from agent_platform.reader import excluded
from agent_runner.crypto.credential import new_header, open_credential, seal_credential, verify_credential
from agent_runner.crypto.encoding import b64u_decode, body_json, format_time, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import DEVICE
from agent_runner.crypto.log.wraps import CRED, WrapSlot, cred_readers, revoked_agents
from agent_runner.quota.program_account import account_of
from agent_runner.subscription_kinds import BY_KIND

KAS = sublist.KAS
ORG = "org"
DOMAIN_MAX = 253
JOB_MAX = 200
"""The most records of one job, of both programs together
(`contracts/api/org-subscription-transfer-create.request.json`; the hub refuses a larger one whole). A person may hold
as many of each program (`_in_jobs`)."""
UNCHECKED_MAX = 401
"""The most records `unchecked` names (`contracts/api/org-subscriptions.response.json`): the limits of both programs."""
KEY_MISSING = subscriptions.KEY_MISSING
"""The code of an organization's epoch above every epoch of its key the caller holds (`with_keys`, `key_behind`)."""


def _base(org: str) -> str:
    return f"/v1/orgs/{segment(org)}"


def _sealed(
    account: Account,
    record_id: str,
    owner: str,
    *,
    version: int,
    epoch: int,
    key: bytes,
    body: dict[str, Any],
    kind: str,
    after: object,
) -> dict[str, Any]:
    """The next version of a record, never signed before `after`, the `ts` of the one it replaces, when it is a
    subscription (`sublist.signed_at`)."""
    fields = new_header(
        id=record_id,
        owner=owner,
        kind=kind,
        version=version,
        epoch=epoch,
        author=account.actor,
        ts=sublist.signed_at(kind, after),
    )
    return seal_credential(key, fields, body_json(body), account.signer.sig)


# --- the subscription login of the second agent program (ADR-1882 amendment of 2026-12-23) ------------------------

PROGRAM_KIND = subscriptions.PROGRAM_KIND
"""The kind of the second agent program's subscription login: a person's primary or further record of it moves to the
organization - its primary record, or a further one beside it - and back (`agent_hub.subscriptions.orgowned.
PROGRAM_KINDS`)."""
RENEW_BEFORE_S = 1800.0
"""How long before its access token expires the elected device renews the login (`agent_runner.quota.renewal.
RENEW_BEFORE_S`, which a test keeps equal)."""
MOVE_MARGIN_S = 900.0
"""The time a move must finish in beside `RENEW_BEFORE_S`: a login whose access token expires within both is not moved
(`renewal_due`), so no renewal starts while it moves - the provider rotates the refresh token with every renewal, and a
renewal written to the former owner after the move would leave the moved record with a dead one. A renewal stored
before the item's write is a newer version the hub refuses the write for (`version_conflict`); the move opens it and
seals it again (`_move`)."""


def _expires(body: dict[str, Any]) -> float | None:
    """The expiry of a login's access token (seconds since the epoch), None when the body names none."""
    value = body.get("expires_at")
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _renewal_due(body: dict[str, Any], now: float) -> float | None:
    """When the login may be moved again (seconds), None when it may be moved now (`MOVE_MARGIN_S`). Only a login that
    holds a refresh token is renewed, of either program (`agent_runner.quota.renewal.renewable`)."""
    expiry = _expires(body) if isinstance(body.get("refresh_token"), str) else None
    if expiry is None or now < expiry - RENEW_BEFORE_S - MOVE_MARGIN_S:
        return None
    return expiry


def _primary_program(account: Account) -> str | None:
    """The ID of the caller's own subscription of the second provider that `--program` names: its primary one, else the
    first of the list; None without one."""
    own = [row for row in subscriptions.listed(account) if row["kind"] == PROGRAM_KIND]
    return next((str(row["id"]) for row in sorted(own, key=lambda row: not row["primary"])), None)


def _rows(account: Account, org: str) -> list[dict[str, Any]]:
    """The organization's subscriptions of both providers, each with its sealed record as `record` (None for one removed
    since the list was read): one request (`sublist.of_org`). After them comes, with ID, kind and record alone, every
    sealed record the list does not name yet - before the outcome of its first measurement, or without a stored address
    (ADR-1892 sections 6d and 6e)."""
    return _every(sublist.of_org(account, org, sealed=True))


def _every(answer: dict[str, Any]) -> list[dict[str, Any]]:
    """The rows and the sealed records without one of an answer of `sublist.of_org` (`_rows`)."""
    rows = _with_records(answer)
    named = {row.get("id") for row in rows}
    others = [item for item in sublist.records_by_id(answer).items() if item[0] not in named]
    waiting = [{"id": key, "kind": sublist.kind_of({"record": record}), "record": record} for key, record in others]
    return [*rows, *waiting]


def _with_records(answer: dict[str, Any]) -> list[dict[str, Any]]:
    records = sublist.records_by_id(answer)
    return [{**row, "record": records.get(str(row.get("id")))} for row in rows_of(answer, "subscriptions")]


def _opened(
    account: Account, org: str, row: dict[str, Any], keys: dict[int, bytes], *, shown: bool = False
) -> tuple[int, dict[str, Any]]:
    """The version and body of a row of `_rows`, of either provider, opened with the organization's key after the check
    of its author (`subscriptions.open_own`, for a row that is only `shown` `subscriptions.open_shown`); `Unverifiable`
    with its code otherwise, `not_found` without its record."""
    record_id = str(row.get("id"))
    if row["record"] is None:
        raise subscriptions.Unverifiable("not_found")
    found = {"owner_id": org, "record": row["record"]}
    opener = subscriptions.open_shown if shown else subscriptions.open_own
    header, body = opener(account, record_id, found, keys, org=org, kind=str(row.get("kind")))
    return int(str(header["version"])), body


def _header(item: dict[str, Any]) -> dict[str, Any]:
    """The header of a row's sealed record as the hub sent it, `{}` for a malformed one."""
    record = item.get("record")
    header = record.get("header") if isinstance(record, dict) else None
    return header if isinstance(header, dict) else {}


def _org_logins(
    account: Account, org: str, rows: list[dict[str, Any]], kind: str
) -> Iterator[tuple[str, int, dict[str, Any] | str]]:
    """`(record ID, version, body)` of each of the organization's subscriptions of `kind` in `rows` (`_rows`), opened
    with its key (`_opened`); the code instead of the body of one that does not open. One removed since the list was
    read is left out."""
    wanted = [row for row in rows if row.get("kind") == kind and row["record"] is not None]
    if not wanted:
        return
    keys = account.org_cred_keys(org)
    for row in wanted:
        record_id = str(row.get("id"))
        try:
            version, body = _opened(account, org, row, keys)
        except subscriptions.Unverifiable as error:
            yield record_id, 0, error.code
        else:
            yield record_id, version, body


Login = tuple[str | None, str | None, str | None]
"""What tells two logins of one program apart - the address in lower case and the account the login names, for a pasted
token the one the token names (`program_account.account_of`) - and why that address is the stored one
(`subaddresses.address_fallback`). A login of the first program names no account and its token no address, so its stored
address alone tells, which is no fallback."""


def _account_of(body: dict[str, Any], kind: str) -> Login:
    """The `Login` of an opened body of `kind`."""
    if kind != PROGRAM_KIND:
        stored = body.get("email")
        return stored.lower() if isinstance(stored, str) else None, None, None
    email = subaddresses.program_address(body)
    return None if email is None else email.lower(), account_of(body), subaddresses.address_fallback(body)


def _holds_login(body: dict[str, Any]) -> bool:
    """Whether an opened record holds a login. One that was logged out, or never logged in, has no account to compare
    and uses no quota, also when it keeps an address."""
    return "token" in body


def _same_account(one: Login, other: Login) -> bool:
    """Whether two logins are of one account, which has one quota (ADR-1882, "One account, one record"): the same
    address, and no two different accounts. The account alone says nothing: the members of a team share it, each with a
    quota of their own; a login that names no address is compared with none."""
    return one[0] is not None and one[0] == other[0] and (None in (one[1], other[1]) or one[1] == other[1])


def _decided_by(one: Login, other: Login) -> str | None:
    """Why a stored address decided `_same_account` of two logins, either login's (`Login`), also when it said no; None
    when their tokens named the addresses, or when no address decided it: a login without one, or two different
    accounts."""
    if None in (one[0], other[0]) or (None not in (one[1], other[1]) and one[1] != other[1]):
        return None
    return one[2] or other[2]


def _held_account(
    account: Account, org: str, body: dict[str, Any], kind: str
) -> tuple[str | None, str | None, list[dict[str, str]]]:
    """The ID of the organization's subscription of `kind` that is a login of the account of `body`, None without one,
    why a stored address decided that (`_decided_by`: of the match, or without one of any comparison that said no), and
    the ones that could not be compared (`_not_compared`): those that do not open here (all of them for a caller without
    the organization's key), and those where either login names no address (`NO_ADDRESS`; all of them when `body` names
    none). The hub cannot tell the accounts apart, so the client that opens both compares (`_same_account`).
    Only logins are compared (`_holds_login`): a `body` without one is compared with none, and none is named."""
    if not _holds_login(body):
        return None, None, []
    ours = _account_of(body, kind)
    same: str | None = None
    fallback: str | None = None
    skipped: list[dict[str, str]] = []
    for record_id, _version, opened in _org_logins(account, org, _rows(account, org), kind):
        if isinstance(opened, str):
            skipped.append(_not_compared(record_id, opened, kind))
            continue
        theirs = _account_of(opened, kind) if _holds_login(opened) else None
        opened.pop("mailbox", {}).clear()
        opened.clear()
        if theirs is None:
            continue
        if None in (ours[0], theirs[0]):
            skipped.append(_not_compared(record_id, NO_ADDRESS, kind))
        elif same is None and _same_account(ours, theirs):
            same, fallback = record_id, _decided_by(ours, theirs)
        elif same is None:
            fallback = fallback or _decided_by(ours, theirs)
    return same, fallback, skipped


def _compared(account: Account, org: str, entry: dict[str, Any], body: dict[str, Any], kind: str) -> dict[str, Any]:
    """One account, one record (ADR-1882 point 8) for the move of one subscription of either program (`--id`,
    `--program`): `entry`, what the dry run shows of it, names the organization's subscription of its account
    (`same_account_as`, `_held_account`). Returned, and named in `entry` too, are the fields the answer and a failure of
    the job say as well: `address_fallback` and `not_compared`."""
    same, fallback, skipped = _held_account(account, org, body, kind)
    if same is not None:
        entry["same_account_as"] = same
    named = {**subaddresses.fallback_field(fallback), **({"not_compared": skipped} if skipped else {})}
    entry.update(named)
    return named


def _refuse_held(entry: dict[str, Any]) -> None:
    """`same_account` for a move of an account the organization already holds (`_compared`), before any job, with
    `address_fallback` when a stored address decided it."""
    if "same_account_as" in entry:
        decided = subaddresses.fallback_field(entry.get("address_fallback"))
        raise PlatformError(
            "invalid_argument", reason="same_account", subscription_id=entry["same_account_as"], **decided
        )


def _one_job(account: Account, org: str, record_id: str, filter_text: str, named: dict[str, Any]) -> dict[str, Any]:
    """The job that moves this one subscription to the organization (`_started_job`); its answer and its failure say
    `named` (`_compared`), since `--job` ends the move later without a comparison of its own."""
    ensure_key(account, org)
    body = {"id": uuid7(), "direction": "to_org", "filter": filter_text, "subscriptions": [record_id]}
    try:
        return {**_started_job(account, org, body), **named}
    except PlatformError as error:
        error.fields.update(named)
        raise


NO_ADDRESS = "no_address"
"""Why two opened logins were not compared (`_not_compared`): one of them names no address, so its account is unknown.
It is never taken for a login of the same account and never keeps a subscription from moving."""


def _not_compared(record_id: str, code: str, kind: str) -> dict[str, str]:
    """An entry of `not_compared`: a subscription of the organization that was not compared, and why (`unverifiable`:
    the code of a record that does not open here, as `subscriptions org` names it, or `NO_ADDRESS`). It may be of the
    compared account. Only subscriptions of the compared `kind` are read, so its provider is known without opening
    it."""
    return {"id": record_id, "provider": BY_KIND[kind].family, "unverifiable": code}


COMPARISONS = 3
"""How often `refuse_same_account` compares a login whose record changes between the comparison and the way back."""


def _taken_back(account: Account, org: str, record_id: str, seen: sublist.Seen, other: sublist.Compared) -> bool:
    """Take the compared login back: remove the record it created, log out one that existed. Only while the record and
    the `other` one it was compared with are in their compared states, at this organization: False when one of them
    changed, moved or went meanwhile, and nothing is done. A hub that cannot remove one state alone (`sublist.older`)
    logs the new record out instead; for one that compares no other record it is read once more right before."""
    held = subscriptions.fetch(account, other[0])
    if held is None or held.get("owner_id") != org or sublist.seen(held.get("record")) != other[1]:
        return False
    try:
        if seen[0] == 1:
            try:
                sublist.discard(account, record_id, only=seen, compared=other)
                return True
            except PlatformError as error:
                if not sublist.older(error):
                    raise
                refusals.settled(error)  # logged out below instead of removed
        subscriptions.change(
            account,
            record_id,
            _refused_login,
            owner=org,
            program_edit=_refused_program_login,
            only=seen,
            compared=other,
        )
    except PlatformError as error:
        gone = error.code == "not_found" or error.fields.get("reason") == "owner_changed"
        if gone or error.fields.get("hub_error") in ("version_conflict", "not_found"):
            refusals.settled(error)  # the caller compares the two records again, or fails as a whole
            return False
        raise
    return True


def refuse_same_account(account: Account, org: str, record_id: str, kind: str) -> dict[str, Any]:
    """The check of ADR-1882 point 8 ("One account, one record") after a login of the organization's subscription
    `record_id` of `kind` ended, by the client of the admin who followed it: a login learns its account only
    at the provider, so it can be compared (`_same_account`) only now, with the organization's others of its provider.
    When another logged-in one is of the same account and was written before this one (the time in its header, in the
    same millisecond the smaller ID; the web's `compareLogin` decides alike), this login is taken back - the record it
    created is removed, one that existed before it keeps what its owner set (`subscriptions.KEPT`) and is logged out -
    and refused with `same_account_login` and the other's ID, with `address_fallback` when a stored address decided it
    (`_decided_by`).

    A renewal or a change of the name signs that time again, so it tells which record was written last, not which login
    is the older one: right after a login that is this login. When the other one was written since, both stay and
    `subscriptions org` marks them (`same_account_as`); a follow-up repeated later, after such a write of its own
    record, can take the earlier login back instead.

    Returned are the fields the login's result says of a login that stays: `address_fallback` when a stored address
    decided that it is not of an earlier one's account, and `not_compared`, the subscriptions this login was not
    compared with (`_not_compared`) because they do not open here, or because one of the two logins names no address.
    The login's own record is among them when it does not open: then it was compared with none.

    Only the compared login is ever taken back, and only for the compared other one (`_taken_back`): when another write
    reached one of the two records meanwhile, they are compared again from the start, `COMPARISONS` times at most, then
    `hub_refused` `version_conflict`."""
    for _attempt in range(COMPARISONS):
        found = _compared_login(account, org, record_id, kind)
        if found is not None:
            return found
    raise PlatformError("hub_refused", hub_error="version_conflict")


def _compared_login(account: Account, org: str, record_id: str, kind: str) -> dict[str, Any] | None:
    """One comparison of `refuse_same_account`; None when one of the two records changed before it was taken
    back."""
    rows = _rows(account, org)
    written = {str(row.get("id")): (str(_header(row).get("ts")), str(row.get("id"))) for row in rows}
    states = {str(row.get("id")): sublist.seen(row["record"]) for row in rows}
    found: dict[str, tuple[int, Login]] = {}
    skipped: list[dict[str, str]] = []
    ended = False  # the record holds no login (any more), so there is no account to compare
    for held, version, opened in _org_logins(account, org, rows, kind):
        if isinstance(opened, str):
            skipped.append(_not_compared(held, opened, kind))
            continue
        if _holds_login(opened):
            found[held] = (version, _account_of(opened, kind))
        elif held == record_id:
            ended = True
        opened.pop("mailbox", {}).clear()
        opened.clear()
    named: dict[str, Any] = {"not_compared": skipped} if skipped else {}
    if record_id not in found:
        return {} if ended else named
    ours = found[record_id][1]
    nameless = [
        held for held, (_version, theirs) in found.items() if held != record_id and None in (ours[0], theirs[0])
    ]
    if nameless:
        named["not_compared"] = [*skipped, *(_not_compared(held, NO_ADDRESS, kind) for held in nameless)]
    earlier = {
        held: theirs
        for held, (_version, theirs) in found.items()
        if held != record_id and written[held] < written[record_id]
    }
    same = next((held for held, theirs in earlier.items() if _same_account(ours, theirs)), None)
    if same is None:
        reasons = (_decided_by(ours, theirs) for theirs in earlier.values())
        return {**subaddresses.fallback_field(next(filter(None, reasons), None)), **named}
    seen, other = states[record_id], states[same]
    if seen is None or other is None or not _taken_back(account, org, record_id, seen, (same, other)):
        return None
    revoke_at = subscriptions.REVOKE_PAGES[kind]
    decided = subaddresses.fallback_field(_decided_by(ours, earlier[same]))
    raise PlatformError(
        "invalid_argument", reason="same_account_login", subscription_id=same, revoke_at=revoke_at, **decided
    )


def _refused_program_login(body: dict[str, Any]) -> None:
    """The logged-out form of a record of the second provider whose new login was refused: only what its owner set
    stays, not the address, which is the other record's."""
    kept = {name: body[name] for name in subscriptions.KEPT if name in body}
    body.clear()
    body.update(kept, relogin="logged_out")


def _refused_login(body: dict[str, Any]) -> None:
    """The same for a record of the first provider, whose body always says how it is logged in and its address."""
    _refused_program_login(body)
    body.pop("relogin")
    body.update(kind="oauth_login", email=None)


def _program_entry(record_id: str, kind: str, version: int, body: dict[str, Any], now: float) -> dict[str, Any]:
    """What a dry run and an answer show of the login: its kind, ID and version and whether it may move now - never a
    token."""
    due = _renewal_due(body, now)
    entry: dict[str, Any] = {"id": record_id, "kind": kind, "provider": BY_KIND[kind].family}
    entry.update(version=version, renewal_due=due is not None)
    if due is not None:
        entry["retry_after"] = format_time(datetime.fromtimestamp(due, UTC))
    return entry


def _program_transfer(account: Account, org: str, record_id: str, *, dry_run: bool) -> dict[str, Any]:
    """`subscriptions transfer --program` and `--id` of a subscription of the second provider (module docstring): the
    caller's own `record_id` moves to the organization without a new login: its primary record of the kind, or a further
    one beside it.
    A login that does not open is `unverifiable` with its code, before any job (as `org-rotate` answers it); nothing of
    it is printed. One whose account the organization already holds is not moved (`same_account`; the dry run names the
    organization's as `same_account_as`), with `address_fallback` when a stored address decided it (`_decided_by`). The
    dry run's entry, the answer and a failure of the job name the organization's subscriptions that were not compared
    (`not_compared`), and `address_fallback` as well when a stored address decided that the organization does not hold
    the account (`_compared`)."""
    try:
        kind, version, body, _signed = _open(account, record_id, None)
    except subscriptions.Unverifiable as error:
        raise unverified(error.code) from None
    try:
        entry = _program_entry(record_id, kind, version, body, datetime.now(UTC).timestamp())
        named = _compared(account, org, entry, body, kind)
    finally:
        body.clear()
    if dry_run:
        return {"org_id": org, "program": True, "dry_run": True, "subscriptions": [entry]}
    _refuse_held(entry)
    if entry["renewal_due"]:
        raise PlatformError("invalid_argument", reason="renewal_due", retry_after=entry["retry_after"])
    return _one_job(account, org, record_id, f"program={kind}", named)


def _started_job(account: Account, org: str, body: dict[str, Any]) -> dict[str, Any]:
    """Start the job `body` (`POST .../subscription-transfers`) and move its items (`_resume`), for every move to the
    organization and for every way back: a login another job's pending item reserves is
    `invalid_argument` `transfer_pending` naming that job (the hub's `409 conflict` `duplicate` with `transfer_id`), and
    every refusal after the start names this job's `transfer_id` (a hub's `detail` is never printed and the tool lists
    no jobs), so `--job` finds it again. A start whose answer was lost or did not verify (`hub.may_have_taken_effect`)
    may have been recorded all the same: it names the attempted `transfer_id` with the reason `transfer_unconfirmed`,
    whose next step looks the job up with `--job` (the hub answers `not_found` when it was not recorded); every verified
    refusal stays as the hub gave it."""
    job = str(body["id"])
    try:
        account.call("POST", f"{_base(org)}/subscription-transfers", body)
    except PlatformError as error:
        pending = error.detail.get("transfer_id")
        if error.fields.get("hub_error") == "conflict" and error.detail.get("reason") == "duplicate" and pending:
            # the login has a pending item of an earlier job, which can still finish: go on with exactly that one
            raise PlatformError("invalid_argument", reason="transfer_pending", transfer_id=str(pending)) from None
        if may_have_taken_effect(error):
            # the hub may hold the job: the failure names its ID, never claiming that it exists
            error.fields.update(reason="transfer_unconfirmed", transfer_id=job)
        subscriptions.explain(error)
        raise
    try:
        return _resume(account, org, job)
    except PlatformError as error:
        # the job exists from here on: every refusal names it, so `--job` (or `--back --job`) finds it again
        error.fields.setdefault("transfer_id", job)
        raise


def _address(kind: str, body: dict[str, Any]) -> object:
    """The address of an opened body: of the second provider's login the one its token names (`program_address`)."""
    return subaddresses.program_address(body) if kind == PROGRAM_KIND else body.get("email")


def _open(account: Account, record_id: str, org: str | None) -> tuple[str, int, dict[str, Any], tuple[str, str]]:
    """The kind, version, body and `(signature, ts)` of a subscription of either provider where it lies now: the
    caller's own, or with `org` the organization's; `not_found` when it is not there (any more)."""
    answer = subscriptions.fetch(account, record_id)
    if answer is None or answer.get("owner_id") != (account.user_id if org is None else org):
        raise subscriptions.Unverifiable("not_found")
    keys = account.cred_keys() if org is None else account.org_cred_keys(org)
    kind = sublist.kind_of(answer)
    header, body = subscriptions.open_own(account, record_id, answer, keys, org=org, kind=kind)
    return kind, int(str(header["version"])), body, (str(answer["record"]["sig"]), str(header["ts"]))


def org_list(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`subscriptions org` (module docstring)."""
    org = uuid_argument(args.org)
    # one request: the rows with every record sealed as stored (`records=sealed`), opened here - never a read per row
    answer = sublist.of_org(account, org, sealed=True)
    open_checks = _open_checks(answer)
    keys = account.org_cred_keys(org)
    accounts: list[tuple[str, str, Login]] = []
    stored = subaddresses.stored_entries(answer, "addresses")
    reader = (subaddresses.Opener(account), subaddresses.Owner(org, keys), stored)
    shown = [_shown(account, row, reader, accounts) for row in _with_records(answer)]
    listed: dict[str, Any] = {
        "org_id": org,
        "providers": subscriptions.provider_counts(shown),
        "subscriptions": shown,
        "rotation_due": answer.get("rotation_due") is True,
    }
    # the organization's KAS login (ADR-418 as amended on 2026-12-23) is no subscription: only its ID and version; no
    # command is named, since `credentials show-kas` is refused while `org_kas` or `org_subscriptions` is off, and a
    # record stored while both were on stays listed for the rotation
    kas = answer.get(sublist.KAS)
    if isinstance(kas, dict):  # only while the organization holds a KAS login: without one the answer of before
        header = _header(kas)
        listed["kas"] = {"id": header.get("id"), "version": header.get("version")}
    if open_checks:  # only while a check is open, never from an older hub
        listed["unchecked"] = open_checks
    return listed


Reader = tuple[subaddresses.Opener, subaddresses.Owner, dict[str, dict[str, Any]]]
"""What names a record whose body holds no address: the member keys, the organization with its keys and the address
entries of the list (`subaddresses.stored_address`)."""


def _shown(
    account: Account, row: dict[str, Any], reader: Reader, accounts: list[tuple[str, str, Login]]
) -> dict[str, Any]:
    """One subscription of `subscriptions org`, of either provider with the same fields: what the hub names of it, its
    name, note, address and the end of its login (`subscriptions.login_end`) from the opened record (the address else
    as stored), never a secret, and its one name
    `title`, as the page's list of the organization names it (`titleById` of the web). One that does not verify or open
    names why (`unverifiable`) and no status; one without an address needs a login (`subaddresses.needs_login`). A login
    of the account of an earlier row of its provider in `accounts` names that row (`same_account_as`: both share one
    quota, `_same_account`), with `address_fallback` when the stored address of either login decided it
    (`_decided_by`)."""
    opener, owner, stored = reader
    record_id, kind = str(row.get("id")), str(row.get("kind"))
    entry: dict[str, Any] = {
        "id": record_id,
        "provider": row.get("provider"),
        "primary": row.get("primary"),
        "version": row.get("version"),
        "state": row.get("state"),
        "need": row.get("need"),
        "failure": subsummary.failure_of(row.get("failure")),
    }
    try:
        version, body = _opened(account, owner.id, row, owner.keys, shown=True)
    except subscriptions.Unverifiable as error:
        entry["unverifiable"] = error.code
        return {**entry, **subaddresses.own_title(entry)}
    entry.update(name=body.get("name"), note=body.get("note"), email=_address(kind, body))
    entry.update(own_mailbox="mailbox" in body, status="logged_in" if "token" in body else "not_logged_in")
    entry.update(subscriptions.login_end(body))
    ours = _account_of(body, kind)
    entry.update(subaddresses.fallback_field(ours[2]))
    held = ((found, other) for known, found, other in accounts if known == kind and _same_account(ours, other))
    same = next(held, None)
    if same is not None:
        entry.update(same_account_as=same[0], **subaddresses.fallback_field(_decided_by(ours, same[1])))
    accounts.append((kind, record_id, ours))
    body.pop("mailbox", {}).clear()
    body.clear()
    if entry["email"] is None:
        entry["email"] = subaddresses.stored_address(opener, owner, stored.get(record_id), version)
    subaddresses.needs_login(entry, subsummary.login_command(record_id))
    return {**entry, **subaddresses.own_title(entry)}


def _open_checks(answer: dict[str, Any]) -> list[str]:
    """The subscriptions whose signature check the hub has not made yet (`unchecked`), none from an older hub, which
    sends no such field; one that breaks the contract is `response_invalid`, as `rows_of` answers a malformed list."""
    if "unchecked" not in answer:
        return []
    found = answer["unchecked"]
    if not isinstance(found, dict) or set(found) != {"count", "subscriptions"}:
        raise unverified("response_invalid")
    count, named = found["count"], found["subscriptions"]
    if not isinstance(named, list) or len(named) > UNCHECKED_MAX or not all(is_uuid7(record) for record in named):
        raise unverified("response_invalid")
    if type(count) is not int or count != len(named):  # `False == 0`: a boolean is no count
        raise unverified("response_invalid")
    return named


def _domain(value: str) -> str:
    domain = value.strip().lower().removeprefix("@")
    if not domain or len(domain) > DOMAIN_MAX or any(char.isspace() or char == "@" for char in domain):
        raise PlatformError("invalid_argument", reason="domain")
    return domain


def _matching(account: Account, domain: str) -> tuple[list[dict[str, Any]], dict[str, tuple[str, Login]]]:
    """The caller's own further subscriptions, of either provider, whose address ends in `@domain`, opened with its `CK`
    (provider, label and address only are kept), with `renewal_due` and `retry_after` for a login that may not move now
    (`_renewal_due`); and the kind and `Login` of each that holds one (`_holds_login`) by its ID, for `_compare`."""
    found: list[dict[str, Any]] = []
    logins: dict[str, tuple[str, Login]] = {}
    for meta in subscriptions.listed(account):
        if meta["primary"]:
            continue
        shown = {"id": meta["id"], "provider": meta.get("provider", subscriptions.FIRST_PROVIDER)}
        try:
            kind, _version, body, _signed = _open(account, meta["id"], None)
        except subscriptions.Unverifiable as error:
            found.append({**shown, "unverifiable": error.code})
            continue
        email, name = _address(kind, body), body.get("name")
        login = _account_of(body, kind) if _holds_login(body) else None
        due = _renewal_due(body, datetime.now(UTC).timestamp())
        body.pop("mailbox", {}).clear()
        body.clear()
        if isinstance(email, str) and email.lower().endswith(f"@{domain}"):
            entry = {**shown, "name": name, "email": email}
            if due is not None:
                entry.update(renewal_due=True, retry_after=format_time(datetime.fromtimestamp(due, UTC)))
            found.append(entry)
            if login is not None:
                logins[entry["id"]] = (kind, login)
    return found, logins


def _compare(
    account: Account, org: str, matching: list[dict[str, Any]], logins: dict[str, tuple[str, Login]]
) -> list[dict[str, str]]:
    """One account, one record (ADR-1882 point 8) for `transfer --domain`: names in each entry of `matching` the
    subscription of its provider that is of the same account (`same_account_as`, `_same_account`) - one the organization
    holds, else an earlier match, also one that does not move now -, with `address_fallback` when a stored address
    decided it (`_decided_by`). Returned are the organization's subscriptions that do not open here or name no address
    (`_not_compared`); every match in `logins` names one. A record without a login, on either side, is compared with
    none (`_holds_login`): a match without one moves and keeps no login of its account from moving."""
    if not logins:
        return []
    seen: list[tuple[str, str, Login]] = []
    skipped: list[dict[str, str]] = []
    rows = _rows(account, org)
    for kind in sorted({kind for kind, _login in logins.values()}):
        for record_id, _version, opened in _org_logins(account, org, rows, kind):
            if isinstance(opened, str):
                skipped.append(_not_compared(record_id, opened, kind))
                continue
            theirs = _account_of(opened, kind) if _holds_login(opened) else None
            opened.pop("mailbox", {}).clear()
            opened.clear()
            if theirs is None:
                continue
            if theirs[0] is None:
                skipped.append(_not_compared(record_id, NO_ADDRESS, kind))
            else:
                seen.append((kind, record_id, theirs))
    for entry in matching:
        if entry["id"] not in logins:
            continue  # it does not open, so it does not move, or it holds no login to compare
        kind, ours = logins[entry["id"]]
        others = [(held, known) for of_kind, held, known in seen if of_kind == kind]
        same = next(((held, known) for held, known in others if _same_account(ours, known)), None)
        if same is None:
            decided = next(filter(None, (_decided_by(ours, known) for _held, known in others)), None)
        else:
            entry["same_account_as"] = same[0]
            decided = _decided_by(ours, same[1])
        entry.update(subaddresses.fallback_field(decided))
        seen.append((kind, entry["id"], ours))
    return skipped


STAYS = {"unverifiable": "unverifiable", "same_account_as": "same_account", "renewal_due": "renewal_due"}
"""The field of an entry of `transfer --domain` that keeps it from moving -> the `reason` of its entry in `left_out`;
the first one counts."""


def _stays(entry: dict[str, Any]) -> str | None:
    """Why a match does not move (`STAYS`), None for one that does."""
    return next((reason for field, reason in STAYS.items() if field in entry), None)


def ensure_key(account: Account, org: str, *, reread: bool = False) -> tuple[int, bytes]:
    """The organization's newest key the caller holds; the first epoch when the organization has none yet (an admin
    creates it, `POST /v1/orgs/{org}/credentials/rotate` with no record). When another admin made the first epoch
    meanwhile (`version_conflict`), the transfer answers `org_key_missing` as before; with `reread` (the KAS login,
    `agent_platform.orgkas`) the wraps are read again first, as the web's `ensureOrgKey` does, and the key the other
    admin wrapped for the caller is used - `org_key_missing` only while it is still absent (module docstring)."""
    if account.org_cred_keys(org):
        return account.org_cred_key(org)
    try:
        return _rotate(account, org, 1, [])
    except PlatformError as error:
        if error.fields.get("hub_error") != "version_conflict":
            raise
        refusals.settled(error)  # another admin made the first epoch: its key is used, or the command fails
    if reread:
        try:
            account.refresh_wraps()
        except PlatformError:  # ancillary: the answer stays `org_key_missing`
            raise unverified("org_key_missing") from None
        if account.org_cred_keys(org):
            return account.org_cred_key(org)
    # the organization has a key already, which has not reached the caller yet (catch-up of another holder)
    raise unverified("org_key_missing") from None


def _failed_item(account: Account, url: str, record_id: str, code: str) -> dict[str, Any]:
    """Ends the job's item at `url` as failed with `code`. The hub answers the item's state: `done` when an earlier
    write moved it (no failure is recorded then)."""
    if account.call("PUT", url, {"failed": code}).get("state") == "done":
        return {"id": record_id, "state": "done"}
    return {"id": record_id, "state": "failed", "reason": code}


def _move(account: Account, org: str, job: str, record_id: str, target: str | None) -> dict[str, Any]:
    """Seal one record for its new owner (`target` None: the organization) and store it as the job's item, opened where
    it lies now (`_open`). When the hub refuses the write with `version_conflict` - a renewal stored a newer version
    meanwhile, or another record took the ID - the newer version is opened and sealed again once, so the moved record
    holds the newest tokens (`MOVE_MARGIN_S`); another record under the ID (`subscriptions.continues`) is never moved,
    and the item ends `failed` with `subscriptions.REPLACED`, so no later `--job` moves it either. The body names whom
    the record serves at its new owner (`_seal_use`) and the item the use it holds sealed (`_item_use`). A hub that does
    not compare the signature moves nothing (`sublist.put_over`): it could take the record of another account that has
    the ID by now; one from before `own_words` is asked once more without that word. The write brings the account's
    address for the new owner and the organizations whose members see the record (`subaddresses.address_fields`); a
    record whose account nobody names fails with `address_unknown`."""
    url = f"{_base(org)}/subscription-transfers/{segment(job)}/items/{segment(record_id)}"
    before: subscriptions.ReadRecord | None = None
    while True:
        try:
            kind, version, body, (sig, ts) = _open(account, record_id, org if target is not None else None)
        except subscriptions.Unverifiable as error:
            return _failed_item(account, url, record_id, error.code)
        now = subscriptions.read_record(kind, (version, sig), body)
        if before is not None and not subscriptions.continues(before, now):
            body.pop("mailbox", {}).clear()
            body.clear()
            return _failed_item(account, url, record_id, subscriptions.REPLACED)
        due = _renewal_due(body, datetime.now(UTC).timestamp())
        if due is not None:
            # a renewal may start while it moves: the item stays pending, and `--job <transfer_id>` moves it later
            # (the next step names that, `renewal_due_job`: a new forward job would be refused `duplicate`)
            body.clear()
            retry = format_time(datetime.fromtimestamp(due, UTC))
            raise PlatformError("invalid_argument", reason="renewal_due_job", retry_after=retry, transfer_id=job)
        try:
            held = {"id": record_id, "kind": kind, "version": version}
            email = subaddresses.record_address(account, held, body, None if target is None else org)
            if email is None:
                # a record from before whose account nobody names: a login stores its address, then it can move
                return _failed_item(account, url, record_id, subaddresses.UNKNOWN)
            owner = org if target is None else target
            epoch, key = account.org_cred_key(org) if target is None else account.cred_key()
            stays = _seal_use(account, body, org, kind, back=target is not None)
            record = _sealed(
                account, record_id, owner, version=version + 1, epoch=epoch, key=key, body=body, kind=kind, after=ts
            )
            used = _item_use(body, target, further=stays)
        finally:
            body.pop("mailbox", {}).clear()
            body.clear()
        further = [] if target is None else subaddresses.own_orgs(account)
        named = subaddresses.address_fields(
            account,
            subaddresses.SealedFor(record_id, owner, epoch, key),
            email,
            required=[org] if target is None else [],
            further=further,
        )
        try:
            item = {"record": record, "expected_version": version, "expected_sig": sig, **used, **named}
            answer = sublist.put_over(account, url, item, ("own_words",))
        except PlatformError as error:
            if before is None and error.fields.get("hub_error") == "version_conflict":
                before = now  # a renewal stored a newer version: open it and seal it again, once
                refusals.settled(error)  # the item ends stored or as `failed`, which the transfer names
                continue
            subscriptions.explain(error)
            raise
        stored = {"id": record_id, "state": answer.get("state"), "version": answer.get("version")}
        if answer.get("own_sessions") is False:
            stored["own_sessions"] = False
        opened = (version + 1, str(record["sig"]))
        # back at the person: the organizations of the person this write did not name
        return subaddresses.store_beyond(account, record_id, opened, email, orgs=further, named=named, result=stored)


def _older_runners_differ(kind: str) -> bool:
    """Whether a runner from before the one treatment of both programs takes a record of `kind` differently: it refuses
    an organization's one that names no use, and takes a person's one with words of its owner for a further one."""
    return kind == subscriptions.KIND


def _seal_use(account: Account, body: dict[str, Any], org: str, kind: str, *, back: bool) -> bool:
    """The use of a moved record at its new owner (ADR-1882, amendment of 2026-12-27; `store` of the web's
    `transfer.ts`). To the organization a record of the first program without a use names the
    organization, because a runner from before that change refuses one that names none; every runner opens an
    organization's record of the second program without one. The use for the own sessions of the person who moves the
    record ends there: no session of the organization is one. A use that named nothing else names the organization,
    else the record would serve nobody there. `back` at the person a use that names this organization alone ends, for
    both programs: it is the organization's own, and a person's record serves others only by the person's choice. Beside
    the own sessions, which a tool from before left in the use on the way to the organization, it ends as well, and
    they stay. One with a name or a note then holds the permission for the own sessions in its place, without which a
    runner may refuse it as the person's login (`operator.serves_owner` of the runner) - but not one that stays a
    further one (`_stays_further`): the next name of it would release it to the own sessions. True for that one: its
    item names no use (`_item_use`), so the hub keeps it a further one whatever changed there since it was asked."""
    person = account.user_id
    theirs, own = subscriptions.org_use(org), subscriptions.own_use(person)
    others: dict[str, Any] | None = body.get("use")
    named = others is not None and person in others["orgs"]
    if others is not None and named:
        others = {**others, "orgs": [item for item in others["orgs"] if item != person]}
    if not back:
        if others is not None and named:
            body["use"] = others if others["pool"] or others["orgs"] else theirs
        elif _older_runners_differ(kind):
            body.setdefault("use", theirs)
    elif others is None or others == theirs:
        body.pop("use", None)
        if named:
            body["use"] = own
        elif subscriptions.WORDS & set(body):
            if _stays_further(account, kind):
                return True
            body["use"] = own
    return False


def _stays_further(account: Account, kind: str) -> bool:
    """Whether a record of `kind` with a name or a note that comes back to the person is a further one there
    (`orgowned.put_item` of the hub): beside the person's primary record of the kind, and for the first program while a
    device of the person would misread it as a further one (`devicereq.OWN_WORDS`)."""
    if sublist.holds_primary(account, kind):
        return True
    return _older_runners_differ(kind) and bool(devicereq.without_feature(account, devicereq.OWN_WORDS))


OWN_FIELDS = ("name", "note", "use")
"""The fields with which a runner without `subscriptions.own_words` takes a primary record of the first program for a
further one."""


def _item_use(body: dict[str, Any], target: str | None, *, further: bool) -> dict[str, Any]:
    """The mirror of the moved record's use: the one its body holds; for a record that comes back to a person without
    one, or with the one for the person's own sessions alone, the empty use, with which the hub may make it their login;
    none for an organization's record of the second program without one, which serves that organization. Back at a
    person it also says whether the body holds words of its owner (`OWN_FIELDS`), which the hub cannot read. A record
    that comes back with the use that names nobody (`use --measure`) names no mirror: with the empty use the hub would
    make it the login of the own sessions, which its sealed use refuses, and without one it stays a further record that
    serves nobody. So does a record with a name or a note that was sealed as a `further` one, without the permission
    (`_seal_use`): the primary record beside it may be gone by now."""
    nobody = {"pool": False, "orgs": []}
    used: dict[str, Any] = {"use": dict(body["use"])} if "use" in body else {}
    if target is None:
        return used
    said = {"own_words": any(name in body for name in OWN_FIELDS)}
    if further or body.get("use") == nobody:
        return said
    if body.get("use") == subscriptions.own_use(target):
        return {"use": nobody, **said}
    return {"use": nobody, **used, **said}


def _job(account: Account, org: str, job: str) -> dict[str, Any]:
    answer = account.call("GET", f"{_base(org)}/subscription-transfers/{segment(job)}")
    if not isinstance(answer.get("transfer"), dict) or not isinstance(answer.get("items"), list):
        raise unverified("response_invalid")
    return answer


def transfer(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`subscriptions transfer` (module docstring)."""
    org = uuid_argument(args.org)
    program = bool(getattr(args, "program", False))
    if getattr(args, "id", None) is not None:
        if args.job is not None or args.domain is not None or program or (args.back and args.dry_run):
            raise PlatformError("invalid_argument", reason="transfer")
        return _by_id(account, org, uuid_argument(args.id), args)
    if args.back:
        if args.job is None or args.domain is not None or args.dry_run or program:
            raise PlatformError("invalid_argument", reason="transfer")
        return _back(account, org, uuid_argument(args.job))
    if args.job is not None:
        if program:
            raise PlatformError("invalid_argument", reason="transfer")
        return _resume(account, org, uuid_argument(args.job))
    if program:
        if args.domain is not None:
            raise PlatformError("invalid_argument", reason="transfer")
        own = _primary_program(account)
        if own is None:
            raise PlatformError("invalid_argument", reason="program_missing")
        return _program_transfer(account, org, own, dry_run=bool(args.dry_run))
    if args.domain is None:
        raise PlatformError("invalid_argument", reason="domain")
    return _by_domain(account, org, _domain(args.domain), dry_run=bool(args.dry_run))


def _by_domain(account: Account, org: str, domain: str, *, dry_run: bool) -> dict[str, Any]:
    """`subscriptions transfer --domain` (module docstring): every match is compared before any job (`_compare`), and
    only those that nothing keeps back move (`_stays`), in jobs of at most `JOB_MAX` one after another (`_in_jobs`)."""
    matching, logins = _matching(account, domain)
    skipped = _compare(account, org, matching, logins)
    named: dict[str, Any] = {"not_compared": skipped} if skipped else {}
    movable = [item for item in matching if _stays(item) is None]
    for item in [] if dry_run else matching:
        reason = _stays(item)
        if reason is not None:
            refusal = PlatformError("invalid_argument", reason=reason)
            stay = refusals.refuse if movable else refusals.not_done
            stay("move", refusal, org_id=org, subscription_id=item["id"])
    if dry_run or not movable:
        return {"org_id": org, "domain": domain, "dry_run": dry_run, "subscriptions": matching, **named}
    left_out = [{**item, "reason": reason} for item in matching if (reason := _stays(item)) is not None]
    if left_out:
        named["left_out"] = left_out
    ensure_key(account, org)
    try:
        return {**_in_jobs(account, org, f"domain={domain}", sorted(item["id"] for item in movable)), **named}
    except PlatformError as error:
        error.fields.update(named)  # `--job` ends this move later without a comparison of its own
        raise


def _in_jobs(account: Account, org: str, filter_text: str, wanted: list[str]) -> dict[str, Any]:
    """Move `wanted` to the organization in jobs of at most `JOB_MAX`, each started when the one before it is through
    (`_started_job`). One job answers as ever; of several, `moved` and `items` hold those of all, `transfer` is the
    first and `transfers` names every one, since `--job` and `--back --job` take one job each. A failure names its job
    (`transfer_id`), and in `transfers` the IDs of the ones before it; what no job took yet stays the caller's, and the
    same command moves it."""
    answers: list[dict[str, Any]] = []
    for first in range(0, len(wanted), JOB_MAX):
        part = wanted[first : first + JOB_MAX]
        body = {"id": uuid7(), "direction": "to_org", "filter": filter_text, "subscriptions": part}
        try:
            answers.append(_started_job(account, org, body))
        except PlatformError as error:
            if answers:
                error.fields["transfers"] = [answer["transfer"]["id"] for answer in answers]
            raise
    if len(answers) == 1:
        return answers[0]
    return {
        **answers[0],
        "transfers": [answer["transfer"] for answer in answers],
        "moved": [entry for answer in answers for entry in answer["moved"]],
        "items": [item for answer in answers for item in answer["items"]],
    }


def _by_id(account: Account, org: str, record_id: str, args: Any) -> dict[str, Any]:
    """`subscriptions transfer --id` (module docstring): the way back, or the move of the own subscription it names."""
    if args.back:
        return _back_one(account, org, record_id)
    answer = subscriptions.fetch(account, record_id)
    if answer is None or answer.get("owner_id") != account.user_id:
        raise PlatformError("not_found")
    if sublist.kind_of(answer) == PROGRAM_KIND:
        return _program_transfer(account, org, record_id, dry_run=bool(args.dry_run))
    return _transfer_one(account, org, record_id, answer, dry_run=bool(args.dry_run))


def _transfer_one(
    account: Account, org: str, record_id: str, answer: dict[str, Any], *, dry_run: bool
) -> dict[str, Any]:
    """`subscriptions transfer --id` of the own subscription `answer` of the first provider, the one of the own sessions
    too (module docstring). One that does not open names its code, one of an account the organization already holds is
    `same_account` (`_compared`) and one that is renewed soon `renewal_due`, as for the second provider; each before any
    job."""
    try:
        _header_of, body = subscriptions.open_own(account, record_id, answer, account.cred_keys())
    except subscriptions.Unverifiable as error:
        raise unverified(error.code) from None
    # `open_own` takes a record of the first program's kind only
    entry: dict[str, Any] = {"id": record_id, "provider": subscriptions.FIRST_PROVIDER}
    entry.update(name=body.get("name"), email=body.get("email"))
    try:
        due = _renewal_due(body, datetime.now(UTC).timestamp())
        if due is not None:
            entry.update(renewal_due=True, retry_after=format_time(datetime.fromtimestamp(due, UTC)))
        named = _compared(account, org, entry, body, sublist.kind_of(answer))
    finally:
        body.pop("mailbox", {}).clear()
        body.clear()
    if dry_run:
        return {"org_id": org, "dry_run": True, "subscriptions": [entry]}
    _refuse_held(entry)
    if due is not None:
        raise PlatformError("invalid_argument", reason="renewal_due", retry_after=entry["retry_after"])
    return _one_job(account, org, record_id, f"id={record_id}", named)


def _back_one(account: Account, org: str, record_id: str) -> dict[str, Any]:
    """`subscriptions transfer --back --id` (module docstring): the hub takes it back only to the person whose move
    brought it to the organization and refuses any other one (`not_moved_by_you`)."""
    body = {"id": uuid7(), "direction": "to_user", "filter": f"id={record_id}", "subscriptions": [record_id]}
    try:
        return _started_job(account, org, body)
    except PlatformError as error:
        refused = error.fields.get("hub_error") == "request_invalid"
        if refused and error.detail.get("pointers") == ["/subscriptions"]:
            error.fields["reason"] = "not_moved_by_you"
        raise


def _resume(account: Account, org: str, job: str) -> dict[str, Any]:
    """Move every pending item of the job, one request each; the job's status afterwards. Every entry of `items` names
    its `provider` as `moved` does (`_stored`), null when an older hub sends none. A record that moved but whose address
    did not reach every organization of the person (`subaddresses.INCOMPLETE`) does not stop the others: the refusal is
    raised once every item had its turn. It, and any other one that ends the command before its answer, names these
    records, the ones that moved and the items that failed (`_unfinished`)."""
    view = _job(account, org, job)
    direction = view["transfer"].get("direction")
    target = None if direction == "to_org" else account.user_id
    pending = [
        str(item["subscription_id"])
        for item in view["items"]
        if isinstance(item, dict) and item.get("state") == "pending"
    ]
    moved: list[dict[str, Any]] = []
    due: list[dict[str, Any]] = []
    for record_id in pending:
        try:
            moved.append(_move(account, org, job, record_id, target))
        except PlatformError as error:
            if error.fields.get("reason") == subaddresses.INCOMPLETE:
                entry = ("id", "state", "version", "own_sessions")
                moved.append({name: error.fields[name] for name in entry if name in error.fields})
                due += cast(list[dict[str, Any]], error.fields[subaddresses.INCOMPLETE])
                continue
            error.fields.update(_unfinished(account, org, job, moved, due))
            raise
    if due:
        named = _unfinished(account, org, job, moved, due)
        raise PlatformError("hub_refused", reason=subaddresses.INCOMPLETE, **named)
    try:
        final = _job(account, org, job)
    except PlatformError as error:
        error.fields.update(_unfinished(account, org, job, moved, due))
        raise
    items = [{"provider": None, **item} if isinstance(item, dict) else item for item in final["items"]]
    stored = _stored(moved, items)
    stays = [entry for entry in stored if entry.get("state") == "failed"]
    for item in stays:
        stay = refusals.not_done if len(stays) == len(stored) else refusals.refuse
        stay("move", unverified(str(item.get("reason"))), org_id=org, subscription_id=item["id"])
    return {"org_id": org, "transfer": final["transfer"], "moved": stored, "items": items}


def _unfinished(
    account: Account, org: str, job: str, moved: list[dict[str, Any]], due: list[dict[str, Any]]
) -> dict[str, Any]:
    """What a refusal of `_resume` says beside its reason, each field only with an entry: in `addresses_incomplete`
    every record that moved while its address is still due, an entry with its own `orgs` for each `cause`; in `moved`
    the records this command moved, those included, and in `failed` the items that ended failed, both as the answer of a
    finished job names them. The hub's stored reason counts (`_stored`); when the job cannot be read now, the one this
    command met, since the refusal itself must not be lost."""
    named: dict[str, Any] = {subaddresses.INCOMPLETE: due} if due else {}
    if not moved:
        return named
    try:
        items = _job(account, org, job)["items"]
    except PlatformError:
        items = []
    entries = _stored(moved, items)
    failed = [entry for entry in entries if entry.get("state") == "failed"]
    done = [entry for entry in entries if entry.get("state") != "failed"]
    return {**named, **({"moved": done} if done else {}), **({"failed": failed} if failed else {})}


def _stored(moved: list[dict[str, Any]], items: list[Any]) -> list[dict[str, Any]]:
    """`moved` with what the hub stored for each item this command met as failed (the job's final read): the hub leaves
    an item that had already ended as it is when a late `PUT {failed}` arrives (`orgowned.fail_item`). One another
    transfer moved is `done`, and one that had failed - for example released by a new start (`released`) - has its
    stored reason, never the local error of that late write (Review 2 of #2266, finding 10). Each entry names its
    `provider` as the hub's item does (ADR-1882 as amended on 2026-12-27), null when the hub names none: an older one,
    or a record that is gone."""
    held = {str(item.get("subscription_id")): item for item in items if isinstance(item, dict)}
    found: list[dict[str, Any]] = []
    for entry in moved:
        item = held.get(entry["id"], {})
        named = {**entry, "provider": item.get("provider")}
        if entry.get("state") == "failed" and item.get("state") == "done":
            named["state"] = "done"
            del named["reason"]
        elif entry.get("state") == item.get("state") == "failed" and isinstance(item.get("reason"), str):
            named["reason"] = item["reason"]
        found.append(named)
    return found


def _back(account: Account, org: str, job: str) -> dict[str, Any]:
    """The rollback of a job of the caller (module docstring): a new job of the direction `to_user`."""
    view = _job(account, org, job)
    if view["transfer"].get("direction") != "to_org" or view["transfer"].get("started_by") != account.user_id:
        raise PlatformError("invalid_argument", reason="transfer")
    done = sorted(
        str(item["subscription_id"])
        for item in view["items"]
        if isinstance(item, dict) and item.get("state") == "done" and item.get("from_owner") == account.user_id
    )
    if not done:
        return {"org_id": org, "subscriptions": []}
    back = uuid7()
    body = {"id": back, "direction": "to_user", "filter": f"back={job}", "subscriptions": done}
    return _started_job(account, org, body)


def _org_records(account: Account, org: str, keys: dict[int, bytes]) -> list[tuple[str, int, dict[str, Any]]]:
    """Every record of the organization opened with its key: its subscriptions of both providers, its KAS login (kind
    `kas`, ADR-418 as amended on 2026-12-23) and its company GitHub records, as `(kind, version, body)` with the record
    ID in `body["__id"]` and, but for GitHub, the `ts` of its header in `body["__ts"]`. The sealed
    records come with the list, in one request, also those it does not name yet (`_every`); one the list names
    without its record is `not_found`, and nothing is rotated without it."""
    found: list[tuple[str, int, dict[str, Any]]] = []
    answer = sublist.of_org(account, org, sealed=True)
    log = account.org_log(org)
    skip = excluded(account, log)
    readers = cred_readers([log.state], org, skip)
    kas = answer.get(KAS)
    for item in [*_every(answer), *([kas] if isinstance(kas, dict) else [])]:
        record, header = item.get("record"), _header(item)
        if record is None:
            raise subscriptions.Unverifiable("not_found")
        named = item.get("id", header.get("id"))  # the KAS login's item names no ID beside its record
        if (header.get("id"), header.get("owner"), header.get("kind")) != (named, org, item.get("kind")):
            raise subscriptions.Unverifiable("header_invalid")
        # the KAS login of an author that left is rotated by the remaining admins (`former_reader_key`)
        former = (org, skip) if item.get("kind") == KAS else None
        version, opened = opened_org_record(log, readers, keys, record, former=former)
        found.append((str(item["kind"]), version, {**opened, "__id": str(header.get("id")), "__ts": header["ts"]}))
    identities, _defaults = list_identities(account)
    for meta in identities:
        if meta.owner_kind != ORG or meta.owner_id != org:
            continue
        identity = fetch_identity(account, meta.id)
        stored = None if identity is None else identity.get("record")
        version, opened = opened_org_record(log, readers, keys, stored)
        found.append(("github", version, {**opened, "__id": meta.id}))
    return found


def former_reader_key(log: Any, org: str, author: object, skip: frozenset[str] = frozenset()) -> str | None:
    """The signing key (b64u) `author` had in the newest state of the organization's verified log in which it was an
    admin of the organization or an agent of such an admin (`cred_readers` of that one state without its devices: no
    device ever writes the organization's `kas` record); None when it never was one in any state, or when it is an
    agent revoked by the log's current state (ADR-418 as amended on 2026-12-23, the rule of a former reader).

    A key of this path is valid only for a record under the newest epoch of the organization's key the caller holds
    (`opened_org_record`): every rotation seals every record again, signed by the rotating admin, so a legitimate record
    of an author who left lies under the newest epoch until the next rotation, and a record such an author signs under
    an older epoch after a rotation is refused."""
    if not isinstance(author, str) or author in revoked_agents([log.state]):
        return None
    for state in reversed(log.states):
        found = state.principals.get(author)
        if found is not None and found.kind != DEVICE and author in cred_readers([state], org, skip):
            return str(found.sig)
    return None


def above_held(log: Any, org: str, author: object, record: Any, keys: dict[int, bytes]) -> bool:
    """Whether `record` was written by an author who left the organization (`former_reader_key`: an admin or admin's
    agent of an earlier state) under an epoch above every one in `keys`, checked with that author's key: the key case of
    the module docstring, since the admin who made an epoch sealed every record again under it, not a foreign author."""
    sig = former_reader_key(log, org, author)
    if sig is None:
        return False
    try:
        checked = verify_credential(record, b64u_decode(sig, 32))
    except CryptoError:
        return False
    return int(str(checked["epoch"])) > max(keys, default=0)


def opened_org_record(
    log: Any,
    readers: frozenset[str],
    keys: dict[int, bytes],
    record: Any,
    *,
    former: tuple[str, frozenset[str]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """The version and body of a record of the organization, after the check of its author: a reader of the
    organization's credential key in the verified log's current state (`author_not_writer` otherwise). With `former`
    (`(org, excluded devices)`, only for the organization's `kas` record, ADR-418 as amended on 2026-12-23) also a
    former admin or admin's agent by `former_reader_key`, checked with the key it had then and only for a record under
    the newest epoch the caller holds (`max(keys)`, else `author_not_writer`): so the remaining admins read and rotate
    the KAS login when its author left, and nothing a former admin signs under an older epoch opens. With `former` no
    device is an author at all, also not a current reader: no device writes the `kas` record (ADR-418 as amended).
    A record under an epoch above every one in `keys` is `org_key_missing` (module docstring), also one whose author
    left and is no reader now (`above_held`)."""
    header = record.get("header") if isinstance(record, dict) else None
    author = header.get("author") if isinstance(header, dict) else None
    member = log.state.principals.get(author) if isinstance(author, str) else None
    if former is not None and member is not None and member.kind == DEVICE:
        raise subscriptions.Unverifiable("author_not_writer")
    sig = None if member is None or author not in readers else str(member.sig)
    newest_only = False
    if sig is None and former is not None:
        sig = former_reader_key(log, former[0], author, former[1])
        newest_only = True
    if sig is None:
        if above_held(log, former[0] if former is not None else log.state.org, author, record, keys):
            raise subscriptions.Unverifiable(KEY_MISSING)
        raise subscriptions.Unverifiable("author_not_writer")
    try:
        checked = verify_credential(record, b64u_decode(sig, 32))
        epoch = int(str(checked["epoch"]))
        if epoch > max(keys, default=0):
            # an epoch of the organization above every one the caller holds (module docstring)
            raise subscriptions.Unverifiable(KEY_MISSING)
        if newest_only and epoch != max(keys):
            raise subscriptions.Unverifiable("author_not_writer")
        key = keys.get(epoch)
        if key is None:
            raise subscriptions.Unverifiable("epoch_stale")
        opened = parse_json(open_credential(key, record, b64u_decode(sig, 32)))
    except CryptoError as error:
        raise subscriptions.Unverifiable(error.code) from None
    if not isinstance(opened, dict):
        raise subscriptions.Unverifiable("params_invalid")
    return int(str(checked["version"])), opened


def _rotate(account: Account, org: str, epoch: int, opened: list[tuple[str, int, dict[str, Any]]]) -> tuple[int, bytes]:
    log = account.org_log(org)
    if not log.state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    readers = sorted(cred_readers([log.state], org, excluded(account, log)))
    key = secrets.token_bytes(32)
    kems = {reader: b64u_decode(log.state.principals[reader].kem, 32) for reader in readers}
    wraps = [make_wrap(account.signer, WrapSlot(CRED, org, epoch, reader), kems[reader], key) for reader in readers]
    records: list[dict[str, Any]] = []
    for kind, version, body in opened:
        record_id, ts = body.pop("__id"), body.pop("__ts", None)
        record = _sealed(
            account, record_id, org, version=version + 1, epoch=epoch, key=key, body=body, kind=kind, after=ts
        )
        records.append(record)
    if len(records) <= ROTATED_AT_ONCE and sum(len(record["ct"]) for record in records) <= PART_BYTES:
        account.call("POST", f"{_base(org)}/credentials/rotate", {"epoch": epoch, "wraps": wraps, "records": records})
    else:
        rotation = f"{_base(org)}/credentials/rotations/{uuid7()}"
        for part in _parts(records):
            account.call("POST", f"{rotation}/records", {"epoch": epoch, "records": part})
        account.call("POST", f"{rotation}/finish", {"epoch": epoch, "wraps": wraps})
    account.refresh_wraps()
    return epoch, key


ROTATED_AT_ONCE = 100
"""The most records of one `POST .../credentials/rotate`; more go in parts (ADR-1882, "Built: a limit per program")."""
PART_RECORDS = 100
"""The most records of one part (`org-credentials-rotation-records.request.json`)."""
PART_BYTES = 900 * 1024
"""The most characters of ciphertext of one part: the rest of the hub's bound of a body (1 MiB) is for the headers and
signatures of `PART_RECORDS` records, about 700 bytes each. A rotation with more goes in parts whatever its number of
records: the hub takes at most 1 MiB of ciphertext in one `POST .../credentials/rotate`."""


def _parts(records: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    """The records of a rotation in parts of at most `PART_RECORDS` and, beyond one record, `PART_BYTES`."""
    part: list[dict[str, Any]] = []
    size = 0
    for record in records:
        length = len(record["ct"])
        if part and (len(part) == PART_RECORDS or size + length > PART_BYTES):
            yield part
            part, size = [], 0
        part.append(record)
        size += length
    if part:
        yield part


def with_keys[T](account: Account, org: str, read: Callable[[dict[int, bytes]], T]) -> T:
    """`read` with every epoch of the organization's key the caller holds; when it finds none, or an epoch of the
    organization above all of them (`Unverifiable` `org_key_missing`), the wraps are read once more and `read` runs
    again: an epoch an admin who stays made meanwhile reaches the caller then (module docstring). That second read of
    the wraps is ancillary: when it fails, the answer is the first `org_key_missing`."""
    try:
        return read(_held(account, org))
    except subscriptions.Unverifiable as error:
        if error.code != KEY_MISSING:
            raise
        try:
            account.refresh_wraps()
        except PlatformError:
            raise error from None
    return read(_held(account, org))


def _held(account: Account, org: str) -> dict[int, bytes]:
    """The caller's epochs of the organization's key; `org_key_missing` without any."""
    keys = account.org_cred_keys(org)
    if not keys:
        raise subscriptions.Unverifiable(KEY_MISSING)
    return keys


def key_behind(account: Account, org: str, used: int) -> bool:
    """After the hub refused a write sealed under the epoch `used` (`epoch_stale`, or a rotation's `version_conflict`):
    whether the organization's current epoch is still one the caller holds no key of once its wraps are read again
    (module docstring); False when a newer epoch reached the caller meanwhile - a real concurrent change. The read of
    the wraps is ancillary: when it fails, False, so the hub's refusal stays the answer, as before."""
    try:
        account.refresh_wraps()
    except PlatformError:
        return False
    return max(account.org_cred_keys(org), default=0) <= used


def org_rotate(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`subscriptions org-rotate` (module docstring). Only the failures this change adds name the organization
    (`org_id`, `NAMED_FAILURES`), so the command of their `next` - the rotation by an admin who stays of
    `org_key_missing` - names `--org` with it; every other failure is the one of before, field for field."""
    org = uuid_argument(args.org)
    try:
        return _org_rotate(account, org)
    except PlatformError as error:
        if error.code in NAMED_FAILURES or error.fields.get("reason") in NAMED_FAILURES:
            error.fields.setdefault("org_id", org)
        raise


NAMED_FAILURES = frozenset({KEY_MISSING, "not_in_session"})
"""The failures of `org_rotate` that name the organization: the key case and the refusal in a session while the
organization holds its KAS login (module docstring); a `not_in_session` of the relay never reaches `org_rotate`."""


def _org_rotate(account: Account, org: str) -> dict[str, Any]:
    try:
        keys, opened = with_keys(account, org, lambda keys: (keys, _org_records(account, org, keys)))
    except subscriptions.Unverifiable as error:
        raise unverified(error.code) from None
    kinds: dict[str, int] = {}
    for kind, _version, _body in opened:
        kinds[kind] = kinds.get(kind, 0) + 1
    try:
        epoch, _key = _rotate(account, org, max(keys) + 1, opened)
    except PlatformError as error:
        if relay.relay_path() is not None and error.detail.get("reason") == "human_only":
            # in a session the hub sends no KAS login of the organization and refuses a rotation without it (the
            # owner's order "never to a session", `relay.ORG_KAS_IN_SESSION`); nothing changed
            raise PlatformError("not_in_session") from None
        expected = error.detail.get("expected")
        conflict = error.fields.get("hub_error") == "version_conflict"
        if conflict and isinstance(expected, int) and expected > max(keys) + 1 and key_behind(account, org, max(keys)):
            # the hub's current epoch is one the caller holds no key of (module docstring); nothing changed
            raise unverified(KEY_MISSING) from None
        raise
    finally:
        for _kind, _version, body in opened:
            body.pop("mailbox", {}).clear()
            body.clear()
    found: dict[str, Any] = {"org_id": org, "epoch": epoch, "records": len(opened)}
    if KAS in kinds:
        # the KAS login sealed again (ADR-418 as amended): the records counted by kind, the KAS login as `kas`, never as
        # a subscription; without one the answer is the one of before
        found["kinds"] = dict(sorted(kinds.items()))
    return found


def register(tree: Tree, group: Any) -> None:
    """The commands of this module in the group `subscriptions`."""
    sub = tree.command(
        group,
        "org",
        org_list,
        "the subscriptions of an organization you are an admin of, Claude and ChatGPT, and how many per provider (every"
        " admin sees and manages them alike)",
        example="agent-platform subscriptions org --org <org_id>",
        words="organisation abos firma admin verwalten organization subscriptions company admin manage",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        group,
        "transfer",
        transfer,
        "move your own subscriptions to an organization without a new login: one, or an address domain (or --back)",
        writes=True,
        example="agent-platform subscriptions transfer --org <org_id> --domain example.com --dry-run",
        words="übertragen umziehen organisation domain abos transfer move organization domain subscriptions",
        then="agent-platform subscriptions org --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--id", help="exactly this subscription, of either program (with --back: one you moved there)")
    sub.add_argument("--domain", help="the address domain, e.g. example.com (addresses ending in @<domain>)")
    sub.add_argument(
        "--program",
        action="store_true",
        help="move your own ChatGPT subscription login (openai_subscription) instead: of several the one named"
        " `own sessions` in `subscriptions list`, else its first; --id names another",
    )
    sub.add_argument("--dry-run", action="store_true", help="only show which subscriptions would move")
    sub.add_argument("--job", help="go on with the pending items of this job (with --back: undo it)")
    sub.add_argument("--back", action="store_true", help="move what --job moved, or the one of --id, back to you")
    sub = tree.command(
        group,
        "org-rotate",
        org_rotate,
        "a new key for an organization's credentials after an admin left (when `subscriptions org` says rotation_due)",
        writes=True,
        example="agent-platform subscriptions org-rotate --org <org_id>",
        words="schlüssel rotieren organisation admin entfernt rotate key organization admin removed",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        group,
        "addresses",
        subaddresses.store,
        "store the e-mail addresses of your subscriptions (or with --org of an organization's) for the members",
        writes=True,
        example="agent-platform subscriptions addresses",
        words="adresse email speichern mitglieder titel address e-mail store members title",
        then="agent-platform subscriptions list",
    )
    sub.add_argument("--org", help="the organization whose subscriptions you store the addresses of, as its admin")
