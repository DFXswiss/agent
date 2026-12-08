"""`subscriptions mailbox --from-kas`: further subscriptions without an own mailbox take it over from the KAS account
of the mail provider (ADR-418; 11-agent-access.md section 8.4; ADR-100 section 1).

Only the user's own identity runs it (`vnc.human_only`, reason `owner_only`): it replaces passwords at the provider.
The KAS login comes from the user's `kas` credential (`credentials set-kas`, sealed like every credential); without
one the command is `invalid_argument` with `reason: kas_missing`.

1. The subscriptions: `--id` names one, `--all-missing` takes every further subscription of `subscriptions list`.
   A subscription is a candidate when it is not the primary one, opens, has an address to sign in with (`email`) and
   no own mailbox yet; any other is `unchanged` with its reason (`primary`, `unverifiable`, `no_email`,
   `mailbox_present`).
2. The mail accounts: `get_mailaccounts` of the KAS account. A candidate's address is matched exactly, ignoring case,
   against every address of every mail account; no match is `unchanged` (`no_match`), more than one mail account with
   that address is `unchanged` (`ambiguous`). A mail account that already carries the address of a stored own mailbox
   (of another subscription, or a mailbox record of `mailbox list`) is `unchanged` (`in_use`): a new password would
   lock that mailbox out. A mail account that two named subscriptions match is `unchanged` for both (`shared`): its
   password would be replaced twice and the first subscription's mailbox would stop working within the same run.
   A mail account whose `webmail_autologin` the list does not name (`Y` or `N`) is `unchanged` (`autologin_unknown`):
   the provider switches it to `Y` when a password is set without it, and no other setting may change.
   When a subscription or mailbox record does not open here, its mailbox is unknown, so no mail account is known to be
   free: every match is then `unchanged` (`records_unverifiable`) and the answer names those records (`unverifiable`);
   the records are repaired or removed first. Nothing of an unmatched mail account is ever sent back to the provider.
3. `--dry-run` stops here: each match is `planned` with the mail account's login and the IMAP host, nothing changes.
4. Otherwise a device that checks mailboxes is chosen first (none: `no_device` before anything changed), then one
   subscription at a time: a new password (`new_password`, `PASSWORD_LENGTH` characters of `secrets`) is set on that
   mail account (`update_mailaccount` with the login, the password and the mail account's `webmail_autologin` as
   read, `kas.Kas.set_password`), the subscription's own mailbox is stored (`subscriptions.change`: IMAP host
   `<KAS login>.kasserver.com`, port 993, the mail account's login as IMAP user, the address, the password sealed in
   the record) and the device checks it (`mailbox.check`). The result is `set_checked`, or `failed` with its reason:
   `kas_<code>` with `password_replaced` - false when the provider answered with one of its documented faults
   (`kas.FAULTS`: it refused the password, the mail account is unchanged), `"unknown"` when the call was sent but its
   answer did not arrive, did not read or was a fault the client does not know (`unreachable`, `response_invalid`,
   `fault`: the provider may have replaced the password already; run the command again for this subscription, which
   sets a new one) -, `store_failed` (the password was replaced at the provider but not
   stored: `password_replaced` true; run the command again for this subscription), `check_failed` (the device could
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
from typing import Any

from agent_platform import mailboxes, subscriptions, vnc
from agent_platform.account import Account
from agent_platform.commands import Context
from agent_platform.credentials import read_record, valid_kas
from agent_platform.devicereq import submit, wait
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.kas import Kas, KasError, MailAccount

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


def _credential(account: Account) -> Kas:
    _record, body = read_record(account, "kas")
    if body is None or not valid_kas(body):
        raise PlatformError("invalid_argument", reason="kas_missing")
    found = Kas(body["login"], body["password"])
    body.clear()
    return found


def _selected(account: Account, args: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Every subscription of `subscriptions list` and the ones the command names (module docstring point 1)."""
    entries = subscriptions.overview(account, named=False)["subscriptions"]
    if args.id is None:
        return entries, [entry for entry in entries if not entry["primary"]]
    wanted = uuid_argument(args.id)
    chosen = [entry for entry in entries if entry["id"] == wanted]
    if not chosen:
        raise PlatformError("not_found")
    return entries, chosen


