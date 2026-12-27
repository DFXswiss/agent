"""Devices of an org (11-agent-access.md section 8.4; 06-web.md section 7.3; 03-api.md sections 4.2, 4.5, 4.6.2;
04-crypto.md sections 4.6, 5.7-5.10; twin of the web client's `org/devices.ts` and `org/invites.ts`).

- `device list`: every active device member of the verified log (newest first) with its kind, the workgroups it is
  assigned to and, for platform devices, whether the verified platform log still certifies it; labels from the newest
  verified `device.profile` of the org scope, `organization` when the verified log assigns it to the whole
  organization (`device_assign_org`, ADR-075 section 5); the hub's list (`GET /v1/orgs/{org}/devices`) only adds
  presence, version, capacity (with its counters and limits and the hub's figures of it: `capacity_low` with its
  reasons, `memory_use`, `session_limit`), the device's `load` (ADR-819: its load score in percent with the CPU and
  RAM use it was computed from, the hub's time of the measurement and whether it is fresh; null for a device that
  never reported one), the device's VMs with workgroup and sessions and the
  hardware name its runner proposed (`name_hint`), the host name of a platform device (`host_name`, ADR-3033) and, for
  a platform device, `serves` (ADR-471: the organizations it
  serves, whether it joined this one by itself, its sessions and VMs) and `runner_version` (KONZEPT E-89: the running
  and the expected runner version, `below_minimum_version` for a device the hub gives no work) and `start_failures`
  (rule E-78 point 6: the starts that failed there in the hub's window, `failing` when they take it out of the
  placement), and a device the log
  does not know is not shown. For an admin a
  device without a label gets "<host name> · <hardware>" (or the one known) as its label once, and one whose verified
  label is only its hardware name gets that once, without a question (`label_unnamed`, `named`). A device
  whose hub row carries a retirement mark (`retired`, ADR-1006) is in no row; an admin gets each retired org device
  still in the log under `retired` with the `member remove` that takes it out (`next`).
- `device unassign`: `device_unassign` plus the rotation of R (`membership.submit`), then the credential-key check;
  with `--org` instead of `--wg` the end of an assignment to the whole organization (`device_unassign_org`, ADR-075).
- `device rename`: a new `device.profile` event (org scope, `ref` = device) sealed with the current org key.
- `device invite`: what the device screen does to add an org device: an `invite` entry of kind `device` for the chosen
  workgroups with the sealed package (the org key and the keys of those workgroups), `POST /v1/orgs/{org}/invites`; the
  code is printed once with the enrollment command `agent-runner enroll --hub <origin> --code <code>`, which the
  device's owner runs on the device.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from agent_platform import credkey, deviceretire, membership
from agent_platform.account import Account, unverified
from agent_platform.batch import build_batch
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import post_event, seal
from agent_platform.hub import segment
from agent_platform.orgs import EXPIRY_HOURS_MAX, crypto_refusal, device_unassign_org, find_org, now_text, with_retry
from agent_platform.reader import VERIFIED, Settled, scope_events, settle
from agent_runner.crypto import invite as invite_format
from agent_runner.crypto.encoding import b64u_encode, format_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import DEVICE, ORG, WG, OrgState
from agent_runner.crypto.log.verify import VerifiedLog

DEVICE_PROFILE = "device.profile"
LABEL_MAX = 100
DEVICE_EXPIRY_HOURS = 24
HUB_FIELDS = (
    "online",
    "last_seen_at",
    "agent_version",
    "capacity",
    "capacity_low",
    "capacity_reasons",
    "memory_use",
    "load",
    "session_limit",
    "state",
    "vms",
)
"""What the device list prints of the hub's row: presence, version, the reported capacity with the hub's figures of it
(what is short, `capacity_reasons`, as the web's device card names it, the memory use, the session limit per VM;
03-api.md section 4.5), the device's load (`load`: `score_pct`, `cpu_pct`, `memory_pct`, `measured_at` and `fresh` -
the hub judges the age, the tool does not), state and VMs."""


def device_label(text: str) -> str:
    label = text.strip()
    if not 1 <= len(label) <= LABEL_MAX or "\r" in label or "\n" in label:
        raise PlatformError("invalid_argument")
    return label


def labels(account: Account, org: str) -> dict[str, str]:
    """Device ID -> label from the verified `device.profile` events (the newest by position wins)."""
    found: dict[str, str] = {}
    ring = account.keys(org)
    settled = [settle(account, org, item, ring) for item in scope_events(account, org, {"kinds": DEVICE_PROFILE})]
    for event in sorted(settled, key=lambda item: item.seq):
        body = event.body
        if event.status == VERIFIED and isinstance(body, dict) and isinstance(body.get("label"), str):
            found[str(event.header["ref"])] = body["label"]
    return found


def labelled(account: Account, org: str) -> frozenset[str] | None:
    """The devices that have any `device.profile` event, whatever its status (verified, unverifiable, not yet
    readable): taken from the unchecked header (`ref`) of every stored event of the kind, all pages. None when an event
    of the answer names no device in its header (it could be any device's label: then no device counts as unnamed)."""
    found = set()
    for item in scope_events(account, org, {"kinds": DEVICE_PROFILE}):
        event = item.get("event") if isinstance(item, dict) else None
        header = event.get("header") if isinstance(event, dict) else None
        if not isinstance(header, dict) or header.get("kind") != DEVICE_PROFILE:
            return None
        ref = header.get("ref")
        if not isinstance(ref, str) or not ref:
            return None
        found.add(ref)
    return frozenset(found)


def name_hint(value: object) -> str | None:
    """A proposal of the hub's list (`name_hint`) that is a valid label, else None."""
    if not isinstance(value, str):
        return None
    try:
        return device_label(value)
    except PlatformError:
        return None


def host_name(value: object) -> str | None:
    """A host name of the hub's list (`host_name`, ADR-3033) that is one label (a valid label without white space or
    dot, not `localhost`), else None; twin of the web client's `hostName`."""
    name = name_hint(value)
    if name is None or name.lower() == "localhost" or any(char.isspace() or char == "." for char in name):
        return None
    return name


def is_host_hint(host: str | None, hint: str | None) -> bool:
    """Whether the hardware name is no hardware but the host name itself: a computer without a model proposes its host
    name (`agent_runner.hardware`), equal but for case and surrounding space, or the full host name whose first label it
    is; twin of the web client's `isHostHint`."""
    if host is None or hint is None:
        return False
    name = hint.strip().lower()
    return not any(char.isspace() for char in name) and name.split(".")[0] == host.strip().lower()


def proposed_label(host: str | None, hint: str | None, fallback: bool = True) -> str | None:
    """The label an admin writes for a device (ADR-3033): "<host name> · <hardware>", or the one of them that is known,
    the host name alone when the hardware name is the host name (`is_host_hint`); None when neither is known, or when
    the two together exceed `LABEL_MAX` (then the hardware name alone when `fallback`); twin of the web client's
    `proposedLabel`."""
    if host is None:
        return hint
    if hint is None or is_host_hint(host, hint):
        return host
    both = f"{host} · {hint}"
    return both if len(both) <= LABEL_MAX else hint if fallback else None


def _label_of(event: Settled, ref: str) -> str | None:
    """The label of a verified `device.profile` of `ref`, else None."""
    body = event.body
    if event.status != VERIFIED or event.header.get("ref") != ref or not isinstance(body, dict):
        return None
    label = body.get("label")
    return label if isinstance(label, str) else None


def newest_labels(account: Account, org: str) -> dict[str, str | None]:
    """Device ID -> the label of its newest `device.profile` event by position (the unchecked header's `ref`), None
    when that event is not verified (unverifiable, not yet readable) or holds no label."""
    ring = account.keys(org)
    newest: dict[str, Settled] = {}
    for item in scope_events(account, org, {"kinds": DEVICE_PROFILE}):
        event = settle(account, org, item, ring)
        ref = event.raw.get("ref")
        if isinstance(ref, str) and (ref not in newest or newest[ref].seq < event.seq):
            newest[ref] = event
    return {ref: _label_of(event, ref) for ref, event in newest.items()}


def _hub_row(row: dict[str, Any]) -> dict[str, Any]:
    hint = name_hint(row.get("name_hint"))
    host = host_name(row.get("host_name"))
    serves = row.get("serves")
    version = row.get("runner_version")
    failures = row.get("start_failures")
    return {
        **{key: row.get(key) for key in HUB_FIELDS},
        **({} if hint is None else {"name_hint": hint}),
        # ADR-3033: the host name of a platform device (the hub sends none for an org device or while it knows none)
        **({} if host is None else {"host_name": host}),
        # ADR-471: a platform device's organizations served, whether it joined this one by itself, its load
        **({"serves": serves} if isinstance(serves, dict) else {}),
        # KONZEPT E-89: the running and the expected runner version, `below_minimum_version` gets no work (the hub
        # judges it; an older hub does not send it)
        **({"runner_version": version} if isinstance(version, dict) else {}),
        # rule E-78 point 6, task 01a29cae: the starts that failed there and whether the hub takes the device out of
        # the placement for them (`failing`; the hub judges it, an older hub does not send it)
        **({"start_failures": failures} if isinstance(failures, dict) else {}),
    }


def _hub_rows(account: Account, org: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, str]]]:
    """The hub's rows by device and the retirement marks of the retired devices among them."""
    rows = deviceretire.org_rows(account, org)
    marks = {str(row["device_id"]): deviceretire.retirement(row) for row in rows}
    retired = {device: mark for device, mark in marks.items() if mark is not None}
    return {str(row["device_id"]): _hub_row(row) for row in rows}, retired


