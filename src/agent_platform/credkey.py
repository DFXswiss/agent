"""Rotation of the user's credential key `CK` (11-agent-access.md section 8.4; 04-crypto.md sections 4.4, 5.10, 6.3;
03-api.md section 4.8; twin of the web client's job 5, `jobs/credential-rewrap.ts`, and `credentials/records.ts`).

A device is entitled to `CK` while it is an active device assigned to a workgroup in which the user has access
(`cred_readers` over the verified logs of the user's orgs, decertified platform devices excluded). A rotation is owed
when a device lost that eligibility:

- `credential_losses`: replaying the verified logs, a device that read `CK` before an entry and not after it, and that
  no log entitles now, lost it at the entry's signed `ts`; a decertified platform device at its newest
  `device_decertify`;
- `removal_losses`: devices entitled only through a log the run holds for an org that `GET /v1/me` no longer lists
  (the org the user just left), lost now;
- `holder_losses`: devices that `GET /v1/me` names as holders of the current `CK` (`cred_holders`, counted only when
  its epoch is the newest own `CK`) and that no verified log entitles, lost now.

An org whose log the hub served but that does not verify (`LogUnverifiable`) entitles nobody, like the web's blocked
org. An org whose log the hub refuses (any other `hub_refused`, e.g. a `403` or `500`) has no verdict yet, like an org
the web is still verifying: the check waits (`not_owed` with `reason: org_log_unavailable` and the `orgs`; `--force`
fails with the refusal), so a flaky or malicious hub cannot make the tool rotate `CK` away from entitled devices or
delete their records.

It is owed when the newest epoch the tool opens was wrapped only by another agent of the user (an active one that
rotated: nothing new is sealed under it, ADR-082 section 9.5), and for a loss not clearly older than the start of the
current epoch (`SKEW` margin; unknown or future: owed). An epoch a former agent of the user wrapped opens records only
when it is not above the newest one the user, the actor or an active agent of the user wrapped (`Account.cred_epochs`,
ADR-082 section 9.15), so it is never the newest one and owes nothing itself.
The start is the hub's `created_at` of the user's own self-wrap, which nothing signs: like the web client
(`spec-deviations.md`, 06 §11 job 5), a hub that dates the self-wrap after a loss makes the loss look handled and so
withholds a rotation the logs owe, as it can by refusing the rotation request; it cannot make the
new key reach a device the verified logs do not entitle. A loss is handled once: like the browser per sign-in, the tool
keeps the keys of the losses a rotation handled with its pairing (`handled_losses` in `state.json`, the newest
`HANDLED_MAX`), so the checks around every writing command (`upkeep`) do not rotate again for the same loss.

A rotation another client made settles a loss within the margin too, by what the margin asks: whether the device can
read the newest epoch (`unsettled`, ADR-5858). `cred_holders` names every recipient of that epoch's wraps and the hub
deletes none of them, so a device that is not among them never got the key. Only with holders of exactly the newest
epoch, not cut, and a known start that is not in the future; a loss later than `SKEW` after the start stays owed. So
the attempts end with the first epoch of any client that leaves the lost device out. A hub that leaves a device out of
the holders withholds a rotation, as it can by the start; no holders make a key reach a device. Nothing is remembered
of it: every check reads the holders again.

An automatic check (`rotate_if_owed`) never waits for the person. Where the hub asks for a confirmation, the body of
the refused rotation is kept for as long as the confirmation lives, and the next check sends it once the person
confirmed, if it would make the same rotation itself (`_confirmed`, `stepmemory`). `credentials rotate` waits for the
decision and looks at no memory.

`--force` rotates without a loss. The rotation's own new epoch (or another client's) raises the bound above an epoch a
former agent wrapped, so that one opens again for what is still sealed under it; neither the further steps nor
`follow_replacements` re-sign a record under it, because they re-sign only under an epoch the user, the actor or an
active agent wrapped to the actor (`Account.vouched_epochs`, ADR-082 section 9.15).

The rotation: a fresh `CK_{e+1}`, wrapped for the user, the user's active agents and every device entitled now; every
record re-encrypted by the actor under it (same ID and kind, `version + 1`; a record of an agent of the user, also of
a revoked one, is re-signed, ADR-082 section 9.5), all in one `POST /v1/me/credentials/rotate`, under the epoch after
the newest one the tool knows (also one only a former agent wrapped above that bound). A record written by a device
that lost eligibility is deleted first (re-signing it would launder what that device wrote), and so is a record under
an epoch only a former agent wrapped above that bound (it opens for no reader; the result names it under `dropped`,
the person enters that credential again, ADR-082 section 9.15; while the log of one of the user's orgs is missing or
does not verify, every epoch above the bound is unjudged and the rotation waits, `cred_epoch_unjudged`); any other
record that cannot be opened (signature, epoch, body as `contracts/credentials/<kind>.json` allows, for a subscription
but for a field a later version added) blocks the rotation and nothing is deleted. A `409 version_conflict` is retried
once from the start. The primary `github` record is one of these records; the
user's further GitHub identities (ADR-078 section 1) are re-sealed right after the rotation
(`identities.rewrap_own`, same ID, `version + 1`; the result names `github_resealed` when it re-sealed some and
`github_rewrap_error` with the hub's code when it failed, which `github rewrap` or the next rotation repeats). The
further subscriptions (ADR-090) and mailboxes (ADR-099) that a replaced agent of the user wrote last follow the same
way (`subscriptions.resign_replaced`, `mailboxes.resign_replaced`; `subscriptions_resealed`/`mailboxes_resealed`,
`subscriptions_rewrap_error`/`mailboxes_rewrap_error`), so a new pairing never orphans what the replaced agent wrote
(ADR-082 sections 9.5 and 9.14). Last, the user's personal vault items (ADR-904 decision 2) are sealed again under the
newest epoch (`vault.reseal_personal`, same ID, `version + 1`; `vault_resealed`/`vault_rewrap_error`). Another
client may have rotated first (the browser rotates when it confirms the pairing): `follow_replacements`, in the
checks around every writing command, runs the same steps once for every replaced agent of the user
(`resign.replaced_agents`) this pairing has not handled yet and keeps them in `state.json` (`resigned_for`; a
rotation that re-sealed everything keeps them too). These automatic steps re-sign for every replaced agent of the
user, also one a pairing on another computer replaced (ADR-082 section 9.14, "never orphan"); the person's own
`credentials rotate [--force]` does the same also for an agent handled before, and when no rotation happens (not
owed, or blocked) it still runs the further steps: the one-time repair of a record already affected. With no
replaced agent it still runs the vault step (`_reseal_vault`): the personal items another client's rotation (the
browser) left under an older epoch are sealed again; its answer names `vault_resealed` (also 0) or
`vault_rewrap_error`.
"""

