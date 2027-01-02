"""`subscriptions mailbox --from-kas`: further subscriptions without an own mailbox take it over from the KAS account
of the mail provider (ADR-418; 11-agent-access.md section 8.4; ADR-100 section 1).

The person and the person's agent with its own identity run it alike (ADR-4749 D5): it replaces passwords at the
provider with the login the caller reads from the hub, whose routes decide who reads it (`agent_hub.credentials.orgkas`:
never the agent of an ordinary session), and every write it makes is audited with the agent and tells the person. The
command calls the provider from the computer the tool runs on. In a session that is the guest, which reaches the hub
alone, so there a device makes every call of the provider (`agent_platform.kas_device`, ADR-5505): the device that
checks the mailboxes, chosen first also for the dry run and for the user's own login (`no_device` before anything is
read at the provider); the hub takes such a call from the person's hosted orchestrator only while it has full access
and never from the agent of an ordinary session. A call the device could not be asked for, or did not answer, is the
hub's or the device's failure as it is (`hub_unreachable`, `hub_refused`, `device_request_failed`) and never a refusal
of the provider; for a password that may have been set all the same the row is `failed` `call_failed` with
`password_replaced` `"unknown"` (false when nothing was sent), the error's code and, where the hub or the device names
one, `hub_error`, `failure` and `request_id`.

Whose KAS login and subscriptions (ADR-418 as amended on 2026-12-23): while the hub's switches `org_kas` and
`org_subscriptions` are both on (`orgkas.org_kas_on`; "the switch" below means both) the KAS login is the
organization's (`agent_platform.orgkas`; `--org`, else the one `orgkas.team_org` takes), every active
admin runs the command alike, and the candidates are the organization's subscriptions only, each opened with the
organization's key; their mailboxes are stored and checked as the organization's (the check names it). A further
subscription of the user's own is no candidate then (`--id` of one is `invalid_argument` `kas_not_org`): the owner
decided that the organization's login serves the organization's subscriptions only, so such a subscription moves to the
organization first (`subscriptions transfer`). Its own mailbox still counts as in use. The answer (the dry run and a
run without a failure) names `org_id` and, while the caller still holds an own `kas` record, `own_kas {version, next}`
with the step the caller takes (`orgkas.own_step`); without the organization's login the command is `invalid_argument`
with `reason: org_kas_login_missing`. While the switch is off the KAS login is the user's `kas` credential and the
candidates are the user's own subscriptions, exactly as before; without a login the command is `invalid_argument` with
`reason: kas_missing`. The changes of existing answers whatever the switch says (`agent_platform.orgsubs`, module
docstring: an organization's record under an epoch above every one the caller holds is `org_key_missing`, and the
`next` of `not_in_session`) concern only an organization's records and the refusal in a session; with the switch off
this command reads the switch after checking its arguments, so a failure of that read is its answer where before the
next call to the hub failed (point 3 there). Everything else of its path with the switch off is as before, a
`store_failed` row of the user's own login included (no `error_reason`, which only the organization's path names).

1. The subscriptions: `--id` names one, `--all-missing` takes every further subscription of `subscriptions list`.
   A subscription is a candidate when it is not the primary one, opens, has an address to sign in with (`email`) and
   no own mailbox yet; any other is `unchanged` with its reason (`primary`, `unverifiable`, `no_email`,
   `mailbox_present`). It opens by the rule of `subscriptions list`, so one with a field a later version added has a
   known mailbox and stops no other one; when this version cannot write such a record (`subscriptions.writable`), it is
   `unchanged` (`shown_only`), since its new password could not be stored.
2. The mail accounts: `get_mailaccounts` of the KAS account. A candidate's address is matched exactly, ignoring case,
   against every address of every mail account; no match is `unchanged` (`no_match`), more than one mail account with
   that address is `unchanged` (`ambiguous`). A mail account that already carries the address of a stored own mailbox
   (of another subscription, or a mailbox record of `mailbox list`) is `unchanged` (`in_use`): a new password would
   lock that mailbox out. A mail account that two named subscriptions match is `unchanged` for both (`shared`): its
   password would be replaced twice and the first subscription's mailbox would stop working within the same run.
   A mail account whose `webmail_autologin` the list does not name (`Y` or `N`) is `unchanged` (`autologin_unknown`):
   the provider switches it to `Y` when a password is set without it, and no other setting may change.
   When a subscription or mailbox record does not open here, its mailbox is unknown, so no mail account is known to be
   free: every match is then `unchanged` (`records_unverifiable`) and the answer names those records (`unverifiable`,
   and the subscriptions among them with their `provider` in `unverifiable_subscriptions`);
   the records are repaired or removed first. Nothing of an unmatched mail account is ever sent back to the provider.
3. `--dry-run` stops here: each match is `planned` with the mail account's login and the IMAP host, nothing changes.
4. Otherwise a device that checks mailboxes is chosen first (none: `no_device` before anything changed). On the
   organization's path the run then reserves the organization's KAS login for itself (`Reservation`), so two admins
   never replace the password of one mail account one after the other: the reservation is the field `takeover`
   `{by, run, until}` of the organization's `kas` record, written with the record's versioned `PUT`
   (`expected_version`), so exactly one of two concurrent runs gets it. It is taken before points 1 and 2 are read,
   so the whole plan is made under it: a run that waited for another one sees the mailboxes that one stored
   (`in_use`). A live reservation of another run refuses the command before anything is sent to the provider
   (`hub_refused` `kas_takeover_running` with `until`, nothing changed); one whose `until` passed (a run that crashed)
   is taken over. Before every subscription the run reads the record again and requires its own reservation (one read
   of the hub, no call of the provider); it lasts `RESERVATION` and is extended once less than `RENEW_BELOW` is left.
   When the record holds no reservation of this run - it was deleted, stored anew without it, or another run took it
   over after it ran out (and maybe released it already) -, no further subscription is taken over and every one left
   is reported `failed` `takeover_lost` with `password_replaced` false. When that read or the renewal fails itself (the
   hub refuses or does not answer, the record does not open), the run stops the same way: every subscription left is
   `failed` `reservation_check_failed` with the error's code and `password_replaced` false, and the subscriptions done
   before keep their results in the report of point 5. The run works at the provider with the login of exactly the
   body its reservation was written into (also after the write was read again), never with one opened before: a
   login another admin replaced, or deleted and stored anew, while the device was chosen is the one reserved and
   used. It is released at the end of the run, also after
   a refusal or a failure (a release that fails ends at `until`). The computers compare an `until` another computer
   wrote with their own clock: the margin of `RENEW_BELOW` over the longest subscription (more than ten minutes)
   assumes clocks that differ by less (ADR-418). No database transaction is open across the provider's call: every
   write is one request. `--dry-run` takes none, and with the switch off (the user's own login) there is none, as
   before.
   Then one subscription at a time: on the organization's path it is read once more and must still be the
   organization's,
   still have no own mailbox and still name the matched address, ignoring case (else `unchanged` `candidate_changed`,
   nothing sent to the provider); when it cannot be read again at all (the hub refuses or does not answer) it is
   `failed` `reread_failed` with the error's code and `password_replaced` false, and the next subscription goes on; a
   new password
   (`new_password`, `PASSWORD_LENGTH` characters of `secrets`) is set on that
   mail account (`update_mailaccount` with the login, the password and the mail account's `webmail_autologin` as
   read, `kas.Kas.set_password`), the subscription's own mailbox is stored (`subscriptions.change`: IMAP host
   `<KAS login>.kasserver.com`, port 993, the mail account's login as IMAP user, the address, the password sealed in
   the record) and the device checks it (`mailbox.check`). The result is `set_checked`, or `failed` with its reason:
   `kas_<code>` with `password_replaced` - false when the provider answered with one of its documented faults
   (`kas.FAULTS`: it refused the password, the mail account is unchanged), `"unknown"` when the call was sent but its
   answer did not arrive, did not read or was a fault the client does not know (`unreachable`, `response_invalid`,
   `fault`: the provider may have replaced the password already; run the command again for this subscription, which
   sets a new one) -, `store_failed` (the password was replaced at the provider but not
   stored: `password_replaced` true; on the organization's path also when the record changed owner, got a mailbox or
   names another address meanwhile - `error_reason` `owner_changed`, `mailbox_present` or `address_changed`; the
   write is pinned to the organization, never to a new owner; run the command again for this subscription; while the
   switch is off none of these checks exists, as before),
   `check_failed` (the device could
   not sign in: `valid` false, or the request's `failure`) or `check_unfinished` (no answer within `--wait`;
   `request_id` names the check). A failure never stops the next subscription.
5. One result per subscription in the order of the list. When any of them `failed`, the command fails with
   `kas_incomplete` (exit code 1) and the same list; a refusal of the KAS login itself is `kas_refused` with the
   provider's code before anything changed.

The new password exists only in memory between the provider and the sealed record; it is never printed or logged.
"""

