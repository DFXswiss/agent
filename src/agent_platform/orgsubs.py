"""Subscriptions owned by an organization (ADR-1892): list them, move the own ones to the organization and back, and
rotate the organization's credential key.

Every active admin of an organization reads its credential key (KM-35 as amended) and so every one of its
subscriptions, the own mailbox included; the other `subscriptions` commands (`login`, `check --org`, `logout`,
`rename`, `note`, `use`, `mailbox`, `remove`) take an organization's subscription by its ID like an own one
(`agent_platform.subscriptions.owner_keys`).

- `subscriptions org --org <org>`: `GET /v1/orgs/{org}/subscriptions?records=sealed` (one request: every record sealed
  as stored comes with the rows), `providers` (how many of both lists each provider has), each row with its `provider`
  (`claude` or `openai`), its label and address opened with the organization's key and its one
  name `title` (`subaddresses.own_title`: its address, else why there is none with its ID), the organization's
  subscriptions of the second agent program (`program_subscriptions`, ADR-1882 as amended on 2026-12-24: the primary
  one first, each with its name, note, status, state and need, `same_account_as` for a second login of one account;
  managed by their ID as the others, a new one is `subscriptions add --for-org <org> --program`), `rotation_due`,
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
  the organization's newest epoch with the same ID and the next version (`PUT .../items/{id}`), one short request per
  record; a record that does not open ends `failed` with its reason. `--job <id>` goes on with the pending items of an
  earlier job (after an interruption). The hub shows the job to every admin.
- `subscriptions transfer --org <org> --program [--dry-run]` (ADR-1882 amendment of 2026-12-23): the caller's own
  subscription login of the second agent program (`openai_subscription`, its one primary record) moves to the
  organization without a new login - as its primary record, or as a further one beside it (amendment of 2026-12-25) -,
  by the same job; a login of an account the organization already holds is refused (`same_account`), and the
  organization's records that do not open here, so were not compared, are named (`not_compared`). It is opened
  with the caller's `CK` (a device entitled to it logged it in), sealed again under the organization's newest epoch
  with the same ID and the next version, one record - never two live copies of the login. A login whose access
  token is renewed within
  `RENEW_BEFORE_S` plus `MOVE_MARGIN_S` is not moved (`renewal_due` with `retry_after`; the dry run names it), and a
  renewal stored before the item's write is opened and sealed again (`version_conflict`, `_move`). `--job <id>` goes
  on with it, `--back --job <id>` moves it back to the caller.
- `subscriptions transfer --org <org> --id <subscription> [--dry-run]` (ADR-1882 amendment of 2026-12-25): exactly this
  one of the caller's own subscriptions moves, of either program - a further one of the first program by the job above,
  the own login or a further one of the second one as `--program` moves it. `--back --id <subscription>` moves one of
  the organization's back that the caller moved there, whatever job or client moved it (`not_moved_by_you` for any
  other).
- `subscriptions transfer --org <org> --back --job <id>`: the rollback - the records the caller moved with that job go
  back under the caller's own `CK`, as a job of the direction `to_user`.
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
from typing import Any

from agent_platform import relay, subaddresses, subscriptions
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

KIND = subscriptions.KIND
KAS = "kas"
ORG = "org"
DOMAIN_MAX = 253
UNCHECKED_MAX = 401
"""The most records `unchecked` names (`contracts/api/org-subscriptions.response.json`): the limits of both programs."""
KEY_MISSING = subscriptions.KEY_MISSING
"""The code of an organization's epoch above every epoch of its key the caller holds (`with_keys`, `key_behind`)."""


def _base(org: str) -> str:
    return f"/v1/orgs/{segment(org)}"


def _now() -> str:
    return format_time(datetime.now(UTC))


def _sealed(
    account: Account,
    record_id: str,
    owner: str,
    *,
    version: int,
    epoch: int,
    key: bytes,
    body: dict[str, Any],
    kind: str = KIND,
) -> dict[str, Any]:
    fields = new_header(
        id=record_id, owner=owner, kind=kind, version=version, epoch=epoch, author=account.actor, ts=_now()
    )
    return seal_credential(key, fields, body_json(body), account.signer.sig)


# --- the subscription login of the second agent program (ADR-1882 amendment of 2026-12-23) ------------------------

PROGRAM_KIND = subscriptions.PROGRAM_KIND
"""The kind of the second agent program's subscription login: a person's primary or further record of it moves to the
organization - its primary record, or a further one beside it - and back (`agent_hub.subscriptions.orgowned.
PROGRAM_KINDS`)."""
PROGRAM_PROVIDER = "openai"
"""The provider family of the second program's records, for a row of a hub that names none."""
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
    """When the login may be moved again (seconds), None when it may be moved now (`MOVE_MARGIN_S`)."""
    expiry = _expires(body)
    if expiry is None or now < expiry - RENEW_BEFORE_S - MOVE_MARGIN_S:
        return None
    return expiry


