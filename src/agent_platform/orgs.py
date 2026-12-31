"""Organizations, invitations, workgroups and the platform device (11-agent-access.md section 8.4; 04-crypto.md
sections 4.6, 4.7, 5.2a, 5.3, 5.7, 5.9, 5.10; the web client's `account/genesis.ts`, `account/join.ts`,
`org/invites.ts`, `org/workgroups.ts`, `org/devices.ts`).

Every command reads the verified log of the org (`Account.org_log`) and the keys from verified wraps, builds its
entries with `batch.build_batch` (which runs the hub's checks on the result) and sends one request; the answer must
name the head the batch produces. A `409 seq_conflict` (another client appended first) re-reads the log and builds
again, at most `ATTEMPTS` times.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform import refusals, vmsize
from agent_platform.account import Account, Names, check_package_head, needs_platform, unverified
from agent_platform.batch import Built, build_batch, make_wrap
from agent_platform.deviceretire import retired_devices
from agent_platform.errors import PlatformError
from agent_platform.hub import anon_request, lookup_body, segment
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto import identity as identity_format
from agent_runner.crypto import invite as invite_format
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, body_json, format_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.event import new_header, seal_event
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.platform import PlatformState
from agent_runner.crypto.log.state import ADMIN, DEVICE, MEMBER, ORG, READ, WG, WRITE, OrgState
from agent_runner.crypto.log.verify import VerifiedLog, verify_log
from agent_runner.crypto.log.wraps import CRED, WrapSlot

ATTEMPTS = 3
DISPLAY_NAME_MAX = 80
# The private organization of a registration and its default workgroup are named "Privat <own display name>".
PRIVATE_PREFIX = "Privat"
# The names earlier clients gave every private organization and every default workgroup (per locale); the default
# workgroup is named like its org now.
LEGACY_PRIVATE_NAMES = frozenset({"Private", "Privat"})
LEGACY_WG_NAMES = frozenset({"Default", "Standard"})
EXPIRY_HOURS_MAX = 720
VM_ID = re.compile(r"^vm-[0-9a-f]{8}$")


def private_name(own: str) -> str:
    """`Privat <own display name>`, cut to `DISPLAY_NAME_MAX` characters (a valid org and workgroup name)."""
    return f"{PRIVATE_PREFIX} {own.strip()}"[:DISPLAY_NAME_MAX].strip()


def now_text() -> str:
    return format_time(datetime.now(UTC))


def display_name(text: str) -> str:
    name = text.strip()
    if not 1 <= len(name) <= DISPLAY_NAME_MAX:
        raise PlatformError("invalid_argument")
    return name


def with_retry[T](account: Account, org: str, attempt: Callable[[], T]) -> T:
    """`attempt` again after `seq_conflict` on a re-read log."""
    number = 1
    while True:
        try:
            return attempt()
        except PlatformError as error:
            if error.fields.get("hub_error") != "seq_conflict" or number == ATTEMPTS:
                raise
            refusals.again(error)
        account.forget(org)
        number += 1


def require_head(answer: Mapping[str, Any], log: VerifiedLog) -> None:
    if answer.get("head") != log.head.to_json():
        raise unverified("response_invalid")


def crypto_refusal(error: CryptoError) -> PlatformError:
    if error.code in ("log_rights", "forbidden"):
        return PlatformError("not_admin", reason=error.code)
    return PlatformError("hub_refused", reason=error.code)


def seal_epoch(state: OrgState, scope: str, scope_id: str) -> int:
    """The epoch a new event of the scope is sealed under: the current one, unless the scope's rotation is owed
    (`pending`: a member that left by itself could still read it): `rotation_pending` until an admin or writer has
    rotated (`upkeep.prepare` does it before every writing command when the user may)."""
    if (scope, scope_id) in state.pending:
        raise PlatformError("rotation_pending", scope=scope, scope_id=scope_id)
    return state.epoch(scope, scope_id)


def profile_event(
    account: Account, org: str, key: bytes, kind: str, body: Mapping[str, object], *, epoch: int, lh: int, **extra: str
) -> dict[str, object]:
    header = new_header(
        id=uuid7(),
        org=org,
        scope=ORG,
        scope_id=org,
        epoch=epoch,
        author=account.actor,
        kind=kind,
        ts=now_text(),
        lh=lh,
        **extra,
    )
    return seal_event(key, header, body_json(dict(body)), account.signer.sig)


def own_display_name(account: Account, given: str | None) -> str:
    if given is not None:
        return display_name(given)
    found = account.display_name()
    if found is None:
        raise PlatformError("invalid_argument", reason="display_name_missing")
    return found


# --- org list / show ---


def name_fields(entry: Mapping[str, Any]) -> dict[str, Any]:
    """`unique_name` and `former_names` of an organization's entry (ADR-2813): the name its links carry instead of the
    ID, None without one, and the names it had before. A hub from before the names sends neither."""
    name, former = entry.get("unique_name"), entry.get("former_names")
    return {
        "unique_name": name if isinstance(name, str) and name else None,
        "former_names": [item for item in former if isinstance(item, str)] if isinstance(former, list) else [],
    }


def own_entry(account: Account, org: str) -> dict[str, Any] | None:
    """The entry of `org` in `GET /v1/me`, None when the user is not in it."""
    listed = account.me().get("orgs", [])
    return next((item for item in listed if isinstance(item, dict) and item.get("org_id") == org), None)


def org_list(account: Account) -> dict[str, Any]:
    orgs = []
    for item in account.me().get("orgs", []):
        org = str(item["org_id"])
        try:
            name = account.names(org).org
        except PlatformError as error:
            refusals.not_read("org_name", error, org_id=org)
            name = None
        orgs.append(
            {
                "org_id": org,
                "role": item.get("role"),
                "private": item.get("private"),
                "default_wg": item.get("default_wg"),
                "name": name,
                **name_fields(item),
            }
        )
    return {"orgs": orgs}


def org_show(account: Account, org: str) -> dict[str, Any]:
    log = account.org_log(org)
    state = log.state
    names = account.names(org)
    me = state.member(account.user_id)
    # ADR-1006 C6: a device the hub marks retired is in no list or count, although the log still names it
    retired = retired_devices(account, org)
    members = [
        {
            "principal_id": p.id,
            "kind": p.kind,
            "role": p.role,
            "name": names.members.get(p.id),
            # where the name comes from (ADR-073): own, admin (given_by), invitation (given_by) or none
            "name_source": names.sources.get(p.id, {}).get("source", "none"),
            "name_given_by": names.sources.get(p.id, {}).get("by"),
        }
        for p in sorted(state.principals.values(), key=lambda p: p.joined_seq)
        if p.active and not (p.kind == DEVICE and p.id in retired)
    ]
    devices = [p.id for p in state.principals.values() if p.kind == DEVICE and p.id not in retired]
    workgroups = [
        {
            "wg_id": wg.id,
            "name": names.workgroups.get(wg.id),
            "default": wg.default,
            "archived": wg.archived_seq is not None,
            "epoch": state.epoch(WG, wg.id),
            "my_access": state.wg_access(account.user_id, wg.id),
            # read only because the user is an admin of the org (ADR-058), not by an own grant
            "my_access_inherited": state.inherited(account.user_id, wg.id),
            "devices": sorted(device for device in devices if state.assigned(device, wg.id)),
        }
        for wg in sorted(state.workgroups.values(), key=lambda wg: wg.created_seq)
    ]
    invites = [
        {
            "invite_id": inv.invite_id,
            "kind": inv.kind,
            "role": inv.role,
            "expires": inv.expires,
            "seq": inv.seq,
            "name": names.invitations.get(inv.invite_id, {}).get("name"),
        }
        for inv in state.invites.values()
        if inv.revoked_seq is None and inv.accepted_seq is None
    ]
    return {
        "org_id": org,
        "name": names.org,
        "private": state.private,
        "default_wg": state.default_wg,
        "head": log.head.to_json(),
        "role": None if me is None else me.role,
        "members": members,
        "workgroups": workgroups,
        "org_devices": sorted(
            p.id for p in state.principals.values() if state.org_assigned(p.id) and p.id not in retired
        ),
        "open_invites": invites,
        **({"invites": invite_states(account, org, state, names)} if me is not None and me.role == "admin" else {}),
    }


# The statuses of `GET /v1/orgs/{org}/invites` the inviter's list shows (the hub's `status`; revoked and expired ones
# are not listed).
SHOWN_STATUSES = ("open", "opened", "registered", "settled", "accepted")


def log_confirms(state: OrgState, row: Mapping[str, Any]) -> bool:
    """The zero-trust check of a hub row against the verified log (the one thing the client still checks itself; the
    status is the hub's): the log knows the invitation with the row's kind; `accepted` only with the log's `accept`
    and, where the log still names the principal it admitted, that principal as `accepted_by` (else nobody or a
    principal of the log: one that left and joined again keeps its ID); an open status only
    while the log has neither revoked nor accepted it, and `settled` only with an `accepted_by` that is an active user
    member of the log (the hub's status and `accepted_by` are trusted only within this membership check). A row the
    log does not confirm is not shown (a hub ahead of the read log, or a lie)."""
    inv = state.invites.get(str(row.get("invite_id")))
    if inv is None or inv.kind != row.get("kind"):
        return False
    if row.get("status") == "accepted":
        if inv.accepted_seq is None:
            return False
        joined = next((p.id for p in state.principals.values() if p.joined_seq == inv.accepted_seq), None)
        by = row.get("accepted_by")
        known_by = by is None or (isinstance(by, str) and by in state.principals)
        return known_by if joined is None else by == joined
    if inv.revoked_seq is not None or inv.accepted_seq is not None:
        return False
    if row.get("status") != "settled":
        return True
    by = row.get("accepted_by")
    member = state.member(by) if isinstance(by, str) else None
    return member is not None and member.kind == "user"


def invite_states(account: Account, org: str, state: OrgState, names: Names | None = None) -> list[dict[str, Any]]:
    """The user invitations with the hub's `status` for the inviter (KOR-36, 03-api.md section 4.2): `open` (not
    opened yet), `opened` (someone looked the link up), `registered` (a new account was created with it, the join is
    still missing), `settled` (that account is a member now, admitted directly: the invitation is no longer needed,
    ADR-073; `registered_user` names it) or `accepted` (`accepted_by` names the member), with the name an admin gave
    the invitation (`name`, null without one), newest first by the log's seq. Revoked and expired invitations are not
    listed (accepted ones stay until their expiry, so that "did they accept?" is answered); a row the verified log
    does not confirm is left out (`log_confirms`)."""
    names = account.names(org) if names is None else names
    answer = account.call("GET", f"/v1/orgs/{segment(org)}/invites")
    found: list[tuple[int, dict[str, Any]]] = []
    for row in answer.get("invites", []):
        if not isinstance(row, dict) or row.get("kind") != "user" or row.get("status") not in SHOWN_STATUSES:
            continue
        if not log_confirms(state, row):
            continue
        inv = state.invites[str(row["invite_id"])]
        status = row["status"]
        found.append(
            (
                inv.seq,
                {
                    "invite_id": inv.invite_id,
                    "role": inv.role,
                    "expires": inv.expires,
                    "status": status,
                    "opened_at": row.get("opened_at"),
                    "accepted_by": row.get("accepted_by") if status == "accepted" else None,
                    "registered_user": row.get("accepted_by") if status == "settled" else None,
                    "name": names.invitations.get(inv.invite_id, {}).get("name"),
                },
            )
        )
    return [item for _seq, item in sorted(found, key=lambda pair: -pair[0])]


# --- org create ---


def org_create(
    account: Account, name: str, given_display_name: str | None, session_vm_cpus: object = None
) -> dict[str, Any]:
    """`org create`: `session_vm_cpus` (the size of the default workgroup's session VM, ADR-1085 D5) is required; it is
    checked before anything is built (`vm_size_invalid`)."""
    cpus = vmsize.cpus_of(session_vm_cpus)
    return genesis(account, display_name(name), own_display_name(account, given_display_name), session_vm_cpus=cpus)


def genesis(
    account: Account,
    org_name: str,
    member_name: str,
    platform_invite: str | None = None,
    *,
    session_vm_cpus: int = vmsize.SESSION_DEFAULT,
) -> dict[str, Any]:
    """A new organization with this user as its founder; with `platform_invite` the private organization of a
    registration through that platform invitation (04-crypto.md section 5.3). The default workgroup is named like the
    organization; its session VM has `session_vm_cpus` cores (ADR-1085 D5: `org create` names them; a registration
    of an agent alone, which no person fills in, takes `vmsize.SESSION_DEFAULT`, the value the web form shows
    first)."""
    org, wg = uuid7(), uuid7()
    first = {"type": "genesis", "subject": account.user_id, "pub": account.user_pub, "default_wg": wg}
    built = build_batch(
        None,
        org=org,
        author=account.user_id,
        identity=account.signer,
        fields=[{**first, "private": platform_invite is not None, **account.agent_member()}],
        ts=now_text(),
        held={},
        wrapper=account.actor,
    )
    key = built.new_keys[(ORG, org, 1)]
    events = [
        profile_event(account, org, key, "org.profile", {"name": org_name}, epoch=1, lh=0),
        profile_event(account, org, key, "wg.profile", {"name": org_name}, epoch=1, lh=0, wg=wg),
        profile_event(
            account, org, key, "member.profile", {"display_name": member_name}, epoch=1, lh=0, ref=account.user_id
        ),
    ]
    body = {"genesis": built.entries[0], "wraps": built.wraps, "events": events, "session_vm_cpus": session_vm_cpus}
    if platform_invite is not None:
        body["platform_invite_id"] = platform_invite
    answer = account.call("POST", "/v1/orgs", body)
    if answer.get("org_id") != org or answer.get("default_wg") != wg:
        raise unverified("response_invalid")
    account.remember(org, built.log)
    return {"org_id": org, "default_wg": wg, "name": org_name, "session_vm_cpus": session_vm_cpus}


# --- invitations ---


def parse_wgs(values: list[str]) -> dict[str, str]:
    """`--wg <id>[:read|write]` (default write)."""
    found: dict[str, str] = {}
    for value in values:
        wg, _, access = value.partition(":")
        access = access or WRITE
        if not is_uuid7(wg) or access not in (READ, WRITE):
            raise PlatformError("invalid_argument")
        found[wg] = access
    return found


def org_invite(
    account: Account, org: str, role: str, wgs: dict[str, str], hours: int, *, message: str | None = None
) -> dict[str, Any]:
    if not 1 <= hours <= EXPIRY_HOURS_MAX:
        raise PlatformError("invalid_argument")
    try:
        if message is not None:
            agent_crypto.check_message(message)
    except CryptoError:
        raise PlatformError("invalid_argument") from None
    code = invite_format.generate_code()
    secrets = invite_format.invite_secrets(code)

    def attempt() -> dict[str, Any]:
        log = account.org_log(org)
        state = log.state
        if not state.is_admin(account.user_id):
            raise PlatformError("not_admin")
        invited = {wg: access for wg, access in wgs.items() if wg != state.default_wg}
        if any(wg not in state.workgroups or not state.writable(wg) for wg in invited):
            raise PlatformError("invalid_argument")
        expires = format_time(datetime.now(UTC) + timedelta(hours=hours))
        fields = {
            "type": "invite",
            "invite_id": secrets.invite_id,
            "pk_inv": secrets.pk_inv,
            "kind": "user",
            "role": role,
            "wgs": invited,
            "expires": expires,
        }
        ring = account.keys(org)
        package_wgs = sorted({state.default_wg, *invited})
        keys = []
        for scope, scope_id in [(ORG, org), *((WG, wg) for wg in package_wgs)]:
            epoch = state.epoch(scope, scope_id)
            key = ring.get((scope, scope_id, epoch))
            if key is None:
                raise PlatformError("hub_refused", reason="epoch_stale")
            keys.append({"scope": scope, "scope_id": scope_id, "epoch": epoch, "key": b64u_encode(key)})
        built = build_batch(
            log, org=org, author=account.actor, identity=account.signer, fields=[fields], ts=now_text(), held={}
        )
        names = account.names(org)
        package = {
            "org": org,
            "org_name": names.org or "",
            "wg_names": {wg: names.workgroups.get(wg, "") for wg in package_wgs},
            "founder": state.founder,
            "head": built.log.head.to_json(),
            "keys": keys,
            "hub_key": dict(account.state["hub_key"]),
            "v": 1,
        }
        if message is not None:
            package["message"] = message
        sealed = invite_format.seal_package(secrets, package)
        answer = account.call(
            "POST", f"/v1/orgs/{segment(org)}/invites", {"entry": built.entries[0], "package_ct": sealed}
        )
        if answer.get("invite_id") != secrets.invite_id or answer.get("seq") != built.log.head.seq:
            raise unverified("response_invalid")
        account.remember(org, built.log)
        return {"invite_id": secrets.invite_id, "expires": expires, "seq": built.log.head.seq}

    result = with_retry(account, org, attempt)
    link = f"{account.origin}/invite#{invite_format.format_code(code)}"
    return {**result, "role": role, "invite_link": link, "secret_fields": ["invite_link"]}


def parse_link(text: str) -> bytes:
    """The code of `<origin>/invite#<code>[&...]` (or the bare code)."""
    fragment = text.strip().split("#", 1)[-1]
    try:
        return invite_format.parse_code(fragment.split("&", 1)[0])
    except CryptoError:
        raise PlatformError("invalid_argument") from None


def org_join(account: Account, link: str, given_display_name: str | None) -> dict[str, Any]:
    """Accept an org invitation as the existing user (04-crypto.md section 5.2a)."""
    secrets = invite_format.invite_secrets(parse_link(link))
    member_name = own_display_name(account, given_display_name)

    def attempt() -> dict[str, Any]:
        lookup = anon_request(account.origin, "POST", "/v1/invites/lookup", lookup_body(secrets))
        try:
            package = invite_format.open_package(secrets, str(lookup.get("package_ct")))
            org = str(package["org"])
            entries = cast(list[dict[str, object]], lookup.get("log"))
            if not isinstance(entries, list):
                raise CryptoError("log_empty")
            check_package_head(cast(dict[str, Any], package["head"]), entries)
            platform = account.platform() if needs_platform(entries) else None
            log = verify_log(entries, str(package["founder"]), platform=platform)
            if log.state.org != org or lookup.get("log_head") != log.head.to_json():
                raise CryptoError("log_chain")
            found = log.state.invites.get(secrets.invite_id)
            if found is None or found.pk_inv != secrets.pk_inv or found.kind != "user":
                raise CryptoError("invite_not_in_log")
            if found.revoked_seq is not None or found.accepted_seq is not None:
                raise CryptoError("invite_consumed")
            ring = {
                (str(k["scope"]), str(k["scope_id"]), int(k["epoch"])): b64u_decode(k["key"], 32)
                for k in cast(list[dict[str, Any]], package["keys"])
            }
            accept = {
                "type": "accept",
                "invite_id": secrets.invite_id,
                "subject": account.user_id,
                "kind": "user",
                "pub": account.user_pub,
                **account.agent_member(),
            }
            built = build_batch(
                log,
                org=org,
                author=account.user_id,
                identity=account.signer,
                fields=[accept],
                ts=now_text(),
                held=ring,
                platform=platform,
                invite=secrets.signing,
                wrapper=account.actor,
            )
        except CryptoError as error:
            raise crypto_refusal(error) from None
        epoch = built.log.state.epoch(ORG, org)
        key = ring.get((ORG, org, epoch))
        events = (
            []
            if key is None
            else [
                profile_event(
                    account,
                    org,
                    key,
                    "member.profile",
                    {"display_name": member_name},
                    epoch=epoch,
                    lh=built.log.head.seq,
                    ref=account.user_id,
                )
            ]
        )
        result = {"org_id": org, "role": found.role, "org_name": package.get("org_name") or None}
        if "message" in package:
            result["message"] = package["message"]
        try:
            answer = account.call("POST", f"/v1/orgs/{segment(org)}/log", built.body(events))
            require_head(answer, built.log)
        except PlatformError as refusal:
            # an `accept` the hub stored although its answer got lost (also of an earlier attempt) or that won a
            # race: the membership says so and the verified log must hold this invitation accepted by this user
            if not _member(account, org):
                raise
            joined_log(account, org, secrets.invite_id, cast(dict[str, Any], package["head"]))
            refusals.settled(refusal)  # the verified log holds the acceptance
            return result
        account.remember(org, built.log)
        return result

    return with_retry(account, "", attempt)


def _member(account: Account, org: str) -> bool:
    try:
        return any(isinstance(item, dict) and item.get("org_id") == org for item in account.me().get("orgs", []))
    except PlatformError:
        return False


def joined_log(account: Account, org: str, invite: str, package_head: dict[str, Any]) -> VerifiedLog:
    """The org's log read as a member, extending the package head, with `invite` accepted by this user (`log_accept`
    otherwise), as the web's `joinedLog`."""
    account.forget(org)
    log = account.org_log(org)
    try:
        check_package_head(package_head, log.entries)
    except CryptoError as error:
        raise crypto_refusal(error) from None
    accepted = log.state.invites[invite].accepted_seq if invite in log.state.invites else None
    entry = None if accepted is None else cast(dict[str, Any], log.entries[accepted]["body"])
    if entry is None or entry.get("subject") != account.user_id or log.state.member(account.user_id) is None:
        raise PlatformError("hub_refused", reason="log_accept")
    return log


# --- direct admission (ADR-060) ---


def _proven(platform: PlatformState, answer: Mapping[str, Any], user: str | None, code: str | None) -> dict[str, Any]:
    """The identity answer of the hub, verified against the platform log (never trusted as such): the anchor at
    `platform_seq` proves `(user_id, pub)`; a typed account code must be the code of exactly these keys."""
    try:
        found = {
            "user_id": str(answer["user_id"]),
            "pub": {"kem": str(answer["pub"]["kem"]), "sig": str(answer["pub"]["sig"])},
            "platform_seq": answer["platform_seq"],
            "id_sig": str(answer["id_sig"]),
        }
        seq = found["platform_seq"]
        anchored = (
            isinstance(seq, int)
            and not isinstance(seq, bool)
            and (user is None or found["user_id"] == user)
            and platform.identity_anchored(seq, found["user_id"], found["pub"], found["id_sig"], current=True)
            and (code is None or identity_format.account_code(found["user_id"], found["pub"]) == code)
        )
    except (KeyError, TypeError, CryptoError):
        anchored = False
    if not anchored:
        raise unverified("identity_unproven")
    return found


def _identity_of(account: Account, platform: PlatformState, who: str) -> dict[str, Any]:
    """The proven identity of a user ID or of an account code."""
    if is_uuid7(who):
        return _proven(platform, account.call("GET", f"/v1/users/{segment(who)}/identity"), who, None)
    try:
        code = identity_format.parse_account_code(who)
    except CryptoError:
        raise PlatformError("invalid_argument") from None
    return _proven(platform, account.call("GET", f"/v1/users/lookup?code={code}"), None, code)


def org_admit(account: Account, org: str, who: str, role: str, wgs: dict[str, str]) -> dict[str, Any]:
    """Admit an existing account (user ID or account code) as member or admin with workgroup access, without any step
    of the admitted person (04-crypto.md section 5.13): the identities of both sides are verified against the platform
    log, then `admit` is appended with the wraps of the current org key, the default workgroup key and every listed
    workgroup key the user holds (the rest arrives by catch-up)."""
    if role not in (ADMIN, MEMBER):
        raise PlatformError("invalid_argument")
    platform = account.platform()
    subject = _identity_of(account, platform, who)
    own = _proven(
        platform, account.call("GET", f"/v1/users/{segment(account.user_id)}/identity"), account.user_id, None
    )
    if own["pub"] != account.user_pub:
        raise unverified("identity_mismatch")

    def attempt() -> Built:
        log = account.org_log(org)
        state = log.state
        if not state.is_admin(account.user_id):
            raise PlatformError("not_admin")
        if state.member(subject["user_id"]) is not None:
            raise PlatformError("invalid_argument", reason="already_member")
        granted = {wg: access for wg, access in wgs.items() if wg != state.default_wg}
        if any(not state.writable(wg) for wg in granted):
            raise PlatformError("invalid_argument")
        fields = {
            "type": "admit",
            "subject": subject["user_id"],
            "pub": subject["pub"],
            "platform_seq": subject["platform_seq"],
            "id_sig": subject["id_sig"],
            "by_platform_seq": own["platform_seq"],
            "by_id_sig": own["id_sig"],
            "role": role,
            "wgs": granted,
        }
        try:
            built = build_batch(
                log,
                org=org,
                author=account.actor,
                identity=account.signer,
                fields=[fields],
                ts=now_text(),
                held=account.keys(org),
                platform=platform,
                by_catch_up=frozenset(granted),
            )
        except CryptoError as error:
            raise crypto_refusal(error) from None
        answer = account.call("POST", f"/v1/orgs/{segment(org)}/log", built.body([]))
        require_head(answer, built.log)
        account.remember(org, built.log)
        return built

    built = with_retry(account, org, attempt)
    code = identity_format.account_code(subject["user_id"], subject["pub"])
    return {
        "org_id": org,
        "user_id": subject["user_id"],
        "account_code": identity_format.format_account_code(code),
        "role": role,
        "wgs": dict(sorted(cast(dict[str, str], cast(dict[str, Any], built.entries[0]["body"])["wgs"]).items())),
        "seq": built.log.head.seq,
    }


def org_invitees(account: Account, org: str | None) -> dict[str, Any]:
    """The accounts registered through the user's own platform invitations (`GET /v1/me/invitees`, `loadInvitees`),
    newest first, each identity verified against the platform log like `org admit` (`admissible` false and no account
    code when it is missing or does not verify). With `--org` only the accounts that can be admitted there: proven and
    not a member yet (the list of the web's "Add an existing account")."""
    if org is not None and not is_uuid7(org):
        raise PlatformError("invalid_argument")
    state = None if org is None else account.org_log(org).state
    platform = account.platform()
    items = account.call("GET", "/v1/me/invitees").get("invitees")
    rows = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("user_id"), str):
            continue
        if not isinstance(item.get("registered_at"), str):
            continue
        user = item["user_id"]
        try:
            proven: dict[str, Any] | None = _proven(platform, item["identity"], user, None)
        except (PlatformError, KeyError, TypeError):
            proven = None
        if state is not None and (proven is None or state.member(user) is not None):
            continue
        code = None if proven is None else identity_format.account_code(user, proven["pub"])
        rows.append(
            {
                "user_id": user,
                "registered_at": item["registered_at"],
                "admissible": proven is not None,
                "account_code": None if code is None else identity_format.format_account_code(code),
            }
        )
    return {"org_id": org, "invitees": rows}


