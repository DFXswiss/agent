"""Copied from src/agent_hub/log/platform.py.

Platform log verification P1-P4 and the certification state (04-crypto.md sections 4.8 and 6.2, ADR-023, ADR-026).

Every entry is signed by the platform root (label `platform-log\\0`); the root public key is pinned by the verifier
(compiled into the web build, configured in hub and runner). Checks per entry, in this order:

1. format (`entries.check_platform_entry`);
2. P1 `seq` gapless from 0 (`log_chain`; the first entry of an append: `seq_conflict`), P2 `prev` (`log_chain`);
3. P3 `root` exactly at `seq` 0 (`log_genesis`) and its `pub` equal to the pinned key (`platform_root_mismatch`);
4. P4 signature under the pinned root key (`log_signature`);
5. type rules (`log_rights` unless stated): invitation IDs unique; `device_certify` names an open `device_invite`
   (`invite_not_in_log`, used once: `invite_consumed`) and carries valid `enroll_sig`/`inv_sig` over the
   enrollment text rebuilt from the entry (`log_accept`), and the device is not currently certified;
   `device_decertify` names a certified device; `role_grant`/`role_revoke` change the role (`role_grant support`
   only for a user with a valid certification, ADR-096); `user_certify` binds a
   user to its identity keys (ADR-060): the user has no valid certification and its ID was never certified as a
   device (and a device ID never as a user); `user_decertify` ends the user's valid certification;
   `platform_policy` sets a switch and `org_operator_subscriptions` an organization's use of the operator's
   subscriptions (ADR-079; the latest entry counts, any value is allowed).

Identity anchors of users (ADR-060, `identity_anchored`): the entry `seq` is a `user_certify` of `(user, pub)` and
the identity proof is `""`, or a `user_invite` for which `user` is the ID derived from the invitation
(`identity.invited_user_id`) and whose `pk_inv` verifies the identity proof of `(user, pub)`. At the hub (`current`)
a certification must still be valid.

Support roster (ADR-096): a `role_grant support` binds the role to the certification valid at that entry
(`support_bound`). `support_roster` = every user whose role is active and whose bound certification is still its valid
one, with the keys of that certification (wraps to support persons, the hub's checks at receipt); a later
`user_decertify` ends it, and a renewed certification needs a new grant. `support_authors` = every user that was ever
bound, with the keys of its latest bound certification (readers verifying the history of support events).

A certification is valid until a later `device_decertify` of the device (section 6.2). Validity is per certification
(`valid(seq)`): a device that is decertified and certified again with new keys does not make its old certification,
and the old keys an org learnt from it, valid again (`excluded`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from types import MappingProxyType
from typing import Any, cast

from agent_runner.crypto import enroll
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError, fail
from agent_runner.crypto.identity import identity_valid, invited_user_id
from agent_runner.crypto.log.entries import (
    Head,
    platform_body,
    platform_entry_text,
    signature_valid,
    signed_platform_text,
    text_hash,
)
from agent_runner.crypto.log.state import OrgState, SupportPerson

CERTIFIED = "certified"
DECERTIFIED = "decertified"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Certification:
    """A `device_certify` entry (`seq`) and its end, if any."""

    device: str
    kem: str
    sig: str
    seq: int
    invite_id: str
    decertified_seq: int | None = None


@dataclass(frozen=True)
class UserCertification:
    """A `user_certify` entry (`seq`): the identity keys of a user, attested by the root (ADR-060)."""

    user: str
    kem: str
    sig: str
    seq: int
    decertified_seq: int | None = None


@dataclass(frozen=True)
class PlatformInvite:
    """A `device_invite` or `user_invite` (both carry `pk_inv`; ADR-043 added it to `user_invite`)."""

    invite_id: str
    kind: str
    pk_inv: str
    expires: str
    seq: int
    certified_seq: int | None = None
    ts: str = ""
    """The time of the entry (the derived user ID of a `user_invite`, ADR-060)."""


@dataclass(frozen=True)
class PlatformState:
    """The state after the platform-log entry `seq`."""

    root: str
    seq: int
    head: str
    invites: Mapping[str, PlatformInvite] = field(default_factory=dict)
    certifications: Mapping[int, Certification] = field(default_factory=dict)
    devices: Mapping[str, int] = field(default_factory=dict)
    """`device -> seq` of its latest certification."""
    roles: Mapping[tuple[str, str], int] = field(default_factory=dict)
    org_access: Mapping[str, bool] = field(default_factory=dict)
    user_certifications: Mapping[int, UserCertification] = field(default_factory=dict)
    users: Mapping[str, int] = field(default_factory=dict)
    """`user -> seq` of its latest `user_certify`."""
    user_invites: Mapping[int, str] = field(default_factory=dict)
    """`seq -> invite_id` of every `user_invite`."""
    policies: Mapping[str, bool] = field(default_factory=dict)
    """`name -> on` of the latest `platform_policy` of each switch (ADR-079 §2; a switch without one is off)."""
    operator_subscriptions: Mapping[str, bool] = field(default_factory=dict)
    """`org -> granted` of the latest `org_operator_subscriptions` of each organization (ADR-079 §2)."""
    support_bound: Mapping[str, int] = field(default_factory=dict)
    """`user -> seq` of the certification its latest `role_grant support` was bound to (ADR-096)."""

    def identity_anchored(
        self, seq: int, user: str, pub: Mapping[str, str], id_sig: object, *, current: bool = False
    ) -> bool:
        """ADR-060: the entry `seq` anchors the identity `pub = {kem, sig}` of `user` (module docstring)."""
        cert = self.user_certifications.get(seq)
        if cert is not None:
            same = (cert.user, cert.kem, cert.sig) == (user, pub["kem"], pub["sig"])
            return id_sig == "" and same and not (current and cert.decertified_seq is not None)
        invite = self.invites.get(self.user_invites.get(seq, ""))
        return (
            invite is not None
            and id_sig != ""
            and user == invited_user_id(invite.invite_id, invite.ts)
            and identity_valid(invite.pk_inv, user, pub, id_sig)
        )

    def user_certified(self, user: str) -> bool:
        """The user has a valid `user_certify`."""
        latest = self.user_certifications.get(self.users.get(user, -1))
        return latest is not None and latest.decertified_seq is None

    def certification(self, seq: int) -> Certification | None:
        """The certification made by the entry `seq` (None if that entry is not a `device_certify`)."""
        return self.certifications.get(seq)

    def status(self, device: str) -> str:
        """`certified`, `decertified` or `unknown`."""
        latest = self.devices.get(device)
        if latest is None:
            return UNKNOWN
        return CERTIFIED if self.certifications[latest].decertified_seq is None else DECERTIFIED

    def valid(self, seq: int) -> bool:
        """The entry `seq` is a `device_certify` that no later `device_decertify` has ended (section 6.2)."""
        found = self.certifications.get(seq)
        return found is not None and found.decertified_seq is None

    def excluded(self, org: OrgState) -> frozenset[str]:
        """Platform devices of an org whose certification (the one their keys come from, `platform_seq`) has ended:
        they are no recipients, readers or authors any more, also after a re-certification with new keys. ADR-471: so
        is a platform device that joined by itself (`Principal.self_joined`) while this platform state gives the org no
        platform access - only the hub checks the access when it appends the join, so every verifier checks it here
        again, and an admin's client then ends the assignment like that of a decertified device."""
        access = self.platform_access(org.org, org.private)
        return frozenset(
            p.id
            for p in org.principals.values()
            if p.platform_seq is not None and (not self.valid(p.platform_seq) or (p.self_joined and not access))
        )

    def has_role(self, user: str, role: str) -> bool:
        """Platform role (e.g. `inviter`)."""
        return (user, role) in self.roles

    def _person(self, user: str) -> SupportPerson:
        cert = self.user_certifications[self.support_bound[user]]
        return SupportPerson(user, cert.kem, cert.sig)

    def support_roster(self) -> dict[str, SupportPerson]:
        """ADR-096: users with an active role `support` whose bound certification is still their valid one, with the
        keys of that certification."""
        return {
            user: self._person(user)
            for user, role in sorted(self.roles)
            if role == "support" and self.user_certified(user) and self.users[user] == self.support_bound[user]
        }

    def support_authors(self) -> dict[str, SupportPerson]:
        """ADR-096: every user that was ever bound to the role `support`, with the keys of its latest bound
        certification (the history of its events stays verifiable after it left support)."""
        return {user: self._person(user) for user in sorted(self.support_bound)}

    def platform_access(self, org: str, private: bool) -> bool:
        """ADR-026, ADR-079 §3: a private org has platform access; any other org by its latest `org_platform_access`,
        and without one by the switch `open_platform_access`."""
        return private or self.org_access.get(org, self.policy("open_platform_access"))

    def policy(self, name: str) -> bool:
        """The switch `name` (ADR-079 §2): on only after a `platform_policy` turned it on."""
        return self.policies.get(name, False)

    def operator_subscribed(self, org: str) -> bool:
        """ADR-079 §3: the latest `org_operator_subscriptions` of the org grants the operator's subscriptions."""
        return self.operator_subscriptions.get(org, False)

    def head_value(self) -> Head:
        """`(seq, hash)` of the last entry."""
        return Head(self.seq, self.head)

    def projection(self) -> dict[str, object]:
        """A JSON view of the state (vectors)."""
        return {
            "head": {"seq": self.seq, "hash": self.head},
            "devices": [
                {"device": device, "status": self.status(device), "certify_seq": seq}
                for device, seq in sorted(self.devices.items())
            ],
            "invites": [
                {"invite_id": inv.invite_id, "kind": inv.kind, "seq": inv.seq, "certified_seq": inv.certified_seq}
                for inv in sorted(self.invites.values(), key=lambda inv: inv.invite_id)
            ],
            "roles": [{"user": user, "role": role} for user, role in sorted(self.roles)],
            "org_access": dict(sorted(self.org_access.items())),
            "policies": dict(sorted(self.policies.items())),
            "operator_subscriptions": dict(sorted(self.operator_subscriptions.items())),
            "users": [
                {"user": user, "certify_seq": seq, "certified": self.user_certified(user)}
                for user, seq in sorted(self.users.items())
            ],
            **({"support": sorted(self.support_roster())} if self.support_bound else {}),
        }