def _own_program(account: Account) -> tuple[str, int, dict[str, Any]] | None:
    """`(record ID, version, body)` of the caller's own subscription login of the second program, opened with its
    `CK` after the check of its author (`_own_program_record`); None without one."""
    found = _own_program_record(account)
    return None if found is None else (found[0], found[1], found[3])


def _own_program_record(account: Account) -> tuple[str, int, str, dict[str, Any]] | None:
    """`(record ID, version, signature, body)` of the caller's own subscription login of the second program, opened
    with its `CK` after the check of its author (a device the verified logs entitle to the caller's `CK` logged it in,
    `credentials.author_key`); the signature (`sig`) of the stored record binds a write of its address
    (`subaddresses`). None without one."""
    from agent_platform import credentials  # noqa: PLC0415 - credentials imports the device requests of this tool

    try:
        answer = account.call("GET", f"/v1/me/credentials/{PROGRAM_KIND}")
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            return None
        raise
    record: Any = answer.get("record")
    header = record.get("header") if isinstance(record, dict) else None
    if not isinstance(header, dict) or (header.get("owner"), header.get("kind")) != (account.user_id, PROGRAM_KIND):
        raise subscriptions.Unverifiable("header_invalid")
    author = credentials.author_key(account, header.get("author"))
    if author is None:
        raise subscriptions.Unverifiable("author_not_writer")
    try:
        checked = verify_credential(record, author)
        key = account.cred_keys().get(int(str(checked["epoch"])))
        if key is None:
            raise subscriptions.Unverifiable("epoch_stale")
        opened = parse_json(open_credential(key, record, author))
    except CryptoError as error:
        raise subscriptions.Unverifiable(error.code) from None
    if not isinstance(opened, dict):
        raise subscriptions.Unverifiable("params_invalid")
    return str(checked["id"]), int(str(checked["version"])), str(record["sig"]), opened


def _program_rows(answer: dict[str, Any]) -> list[dict[str, Any]]:
    """The rows of the program login in an answer of `GET /v1/orgs/{org}/subscriptions` (`program_records`; absent in
    the answer of a hub before ADR-1882 as amended, which holds no record of the kind)."""
    rows = rows_of(answer, "program_records") if "program_records" in answer else []
    return [item for item in rows if item.get("kind") == PROGRAM_KIND]


def _header(item: dict[str, Any]) -> dict[str, Any]:
    """The header of a row's sealed record as the hub sent it, `{}` for a malformed one."""
    record = item.get("record")
    header = record.get("header") if isinstance(record, dict) else None
    return header if isinstance(header, dict) else {}


def has_primary_program(account: Account, org: str) -> bool:
    """Whether the organization holds its primary subscription of the second program (a row of a hub before the ADR-1882
    amendment of 2026-12-24 names no `primary`: it lists the primary one alone)."""
    rows = _program_rows(account.call("GET", f"{_base(org)}/subscriptions"))
    return any(item.get("primary", True) is True for item in rows)


def _org_programs(
    account: Account, org: str, rows: list[dict[str, Any]]
) -> Iterator[tuple[str, int, dict[str, Any] | str]]:
    """`(record ID, version, body)` of each of the organization's subscriptions of the second program in `rows`, opened
    with its key after the check of its author (`opened_org_record`); the code instead of the body of one that does not
    open."""
    if not rows:
        return
    log = account.org_log(org)
    readers = cred_readers([log.state], org, excluded(account, log))
    keys = account.org_cred_keys(org)
    for item in rows:
        header = _header(item)
        record_id = header.get("id")
        try:
            if (header.get("owner"), header.get("kind")) != (org, PROGRAM_KIND) or not isinstance(record_id, str):
                raise subscriptions.Unverifiable("header_invalid")
            version, body = opened_org_record(log, readers, keys, item.get("record"))
        except subscriptions.Unverifiable as error:
            yield str(record_id), 0, error.code
        else:
            yield record_id, version, body


def _org_program(account: Account, org: str, record_id: str) -> tuple[str, int, dict[str, Any]] | None:
    """`(record ID, version, body)` of the organization's subscription `record_id` of the second program; None when the
    organization holds no such one, `Unverifiable` with its code when it does not open."""
    rows = _program_rows(account.call("GET", f"{_base(org)}/subscriptions"))
    for found, version, body in _org_programs(account, org, [r for r in rows if _header(r).get("id") == record_id]):
        if isinstance(body, str):
            raise subscriptions.Unverifiable(body)
        return found, version, body
    return None