from __future__ import annotations

import secrets
import string
from collections import Counter
from datetime import timedelta
from typing import Any

from agent_platform import kas_device, mailboxes, orgkas, refusals, subaddresses, sublist, subscriptions
from agent_platform.account import Account
from agent_platform.commands import Context
from agent_platform.credentials import read_record, valid_kas
from agent_platform.devicereq import submit, wait
from agent_platform.errors import KAS_UNCHANGED, PlatformError, for_org
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.kas import Kas, KasError, MailAccount
from agent_platform.kas_device import DeviceKas
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.ids import uuid7

Provider = Kas | DeviceKas
"""The KAS account the run works with: called from this computer, or in a session through a device (`kas_device`)."""

RESERVATION = timedelta(minutes=30)
"""How long a reservation of the organization's login lasts (module docstring, point 4): longer than one subscription
can take - one call of the provider with its flood delay of at most a minute and its retries, the store and a check of
at most `devicereq.WAIT_MAX_S` (600 s), about 12 minutes together -, so a run renews it in time, and short enough that
a crashed run blocks no other for long."""
RENEW_BELOW = timedelta(minutes=25)
"""A run renews its reservation before the next subscription once less than this is left of it: the longest
subscription leaves more than ten minutes, the margin for the clocks of two computers that compare an `until` (module
docstring, point 4)."""
RUNNING = orgkas.RUNNING
LOST = "takeover_lost"
CHECK_FAILED = "reservation_check_failed"
"""The result of every subscription left once the check or renewal of the reservation failed (`_work`)."""
_ACQUIRE, _CHECK, _RENEW, _RELEASE = "acquire", "check", "renew", "release"