@dataclass(frozen=True)
class VerifiedPlatformLog:
    """Entries and the state after each of them."""

    entries: tuple[dict[str, object], ...]
    states: tuple[PlatformState, ...]

    @property
    def state(self) -> PlatformState:
        """The current state."""
        return self.states[-1]


def _enrollment(body: Mapping[str, object]) -> dict[str, object]:
    """The signed enrollment a `device_certify` repeats, as the device sent it."""
    return {
        "device_id": body["device"],
        "kind": "platform",
        "invite_id": body["invite_id"],
        "pub": body["pub"],
        "agent_version": body["agent_version"],
        "os": body["os"],
        "arch": body["arch"],
        "capacity": body["capacity"],
        "enroll_sig": body["enroll_sig"],
        "inv_sig": body["inv_sig"],
    }


def _enrollment_valid(signed: dict[str, object], pk_inv: str) -> bool:
    try:
        enroll.verify_enrollment(signed, b64u_decode(pk_inv))
    except CryptoError:
        return False
    return True


NONE_ENROLLED: Mapping[str, object] = MappingProxyType({})


class _Own[K, V](dict[K, V]):
    """A mapping of the state that a running `apply_batch` copied for itself and so changes in place."""


def _put[K, V](mapping: Mapping[K, V], key: K, value: V) -> Mapping[K, V]:
    """`mapping` with `value` at `key`: a copy, as a state never changes, or the batch's own mapping changed."""
    if isinstance(mapping, _Own):
        mapping[key] = value
        return mapping
    return {**mapping, key: value}