from __future__ import annotations

import argparse
import contextlib
import secrets
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from agent_platform import identities, mailboxes, refusals, sublist, subscriptions, vault
from agent_platform.account import Account, CredEpochs, LogUnverifiable, needs_platform, unverified
from agent_platform.batch import make_wrap
from agent_platform.commands import Context, Tree
from agent_platform.credentials import KINDS, valid_body
from agent_platform.errors import PlatformError
from agent_platform.resign import SKEW, Resigner
from agent_platform.stepmemory import ROTATE
from agent_runner.crypto.credential import new_header, open_credential, seal_credential, verify_credential
from agent_runner.crypto.encoding import b64u_decode, body_json, format_time, parse_json, parse_time
from agent_runner.crypto.errors import CryptoError, fail
from agent_runner.crypto.log.platform import VerifiedPlatformLog
from agent_runner.crypto.log.state import DEVICE, OrgState
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.crypto.log.wraps import CRED, WrapSlot, cred_readers
from agent_runner.subscription_kinds import BY_KIND

HANDLED_MAX = 256
HOLDERS_MAX = 10_000
"""The most holders `GET /v1/me` names (the hub's `MAX_HOLDERS`): a list this long may be cut."""
FURTHER: tuple[tuple[str, Callable[[Account, Resigner], int]], ...] = (
    ("github", identities.rewrap_own),
    ("subscriptions", subscriptions.resign_replaced),
    ("mailboxes", mailboxes.resign_replaced),
    ("vault", vault.reseal_personal),
)
"""What follows a rotation, in this order: the further records of the user (module docstring)."""