# --- workgroups ---


def wg_list(account: Account, org: str) -> dict[str, Any]:
    return {"org_id": org, "workgroups": org_show(account, org)["workgroups"]}


def _append(
    account: Account,
    org: str,
    fields: list[dict[str, object]],
    events_of: Callable[[Built], list[dict[str, object]]] | None = None,
    *,
    held_only: bool = False,
    extra: dict[str, object] | None = None,
) -> Built:
    """Append `fields` (and the events of `events_of`) to the org's log; `extra` are further top-level fields of the
    request (`session_vm_cpus` with a `wg_create`, ADR-1085 D5)."""

    def attempt() -> Built:
        log = account.org_log(org)
        if not log.state.is_admin(account.user_id):
            raise PlatformError("not_admin")
        # the platform log also for a log with platform devices: decertified ones get no wraps of new epochs
        platform_devices = any(p.platform_seq is not None for p in log.state.principals.values())
        platform = account.platform() if platform_devices or any("platform_seq" in item for item in fields) else None
        try:
            built = build_batch(
                log,
                org=org,
                author=account.actor,
                identity=account.signer,
                fields=fields,
                ts=now_text(),
                held=account.keys(org),
                platform=platform,
                held_only=held_only,
            )
        except CryptoError as error:
            raise crypto_refusal(error) from None
        events = [] if events_of is None else events_of(built)
        answer = account.call("POST", f"/v1/orgs/{segment(org)}/log", {**built.body(events), **(extra or {})})
        require_head(answer, built.log)
        account.remember(org, built.log)
        return built

    return with_retry(account, org, attempt)