class Reservation:
    """The exclusive reservation of the organization's KAS login for one run (module docstring, point 4): the field
    `takeover` `{by, run, until}` of the organization's `kas` record, written with the record's versioned `PUT`
    (`orgkas.write_body`), so of two admins only one acquires it. A live reservation of another run is refused before
    anything is sent to the provider (`hub_refused` `kas_takeover_running` with `until`); one that ended is taken
    over. Only `acquire` creates a reservation: before every subscription the run reads the record and requires its
    own, which `renew` only extends; anything else is `takeover_lost`."""

    def __init__(self, account: Account, org: str) -> None:
        self.account, self.org = account, org
        self.run = uuid7()
        self.version = 0
        self.until = orgkas.clock()
        self.kas: Kas | None = None
        """The KAS login of exactly the body whose reservation `PUT` succeeded (`acquire`, also after its read again):
        the run works at the provider with this login and no other - one another admin stored, replaced or deleted and
        stored anew before the reservation is never mixed with the one it reserved (module docstring, point 4)."""

    def _write(self, until: str | None, step: str) -> None:
        """One `step` on the record as the hub holds it now: `_ACQUIRE` writes this run's reservation until `until`,
        refused while another run's lasts (`kas_takeover_running`, with the record gone `org_kas_login_missing`);
        `_CHECK` (no write) and `_RENEW` (until `until`) require the record's reservation to be this run's, `LOST`
        otherwise - also without a record or a reservation (deleted and stored anew, or taken over by another run after
        it ran out and released); `_RELEASE` removes this run's reservation and leaves any other one."""
        found = orgkas.current(self.account, self.org)
        if found is None:
            if step == _ACQUIRE:
                raise PlatformError("invalid_argument", reason="org_kas_login_missing")
            raise PlatformError("hub_refused", reason=LOST)
        version, header, body = found
        try:
            stored = body.get(orgkas.TAKEOVER)
            ours = isinstance(stored, dict) and stored.get("run") == self.run
            if step == _ACQUIRE:
                other = orgkas.live(body)
                if other is not None and not ours:
                    raise PlatformError("hub_refused", reason=RUNNING, until=other["until"])
            elif not ours:
                if step == _RELEASE:
                    return  # nothing of this run to release
                raise PlatformError("hub_refused", reason=LOST)
            if step == _CHECK:
                return
            body.pop(orgkas.TAKEOVER, None)
            if until is not None:
                body[orgkas.TAKEOVER] = {"by": self.account.actor, "run": self.run, "until": until}
            self.version = orgkas.write_body(self.account, self.org, header, version, body)
            if step == _ACQUIRE:
                # the login of the body just reserved, never one opened before it (`kas`)
                self.kas = Kas(body["login"], body["password"])
        finally:
            body.clear()

    def _try(self, until: str | None, step: str) -> None:
        """`_write`, read again once after a version written meanwhile (a store or a rotation)."""
        try:
            self._write(until, step)
        except PlatformError as error:
            if error.fields.get("hub_error") != "version_conflict":
                raise
            self._write(until, step)

    def _until(self, step: str) -> None:
        until = orgkas.clock() + RESERVATION
        self._try(format_time(until), step)
        self.until = until

    def acquire(self) -> Kas:
        """Takes the reservation, before the subscriptions and mail accounts are read (module docstring, point 4); the
        KAS login of the body it reserved (`kas`)."""
        self._until(_ACQUIRE)
        assert self.kas is not None  # set by the write that succeeded
        return self.kas

    def renew(self) -> None:
        """Before every subscription: the record is read and its reservation must still be this run's (`hub_refused`
        `takeover_lost` otherwise: the record was removed, stored anew without it, or another run took it over); it is
        extended once less than `RENEW_BELOW` is left, so it outlasts the subscription. One read of the hub, no call of
        the provider."""
        if self.until - orgkas.clock() >= RENEW_BELOW:
            self._try(None, _CHECK)
        else:
            self._until(_RENEW)

    def release(self) -> None:
        """Removes this run's reservation at the end of the run, also after a failure; a release that fails leaves it
        to its expiry (`until`), which the answer names: until then no other run can take the login."""
        try:
            self._try(None, _RELEASE)
        except PlatformError as error:
            refusals.refuse("release_reservation", error, org_id=self.org, until=format_time(self.until))