Login = tuple[str | None, object, str | None]
"""What tells two logins of the second program apart - the address in lower case and the account the login names - and
why that address is the stored one (`subaddresses.address_fallback`)."""


def _account_of(body: dict[str, Any]) -> Login:
    """The `Login` of an opened body."""
    email = subaddresses.program_address(body)
    return None if email is None else email.lower(), body.get("account_id"), subaddresses.address_fallback(body)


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
    account: Account, org: str, body: dict[str, Any]
) -> tuple[str | None, str | None, list[dict[str, str]]]:
    """The ID of the organization's subscription of the second program that is a login of `body`'s account, None without
    one, why a stored address decided that (`_decided_by`: of the match, or without one of any comparison that said no),
    and the ones that could not be compared because they do not open here (`_not_compared`; all of them for a caller
    without the organization's key); the hub cannot see the account, so the client that opens both compares
    (`_same_account`)."""
    ours = _account_of(body)
    if ours[0] is None:
        return None, None, []
    same: str | None = None
    fallback: str | None = None
    skipped: list[dict[str, str]] = []
    rows = _program_rows(account.call("GET", f"{_base(org)}/subscriptions"))
    for record_id, _version, opened in _org_programs(account, org, rows):
        if isinstance(opened, str):
            skipped.append(_not_compared(record_id, opened))
            continue
        theirs = _account_of(opened)
        if same is None and _same_account(ours, theirs):
            same, fallback = record_id, _decided_by(ours, theirs)
        elif same is None:
            fallback = fallback or _decided_by(ours, theirs)
        opened.clear()
    return same, fallback, skipped


def _not_compared(record_id: str, code: str) -> dict[str, str]:
    """An entry of `not_compared`: a subscription of the organization whose account is unknown here, since its record
    does not open, and why (`unverifiable`, as `subscriptions org` names it). It may be of the compared account. Only
    subscriptions of the second program are compared, so its provider is known without opening it."""
    return {"id": record_id, "provider": PROGRAM_PROVIDER, "unverifiable": code}


def refuse_same_account(account: Account, org: str, record_id: str) -> dict[str, Any]:
    """The check of ADR-1882 point 8 ("One account, one record") after a login of the organization's subscription
    `record_id` of the second program ended, by the client of the admin who followed it: a login learns its account only
    at the provider, so it can be compared (`_same_account`) only now. When another logged-in one of the organization is
    of the same account and was written before this one (the time in its header), this login is taken back - the record
    it created is removed, one that existed keeps its name and note and is logged out - and refused with
    `same_account_login` and the other's ID, with `address_fallback` when a stored address decided it (`_decided_by`).

    A renewal or a change of the name signs that time again, so it tells which record was written last, not which login
    is the older one: right after a login that is this login. When the other one was written since, both stay and
    `subscriptions org` marks them (`same_account_as`); a follow-up repeated later, after such a write of its own
    record, can take the earlier login back instead.

    Returned are the fields the login's result says of a login that stays: `address_fallback` when a stored address
    decided that it is not of an earlier one's account, and `not_compared`, the subscriptions this login was not
    compared with because they do not open here (`_not_compared`). The login's own record is among them when it does not
    open: then it was compared with none."""
    rows = _program_rows(account.call("GET", f"{_base(org)}/subscriptions"))
    written = {str(_header(item).get("id")): str(_header(item).get("ts")) for item in rows}
    found: dict[str, tuple[int, Login]] = {}
    skipped: list[dict[str, str]] = []
    ended = False  # the record holds no login (any more), so there is no account to compare
    for held, version, opened in _org_programs(account, org, rows):
        if isinstance(opened, str):
            skipped.append(_not_compared(held, opened))
            continue
        if "token" in opened:
            found[held] = (version, _account_of(opened))
        elif held == record_id:
            ended = True
        opened.clear()
    named: dict[str, Any] = {"not_compared": skipped} if skipped else {}
    if record_id not in found:
        return {} if ended else named
    version, ours = found[record_id]
    earlier = {
        held: theirs
        for held, (_version, theirs) in found.items()
        if held != record_id and written[held] < written[record_id]
    }
    same = next((held for held, theirs in earlier.items() if _same_account(ours, theirs)), None)
    if same is None:
        reasons = (_decided_by(ours, theirs) for theirs in earlier.values())
        return {**subaddresses.fallback_field(next(filter(None, reasons), None)), **named}
    if version == 1:
        subscriptions.discard(account, record_id)
    else:
        subscriptions.change(account, record_id, _refused_login, program_edit=_refused_login)
    revoke_at = subscriptions.PROGRAM_REVOKE_AT
    decided = subaddresses.fallback_field(_decided_by(ours, earlier[same]))
    raise PlatformError(
        "invalid_argument", reason="same_account_login", subscription_id=same, revoke_at=revoke_at, **decided
    )