def wg_create(account: Account, org: str, name: str, session_vm_cpus: object = None) -> dict[str, Any]:
    """`wg create`: `session_vm_cpus` (the size of the workgroup's session VM, ADR-1085 D5) is required and checked
    before anything is built (`vm_size_invalid`)."""
    cpus = vmsize.cpus_of(session_vm_cpus)
    wg_name = display_name(name)
    wg = uuid7()

    def events(built: Built) -> list[dict[str, object]]:
        state = built.log.state
        epoch = seal_epoch(state, ORG, org)
        key = {**account.keys(org), **built.new_keys}.get((ORG, org, epoch))
        if key is None:
            raise PlatformError("hub_refused", reason="epoch_stale")
        lh = built.log.head.seq
        return [profile_event(account, org, key, "wg.profile", {"name": wg_name}, epoch=epoch, lh=lh, wg=wg)]

    fields: list[dict[str, object]] = [{"type": "wg_create", "wg": wg, "epoch": 1}]
    built = _append(account, org, fields, events_of=events, extra={"session_vm_cpus": cpus})
    return {"org_id": org, "wg_id": wg, "name": wg_name, "seq": built.log.head.seq, "session_vm_cpus": cpus}


def find_org(account: Account, wg: str) -> str:
    """The org of a workgroup the user belongs to."""
    for item in account.me().get("orgs", []):
        org = str(item["org_id"])
        if wg in account.org_log(org).state.workgroups:
            return org
    raise PlatformError("no_org")