class BodyInvalid(Exception):
    """A record body that `contracts/credentials/<kind>.json` does not allow (the web's `params_invalid`)."""


# --- losses ---


@dataclass(frozen=True)
class Loss:
    """A device's loss of eligibility: when, and the key that marks it handled (the web's `Loss`)."""

    at: datetime
    key: str


Losses = dict[str, Loss]


@dataclass(frozen=True)
class OwnKey:
    epoch: int
    key: bytes
    created_at: datetime | None
    sealable: bool = True
    """False for an epoch only another agent of the user wrapped (within the bound): new records are never sealed
    under it, the rotation replaces it."""


def _excluded(platform: VerifiedPlatformLog | None, states: Iterable[OrgState]) -> list[str]:
    return [] if platform is None else [device for state in states for device in platform.state.excluded(state)]


def credential_losses(logs: Sequence[VerifiedLog], platform: VerifiedPlatformLog | None, owner: str) -> Losses:
    """Devices that lost eligibility in the verified logs and are not entitled now, with the time of the loss."""
    states = [log.state for log in logs]
    now = cred_readers(states, owner, _excluded(platform, states))
    losses: Losses = {}

    def note(device: str, at: datetime) -> None:
        if device not in now and (device not in losses or at > losses[device].at):
            losses[device] = Loss(at, f"{device} {format_time(at)}")

    for log in logs:
        for seq in range(1, len(log.states)):
            after = cred_readers([log.states[seq]], owner)
            for device in cred_readers([log.states[seq - 1]], owner) - after:
                note(device, parse_time(cast(dict[str, object], log.entries[seq]["body"])["ts"]))
    bodies = [] if platform is None else [cast(dict[str, object], entry["body"]) for entry in platform.entries]
    # an excluded platform device: its certification ended with a `device_decertify`, the newest one counts
    for device in cred_readers(states, owner) - now:
        ends = [body for body in bodies if body["type"] == "device_decertify" and body["device"] == device]
        note(device, parse_time(ends[-1]["ts"]))
    return losses


def removal_losses(logs: Sequence[VerifiedLog], member: set[str], owner: str, now: datetime) -> Losses:
    """Devices entitled only through logs of orgs the user no longer belongs to (lost now)."""
    remaining = cred_readers([log.state for log in logs if log.state.org in member], owner)
    return {
        device: Loss(now, f"{device} left {log.state.org}")
        for log in logs
        if log.state.org not in member
        for device in cred_readers([log.state], owner)
        if device != owner and device not in remaining
    }


def holder_losses(
    states: Sequence[OrgState], platform: VerifiedPlatformLog | None, holders: Sequence[str], owner: str, now: datetime
) -> Losses:
    """Holders of the current `CK` that no verified log of an org the user belongs to entitles (lost now)."""
    readers = cred_readers(states, owner, _excluded(platform, states))
    return {device: Loss(now, f"{device} holds") for device in holders if device != owner and device not in readers}


def rotation_owed(losses: Iterable[Loss], start: datetime | None, now: datetime, handled: Collection[str] = ()) -> bool:
    """A loss not handled yet and not clearly older than the start of the current epoch; an unknown or future start
    fails closed."""
    pending = [loss for loss in losses if loss.key not in handled]
    if not pending:
        return False
    if start is None or start > now + SKEW:
        return True
    return any(loss.at >= start - SKEW for loss in pending)


def unsettled(
    groups: Sequence[Losses], latest: OwnKey, holders: tuple[int, list[str]] | None, now: datetime
) -> list[Losses]:
    """`groups` without the losses the newest epoch settled although they lie within `SKEW` of its start: the device is
    not among the holders of that epoch (module docstring). Holders that are missing, of another epoch or cut at
    `HOLDERS_MAX`, and an unknown or future start, settle nothing."""
    start = latest.created_at
    if start is None or start > now + SKEW:
        return list(groups)
    if holders is None or holders[0] != latest.epoch or len(holders[1]) >= HOLDERS_MAX:
        return list(groups)
    held = set(holders[1])
    return [
        {device: loss for device, loss in found.items() if device in held or loss.at > start + SKEW} for found in groups
    ]