def _order(state: OrgState) -> list[str]:
    return sorted(state.workgroups, key=lambda wg: (wg != state.default_wg, wg))


def device_rows(account: Account, org: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The device rows of the org's list and its retired org devices (ADR-1006 C6, C10): a device of the verified log
    whose hub row carries a retirement mark is in no row; a retired org device still in the log is named with its
    mark and the removal an admin owes (`next`). A retired platform device is only left out: the platform root's
    decertification takes it out of the org's log by itself (C9)."""
    state = account.org_log(org).state
    platform = account.platform() if account.platform_root else None
    excluded = frozenset() if platform is None else platform.excluded(state)
    hub, marks = _hub_rows(account, org)
    names = labels(account, org)
    members = sorted(
        (p for p in state.principals.values() if p.kind == DEVICE and p.active),
        key=lambda p: (-p.joined_seq, p.id),
    )
    devices = [p for p in members if p.id not in marks]
    retired = [
        {"device_id": p.id, "retired": marks[p.id], "next": deviceretire.remove_command(org, p.id)}
        for p in members
        if p.id in marks and p.platform_seq is None
    ]
    return [
        {
            "device_id": p.id,
            "label": names.get(p.id),
            "kind": "org" if p.platform_seq is None else "platform",
            "platform_seq": p.platform_seq,
            "decertified": p.id in excluded,
            "workgroups": [wg for wg in _order(state) if state.assigned(p.id, wg)],
            "organization": state.org_assigned(p.id),
            "hub": hub.get(p.id),
        }
        for p in devices
    ], retired


def _proposal(row: dict[str, Any], known: frozenset[str], newest: Callable[[], dict[str, str | None]]) -> str | None:
    """The label `label_unnamed` writes for `row`, judged by `known` (`labelled`) and, for a labelled device, the
    newest labels (`newest_labels`, read only then); None when it writes none."""
    hub = row["hub"] or {}
    hint, host = hub.get("name_hint"), hub.get("host_name")
    if row["device_id"] not in known:
        return None if row["label"] is not None else proposed_label(host, hint)
    # a hardware name that is the host name itself (a computer without a model) is no hardware to add to
    if host is None or hint is None or row["label"] != hint or is_host_hint(host, hint):
        return None
    return proposed_label(host, hint, fallback=False) if newest().get(row["device_id"]) == hint else None


def label_unnamed(account: Account, org: str, rows: list[dict[str, Any]]) -> list[str]:
    """An admin names every device without a label once by what its runner names (ADR-3033): "<host name> ·
    <hardware>" (`proposed_label`), the hardware name alone while the hub knows no host name: a `device.profile` sealed
    and signed like `device rename`, without a question. A label is never replaced: a device with any
    `device.profile` event counts as labelled, also one that cannot be verified (`labelled`). The one exception: a
    device whose newest `device.profile` is verified and names exactly its hardware name (an earlier proposal) is
    relabelled once to "<host name> · <hardware>" when the hub knows its host name (`newest_labels`, read only when
    such a device is listed), never when that hardware name is the host name itself (`is_host_hint`); the new label no
    longer equals the hardware name. A label a person sets between that read and the write is never replaced either:
    directly before each write the labels are read again and the label is written only when the fresh read gives the
    same one (`_proposal`). A write that fails (no current org key,
    a refusal) is left for the next list. The devices named; twin of the web client's `labelUnnamedDevices`."""
    if not account.org_log(org).state.is_admin(account.user_id):
        return []
    known = labelled(account, org)
    if known is None:
        return []
    newest: dict[str, str | None] | None = None

    def read_newest() -> dict[str, str | None]:
        nonlocal newest
        newest = newest_labels(account, org) if newest is None else newest
        return newest

    named = []
    for row in rows:
        name = _proposal(row, known, read_newest)
        if name is None:
            continue
        fresh = labelled(account, org)
        if fresh is None or _proposal(row, fresh, lambda: newest_labels(account, org)) != name:
            continue
        try:
            device_rename(account, row["device_id"], name, org)
        except PlatformError:
            continue
        row["label"] = name
        named.append(row["device_id"])
    return named


def _org_devices(account: Account, org: str) -> dict[str, Any]:
    rows, retired = device_rows(account, org)
    named = label_unnamed(account, org, rows)
    # the retired org devices only for an admin, who alone can remove them (ADR-1006 C10)
    owed = retired if retired and account.org_log(org).state.is_admin(account.user_id) else []
    return {
        "org_id": org,
        "devices": rows,
        **({"named": named} if named else {}),
        **({"retired": owed} if owed else {}),
    }


def device_list(account: Account, org: str | None) -> dict[str, Any]:
    orgs = [org] if org is not None else [str(item["org_id"]) for item in account.me().get("orgs", [])]
    return {"orgs": [_org_devices(account, found) for found in orgs]}


# --- unassign ---


def unassign_plan(device: str, wg: str) -> membership.Planner:
    def plan(log: VerifiedLog, me: str) -> membership.Fields | None:
        state = log.state
        membership.require_admin(state, me)
        if not state.assigned(device, wg):
            return None
        return [{"type": "device_unassign", "device": device, "wg": wg}]

    return plan


def device_unassign(account: Account, wg: str, device: str) -> dict[str, Any]:
    org = find_org(account, membership.require_id(wg))
    built = membership.submit(account, org, unassign_plan(membership.require_id(device), wg))
    return {**membership.changed(account, org, built, credentials=True), "wg_id": wg, "device_id": device}


def unassign_org(account: Account, org: str, device: str) -> dict[str, Any]:
    """`device_unassign_org` with the rotations it owes (one batch), then the follow-ups of a removal: the pending
    rotation and the credential-key check (the device held the credential keys of the members, ADR-075 section 5)."""
    result = device_unassign_org(account, org, device)
    result["pending_rotation"] = membership.follow_up(lambda: membership.rotate_pending(account, org))
    result["credentials"] = membership.follow_up(lambda: credkey.rotate_if_owed(account))
    return result


# --- rename ---


def _device_org(account: Account, device: str) -> str:
    found = [
        str(item["org_id"])
        for item in account.me().get("orgs", [])
        if getattr(account.org_log(str(item["org_id"])).state.member(device), "kind", None) == DEVICE
    ]
    if len(found) != 1:
        raise PlatformError("not_found") if not found else PlatformError("invalid_argument", reason="org_ambiguous")
    return found[0]


def device_rename(account: Account, device: str, name: str, org: str | None) -> dict[str, Any]:
    label = device_label(name)
    org = org if org is not None else _device_org(account, membership.require_id(device))
    log = account.org_log(org)
    state = log.state
    membership.require_admin(state, account.user_id)
    if getattr(state.member(device), "kind", None) != DEVICE:
        raise PlatformError("not_found")
    event = seal(account, org, (ORG, org), DEVICE_PROFILE, {"label": label}, ref=device)
    return {"org_id": org, "device_id": device, "label": label, "scope_seq": post_event(account, event)}


# --- invite ---


def device_invite(account: Account, org: str, wgs: list[str], hours: int) -> dict[str, Any]:
    """An org device invitation for `wgs` (the device screen's "add device"); the code is printed once."""
    chosen = sorted({membership.require_id(wg) for wg in wgs})
    if not chosen or not 1 <= hours <= EXPIRY_HOURS_MAX:
        raise PlatformError("invalid_argument")
    code = invite_format.generate_code()
    secrets = invite_format.invite_secrets(code)

    def attempt() -> dict[str, Any]:
        log = account.org_log(org)
        state = log.state
        membership.require_admin(state, account.user_id)
        if not all(state.writable(wg) for wg in chosen):
            raise PlatformError("invalid_argument")
        ring = account.keys(org)
        keys = []
        for scope, scope_id in [(ORG, org), *((WG, wg) for wg in chosen)]:
            epoch = state.epoch(scope, scope_id)
            key = ring.get((scope, scope_id, epoch))
            if key is None:
                raise PlatformError("hub_refused", reason="epoch_stale")
            keys.append({"scope": scope, "scope_id": scope_id, "epoch": epoch, "key": b64u_encode(key)})
        expires = format_time(datetime.now(UTC) + timedelta(hours=hours))
        fields: dict[str, object] = {
            "type": "invite",
            "invite_id": secrets.invite_id,
            "pk_inv": secrets.pk_inv,
            "kind": "device",
            "wgs": dict.fromkeys(chosen, "device"),
            "expires": expires,
        }
        try:
            built = build_batch(
                log, org=org, author=account.actor, identity=account.signer, fields=[fields], ts=now_text(), held={}
            )
        except CryptoError as error:
            raise crypto_refusal(error) from None
        names = account.names(org)
        package = {
            "org": org,
            "org_name": names.org or "",
            "wg_names": {wg: names.workgroups.get(wg, "") for wg in chosen},
            "founder": state.founder,
            "head": built.log.head.to_json(),
            "keys": keys,
            "hub_key": dict(cast(dict[str, Any], account.state["hub_key"])),
            "v": 1,
        }
        sealed = invite_format.seal_package(secrets, package)
        answer = account.call(
            "POST", f"/v1/orgs/{segment(org)}/invites", {"entry": built.entries[0], "package_ct": sealed}
        )
        if answer.get("invite_id") != secrets.invite_id or answer.get("seq") != built.log.head.seq:
            raise unverified("response_invalid")
        account.remember(org, built.log)
        return {"org_id": org, "invite_id": secrets.invite_id, "expires": expires, "seq": built.log.head.seq}

    result = with_retry(account, org, attempt)
    text = invite_format.format_code(code)
    return {
        **result,
        "wgs": chosen,
        "code": text,
        "enroll_command": f"agent-runner enroll --hub {account.origin} --code {text}",
        "secret_fields": ["code", "enroll_command"],
    }


# --- command line ---


def _list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return device_list(account, args.org)


def _unassign(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    if args.org is not None:
        return unassign_org(account, args.org, args.device)
    return device_unassign(account, args.wg, args.device)


def _rename(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return device_rename(account, args.device, args.name, args.org)


def _invite(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return device_invite(account, args.org, args.wg, args.expires_hours)


def register(tree: Tree) -> None:
    group = tree.group("device", "execution devices")
    sub = tree.command(
        group,
        "list",
        _list,
        "devices of the organizations (verified log, labels, presence)",
        example="agent-platform device list [--org <org_id>]",
        words="geräte rechner computer online anwesenheit devices machines presence",
        trim="first",
    )
    sub.add_argument("--org")
    sub = tree.command(
        group,
        "unassign",
        _unassign,
        "take a device off a workgroup or the organization (rotates the keys)",
        writes=True,
        example="agent-platform device unassign --wg <wg_id> --device <device_id>",
        words="abziehen gerät entziehen trennen arbeitsgruppe organisation detach remove machine organization",
    )
    target = sub.add_mutually_exclusive_group(required=True)
    target.add_argument("--wg", help="end the assignment to this workgroup")
    target.add_argument("--org", help="end the assignment to the whole organization")
    sub.add_argument("--device", required=True)
    sub = tree.command(
        group,
        "rename",
        _rename,
        "set a device's label (device.profile)",
        writes=True,
        example='agent-platform device rename --device <device_id> --name "Mac mini"',
        words="beschriften umbenennen gerät name bezeichnung label",
    )
    sub.add_argument("--device", required=True)
    sub.add_argument("--name", required=True)
    sub.add_argument("--org", help="the organization (default: the only one the device belongs to)")
    sub = tree.command(
        group,
        "invite",
        _invite,
        "invite an org device (prints the enrollment code once)",
        writes=True,
        example="agent-platform device invite --org <org_id> --wg <wg_id>",
        words="einbinden eigener rechner gerät einrichten hinzufügen enroll own computer add machine code",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--wg", action="append", default=[], help="workgroup to assign, repeatable")
    sub.add_argument("--expires-hours", type=int, default=DEVICE_EXPIRY_HOURS)