# --- devices (ADR-075) ---


def _certified(platform: PlatformState, item: object) -> tuple[str, int] | None:
    """`(device, platform_seq)` of a candidate whose certification is valid in the verified platform log."""
    if not isinstance(item, dict):
        return None
    device, seq = item.get("device_id"), item.get("platform_seq")
    cert = platform.certification(seq) if isinstance(seq, int) and not isinstance(seq, bool) else None
    if cert is None or cert.device != device or not platform.valid(cert.seq):
        return None
    return str(device), cert.seq


def _candidates(account: Account, wg: str) -> list[object]:
    answer = account.call("GET", f"/v1/workgroups/{segment(wg)}/device-candidates")
    candidates = answer.get("candidates")
    if not isinstance(candidates, list):
        raise unverified("response_invalid")
    return candidates


def _admin_log(account: Account, org: str) -> VerifiedLog:
    log = account.org_log(org)
    if not log.state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    return log


def device_candidate(account: Account, wg: str) -> tuple[str, tuple[str, int]]:
    """The organization of `wg` and the first certified platform candidate not assigned to it, with its entry of the
    platform log. It only reads; `no_device` or `platform_access_denied` when there is nothing to assign."""
    org = find_org(account, wg)
    log = _admin_log(account, org)
    platform = account.platform()
    if not platform.platform_access(org, log.state.private):
        raise PlatformError("hub_refused", reason="platform_access_denied")
    for item in _candidates(account, wg):
        found = _certified(platform, item)
        if found is not None and not log.state.assigned(found[0], wg):
            return org, found
    raise PlatformError("no_device")