def handled_losses(account: Account) -> list[str]:
    """The keys of the losses a rotation of this pairing handled (`state.json`, `handled_losses`)."""
    found = account.state.get("handled_losses")
    return [key for key in found if isinstance(key, str)] if isinstance(found, list) else []


def remember_handled(account: Account, losses: Iterable[Loss]) -> None:
    """Keep the handled losses (the newest `HANDLED_MAX`) so that later checks do not rotate again for them."""
    known = handled_losses(account)
    keys = [*known, *(loss.key for loss in losses if loss.key not in known)][-HANDLED_MAX:]
    account.state["handled_losses"] = keys
    account.home.save(account.state)


def own_keys(account: Account, epochs: Mapping[int, tuple[bytes, bool]] | None = None) -> list[OwnKey]:
    """The user's verified `CK` epochs (`epochs`, else `Account.cred_epochs`), newest first, with the hub's
    `created_at` of the wrap to the actor."""
    epochs = account.cred_epochs() if epochs is None else epochs
    keys = {epoch: key for epoch, (key, _sealable) in epochs.items()}
    created: dict[int, datetime | None] = {}
    for item in account.wraps():
        epoch = item.get("epoch")
        own = (item.get("scope"), item.get("scope_id"), item.get("recipient_id"))
        mine = own == (CRED, account.user_id, account.actor) and item.get("wrapped_by") in (
            account.user_id,
            account.actor,
        )
        if not mine or epoch not in keys or epoch in created:
            continue
        try:
            created[cast(int, epoch)] = parse_time(item.get("created_at"))
        except CryptoError:
            created[cast(int, epoch)] = None
    return [
        OwnKey(epoch, epochs[epoch][0], created.get(epoch), epochs[epoch][1]) for epoch in sorted(keys, reverse=True)
    ]


def _holders(me: Mapping[str, Any]) -> tuple[int, list[str]] | None:
    found = me.get("cred_holders")
    if not isinstance(found, dict):
        return None
    epoch, devices = found.get("epoch"), found.get("devices")
    if not isinstance(epoch, int) or not isinstance(devices, list) or not all(isinstance(d, str) for d in devices):
        return None
    return epoch, devices


# --- records ---


def _listed(account: Account) -> list[str]:
    answer = account.call("GET", "/v1/me/credentials")
    items = answer.get("credentials")
    if not isinstance(items, list) or not all(isinstance(i, dict) and i.get("kind") in KINDS for i in items):
        raise unverified("response_invalid")
    return sorted({str(item["kind"]) for item in items}, key=KINDS.index)


def _fetch(account: Account, kind: str) -> dict[str, Any] | None:
    try:
        answer = account.call("GET", f"/v1/me/credentials/{kind}")
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            return None
        raise
    record = answer.get("record")
    return record if isinstance(record, dict) else None


def device_key(
    account: Account, states: Sequence[OrgState], platform: VerifiedPlatformLog | None, author: str
) -> bytes:
    """The signing key of a device the verified logs entitle to the user's `CK` now (`requests/client.ts`
    `deviceKeys`); `author_not_writer` otherwise."""
    for state in states:
        found = state.member(author)
        if getattr(found, "kind", None) == DEVICE and author in cred_readers(
            [state], account.user_id, _excluded(platform, [state])
        ):
            return b64u_decode(cast(Any, found).sig, 32)
    fail("author_not_writer")


def open_record(
    account: Account, kind: str, record: dict[str, Any], keys: Sequence[OwnKey], sig_key: bytes
) -> tuple[dict[str, Any], object]:
    """The checked header and body of a record of `kind` (`openRecord`). A subscription's is read by the rule of the
    commands that show it (`subscriptions.readable`): a field a later version added is sealed again with the rest."""
    header = record.get("header")
    if not isinstance(header, dict) or header.get("owner") != account.user_id or header.get("kind") != kind:
        fail("header_invalid")
    checked = verify_credential(record, sig_key)
    key = next((item.key for item in keys if item.epoch == checked["epoch"]), None)
    if key is None:
        fail("epoch_stale")
    body = parse_json(open_credential(key, record, sig_key))
    if not isinstance(body, dict) or not (
        subscriptions.readable(kind, body) if kind in BY_KIND else valid_body(kind, body)
    ):
        raise BodyInvalid(kind)
    return checked, body