def _in_use(account: Account, entries: list[dict[str, Any]]) -> tuple[set[str], list[str]]:
    """The addresses (lower case) of every own mailbox already stored - of a subscription (`subscriptions list`) or of
    a mailbox record (`mailboxes.overview`, the list of `mailbox list`) - and the IDs of the records that do not open
    here, whose mailbox is unknown (module docstring point 2)."""
    found = {str(entry["mailbox"]).lower() for entry in entries if entry.get("mailbox") is not None}
    unknown = [entry["id"] for entry in entries if entry["status"] == "unverifiable"]
    for box in mailboxes.overview(account)["mailboxes"]:
        if box["status"] == "verified":
            found.add(str(box["email"]).lower())
        else:
            unknown.append(box["id"])
    return found, unknown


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
    return None


def _row(entry: dict[str, Any]) -> dict[str, Any]:
    return {"subscription_id": entry["id"], "name": entry.get("name"), "email": entry.get("email")}


def _match(entry: dict[str, Any], accounts: list[MailAccount], used: set[str]) -> MailAccount | str:
    found = [item for item in accounts if str(entry["email"]).lower() in item.addresses]
    if not found:
        return "no_match"
    if len(found) > 1:
        return "ambiguous"
    if used.intersection(found[0].addresses):
        return "in_use"
    return "autologin_unknown" if found[0].autologin is None else found[0]


def _check(account: Account, target: tuple[str, Any], record_id: str, seconds: int) -> dict[str, Any]:
    """`mailbox.check` of the new own mailbox: `set_checked`, or `failed` with its reason (module docstring)."""
    try:
        prepared = submit(account, target, "mailbox.check", {"subscription_id": record_id})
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


def _take_over(
    account: Account, kas: Kas, target: tuple[str, Any], entry: dict[str, Any], *, mail: MailAccount, seconds: int
) -> dict[str, Any]:
    """Point 4 of the module docstring for one subscription."""
    password = new_password()
    try:
        kas.set_password(mail, password)
    except KasError as error:
        replaced: bool | str = "unknown" if error.code in UNKNOWN_OUTCOME else False
        return {"result": "failed", "reason": f"kas_{error.code}", "password_replaced": replaced}
    box = {
        "imap_host": imap_host(kas.login),
        "imap_port": IMAP_PORT,
        "imap_user": mail.login,
        "imap_password": password,
        "email": str(entry["email"]),
    }
    password = ""

    def edit(body: dict[str, Any]) -> None:
        body["mailbox"] = dict(box)

    try:
        subscriptions.change(account, entry["id"], edit)
    except PlatformError as error:
        return {"result": "failed", "reason": "store_failed", "error": error.code, "password_replaced": True}
    finally:
        box.clear()
    return _check(account, target, entry["id"], seconds)


def from_kas(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`subscriptions mailbox --from-kas` (module docstring)."""
    vnc.human_only(account, reason="owner_only")
    if (args.id is None) == (not args.all_missing):
        raise PlatformError("invalid_argument", reason="kas_target")
    subscriptions._wait_option(args)
    kas = _credential(account)
    try:
        return _run(account, args, kas)
    finally:
        kas.password = ""
        kas.token = None


def _run(account: Account, args: Any, kas: Kas) -> dict[str, Any]:
    entries, chosen = _selected(account, args)
    try:
        accounts = kas.mail_accounts()
    except KasError as error:
        raise PlatformError("kas_refused", reason=error.code) from None
    used, unknown = _in_use(account, entries)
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
    extra = {"unverifiable": unknown} if unknown else {}
    if args.dry_run:
        for _entry, row, _mail in work:
            row["result"] = "planned"
        return {"dry_run": True, "kas_login": kas.login, "subscriptions": rows, **extra}
    if work:
        device, keys, _side = subscriptions._device(account, args.device, parallel=True)
        for entry, row, mail in work:
            row.update(_take_over(account, kas, (device, keys), entry, mail=mail, seconds=args.wait))
    failed = sum(row["result"] == "failed" for row in rows)
    if failed:
        raise PlatformError("kas_incomplete", failed=failed, subscriptions=rows)
    return {"dry_run": False, "kas_login": kas.login, "subscriptions": rows, **extra}