def device_assign(account: Account, wg: str) -> dict[str, Any]:
    return assign_candidate(account, wg, *device_candidate(account, wg))


def assign_candidate(account: Account, wg: str, org: str, chosen: tuple[str, int]) -> dict[str, Any]:
    """Assign what `device_candidate` found."""
    device, seq = chosen
    built = _append(account, org, [{"type": "device_assign", "device": device, "wg": wg, "platform_seq": seq}])
    cred = _cred_wrap(account, device, built.log.state.principals[device].kem)
    return {"org_id": org, "wg_id": wg, "device_id": device, "seq": built.log.head.seq, "cred_wrap": cred}


def _org_device(account: Account, log: VerifiedLog, device: str | None) -> dict[str, object]:
    """The entry `device_assign_org` for `device` (an active org device of the verified log, a platform device of the
    log or a certified platform candidate; without `device` the first candidate not yet assigned to the org)."""
    state = log.state
    member = None if device is None else state.member(device)
    if member is not None and member.kind == DEVICE and member.platform_seq is None:
        return {"type": "device_assign_org", "device": member.id}
    platform = account.platform()
    if not platform.platform_access(state.org, state.private):
        raise PlatformError("hub_refused", reason="platform_access_denied")
    if member is not None and member.kind == DEVICE and member.platform_seq is not None:
        if not platform.valid(member.platform_seq):
            raise PlatformError("no_device")
        return {"type": "device_assign_org", "device": member.id, "platform_seq": member.platform_seq}
    for item in _candidates(account, state.default_wg):
        found = _certified(platform, item)
        if found is None or state.org_assigned(found[0]) or device not in (None, found[0]):
            continue
        return {"type": "device_assign_org", "device": found[0], "platform_seq": found[1]}
    raise PlatformError("no_device")