# --- the rotation ---


@dataclass
class _View:
    """One snapshot: the verified logs of the user's orgs, the former ones held by the run, the platform log (None when
    no log names a platform device), the holders and the orgs whose log the hub refused (no verdict yet)."""

    member: list[VerifiedLog]
    former: list[VerifiedLog]
    platform: VerifiedPlatformLog | None
    holders: tuple[int, list[str]] | None
    unavailable: list[tuple[str, PlatformError]]

    @property
    def states(self) -> list[OrgState]:
        return [log.state for log in self.member]

    @property
    def all_states(self) -> list[OrgState]:
        return [log.state for log in (*self.member, *self.former)]


def _view(account: Account, former: Sequence[VerifiedLog]) -> _View:
    me = account.me()
    member: list[VerifiedLog] = []
    unavailable: list[tuple[str, PlatformError]] = []
    ids: set[str] = set()
    for item in me.get("orgs", []):
        org = str(item.get("org_id")) if isinstance(item, dict) else ""
        ids.add(org)
        try:
            member.append(account.org_log(org))
        except LogUnverifiable:
            continue  # served but does not verify: entitles nobody
        except PlatformError as error:
            if error.code != "hub_refused":
                raise
            unavailable.append((org, error))
    kept = [log for log in former if log.state.org not in ids]
    # only a platform device can be decertified: without one in the logs the platform log, which a new hub does not
    # have yet (`404`), decides nothing; a log that names one was itself verified with it
    named = any(needs_platform(log.entries) for log in (*member, *kept))
    platform = account.platform_log() if account.platform_root and named else None
    return _View(member, kept, platform, _holders(me), unavailable)


def _kem(view: _View, account: Account, recipient: str) -> bytes:
    if recipient == account.user_id:
        return account.user_kem_public()
    found = next(state.principals[recipient] for state in view.all_states if recipient in state.principals)
    return b64u_decode(found.kem, 32)


def _attempt(account: Account, force: bool, former: Sequence[VerifiedLog]) -> dict[str, Any]:
    account.refresh_wraps()
    view = _view(account, former)
    if view.unavailable:
        if force:
            raise view.unavailable[0][1]
        for org, refusal in view.unavailable:  # whether a rotation is owed is not known: the check did not happen
            refusals.refuse("credentials", refusal, org_id=org)
        orgs = sorted(org for org, _ in view.unavailable)
        return {"status": "not_owed", "reason": "org_log_unavailable", "orgs": orgs, "lost_devices": []}
    now = datetime.now(UTC)
    user = account.user_id
    logs = [*view.member, *view.former]
    from_logs = [
        credential_losses(logs, view.platform, user),
        removal_losses(logs, {log.state.org for log in view.member}, user, now),
    ]
    holders = [] if view.holders is None else view.holders[1]
    from_holders = holder_losses(view.states, view.platform, holders, user, now)
    # one split of the wraps for the whole attempt: the epochs that open, those above the bound and those unjudged
    split = account.cred_split()
    keys = own_keys(account, split.kept)
    if not keys:
        if force:
            raise unverified("cred_key_missing")
        return {"status": "not_owed", "lost_devices": []}
    latest = keys[0]
    lost_holders = from_holders if view.holders is not None and view.holders[0] == latest.epoch else {}
    # a device may have lost eligibility in several ways (a log entry, leaving, holding the key): each loss counts
    groups = [*from_logs, lost_holders]
    if not force and not _owed(account, latest, unsettled(groups, latest, view.holders, now), now):
        return {"status": "not_owed", "lost_devices": _devices(groups)}
    if split.unjudged:  # it waits for every log of the user's orgs: an unjudged epoch may open once they are at hand
        if force:
            raise unverified("cred_epoch_unjudged")
        refusals.refuse("credentials", unverified("cred_epoch_unjudged"))
        return {"status": "not_owed", "reason": "cred_epoch_unjudged", "lost_devices": _devices(groups)}
    opened, dropped, blocked = _open_records(account, view, keys, lost_holders, split)
    if blocked:
        return {"status": "blocked", "kinds": blocked}
    for kind in dropped:
        _delete(account, kind)
    epoch = max([latest.epoch, *split.beyond]) + 1
    recipients = sorted(cred_readers(view.states, user, _excluded(view.platform, view.states)))
    replaced = [{"id": str(header["id"]), "sig": sig} for header, _body, sig in opened]
    with contextlib.nullcontext() if account.steps is None else account.steps.held():
        rotation = _confirmed(account, epoch, recipients, replaced)
        if rotation is None:
            rotation = _sealed(account, view, epoch, recipients, opened=opened, replaced=replaced)
        _post(account, rotation)
    account.refresh_wraps()
    remember_handled(account, _every(groups))
    return {
        "status": "rotated",
        "epoch": epoch,
        "records": len(replaced),
        "dropped": dropped,
        "recipients": len(recipients),
        "lost_devices": _devices(groups),
    }