IMAP_PORT = subscriptions.IMAP_PORT
IMAP_DOMAIN = "kasserver.com"
PASSWORD_LENGTH = 30
"""The longest mailbox password the provider takes (10 to 30 characters); 30 letters and digits are about 178 bits."""
ALPHABET = string.ascii_letters + string.digits
UNKNOWN_OUTCOME = frozenset({"unreachable", "response_invalid", "fault"})
"""Failures of `update_mailaccount` after which the provider may have replaced the password (module docstring)."""


def new_password() -> str:
    """A random password of `PASSWORD_LENGTH` letters and digits with at least one lower and upper case letter and
    one digit (accepted by mail programs without quoting)."""
    while True:
        found = "".join(secrets.choice(ALPHABET) for _ in range(PASSWORD_LENGTH))
        if any(c.islower() for c in found) and any(c.isupper() for c in found) and any(c.isdigit() for c in found):
            return found


def imap_host(login: str) -> str:
    """The IMAP host of the KAS account: `<login>.kasserver.com`, as the provider names it for every mail account."""
    return f"{login}.{IMAP_DOMAIN}"


def _credential(account: Account, org: str | None) -> Kas:
    """The KAS login: the user's own record, or with `org` the organization's (module docstring)."""
    if org is None:
        _record, body = read_record(account, "kas")
    else:
        found = orgkas.fetch(account, org)
        if found is None:
            raise PlatformError("invalid_argument", reason="org_kas_login_missing")
        _version, _header, body = orgkas.opened(account, org, found["record"])
    if body is None or not valid_kas(body):
        raise PlatformError("invalid_argument", reason="kas_missing")
    login = Kas(body["login"], body["password"])
    body.clear()
    return login


def _org_entries(account: Account, org: str) -> list[dict[str, Any]]:
    """The organization's subscriptions of both providers as the candidates of point 1 (module docstring): each opened
    with the organization's key (`subscriptions.open_shown`), with its address and own mailbox; one that does not open
    is `unverifiable`, one this version cannot write `shown_only`."""
    keys = account.org_cred_keys(org)
    entries = []
    for row in rows_of(sublist.of_org(account, org), "subscriptions"):
        record_id = str(row.get("id"))
        entry: dict[str, Any] = {"id": record_id, "primary": False, "status": "unverifiable", "name": None}
        entry.update(provider=row.get("provider", subscriptions.FIRST_PROVIDER), email=None, mailbox=None)
        found = subscriptions.fetch(account, record_id)
        if found is None:
            continue
        try:
            kind = sublist.kind_of(found)
            _header, body = subscriptions.open_shown(account, record_id, found, keys, org=org, kind=kind)
        except subscriptions.Unverifiable:
            entries.append(entry)
            continue
        entry.update(status="verified", name=body.get("name"), email=subaddresses.program_address(body))
        entry["mailbox"] = body["mailbox"]["email"] if "mailbox" in body else None
        entry["shown_only"] = not subscriptions.writable(kind, body)
        body.pop("mailbox", {}).clear()
        body.clear()
        entries.append(entry)
    return entries