def device_assign_org(account: Account, org: str, device: str | None) -> dict[str, Any]:
    """Assign a device to the whole organization (`device_assign_org`, ADR-075 section 5): the batch wraps the current
    `OK` and every `WK` the admin holds, then the admin's own `CK`; the other keys reach the device by catch-up. The
    device can read every workgroup of the organization, present and future."""
    if device is not None and not is_uuid7(device):
        raise PlatformError("invalid_argument")
    log = _admin_log(account, org)
    if device is not None and log.state.org_assigned(device):
        raise PlatformError("invalid_argument", reason="already_assigned")
    entry = _org_device(account, log, device)
    built = _append(account, org, [entry], held_only=True)
    chosen = str(entry["device"])
    state = built.log.state
    before = built.log.states[built.expected_seq - 1]
    wrapped = {(str(w["scope"]), str(w["scope_id"])) for w in built.wraps if w["recipient_id"] == chosen}
    missing = [
        {"scope": scope, "scope_id": scope_id}
        for scope, scope_id in state.readable_scopes(chosen)
        if not before.can_read(chosen, scope, scope_id) and (scope, scope_id) not in wrapped
    ]
    cred = _cred_wrap(account, chosen, state.principals[chosen].kem)
    return {
        "org_id": org,
        "device_id": chosen,
        "seq": built.log.head.seq,
        "cred_wrap": cred,
        "keys_pending": missing,
    }