def _without[K, V](mapping: Mapping[K, V], key: K) -> Mapping[K, V]:
    """`mapping` without `key`, as `_put`."""
    if isinstance(mapping, _Own):
        del mapping[key]
        return mapping
    return {k: v for k, v in mapping.items() if k != key}


def _with_mappings(state: PlatformState, kind: type[dict[Any, Any]]) -> PlatformState:
    """`state` with a copy of `kind` of each of its mappings."""
    values = {item.name: getattr(state, item.name) for item in fields(state)}
    copied: dict[str, Any] = {name: kind(value) for name, value in values.items() if isinstance(value, Mapping)}
    return replace(state, **copied)


def _invite(state: PlatformState, body: dict[str, object], seq: int) -> PlatformState:
    invite_id = cast(str, body["invite_id"])
    if invite_id in state.invites:
        fail("log_rights")
    kind = "device" if body["type"] == "device_invite" else "user"
    invite = PlatformInvite(
        invite_id, kind, cast(str, body["pk_inv"]), cast(str, body["expires"]), seq, ts=cast(str, body["ts"])
    )
    user_invites = _put(state.user_invites, seq, invite_id) if kind == "user" else state.user_invites
    return replace(state, invites=_put(state.invites, invite_id, invite), user_invites=user_invites)