def _refused_login(body: dict[str, Any]) -> None:
    """The logged-out form of a record whose new login was refused: only the owner's words and the use stay, not the
    address, which is the other record's."""
    kept = {name: body[name] for name in subscriptions.KEPT if name in body}
    body.clear()
    body.update(kept, relogin="logged_out")


def _program_entry(record_id: str, version: int, body: dict[str, Any], now: float) -> dict[str, Any]:
    """What a dry run and an answer show of the login: its kind, ID and version and whether it may move now - never a
    token."""
    due = _renewal_due(body, now)
    entry: dict[str, Any] = {"id": record_id, "kind": PROGRAM_KIND, "provider": PROGRAM_PROVIDER, "version": version}
    entry["renewal_due"] = due is not None
    if due is not None:
        entry["retry_after"] = format_time(datetime.fromtimestamp(due, UTC))
    return entry


def _program_transfer(account: Account, org: str, *, dry_run: bool) -> dict[str, Any]:
    """`subscriptions transfer --program` (module docstring): the caller's own subscription login of the second
    program moves to the organization without a new login: its primary record of the kind, or a further one beside it.
    A login that does not open is `unverifiable` with its code, before any job (as `org-rotate` answers it); nothing of
    it is printed. One whose account the organization already holds is not moved (`same_account`; the dry run names the
    organization's as `same_account_as`), with `address_fallback` when a stored address decided it (`_decided_by`). The
    organization's subscriptions whose records do not open here were not compared: the dry run's entry, the answer and
    a failure of the job name them (`not_compared`), and `address_fallback` as well when a stored address decided that
    the organization does not hold the account."""
    try:
        found = _own_program(account)
    except subscriptions.Unverifiable as error:
        raise unverified(error.code) from None
    if found is None:
        raise PlatformError("invalid_argument", reason="program_missing")
    return _program_move(account, org, found, dry_run=dry_run)


def _program_move(
    account: Account, org: str, found: tuple[str, int, dict[str, Any]], *, dry_run: bool
) -> dict[str, Any]:
    """`_program_transfer` of the opened own login `found` (record ID, version, body), the primary one or a further
    one."""
    record_id, version, body = found
    try:
        entry = _program_entry(record_id, version, body, datetime.now(UTC).timestamp())
        same, fallback, skipped = _held_account(account, org, body)
    finally:
        body.clear()
    decided = subaddresses.fallback_field(fallback)
    if same is not None:
        entry["same_account_as"] = same
    named = {**decided, **({"not_compared": skipped} if skipped else {})}
    entry.update(named)
    if dry_run:
        return {"org_id": org, "program": True, "dry_run": True, "subscriptions": [entry]}
    if same is not None:
        raise PlatformError("invalid_argument", reason="same_account", subscription_id=same, **decided)
    if entry["renewal_due"]:
        raise PlatformError("invalid_argument", reason="renewal_due", retry_after=entry["retry_after"])
    ensure_key(account, org)
    job = uuid7()
    body_of_job = {"id": job, "direction": "to_org", "filter": f"program={PROGRAM_KIND}", "subscriptions": [record_id]}
    try:
        return {**_started_job(account, org, body_of_job), **named}
    except PlatformError as error:
        error.fields.update(named)  # `--job` ends this move later without a comparison of its own
        raise


def _started_job(account: Account, org: str, body: dict[str, Any]) -> dict[str, Any]:
    """Start the job `body` (`POST .../subscription-transfers`) and move its items (`_resume`), for the program login
    towards the organization and for every way back: a login another job's pending item reserves is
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


def _program_ids(account: Account, org: str, *, to_org: bool) -> frozenset[str]:
    """The IDs of the program logins a job's items may name, from their headers alone (nothing is opened): the caller's
    own one for a job towards the organization, each of the organization's for a job back to the caller."""
    if to_org:
        try:
            rows = [account.call("GET", f"/v1/me/credentials/{PROGRAM_KIND}")]
        except PlatformError as error:
            if error.fields.get("hub_error") == "not_found":
                return frozenset()
            raise
    else:
        rows = _program_rows(account.call("GET", f"{_base(org)}/subscriptions"))
    return frozenset(str(_header(item)["id"]) for item in rows if isinstance(_header(item).get("id"), str))


def _opened_program(account: Account, org: str, record_id: str, target: str | None) -> tuple[int, dict[str, Any]]:
    """The version and body of the program login a job moves (`_move`): the caller's own one towards the organization
    (`target` None), the organization's `record_id` back to the caller; `not_found` when it is not there any more."""
    found = _own_program(account) if target is None else _org_program(account, org, record_id)
    if found is None or found[0] != record_id:
        if found is not None:
            found[2].clear()
        raise subscriptions.Unverifiable("not_found")
    return found[1], found[2]