def _selected(
    account: Account, args: Any, org: str | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """The subscriptions every mailbox in use is read from, the candidates of the command (module docstring point 1)
    and the ones it names: the user's own (`subscriptions list`), or with `org` the organization's - beside the
    user's own, whose mailboxes are in use as well."""
    closed: set[str] = set()
    own = subscriptions.overview(account, named=False, shown_only=closed)["subscriptions"]
    for entry in own:
        entry["shown_only"] = entry["id"] in closed
    entries = own if org is None else _org_entries(account, org)
    every = own if org is None else [*entries, *own]
    if args.id is None:
        return every, entries, [entry for entry in entries if not entry["primary"]]
    wanted = uuid_argument(args.id)
    chosen = [entry for entry in entries if entry["id"] == wanted]
    if not chosen and org is not None and any(entry["id"] == wanted for entry in own):
        # the KAS login is the organization's: the user's own subscription is no candidate (module docstring)
        raise PlatformError("invalid_argument", reason="kas_not_org")
    if not chosen:
        raise PlatformError("not_found")
    return every, entries, chosen


def _in_use(account: Account, entries: list[dict[str, Any]]) -> tuple[set[str], list[str]]:
    """The addresses (lower case) of every own mailbox already stored - of a subscription (`subscriptions list`, and
    the organization's) or of a mailbox record (`mailboxes.overview`, the list of `mailbox list`) - and the IDs of the
    records that do not open here, whose mailbox is unknown (module docstring point 2)."""
    found = {str(entry["mailbox"]).lower() for entry in entries if entry.get("mailbox") is not None}
    unknown = [entry["id"] for entry in entries if entry["status"] == "unverifiable"]
    for box in mailboxes.overview(account)["mailboxes"]:
        if box["status"] == "verified":
            found.add(str(box["email"]).lower())
        else:
            unknown.append(box["id"])
    return found, unknown


def _closed(entries: list[dict[str, Any]], unknown: list[str]) -> dict[str, Any]:
    """What an answer names of the records that do not open here (`_in_use`), nothing without one: their IDs
    (`unverifiable`) and the subscriptions among them with their provider (`unverifiable_subscriptions`,
    SUB-PROVIDER), as with `--id` one may have no row in the answer."""
    found: dict[str, Any] = {"unverifiable": unknown} if unknown else {}
    closed = [entry for entry in entries if entry["status"] == "unverifiable"]
    if closed:
        found["unverifiable_subscriptions"] = [{"id": one["id"], "provider": one["provider"]} for one in closed]
    return found


def _skip(entry: dict[str, Any]) -> str | None:
    """Why a subscription is not a candidate (module docstring point 1), None for a candidate."""
    if entry["primary"]:
        return "primary"
    if entry["status"] == "unverifiable":
        return "unverifiable"
    if entry["email"] is None:
        return "no_email"
    if entry["mailbox"] is not None:
        return "mailbox_present"
    return "shown_only" if entry["shown_only"] else None


def _row(entry: dict[str, Any]) -> dict[str, Any]:
    """What an answer shows of a subscription: its ID, its provider (`subscriptions list`), its name and address."""
    shown = {"subscription_id": entry["id"], "provider": entry["provider"]}
    return {**shown, "name": entry.get("name"), "email": entry.get("email")}


def _match(entry: dict[str, Any], accounts: list[MailAccount], used: set[str]) -> MailAccount | str:
    found = [item for item in accounts if str(entry["email"]).lower() in item.addresses]
    if not found:
        return "no_match"
    if len(found) > 1:
        return "ambiguous"
    if used.intersection(found[0].addresses):
        return "in_use"
    return "autologin_unknown" if found[0].autologin is None else found[0]


def _check(
    account: Account, target: tuple[str, Any], record_id: str, seconds: int, org: str | None = None
) -> dict[str, Any]:
    """`mailbox.check` of the new own mailbox (of the organization's subscription with `org`, which the request names):
    `set_checked`, or `failed` with its reason (module docstring)."""
    request: dict[str, Any] = {"subscription_id": record_id}
    if org is not None:
        request["owner"] = org
    try:
        prepared = submit(account, target, "mailbox.check", request, org=org)
        found = wait(account, prepared, seconds, subscriptions.STEPS)
    except PlatformError as error:
        return {"result": "failed", "reason": "check_failed", "error": error.code}
    if found["step"] == "done" and found.get("valid") is True:
        return {"result": "set_checked", "request_id": prepared["id"]}
    if found["step"] == "done":
        return {"result": "failed", "reason": "check_failed", "valid": False, "request_id": prepared["id"]}
    if found["step"] == "failed":
        failure = found.get("code")
        return {"result": "failed", "reason": "check_failed", "failure": failure, "request_id": prepared["id"]}
    return {"result": "failed", "reason": "check_unfinished", "request_id": prepared["id"]}


def _same_address(found: object, matched: object) -> bool:
    """The address a record names now is the one the mail account was matched by (exactly, ignoring case)."""
    return isinstance(found, str) and isinstance(matched, str) and found.lower() == matched.lower()


def _still_candidate(account: Account, entry: dict[str, Any], org: str | None) -> dict[str, Any] | None:
    """None while the subscription is still the candidate it was selected as for the owner `org` (None for the user's
    own): its record exists, belongs to that owner, opens, has no own mailbox and names the address its mail account
    was matched by (a concurrent login may have replaced the address). Otherwise the row's result, before anything is
    sent to the provider: `unchanged` `candidate_changed`, or - when the record cannot be read again at all (the hub's
    refusal or no answer) - `failed` `reread_failed` with the error's code and `password_replaced` false, a failure of
    this subscription alone (the next one goes on, module docstring point 4)."""
    changed = {"result": "unchanged", "reason": "candidate_changed"}
    record_id = entry["id"]
    try:
        answer = subscriptions.fetch(account, record_id)
    except PlatformError as error:
        return {"result": "failed", "reason": "reread_failed", "error": error.code, "password_replaced": False}
    if answer is None:
        return changed
    if answer.get("owner_id") != (account.user_id if org is None else org):
        return changed  # compared before any key of the record's owner is read
    try:
        owner, keys = subscriptions.owner_keys(account, answer)
        kind = sublist.kind_of(answer)
        _header, body = subscriptions.open_own(account, record_id, answer, keys, org=owner, kind=kind)
    except (subscriptions.Unverifiable, PlatformError):
        return changed
    still = "mailbox" not in body and _same_address(subaddresses.program_address(body), entry["email"])
    body.pop("mailbox", {}).clear()
    body.clear()
    return None if still else changed


CALL_FAILED = "call_failed"
"""The result of a subscription whose call of the provider a device was to make and did not answer for (module
docstring): no answer of the provider."""


def _call_failure(error: PlatformError) -> dict[str, Any]:
    """The row of a subscription whose `update_mailaccount` through a device ended with `error` (`kas_device`):
    `failed` `call_failed` with the error's code and what the hub or the device names of it (codes and the request's
    ID, never a secret); `password_replaced` is `"unknown"` when the call may have reached the provider all the same
    (`kas_device.maybe_sent`), false when nothing was sent."""
    found: dict[str, Any] = {"result": "failed", "reason": CALL_FAILED, "error": error.code}
    for field, name in (("hub_error", "hub_error"), ("reason", "error_reason"), ("failure", "failure")):
        value = error.fields.get(field)
        if isinstance(value, str):
            found[name] = value
    request = error.fields.get("request_id")
    if isinstance(request, str):
        found["request_id"] = request
    return {**found, "password_replaced": "unknown" if kas_device.maybe_sent(error) else False}


def _take_over(
    account: Account,
    kas: Provider,
    target: tuple[str, Any],
    entry: dict[str, Any],
    *,
    mail: MailAccount,
    seconds: int,
    org: str | None = None,
) -> dict[str, Any]:
    """Point 4 of the module docstring for one subscription. On the organization's path (`org`) the candidate is
    checked once more right before the provider's password changes (`_still_candidate`: `unchanged`
    `candidate_changed` otherwise, nothing sent), and the own mailbox is written only to the organization's record
    (`subscriptions.change` with `owner` pinned in every attempt; a record that changed owner or got a mailbox
    meanwhile is `store_failed` with `password_replaced` true, since the provider's password was replaced already).
    The second check and every attempt of the write also compare the record's address with the matched one, ignoring
    case: a login that replaced it meanwhile is `candidate_changed` before the provider's password changes and
    `store_failed` (`address_changed`, `password_replaced` true) after it. Without `org` (the switch off) the
    takeover is the one of before: no second check, no pinned owner, no comparison of the address."""
    if org is not None:
        stopped = _still_candidate(account, entry, org)
        if stopped is not None:
            return stopped
    password = new_password()
    try:
        kas.set_password(mail, password)
    except KasError as error:
        replaced: bool | str = "unknown" if error.code in UNKNOWN_OUTCOME else False
        return {"result": "failed", "reason": f"kas_{error.code}", "password_replaced": replaced}
    except PlatformError as error:
        if not isinstance(kas, DeviceKas):
            raise
        # in a session: the device could not be asked, or did not answer (`kas_device`) - no answer of the provider
        return _call_failure(error)
    box = {
        "imap_host": imap_host(kas.login),
        "imap_port": IMAP_PORT,
        "imap_user": mail.login,
        "imap_password": password,
        "email": str(entry["email"]),
    }
    password = ""

    def edit(body: dict[str, Any]) -> None:
        # the organization's: a mailbox another admin set meanwhile is never overwritten
        if org is not None and "mailbox" in body:
            raise PlatformError("hub_refused", reason="mailbox_present")
        # the organization's: the mailbox belongs to the address its mail account was matched by
        if org is not None and not _same_address(subaddresses.program_address(body), entry["email"]):
            raise PlatformError("hub_refused", reason="address_changed")
        body["mailbox"] = dict(box)

    try:
        subscriptions.change(account, entry["id"], edit, owner=org if org is not None else subscriptions.PINNED_ANY)
    except PlatformError as error:
        why = error.fields.get("reason")
        # the organization's path only: the user's own row of `store_failed` keeps its fields of before
        named = {"error_reason": why} if org is not None and isinstance(why, str) else {}
        return {"result": "failed", "reason": "store_failed", "error": error.code, **named, "password_replaced": True}
    finally:
        box.clear()
    return _check(account, target, entry["id"], seconds, org)


def _org(account: Account, args: Any) -> tuple[str | None, dict[str, Any] | None]:
    """The organization whose KAS login and subscriptions the command takes while the hub's switches `org_kas` and
    `org_subscriptions` are both on (`orgkas.org_kas_on`), with the profile read to find it (`orgkas.resolve`), None
    while either is off (the user's own as before; `--org` is then refused). `--org` is checked before the switches
    are read, and that read is already of the organization it names (`orgkas.scope`)."""
    named = orgkas.named_org(args)
    with orgkas.scope(named):
        on = orgkas.org_kas_on(account)
        if not on and named is not None:
            raise PlatformError("hub_refused", reason="org_kas_off")
    return orgkas.resolve(account, named) if on else (None, None)


def from_kas(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`subscriptions mailbox --from-kas` (module docstring)."""
    if (args.id is None) == (not args.all_missing):
        raise PlatformError("invalid_argument", reason="kas_target")
    subscriptions._wait_option(args)
    org, me = _org(account, args)
    if org is None:
        return _with_login(account, args, None, None)
    with for_org(org):
        return _with_login(account, args, org, me)


def _with_login(account: Account, args: Any, org: str | None, me: dict[str, Any] | None) -> dict[str, Any]:
    kas = _credential(account, org)
    try:
        return _run(account, args, kas, org, me)
    finally:
        kas.password = ""
        kas.token = None


Held = tuple[tuple[str, Any], Reservation]
"""The device that checks the mailboxes and the run's reservation, taken before the plan on the organization's path."""


def _work(
    account: Account,
    args: Any,
    kas: Provider,
    work: list[tuple[dict[str, Any], dict[str, Any], MailAccount]],
    org: str | None,
    *,
    held: Held | None,
) -> None:
    """Point 4 of the module docstring for every matched subscription. On the organization's path the run holds the
    reservation of the organization's login (`held`, taken by `_run` before the plan) and checks before each
    subscription that it is still its own (`Reservation.renew`); when it is lost, no further subscription is taken over
    and every one left is reported (`failed` `takeover_lost`, nothing sent for it). When the check or the renewal itself
    fails - the hub refuses or does not answer, the record does not open -, the run cannot tell whether it still holds
    the reservation: it stops the same way, every one left is `failed` `reservation_check_failed` with the error's code
    and `password_replaced` false, and the results of the subscriptions already done stay in the report
    (`kas_incomplete`), so a password the provider replaced already is never lost from it."""
    target: tuple[str, Any]
    if isinstance(kas, DeviceKas):
        target = kas.target  # in a session: the device that makes the calls checks the mailboxes too
    elif held is None:
        device, keys, _side = subscriptions._device(account, args.device, parallel=True, org=org)
        target = (device, keys)
    else:
        target = held[0]
    for index, (entry, row, mail) in enumerate(work):
        if held is not None:
            try:
                held[1].renew()
            except PlatformError as error:
                failure = {"reason": LOST} if error.fields.get("reason") == LOST else _check_failure(error)
                for _entry, left, _mail in work[index:]:
                    left.update(result="failed", **failure, password_replaced=False)
                return
        row.update(_take_over(account, kas, target, entry, mail=mail, seconds=args.wait, org=org))


def _check_failure(error: PlatformError) -> dict[str, Any]:
    """The result of a subscription left when the reservation's check or renewal failed (`_work`): the error's code,
    the hub's code and the reason when it names them (codes only, never a secret)."""
    found: dict[str, Any] = {"reason": CHECK_FAILED, "error": error.code}
    for field, name in (("hub_error", "hub_error"), ("reason", "error_reason")):
        value = error.fields.get(field)
        if isinstance(value, str):
            found[name] = value
    return found


def _run(account: Account, args: Any, kas: Kas, org: str | None, me: dict[str, Any] | None = None) -> dict[str, Any]:
    """The run (module docstring). On the organization's path a run that is no dry run chooses its device first
    (`no_device` before anything changed), then takes the reservation, and only then reads the subscriptions, the
    mailboxes in use and the mail accounts: the whole plan is made under the reservation, so a run that waited for
    another one sees the mailboxes that one stored (`in_use`). The reservation is released at the end, also after a
    refusal or a failure. In a session a device makes every call of the provider (`_through`), so the device is chosen
    first on every path, the dry run and the user's own login included."""
    remote = kas_device.in_session()
    if (org is None or args.dry_run) and not remote:
        return _plan(account, args, kas, org, None, me=me)
    device, keys, _side = subscriptions._device(account, args.device, parallel=True, org=org)
    target: tuple[str, Any] = (device, keys)
    if org is None or args.dry_run:
        through = _through(account, target, kas, org)
        try:
            return _plan(account, args, through, org, None, me=me)
        finally:
            through.password = ""
    reservation = Reservation(account, org)
    try:
        # the provider is called with the login of the body the reservation was written into, never with `kas`, opened
        # before the device was chosen: another admin may have replaced, or deleted and stored anew, the login since
        reserved = reservation.acquire()
    finally:
        kas.password = ""
        kas.token = None
    called: Provider = _through(account, target, reserved, org) if remote else reserved
    try:
        return _plan(account, args, called, org, (target, reservation), me=me)
    finally:
        called.password = ""
        reserved.password = ""
        reserved.token = None
        reservation.release()


def _through(account: Account, target: tuple[str, Any], kas: Kas, org: str | None) -> DeviceKas:
    """The KAS account `kas` with every call made by the device `target` (`kas_device.DeviceKas`, in a session)."""
    return DeviceKas(account, target, kas.login, kas.password, org)


def _plan(
    account: Account, args: Any, kas: Provider, org: str | None, held: Held | None, *, me: dict[str, Any] | None = None
) -> dict[str, Any]:
    every, _candidates, chosen = _selected(account, args, org)
    try:
        accounts = kas.mail_accounts()
    except KasError as error:
        raise PlatformError("kas_refused", reason=error.code) from None
    used, unknown = _in_use(account, every)
    rows: list[dict[str, Any]] = []
    matched: list[tuple[dict[str, Any], dict[str, Any], MailAccount]] = []
    for entry in chosen:
        row = _row(entry)
        rows.append(row)
        skipped = _skip(entry)
        found = _match(entry, accounts, used) if skipped is None else skipped
        if isinstance(found, str):
            row.update(result="unchanged", reason=found)
            continue
        row.update(mail_login=found.login, imap_host=imap_host(kas.login))
        matched.append((entry, row, found))
    shared = Counter(mail.login for _entry, _row, mail in matched)
    work: list[tuple[dict[str, Any], dict[str, Any], MailAccount]] = []
    for entry, row, mail in matched:
        reason = "records_unverifiable" if unknown else "shared" if shared[mail.login] > 1 else None
        if reason is None:
            work.append((entry, row, mail))
        else:
            row.update(result="unchanged", reason=reason)
    extra = _closed(every, unknown)
    if org is not None:
        # the organization's path only: the own KAS login from before that is still to be moved (`orgkas.own_hint`)
        extra.update(org_id=org, **orgkas.own_hint(account, org, me))
    if args.dry_run:
        # the dry run changes nothing and takes no reservation
        for _entry, row, _mail in work:
            row["result"] = "planned"
        return {"dry_run": True, "kas_login": kas.login, "subscriptions": rows, **extra}
    if work:
        _work(account, args, kas, work, org, held=held)
    failed = sum(row["result"] == "failed" for row in rows)
    if failed:
        raise PlatformError("kas_incomplete", failed=failed, subscriptions=rows)
    if args.id is not None:
        _name_unchanged(rows)
    return {"dry_run": False, "kas_login": kas.login, "subscriptions": rows, **extra}


def _name_unchanged(rows: list[dict[str, Any]]) -> None:
    """The one subscription asked for (`--id`) got no mailbox; `--all-missing` takes the candidates there are."""
    for row in rows:
        if row["result"] == "unchanged" and row["reason"] != "mailbox_present":
            why = PlatformError("invalid_argument", reason=row["reason"], next=KAS_UNCHANGED)
            refusals.not_done("mailbox", why, subscription_id=row["subscription_id"])