def device_unassign_org(account: Account, org: str, device: str) -> dict[str, Any]:
    """End the assignment to the whole organization (`device_unassign_org`) with the rotations it owes: every
    workgroup the device can no longer read and the org scope when nothing is left (one atomic batch). `joins_again`:
    a platform device that joined by itself joins again while the org has platform access (ADR-471); `member remove`
    (unpair) keeps it out."""
    if not is_uuid7(device):
        raise PlatformError("invalid_argument")
    state = _admin_log(account, org).state
    if not state.org_assigned(device):
        raise PlatformError("invalid_argument", reason="not_assigned")
    found = state.member(device)
    joins_again = found is not None and found.self_joined
    built = _append(account, org, [{"type": "device_unassign_org", "device": device}])
    rotated = [
        {"scope": body["scope"], "scope_id": body["scope_id"], "epoch": body["epoch"]}
        for body in (cast(dict[str, object], entry["body"]) for entry in built.entries)
        if body["type"] == "rotate"
    ]
    head = built.log.head.seq
    return {"org_id": org, "device_id": device, "seq": head, "rotated": rotated, "joins_again": joins_again}


# --- placement (ADR-075 section 6) ---


def _shown_placement(answer: dict[str, Any], name: str = "placement") -> dict[str, Any] | None:
    placement = answer.get(name)
    if placement is not None and not isinstance(placement, dict):
        raise unverified("response_invalid")
    return None if placement is None else {"device_id": placement.get("device_id"), "vm_id": placement.get("vm_id")}