def _open(account: Account, record_id: str, org: str | None) -> tuple[int, dict[str, Any]]:
    """The version and body of a subscription of the first program the caller manages (its own, or with `org` the
    organization's)."""
    version, body, kind = _open_any(account, record_id, org)
    if kind != KIND:
        body.clear()
        raise subscriptions.Unverifiable("header_invalid")
    return version, body


def _open_any(account: Account, record_id: str, org: str | None) -> tuple[int, dict[str, Any], str]:
    """The version, body and kind of a subscription of either program the caller manages (`_open`)."""
    answer = subscriptions.fetch(account, record_id)
    if answer is None:
        raise subscriptions.Unverifiable("not_found")
    keys = account.cred_keys() if org is None else account.org_cred_keys(org)
    kind = subscriptions.record_kind(answer)
    header, body = subscriptions.open_own(account, record_id, answer, keys, org=org, kind=kind)
    return int(str(header["version"])), body, kind


def org_list(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`subscriptions org` (module docstring)."""
    org = uuid_argument(args.org)
    # one request: the rows with every record sealed as stored (`records=sealed`), opened here - never a read per row
    answer = account.call("GET", f"{_base(org)}/subscriptions?records=sealed")
    rows = rows_of(answer, "subscriptions")
    open_checks = _open_checks(answer)
    records = answer.get("records")
    sealed = {
        str(item.get("id")): item.get("record")
        for item in (records if isinstance(records, list) else [])
        if isinstance(item, dict)
    }
    keys = account.org_cred_keys(org)
    shown = []
    for row in rows:
        record_id = str(row.get("id"))
        entry: dict[str, Any] = {
            "id": record_id,
            "provider": row.get("provider", subscriptions.FIRST_PROVIDER),
            "version": row.get("version"),
            "state": row.get("state"),
            "need": row.get("need"),
        }
        try:
            if record_id not in sealed:
                raise subscriptions.Unverifiable("not_found")
            found = {"owner_id": org, "record": sealed[record_id]}
            _header, body = subscriptions.open_own(account, record_id, found, keys, org=org)
            entry.update(name=body.get("name"), email=body.get("email"), own_mailbox="mailbox" in body)
            entry["status"] = "logged_in" if "token" in body else "not_logged_in"
            body.pop("mailbox", {}).clear()
            body.clear()
        except subscriptions.Unverifiable as error:
            entry["unverifiable"] = error.code
        # the one name of the row, as the page's list of the organization names it (`recordTitle` of the web); one
        # removed since the list was read is no longer there
        gone = entry.get("unverifiable") == "not_found"
        entry.update(subaddresses.missing("gone", record_id) if gone else subaddresses.own_title(entry))
        shown.append(entry)
    # the organization's KAS login (ADR-418 as amended on 2026-12-23), listed among the same primary records as its
    # subscription of the second agent program (`_program_list`, which takes only that kind), is no subscription: only
    # its ID and version; no command is named, since `credentials show-kas` is refused while `org_kas` or
    # `org_subscriptions` is off, and a record stored while both were on stays listed for the rotation
    kas: dict[str, Any] | None = None
    for item in rows_of(answer, "program_records") if "program_records" in answer else []:
        if item.get("kind") != KAS:
            continue
        record = item.get("record")
        header = record.get("header") if isinstance(record, dict) else {}
        header = header if isinstance(header, dict) else {}
        kas = {"id": header.get("id"), "version": header.get("version")}
    program = _program_list(account, org, answer, keys)
    listed: dict[str, Any] = {
        "org_id": org,
        "providers": subscriptions.provider_counts([*shown, *program]),
        "subscriptions": shown,
        "program_subscriptions": program,
        "rotation_due": answer.get("rotation_due") is True,
    }
    if kas is not None:  # only while the organization holds a KAS login: without one the answer of before
        listed["kas"] = kas
    if open_checks:  # only while a check is open, never from an older hub
        listed["unchecked"] = open_checks
    return listed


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


def _program_list(account: Account, org: str, answer: dict[str, Any], keys: dict[int, bytes]) -> list[dict[str, Any]]:
    """The organization's subscriptions of the second agent program in `subscriptions org` (ADR-1882 as amended), from
    the same answer, the primary one first: each opened with the organization's key after the check of its author
    (`opened_org_record`), titled by its address by the one naming rule (`subaddresses.program_title`), with its name
    and note, and `primary`, `state` and `need` as the hub names them (none from an older hub), never a secret. One that
    does not verify or open names why (`unverifiable` and its title) and no status; a login of the account of an
    earlier row names that row (`same_account_as`: both share one quota), with `address_fallback` when the stored
    address of either login decided it (`_decided_by`)."""
    rows = _program_rows(answer)
    if not rows:
        return []
    log = account.org_log(org)
    readers = cred_readers([log.state], org, excluded(account, log))
    program = []
    accounts: list[tuple[str, Login]] = []
    for item in rows:
        record, header = item.get("record"), _header(item)
        # a record without an ID is named by the placeholder of an unknown one in its sentence
        record_id = str(header["id"]) if isinstance(header.get("id"), str) else "unknown"
        entry: dict[str, Any] = {
            "kind": item.get("kind"),
            "id": header.get("id"),
            "provider": item.get("provider", PROGRAM_PROVIDER),
            "version": header.get("version"),
        }
        entry.update({name: item[name] for name in ("primary", "state", "need") if name in item})
        try:
            owned = (header.get("owner"), header.get("kind")) == (org, PROGRAM_KIND)
            if not owned or not isinstance(header.get("id"), str):
                raise subscriptions.Unverifiable("header_invalid")
            _version, body = opened_org_record(log, readers, keys, record)
        except subscriptions.Unverifiable as error:
            entry["unverifiable"] = error.code
            entry.update(subaddresses.own_title({"id": record_id, "unverifiable": error.code}))
        else:
            token = body.get("token")
            ours = _account_of(body)
            email = subaddresses.program_address(body)
            entry.update({name: body[name] for name in ("name", "note") if name in body})
            body.clear()
            same = next(((found, other) for found, other in accounts if _same_account(ours, other)), None)
            if same is not None:
                entry.update(same_account_as=same[0], **subaddresses.fallback_field(_decided_by(ours, same[1])))
            accounts.append((record_id, ours))
            entry["status"] = "logged_in" if isinstance(token, str) and token else "not_logged_in"
            entry.update(subaddresses.program_title((record_id, email, ours[2]), record_id))
        program.append(entry)
    return program


def _domain(value: str) -> str:
    domain = value.strip().lower().removeprefix("@")
    if not domain or len(domain) > DOMAIN_MAX or any(char.isspace() or char == "@" for char in domain):
        raise PlatformError("invalid_argument", reason="domain")
    return domain


def _matching(account: Account, domain: str) -> list[dict[str, Any]]:
    """The caller's own further subscriptions whose address ends in `@domain`, opened with its `CK` (provider, label
    and address only are kept)."""
    found = []
    for meta in subscriptions.listed(account):
        if meta["primary"]:
            continue
        shown = {"id": meta["id"], "provider": meta.get("provider", subscriptions.FIRST_PROVIDER)}
        try:
            _version, body = _open(account, meta["id"], None)
        except subscriptions.Unverifiable as error:
            found.append({**shown, "unverifiable": error.code})
            continue
        email = body.get("email")
        name = body.get("name")
        body.pop("mailbox", {}).clear()
        body.clear()
        if isinstance(email, str) and email.lower().endswith(f"@{domain}"):
            found.append({**shown, "name": name, "email": email})
    return found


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
    if reread:
        try:
            account.refresh_wraps()
        except PlatformError:  # ancillary: the answer stays `org_key_missing`
            raise unverified("org_key_missing") from None
        if account.org_cred_keys(org):
            return account.org_cred_key(org)
    # the organization has a key already, which has not reached the caller yet (catch-up of another holder)
    raise unverified("org_key_missing") from None


def _move(
    account: Account, org: str, job: str, record_id: str, target: str | None, *, program: bool = False
) -> dict[str, Any]:
    """Seal one record for its new owner (`target` None: the organization) and store it as the job's item. A record
    of the second program (`program`: the own primary one or one of the organization's; a further own one is known by
    its header) is opened where it lies now (`_opened_program`, `_open_any`); when the hub refuses the write with
    `version_conflict` - a renewal stored a newer version meanwhile - the newer version is opened and sealed again once,
    so the moved record holds the newest tokens (`MOVE_MARGIN_S`). The body names whom the record serves at its new
    owner (`_seal_use`) and the item the use it holds sealed (`_item_use`)."""
    url = f"{_base(org)}/subscription-transfers/{segment(job)}/items/{segment(record_id)}"
    retried = False
    while True:
        try:
            if program:
                version, body = _opened_program(account, org, record_id, target)
                kind = PROGRAM_KIND
            else:
                version, body, kind = _open_any(account, record_id, org if target is not None else None)
        except subscriptions.Unverifiable as error:
            # the hub answers the item's state: `done` when an earlier write moved it (no failure is recorded then)
            answer = account.call("PUT", url, {"failed": error.code})
            if answer.get("state") == "done":
                return {"id": record_id, "state": "done"}
            return {"id": record_id, "state": "failed", "reason": error.code}
        due = _renewal_due(body, datetime.now(UTC).timestamp()) if kind == PROGRAM_KIND else None
        if due is not None:
            # a renewal may start while it moves: the item stays pending, and `--job <transfer_id>` moves it later
            # (the next step names that, `renewal_due_job`: a new forward job would be refused `duplicate`)
            body.clear()
            retry = format_time(datetime.fromtimestamp(due, UTC))
            raise PlatformError("invalid_argument", reason="renewal_due_job", retry_after=retry, transfer_id=job)
        try:
            owner = org if target is None else target
            epoch, key = account.org_cred_key(org) if target is None else account.cred_key()
            _seal_use(body, org, target, kind)
            record = _sealed(account, record_id, owner, version=version + 1, epoch=epoch, key=key, body=body, kind=kind)
            used = _item_use(body, target)
        finally:
            body.pop("mailbox", {}).clear()
            body.clear()
        try:
            answer = _put_item(account, url, {"record": record, "expected_version": version, **used})
        except PlatformError as error:
            if kind == PROGRAM_KIND and not retried and error.fields.get("hub_error") == "version_conflict":
                retried = True  # a renewal stored a newer version: open it and seal it again, once
                continue
            subscriptions.explain(error)
            raise
        return {"id": record_id, "state": answer.get("state"), "version": answer.get("version")}


def _seal_use(body: dict[str, Any], org: str, target: str | None, kind: str) -> None:
    """The use of a moved record at its new owner (ADR-1882, amendment of 2026-12-27; `store` of the web's
    `transfer.ts`). To the organization (`target` None) a record of the first program without a use names the
    organization, because a runner from before that change refuses one that names none; every runner opens an
    organization's record of the second program without one. Back at the person a use that names this organization alone
    ends, for both programs: it is the organization's own, and a person's record serves others only by the person's
    choice."""
    own = subscriptions.org_use(org)
    if target is None:
        if kind == subscriptions.KIND:
            body.setdefault("use", own)
    elif body.get("use") == own:
        del body["use"]


def _item_use(body: dict[str, Any], target: str | None) -> dict[str, Any]:
    """The mirror of the moved record's use: the one its body holds; for a record that comes back to a person without
    one the empty use, since a person's record without a use serves nobody; none for an organization's record of the
    second program without one, which serves that organization."""
    if "use" in body:
        return {"use": dict(body["use"])}
    return {} if target is None else {"use": {"pool": False, "orgs": []}}


def _put_item(account: Account, url: str, item: dict[str, Any]) -> dict[str, Any]:
    """Store a moved record; a hub from before 2026-12-27 refuses the field `use`, which is then left out."""
    try:
        return account.call("PUT", url, item)
    except PlatformError as error:
        unknown = error.fields.get("hub_error") == "request_invalid" and error.detail.get("pointers") == ["/use"]
        if "use" not in item or not unknown:
            raise
        return account.call("PUT", url, {name: value for name, value in item.items() if name != "use"})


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
        return _program_transfer(account, org, dry_run=bool(args.dry_run))
    if args.domain is None:
        raise PlatformError("invalid_argument", reason="domain")
    domain = _domain(args.domain)
    matching = _matching(account, domain)
    movable = [item for item in matching if "unverifiable" not in item]
    if args.dry_run or not movable:
        return {"org_id": org, "domain": domain, "dry_run": bool(args.dry_run), "subscriptions": matching}
    ensure_key(account, org)
    job = uuid7()
    body = {
        "id": job,
        "direction": "to_org",
        "filter": f"domain={domain}",
        "subscriptions": sorted(item["id"] for item in movable),
    }
    try:
        account.call("POST", f"{_base(org)}/subscription-transfers", body)
    except PlatformError as error:
        subscriptions.explain(error)
        raise
    return _resume(account, org, job)


def _by_id(account: Account, org: str, record_id: str, args: Any) -> dict[str, Any]:
    """`subscriptions transfer --id` (module docstring): the way back, or the move of the own subscription it names."""
    if args.back:
        return _back_one(account, org, record_id)
    if record_id in _program_ids(account, org, to_org=True):
        return _program_transfer(account, org, dry_run=bool(args.dry_run))
    return _transfer_one(account, org, record_id, dry_run=bool(args.dry_run))


def _transfer_one(account: Account, org: str, record_id: str, *, dry_run: bool) -> dict[str, Any]:
    """`subscriptions transfer --id` of an own further subscription (module docstring); one of the second program moves
    as `--program` moves the primary one (`_program_move`). One that is not the caller's is `not_found`, the primary one
    `primary`, one that does not open names its code; each before any job."""
    answer = subscriptions.fetch(account, record_id)
    if answer is None or answer.get("owner_id") != account.user_id:
        raise PlatformError("not_found")
    if answer.get("primary") is True:
        raise PlatformError("invalid_argument", reason="primary")
    kind = subscriptions.record_kind(answer)
    try:
        header, body = subscriptions.open_own(account, record_id, answer, account.cred_keys(), kind=kind)
    except subscriptions.Unverifiable as error:
        raise unverified(error.code) from None
    if kind == PROGRAM_KIND:
        return _program_move(account, org, (record_id, int(str(header["version"])), body), dry_run=dry_run)
    # a record of the first program's kind from here on
    entry: dict[str, Any] = {"id": record_id, "provider": subscriptions.FIRST_PROVIDER}
    entry.update(name=body.get("name"), email=body.get("email"))
    body.pop("mailbox", {}).clear()
    body.clear()
    if dry_run:
        return {"org_id": org, "dry_run": True, "subscriptions": [entry]}
    ensure_key(account, org)
    body_of_job = {"id": uuid7(), "direction": "to_org", "filter": f"id={record_id}", "subscriptions": [record_id]}
    return _started_job(account, org, body_of_job)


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
    its `provider` as `moved` does (`_stored`), null when an older hub sends none."""
    view = _job(account, org, job)
    direction = view["transfer"].get("direction")
    target = None if direction == "to_org" else account.user_id
    pending = [
        str(item["subscription_id"])
        for item in view["items"]
        if isinstance(item, dict) and item.get("state") == "pending"
    ]
    programs = _program_ids(account, org, to_org=target is None) if pending else frozenset()
    moved = [_move(account, org, job, record_id, target, program=record_id in programs) for record_id in pending]
    final = _job(account, org, job)
    items = [{"provider": None, **item} if isinstance(item, dict) else item for item in final["items"]]
    return {"org_id": org, "transfer": final["transfer"], "moved": _stored(moved, items), "items": items}