def _sealed(
    account: Account,
    view: _View,
    epoch: int,
    recipients: Sequence[str],
    *,
    opened: Sequence[tuple[dict[str, Any], object, str]],
    replaced: Sequence[dict[str, str]],
) -> dict[str, Any]:
    """The rotation to `epoch` under a fresh key: its wraps for `recipients` and every opened record under it."""
    user, key = account.user_id, secrets.token_bytes(32)
    wraps = [make_wrap(account.signer, WrapSlot(CRED, user, epoch, r), _kem(view, account, r), key) for r in recipients]
    records = []
    for header, body, _sig in opened:
        fields = new_header(
            id=str(header["id"]),
            owner=user,
            kind=str(header["kind"]),
            version=cast(int, header["version"]) + 1,
            epoch=epoch,
            author=account.actor,
            ts=sublist.signed_at(str(header["kind"]), header["ts"]),
        )
        records.append(seal_credential(key, fields, body_json(body), account.signer.sig))
    return {"epoch": epoch, "wraps": wraps, "records": records, "replaced": list(replaced)}


def _confirmed(
    account: Account, epoch: int, recipients: Sequence[str], replaced: Sequence[dict[str, str]]
) -> dict[str, Any] | None:
    """Within the lock of an unattended check: the rotation an earlier check sent and the person confirmed since, when
    this check would make the same one - the same epoch, recipients and replaced records, each decided anew by the
    caller; None to seal a fresh one. While this process waited for the lock another one may have rotated: a newer epoch
    is the conflict the hub would answer, found before the person is asked about a rotation that cannot succeed."""
    if account.steps is None:
        return None
    account.refresh_wraps()
    split = account.cred_split()
    if max([*split.kept, *split.beyond, *split.unjudged], default=0) >= epoch:
        raise PlatformError("hub_refused", hub_error="version_conflict", status=409)
    kept = account.steps.confirmed("POST", ROTATE)
    wraps = None if kept is None else kept.get("wraps")
    if kept is None or not isinstance(wraps, list) or not all(isinstance(wrap, dict) for wrap in wraps):
        return None
    sent = (kept.get("epoch"), [wrap.get("recipient_id") for wrap in wraps], kept.get("replaced"))
    return kept if sent == (epoch, list(recipients), list(replaced)) else None


def _open_records(
    account: Account,
    view: _View,
    keys: Sequence[OwnKey],
    lost_holders: Mapping[str, Loss],
    split: CredEpochs,
) -> tuple[list[tuple[dict[str, Any], object, str]], list[str], list[str]]:
    """Every primary record of the user: opened (header, body and signature), dropped (written by a device that lost
    eligibility, or under an epoch only former agents wrapped above the bound, `split.beyond`: it opens for no reader)
    or blocking (module docstring)."""
    opened: list[tuple[dict[str, Any], object, str]] = []
    dropped: list[str] = []
    blocked: list[str] = []
    for kind in _listed(account):
        record = _fetch(account, kind)
        if record is None:
            continue
        header = record.get("header")
        fields = header if isinstance(header, dict) else {}
        epoch = fields.get("epoch")
        # a header epoch that is no number never matches (it blocks below, like any record that does not open)
        if isinstance(epoch, int) and not isinstance(epoch, bool) and epoch in split.beyond:
            dropped.append(kind)
            continue
        try:
            sig_key = _author_key(account, view, fields.get("author"), lost_holders)
            if sig_key is None:
                dropped.append(kind)
                continue
            opened.append((*open_record(account, kind, record, keys, sig_key), str(record["sig"])))
        except (CryptoError, BodyInvalid):
            blocked.append(kind)
    return opened, dropped, blocked