def wg_placement(
    account: Account, wg: str, auto: bool, *, vm_per_task: bool | None = None, session_vm_cpus: object = None
) -> dict[str, Any]:
    """The workgroup's placement: shown without options; `--auto` clears a default device stored before rule E-78
    (the hub never applies one any more and refuses a new one, `placement_forbidden`); `--vm-per-task on|off` marks a
    test workgroup whose every task runs in a fresh VM of its own (ADR-112), which clears such a default as well.
    Printed with the hub's `effective_placement` (always null now) and `default_stale` (KONZEPT E-58: the hub
    decides). `--session-vm-cpus N` changes the size of the workgroup's session VM (ADR-1085 D5, admins of the
    organization; one of the sizes on offer, else `vm_size_invalid` before anything is sent); `session_vm_cpus` shows
    the hub's value, null from an older hub."""
    if not is_uuid7(wg):
        raise PlatformError("invalid_argument")
    target = f"/v1/workgroups/{segment(wg)}/placement"
    extra: dict[str, object] = {} if vm_per_task is None else {"vm_per_task": vm_per_task}
    if session_vm_cpus is not None:
        extra["session_vm_cpus"] = vmsize.cpus_of(session_vm_cpus)
    if not auto and not extra:
        answer = account.call("GET", target)
    else:
        answer = account.call("PUT", target, {"device_id": None, "vm_id": None, **extra})
    return {
        "wg_id": wg,
        "placement": _shown_placement(answer),
        "effective_placement": _shown_placement(answer, "effective_placement"),
        "default_stale": answer.get("default_stale") is True,
        "vm_per_task": answer.get("vm_per_task") is True,
        "session_vm_cpus": answer.get("session_vm_cpus") if type(answer.get("session_vm_cpus")) is int else None,
    }


LOGS_PAGE = 50
"""The log queries of one page of `wg logs` (the web's page as well)."""


def wg_logs(
    account: Account, wg: str, enabled: bool | None, before: str | None = None, limit: int | None = None
) -> dict[str, Any]:
    """The workgroup's release for production logs (ADR-775 section 3): shown without `--on`/`--off` with a page of
    the log queries of its sessions, newest first (`GET /v1/workgroups/{wg}/logs`: `limit` rows, default
    `LOGS_PAGE`, and `--before <next_before>` of the previous page for the older ones, as the web's "Load more"),
    switched on or off with `--on`/`--off` (`PUT`, an admin of the organization; no page options)."""
    if not is_uuid7(wg):
        raise PlatformError("invalid_argument")
    target = f"/v1/workgroups/{segment(wg)}/logs"
    if enabled is not None:
        if before is not None or limit is not None:
            raise PlatformError("invalid_argument")
        return {"wg_id": wg, **account.call("PUT", target, {"enabled": enabled})}
    page: dict[str, str | int] = {"limit": LOGS_PAGE if limit is None else limit}
    if before is not None:
        page["before"] = before
    return {"wg_id": wg, **account.call("GET", f"{target}?{urlencode(page)}")}


AGENT_DEFAULT_FIELDS = ("agent_default", "agent_combinations")


def wg_agent_default(
    account: Account,
    wg: str,
    *,
    program: str | None = None,
    family: str | None = None,
    access: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """The default combination of agent program, provider family, access kind and model that new tasks of the
    workgroup take (ADR-1027): shown from `GET /v1/workgroups/{wg}` (`agent_default` and the allowed
    `agent_combinations`; `hub_refused` with `multi_agent_off` from a hub that has the feature off and answers
    neither), or - with
    `program`, `family` and `access`, all three - set by `PUT /v1/workgroups/{wg}/agent-default` (an admin of the
    organization; `model` optional, none: the program's default). The hub checks the combination against its one
    table; the tool holds no copy of it."""
    if not is_uuid7(wg):
        raise PlatformError("invalid_argument")
    named = (program, family, access)
    if any(value is not None for value in named) or model is not None:
        if any(value is None for value in named):
            raise PlatformError("invalid_argument")
        body = {"agent_program": program, "provider_family": family, "access_kind": access, "model_id": model}
        return {"wg_id": wg, **account.call("PUT", f"/v1/workgroups/{segment(wg)}/agent-default", body)}
    found = account.call("GET", f"/v1/workgroups/{segment(wg)}")
    if any(name not in found for name in AGENT_DEFAULT_FIELDS):
        raise PlatformError("hub_refused", reason="multi_agent_off")
    return {"wg_id": wg, **{name: found[name] for name in AGENT_DEFAULT_FIELDS}}


def _cred_wrap(account: Account, device: str, kem: str) -> bool:
    """Wrap the user's current `CK` for the newly assigned device (W2), `POST /v1/wraps`. The assignment stands without
    it, so a missing key or a refused wrap is named in `refused` (`org catch-up` makes it up)."""
    try:
        epoch, key = account.cred_key()
    except PlatformError as error:
        refusals.refuse("cred_wrap", error, device_id=device)
        print("agent-platform: no verified credential key to share with the device", file=sys.stderr)
        return False
    record = make_wrap(account.signer, WrapSlot(CRED, account.user_id, epoch, device), b64u_decode(kem, 32), key)
    try:
        account.call("POST", "/v1/wraps", {"wraps": [record]})
    except PlatformError as error:
        refusals.refuse("cred_wrap", error, device_id=device)
        return False
    return True