def _stored(moved: list[dict[str, Any]], items: list[Any]) -> list[dict[str, Any]]:
    """`moved` with the reason the hub stored for each failed item (the job's final read): the hub leaves an item that
    had already failed - for example released by a new start (`released`) - as it is when a late `PUT {failed}` names
    another reason (`orgowned.fail_item`), so the local error of that late write is not the item's reason (Review 2
    of #2266, finding 10). Each entry names its `provider` as the hub's item does (ADR-1882 as amended on 2026-12-27),
    null when the hub names none: an older one, or a record that is gone."""
    providers = {str(item.get("subscription_id")): item.get("provider") for item in items if isinstance(item, dict)}
    reasons = {
        str(item.get("subscription_id")): item.get("reason")
        for item in items
        if isinstance(item, dict) and item.get("state") == "failed" and isinstance(item.get("reason"), str)
    }
    found: list[dict[str, Any]] = []
    for entry in moved:
        stored = reasons.get(entry["id"]) if entry.get("state") == "failed" else None
        reason = {} if stored is None else {"reason": stored}
        found.append({**entry, "provider": providers.get(entry["id"]), **reason})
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
    """Every record of the organization opened with its key: its subscriptions, its primary records of
    `program_records` - its subscription of the second agent program (ADR-1882 as amended on 2026-12-21) and its KAS
    login (kind `kas`, ADR-418 as amended on 2026-12-23) - and its company GitHub records, as `(kind, version, body)`
    with the record ID in `body["__id"]`."""
    found: list[tuple[str, int, dict[str, Any]]] = []
    answer = account.call("GET", f"{_base(org)}/subscriptions")
    for row in rows_of(answer, "subscriptions"):
        record_id = str(row.get("id"))
        version, body = _open(account, record_id, org)
        found.append((KIND, version, {**body, "__id": record_id}))
    log = account.org_log(org)
    skip = excluded(account, log)
    readers = cred_readers([log.state], org, skip)
    # absent in the answer of a hub before ADR-1882 as amended: such a hub holds no record of the kind
    for item in rows_of(answer, "program_records") if "program_records" in answer else []:
        record = item.get("record")
        header = record.get("header") if isinstance(record, dict) else None
        if not isinstance(header, dict) or (header.get("owner"), header.get("kind")) != (org, item.get("kind")):
            raise subscriptions.Unverifiable("header_invalid")
        # the KAS login of an author that left is rotated by the remaining admins (`former_reader_key`)
        former = (org, skip) if item.get("kind") == KAS else None
        version, opened = opened_org_record(log, readers, keys, record, former=former)
        found.append((str(item["kind"]), version, {**opened, "__id": str(header.get("id"))}))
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
        record_id = body.pop("__id")
        fields = new_header(
            id=record_id, owner=org, kind=kind, version=version + 1, epoch=epoch, author=account.actor, ts=_now()
        )
        records.append(seal_credential(key, fields, body_json(body), account.signer.sig))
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
        help="move your own subscription login of the second agent program (openai_subscription) instead",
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