def _owed(account: Account, latest: OwnKey, groups: Sequence[Losses], now: datetime) -> bool:
    """A rotation is owed for the newest epoch (module docstring)."""
    return not latest.sealable or rotation_owed(_every(groups), latest.created_at, now, handled_losses(account))


def _every(groups: Sequence[Losses]) -> list[Loss]:
    return [loss for found in groups for loss in found.values()]


def _devices(groups: Sequence[Losses]) -> list[str]:
    return sorted({device for found in groups for device in found})


def _author_key(account: Account, view: _View, author: object, lost_holders: Mapping[str, Loss]) -> bytes | None:
    """The key of the user, of the actor, of an agent of the user in the verified logs (its record is re-signed) or of
    a device author entitled now; None for a device that lost eligibility (its record is dropped); `author_not_writer`
    for any other author (the record blocks the rotation)."""
    if author in (account.user_id, account.actor):
        return account.key_of(str(author))
    agent = next((p for s in view.all_states if (p := s.principals.get(str(author))) is not None), None)
    if agent is not None and agent.parent == account.user_id:
        return b64u_decode(agent.sig, 32)
    try:
        return device_key(account, view.states, view.platform, str(author))
    except CryptoError:
        known = any(getattr(state.principals.get(str(author)), "kind", None) == DEVICE for state in view.all_states)
        if known or author in lost_holders:
            return None
        raise


def _post(account: Account, rotation: dict[str, Any]) -> None:
    """The rotation with the signature of every record it replaces: one stored again meanwhile is `version_conflict`. A
    hub that does not know `replaced` is asked once more without it: a lost device must not keep the key until the hub
    is newer, and such a hub compares the versions as before."""
    try:
        account.call("POST", ROTATE, rotation)
    except PlatformError as error:
        if not sublist.unknown_field(error):
            raise
        refusals.settled(error)  # an older hub takes the same rotation without the field
        account.call("POST", ROTATE, {name: value for name, value in rotation.items() if name != "replaced"})


def _delete(account: Account, kind: str) -> None:
    try:
        account.call("DELETE", f"/v1/me/credentials/{kind}")
    except PlatformError as error:
        if error.fields.get("hub_error") != "not_found":
            raise
        refusals.settled(error)  # the record to drop is gone already


def rotate_credentials(account: Account, *, force: bool = False, former: Sequence[VerifiedLog] = ()) -> dict[str, Any]:
    """The check and, when owed (or forced), the rotation; one retry after `version_conflict`; after a rotation the
    further records follow (module docstring)."""
    try:
        result = _attempt(account, force, former)
    except PlatformError as error:
        if error.fields.get("hub_error") != "version_conflict":
            raise
        refusals.again(error)
        result = _attempt(account, force, former)
    if result["status"] != "rotated":
        return result
    return {**result, **_resign(account, Resigner(account))}


def _resign(account: Account, resigner: Resigner) -> dict[str, Any]:
    """`_further`; the replaced agents of `resigner` count as handled once no step failed."""
    replaced = sorted(resigner.replaced())
    further = _further(account, resigner)
    if not any(key.endswith("_rewrap_error") for key in further):
        remember_resigned(account, replaced)
    return further


def _further(account: Account, resigner: Resigner) -> dict[str, Any]:
    """The further records of the user after a rotation (`FURTHER`): `<name>_resealed` with the count when some were
    re-sealed, `<name>_rewrap_error` with the hub's code when one step failed (the next run repeats it; the command
    names it in `refused` as `<name>_rewrap`)."""
    result: dict[str, Any] = {}
    for name, follow in FURTHER:
        try:
            resealed = follow(account, resigner)
        except PlatformError as error:
            refusals.refuse(f"{name}_rewrap", error)
            result[f"{name}_rewrap_error"] = error.fields.get("hub_error", error.code)
            continue
        if resealed:
            result[f"{name}_resealed"] = resealed
    return result