def _certify(
    state: PlatformState, body: dict[str, object], seq: int, enrolled: Mapping[str, object]
) -> PlatformState:
    found = state.invites.get(cast(str, body["invite_id"]))
    if found is None or found.kind != "device":
        fail("invite_not_in_log")
    if found.certified_seq is not None:
        fail("invite_consumed")
    signed = _enrollment(body)
    if enrolled.get(found.invite_id) != signed and not _enrollment_valid(signed, found.pk_inv):
        fail("log_accept")
    device = cast(str, body["device"])
    if state.status(device) == CERTIFIED or device in state.users:
        fail("log_rights")
    pub = cast(dict[str, str], body["pub"])
    cert = Certification(device, pub["kem"], pub["sig"], seq, found.invite_id)
    return replace(
        state,
        invites=_put(state.invites, found.invite_id, replace(found, certified_seq=seq)),
        certifications=_put(state.certifications, seq, cert),
        devices=_put(state.devices, device, seq),
    )


def _decertify(state: PlatformState, body: dict[str, object], seq: int) -> PlatformState:
    device = cast(str, body["device"])
    if state.status(device) != CERTIFIED:
        fail("log_rights")
    latest = state.devices[device]
    ended = replace(state.certifications[latest], decertified_seq=seq)
    return replace(state, certifications=_put(state.certifications, latest, ended))


def _role(state: PlatformState, body: dict[str, object], seq: int) -> PlatformState:
    key = (cast(str, body["subject"]), cast(str, body["role"]))
    grant = body["type"] == "role_grant"
    support = key[1] == "support"
    # a support person must have root-certified identity keys: they are the keys its wraps are sealed to (ADR-096)
    if (key in state.roles) == grant or (grant and support and not state.user_certified(key[0])):
        fail("log_rights")
    bound = _put(state.support_bound, key[0], state.users[key[0]]) if grant and support else state.support_bound
    return replace(
        state, roles=_put(state.roles, key, seq) if grant else _without(state.roles, key), support_bound=bound
    )


def _org_access(state: PlatformState, body: dict[str, object], _seq: int) -> PlatformState:
    return replace(state, org_access=_put(state.org_access, cast(str, body["org"]), cast(bool, body["granted"])))


def _policy(state: PlatformState, body: dict[str, object], _seq: int) -> PlatformState:
    return replace(state, policies=_put(state.policies, cast(str, body["name"]), cast(bool, body["on"])))


def _operator_subscriptions(state: PlatformState, body: dict[str, object], _seq: int) -> PlatformState:
    org, granted = cast(str, body["org"]), cast(bool, body["granted"])
    return replace(state, operator_subscriptions=_put(state.operator_subscriptions, org, granted))


def _user_certify(state: PlatformState, body: dict[str, object], seq: int) -> PlatformState:
    user, pub = cast(str, body["user"]), cast(dict[str, str], body["pub"])
    if state.user_certified(user) or user in state.devices:
        fail("log_rights")
    cert = UserCertification(user, pub["kem"], pub["sig"], seq)
    return replace(
        state,
        user_certifications=_put(state.user_certifications, seq, cert),
        users=_put(state.users, user, seq),
    )


def _user_decertify(state: PlatformState, body: dict[str, object], seq: int) -> PlatformState:
    user = cast(str, body["user"])
    if not state.user_certified(user):
        fail("log_rights")
    latest = state.users[user]
    ended = replace(state.user_certifications[latest], decertified_seq=seq)
    return replace(state, user_certifications=_put(state.user_certifications, latest, ended))


_TRANSITIONS: dict[str, Callable[[PlatformState, dict[str, object], int], PlatformState]] = {
    "device_invite": _invite,
    "user_invite": _invite,
    "device_decertify": _decertify,
    "role_grant": _role,
    "role_revoke": _role,
    "org_platform_access": _org_access,
    "user_certify": _user_certify,
    "user_decertify": _user_decertify,
    "platform_policy": _policy,
    "org_operator_subscriptions": _operator_subscriptions,
}