def resigned_for(account: Account) -> list[str]:
    """The replaced agents whose further records this pairing re-signed already (`state.json`, `resigned_for`)."""
    found = account.state.get("resigned_for")
    return [agent for agent in found if isinstance(agent, str)] if isinstance(found, list) else []


def remember_resigned(account: Account, agents: Iterable[str]) -> None:
    """Keep the replaced agents handled, every one of them: later checks do not list the records again. No cap, unlike
    `handled_losses`: the replaced agents stay in the logs, so one dropped would be owed again at every command."""
    known = resigned_for(account)
    added = [agent for agent in agents if agent not in known]
    account.state["resigned_for"] = [*known, *added]
    account.home.save(account.state)


def follow_replacements(account: Account, *, explicit: bool = False) -> dict[str, Any]:
    """Once per replaced agent of the user (ADR-082 section 9.14): the further records it wrote are re-signed even when
    another client's rotation of `CK` came first and none is owed here any more (`_further`); empty when the verified
    logs name no replaced agent this pairing has not handled. Handled once every step succeeded. The automatic call
    (`upkeep`) covers every replaced agent not handled yet; `explicit` (`credentials rotate` without a rotation) also
    one handled before."""
    resigner = Resigner(account)
    replaced = sorted(resigner.replaced())
    known = [] if explicit else resigned_for(account)
    if all(agent in known for agent in replaced):
        return {}
    return {"agents": [agent for agent in replaced if agent not in known], **_resign(account, resigner)}


def _reseal_vault(account: Account) -> dict[str, Any]:
    """The vault step of `FURTHER` on its own (`_rotate` when no replaced agent made `_further` run): `vault_resealed`
    with the count, or `vault_rewrap_error` with the hub's code."""
    try:
        return {"vault_resealed": vault.reseal_personal(account, Resigner(account))}
    except PlatformError as error:
        refusals.refuse("vault_rewrap", error)
        return {"vault_rewrap_error": error.fields.get("hub_error", error.code)}


def rotate_if_owed(account: Account, former: Sequence[VerifiedLog] = ()) -> dict[str, Any]:
    """The check the browser's re-wrap job runs after a membership change (module docstring); a rotation a record blocks
    did not happen, so the command it follows names it in `refused`. The change is the command's act and the rotation is
    not, so it never waits for the person (`Account.unattended`)."""
    with account.unattended():
        result = rotate_credentials(account, former=former)
    if result["status"] == "blocked":
        refusals.refuse("credentials", PlatformError("credentials_blocked", kinds=result["kinds"]))
    return result


def _rotate(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    """`credentials rotate`: the rotation; when none happens (not owed, or blocked by a record it cannot open) the
    further records of replaced agents are re-signed all the same - the one-time repair (module docstring) - and,
    also when no agent was replaced, the personal vault items another client's rotation left under an older epoch
    are sealed again (`vault.reseal_personal`, idempotent); the answer names `vault_resealed` (also 0) or
    `vault_rewrap_error`."""
    result = rotate_credentials(account, force=args.force)
    if result["status"] != "rotated":
        followed = follow_replacements(account, explicit=True)
        result = {**result, **followed, **({} if followed else _reseal_vault(account))}
        if "vault_rewrap_error" not in result:
            result.setdefault("vault_resealed", 0)
    if result["status"] == "blocked":
        raise PlatformError("credentials_blocked", **{key: value for key, value in result.items() if key != "status"})
    return result


def register(tree: Tree) -> None:
    group = tree.group("credentials", "credential records")
    sub = tree.command(
        group,
        "rotate",
        _rotate,
        "rotate the credential key when a device lost access (or --force)",
        example="agent-platform credentials rotate",
        words="zugangsschlüssel schlüssel erneuern verloren gerät key rotation lost renew",
    )
    sub.add_argument("--force", action="store_true", help="rotate even when no loss is known")