def apply_platform(
    state: PlatformState | None, entry: object, root: str, *, first_of_append: bool = False
) -> PlatformState:
    """The state after one more entry, or a refusal (P1-P4 and the type rules)."""
    return _applied(state, entry, root, first_of_append=first_of_append)[0]


@dataclass(frozen=True)
class AppliedEntry:
    """An entry `apply_batch` accepted, with its place in the chain and its canonical text."""

    seq: int
    hash: str
    entry: dict[str, object]
    text: str

    @property
    def body(self) -> dict[str, object]:
        return cast(dict[str, object], self.entry["body"])


def apply_batch(
    state: PlatformState | None,
    entries: Sequence[object],
    root: str,
    enrolled: Mapping[str, object] = NONE_ENROLLED,
) -> tuple[PlatformState | None, list[AppliedEntry], CryptoError | None]:
    """`apply_platform` for the entries of one append up to the first one it refuses: the state after them, they
    themselves, and that refusal (None when all are accepted). The mappings of `state` are copied once for the batch
    and not once per entry, which took longer the longer the log was (ADR-1191).

    `enrolled` names per invitation the signed enrollment whose two signatures the caller verified before, under that
    invitation's key: a `device_certify` that repeats exactly this one needs no second check of them, any other is
    checked here."""
    now = None if state is None else _with_mappings(state, _Own)
    accepted: list[AppliedEntry] = []
    refused: CryptoError | None = None
    for index, entry in enumerate(entries):
        try:
            after, text = _applied(now, entry, root, enrolled, first_of_append=index == 0)
        except CryptoError as error:
            refused = error
            break
        now = _with_mappings(after, _Own) if now is None else after
        accepted.append(AppliedEntry(after.seq, after.head, cast(dict[str, object], entry), text.decode("ascii")))
    return None if now is None else _with_mappings(now, dict), accepted, refused


def _applied(
    state: PlatformState | None,
    entry: object,
    root: str,
    enrolled: Mapping[str, object] = NONE_ENROLLED,
    *,
    first_of_append: bool,
) -> tuple[PlatformState, bytes]:
    """The state after one more entry and the entry's canonical text. Every check comes before the first change."""
    body, body_text = platform_body(entry)
    seq = 0 if state is None else state.seq + 1
    if body["seq"] != seq:
        fail("seq_conflict" if first_of_append else "log_chain")
    if body["prev"] != ("" if state is None else state.head):
        fail("log_chain")
    if (state is None) != (body["type"] == "root"):
        fail("log_genesis")
    if state is None and body["pub"] != root:
        fail("platform_root_mismatch")
    signature = cast(dict[str, object], entry)["sig"]
    if not signature_valid(b64u_decode(root), signature, signed_platform_text(body_text)):
        fail("log_signature")
    text = platform_entry_text(body_text, cast(str, signature))
    head = text_hash(text)
    if state is None:
        return PlatformState(root=root, seq=0, head=head), text
    kind = cast(str, body["type"])
    after = (
        _certify(state, body, seq, enrolled) if kind == "device_certify" else _TRANSITIONS[kind](state, body, seq)
    )
    return replace(after, seq=seq, head=head), text


def append_platform(log: VerifiedPlatformLog | None, entries: Sequence[object], root: str) -> VerifiedPlatformLog:
    """Append entries to a verified log (the hub's `POST /v1/platform/log`; a wrong first `seq` is `seq_conflict`)."""
    states = list(() if log is None else log.states)
    added = list(() if log is None else log.entries)
    for index, entry in enumerate(entries):
        states.append(apply_platform(states[-1] if states else None, entry, root, first_of_append=index == 0))
        added.append(cast(dict[str, object], entry))
    if not states:
        fail("log_empty")
    return VerifiedPlatformLog(tuple(added), tuple(states))


def verify_platform_log(entries: Sequence[object], root: str) -> VerifiedPlatformLog:
    """Verify a whole platform log against the pinned root key (b64u Ed25519 public key)."""
    if not entries:
        fail("log_empty")
    states: list[PlatformState] = []
    for entry in entries:
        states.append(apply_platform(states[-1] if states else None, entry, root))
    return VerifiedPlatformLog(tuple(cast(dict[str, object], e) for e in entries), tuple(states))
