"""Copied from src/agent_hub/log/state.py.

The rights state of one organization as derived from its verified membership log (04-crypto.md section 4.7).

`OrgState` is immutable; `verify.apply` returns a new state per entry, so a reader keeps the state at every `seq`
(E5 checks rights "at `lh`"). Derived rights (section 4.7, ADR-024 addendum):

- an active user member reads the org scope and **writes the default workgroup** (not reducible in v1);
- an admin writes the org scope (management, org whiteboard, profiles) and **reads every workgroup** of the org
  (inherited read, ADR-058); the creating admin of a workgroup (`wg_create`) gets explicit `write` on it;
- explicit workgroup access of users comes from `invite.wgs` (applied at `accept`), `grant` and `ungrant`; the
  effective access (`wg_access`) is the explicit access if there is one, else `read` for an active admin; the
  credential scope uses the explicit access only (`explicit_access`, ADR-058 section 1);
- devices read the workgroups they are assigned to (`invite.wgs` at `accept`, `device_assign`, `device_unassign`) and
  the org scope while they have at least one assignment (ADR-007); a device assigned to the organization
  (`device_assign_org` until `device_unassign_org` or `remove`, ADR-075) is assigned to every workgroup of the org,
  including later ones;
- an archived workgroup stays readable but is no longer writable (decision CRY-02);
- `admit` (ADR-060) makes a user a member like `accept` of a user invitation with its role and workgroups, but without
  the user's consent (`Principal.consented` False until it leaves and joins again by an own `accept`).

`remove` deletes every access and assignment of the subject; a former member who accepts a new invitation starts
again from that invitation (rejoin).

Agents (ADR-082): an agent is a sub-principal of its user (`kind` and `role` `agent`, `parent` the user, `gen` its
generation). `acting(p)` is the parent of an agent, else `p`; every right of an agent (`is_admin`, `explicit_access`,
`wg_access`, `inherited`, `can_write_wg`, `can_read`) is the right of its parent, so the active agent of a user reads
exactly what the user reads. An agent never has a role, explicit access or assignments of its own and never counts as
an admin (`admins`). A user may have any number of active agents (`agents_of`, ADR-432): an agent added `alongside`
leaves the user's other agents as they are; an agent added without it replaces every active agent of the user (the
rule of ADR-082 before ADR-432, kept for the entries written under it). `remove` of a user removes all its active
agents at the same `seq` (`removed_with_user`); only such an agent may come back with its user.

Support (ADR-096): `support_grant`/`support_revoke` release a workgroup to the support team (`support`: `wg -> (access,
seq)`). Support persons are no principals of the org log; they come from the verified platform log as a `Roster`
(`PlatformState.support_roster`, keys of their root certification). A person of the roster reads a released workgroup
(`support_reads`, every epoch) and writes it with a `write` release while it is writable (`support_writes`); never the
org scope, never a credential scope.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

USER = "user"
DEVICE = "device"
AGENT = "agent"
ADMIN = "admin"
MEMBER = "member"
READ = "read"
WRITE = "write"
ORG = "org"
WG = "wg"

SUPPORT = "support"
Scope = tuple[str, str]
"""`(scope, scope_id)` with scope `org` or `wg`."""


@dataclass(frozen=True)
class SupportPerson:
    """A person of the support roster (ADR-096): a user with a valid platform role `support` and the identity keys of
    its root certification."""

    id: str
    kem: str
    sig: str


Roster = Mapping[str, SupportPerson]
"""`user -> SupportPerson`: the support persons a verifier knows from its verified platform log."""


@dataclass(frozen=True)
class Principal:
    """A user, device or agent of the org. `role` is `admin`/`member` for users, `device` for devices and `agent` for
    agents."""

    id: str
    kind: str
    role: str
    kem: str
    sig: str
    joined_seq: int
    removed_seq: int | None = None
    platform_seq: int | None = None
    """Platform devices: the platform-log `seq` of their `device_certify` (keys come from there)."""
    consented: bool = True
    """A user that joined by its own signed entry (`genesis`, `accept`); False after `admit` (ADR-060): the devices
    of this org are then no recipients of the user's credential key."""
    parent: str | None = None
    """Agents: the user whose agent it is."""
    gen: int | None = None
    """Agents: the generation of the delegation certificate (ADR-082 section 9.1)."""
    removed_with_user: bool = False
    """Agents: removed at the `seq` of its user's removal (it may come back when the user rejoins)."""
    removed_by_owner: bool = False
    """Agents: removed by its user, by an agent of its user or by itself (a revocation in every log, unlike a removal
    by an admin, which only ends its membership in this org)."""
    join_agent: str | None = None
    """Users: the agent that signed the user's `genesis`/`accept` (its revocation withdraws the consent)."""
    alongside: bool = False
    """Agents: added next to the user's other agents (ADR-432); False: its addition replaced every earlier agent of
    the user (ADR-082 section 1), in this log and - through a higher generation - in every other log."""
    access: str | None = None
    """Agents: the kind of access its user signed (ADR-4880), `full` or `session`: in the certificate the agent was
    added with, or in a later `agent_access`. None: the log proves no kind (an agent added before ADR-4880); nobody
    may read it as `full`."""
    via: tuple[str, ...] = ()
    """Agents: the agents between the user and this one, the one the user confirmed first and the one that confirmed
    this agent last (ADR-5003); empty for an agent the user confirmed. Once one of them is revoked, so is this one."""
    self_joined: bool = False
    """Platform devices: joined the org by their own `device_assign_org` (ADR-471); excluded while the verifier's
    platform log gives the org no platform access (`PlatformState.excluded`)."""
    anchors: tuple[str, ...] = ()
    """Users: the signers of the user's `trust` entries (the user itself, or its agents), each once in the order of its
    first `trust`: the user confirmed this membership explicitly; it carries the consent while one of them is the user
    or an agent that is not revoked, also when the agent of the join is revoked (ADR-082 section 9.1 as amended;
    ADR-432: with several agents the confirmation of each signer counts on its own)."""

    @property
    def active(self) -> bool:
        """Not removed."""
        return self.removed_seq is None


@dataclass(frozen=True)
class Invite:
    """An `invite` entry and what happened to it."""

    invite_id: str
    pk_inv: str
    kind: str
    role: str | None
    wgs: Mapping[str, str]
    expires: str
    seq: int
    revoked_seq: int | None = None
    """The `invite_revoke`, or the `remove`/demotion that ended its creator's admin right."""
    accepted_seq: int | None = None
    created_by: str | None = None
    """The user that created it: `acting(by)` of the `invite` (an agent's user)."""
    creator_ended: bool = False
    """`revoked_seq` is the `remove`/demotion of its creator and no `invite_revoke` of it followed
    (`agent_hub.log.verify`)."""


@dataclass(frozen=True)
class Workgroup:
    """A workgroup of the org."""

    id: str
    default: bool
    created_seq: int
    archived_seq: int | None = None


@dataclass(frozen=True)
class OrgState:
    """Rights after the entry `seq` (whose hash is `head`)."""

    org: str
    founder: str
    """The pinned founder signing key (b64u) of `genesis` (L3)."""
    default_wg: str
    private: bool
    seq: int
    head: str
    principals: Mapping[str, Principal]
    invites: Mapping[str, Invite]
    workgroups: Mapping[str, Workgroup]
    access: Mapping[tuple[str, str], str]
    """Explicit `(user, wg) -> read|write`; the default workgroup is derived and never stored here."""
    assignments: Mapping[tuple[str, str], int]
    """`(device, wg) -> seq` of the explicit assignment."""
    epochs: Mapping[Scope, int]
    epoch_authors: Mapping[tuple[str, str, int], str]
    """`(scope, scope_id, epoch) -> principal` that created the epoch (genesis, `wg_create`, `rotate`)."""
    pending: frozenset[Scope] = field(default_factory=frozenset)
    """Scopes whose rotation is still owed (a member left by itself and cannot rotate, decision CRY-02)."""
    org_assignments: Mapping[str, int] = field(default_factory=dict)
    """`device -> seq` of its assignment to the whole organization (ADR-075)."""
    agent_owed: Mapping[Scope, str] = field(default_factory=dict)
    """`scope -> user`: the rotation of a scope its agent read, owed by the user that removed or replaced that agent
    (ADR-082 section 4); the user or its active agent may rotate it even without the admin or write right."""
    support: Mapping[str, tuple[str, int]] = field(default_factory=dict)
    """`wg -> (access, seq)`: the active release of a workgroup to the support team (ADR-096)."""

    # --- principals and roles ---

    def member(self, principal: str) -> Principal | None:
        """The active principal `principal`, else None (an agent is removed together with its user)."""
        found = self.principals.get(principal)
        return found if found is not None and found.active else None

    def acting(self, principal: str) -> str:
        """The principal whose rights `principal` uses: the parent of an agent, else `principal` itself."""
        found = self.principals.get(principal)
        return principal if found is None or found.parent is None else found.parent

    def _acting_member(self, principal: str) -> Principal | None:
        found = self.member(principal)
        return found if found is None or found.parent is None else self.member(found.parent)

    def agents_of(self, user: str) -> list[Principal]:
        """The active agents of `user`, by generation (ADR-432: any number)."""
        return sorted((p for p in self.principals.values() if p.parent == user and p.active), key=lambda p: p.gen or 0)

    def is_admin(self, principal: str) -> bool:
        """Active admin (an agent: its parent)."""
        found = self._acting_member(principal)
        return found is not None and found.role == ADMIN

    def admins(self) -> list[str]:
        """Active admins, sorted."""
        return sorted(p.id for p in self.principals.values() if p.active and p.role == ADMIN)

    # --- workgroups ---

    def explicit_access(self, principal: str, wg: str) -> str | None:
        """`read`/`write` of an active user (or its agent) on a workgroup from membership alone (default workgroup:
        `write`), else None; the admin role adds nothing here (credential scope, ADR-058 section 1)."""
        found = self._acting_member(principal)
        if found is None or found.kind != USER or wg not in self.workgroups:
            return None
        if wg == self.default_wg:
            return WRITE
        return self.access.get((found.id, wg))

    def wg_access(self, principal: str, wg: str) -> str | None:
        """The effective `read`/`write` of an active user on a workgroup: the explicit access, else `read` for an
        active admin of the org (ADR-058), else None."""
        explicit = self.explicit_access(principal, wg)
        if explicit is None and wg in self.workgroups and self.is_admin(principal):
            return READ
        return explicit

    def inherited(self, principal: str, wg: str) -> bool:
        """The user reads the workgroup only because it is an admin (no explicit access)."""
        return self.explicit_access(principal, wg) is None and self.wg_access(principal, wg) is not None

    def org_assigned(self, device: str) -> bool:
        """An active device assigned to the whole organization."""
        return self.member(device) is not None and device in self.org_assignments

    def assigned(self, device: str, wg: str) -> bool:
        """An active device assigned to the workgroup, explicitly or through the organization."""
        if self.member(device) is None:
            return False
        return (device, wg) in self.assignments or (device in self.org_assignments and wg in self.workgroups)

    def device_wgs(self, device: str) -> list[str]:
        """Workgroups an active device is assigned to, sorted."""
        if self.member(device) is None:
            return []
        if device in self.org_assignments:
            return sorted(self.workgroups)
        return sorted(wg for (dev, wg) in self.assignments if dev == device)

    def writable(self, wg: str) -> bool:
        """An existing workgroup that is not archived."""
        found = self.workgroups.get(wg)
        return found is not None and found.archived_seq is None

    def can_write_wg(self, principal: str, wg: str) -> bool:
        """`wg:write` of a user: write access and the workgroup not archived."""
        return self.wg_access(principal, wg) == WRITE and self.writable(wg)

    # --- support (ADR-096) ---

    def support_release(self, wg: str) -> str | None:
        """The access (`read`/`write`) of the active support release of the workgroup, else None."""
        found = self.support.get(wg)
        return None if found is None else found[0]

    def can_release(self, principal: str, wg: str) -> bool:
        """Releasing a workgroup to support (and revoking it): an active admin or a user with effective `write`."""
        return self.is_admin(principal) or self.wg_access(principal, wg) == WRITE

    def support_reads(self, roster: Roster, person: str, wg: str) -> bool:
        """A person of the roster reads a released workgroup."""
        return person in roster and self.support_release(wg) is not None

    def support_writes(self, roster: Roster, person: str, wg: str) -> bool:
        """A person of the roster writes a workgroup released with `write` that is not archived."""
        return person in roster and self.support_release(wg) == WRITE and self.writable(wg)

    # --- scopes ---

    def can_read(self, principal: str, scope: str, scope_id: str) -> bool:
        """Read right on an `org` or `wg` scope (the entitlement to its key; an agent: its parent's)."""
        found = self._acting_member(principal)
        if found is None:
            return False
        if scope == ORG:
            return scope_id == self.org and (found.kind == USER or bool(self.device_wgs(principal)))
        if found.kind == USER:
            return self.wg_access(principal, scope_id) is not None
        return self.assigned(principal, scope_id)

    def readers(self, scope: str, scope_id: str, excluded: Iterable[str] = ()) -> list[str]:
        """Principals entitled to the scope key, sorted; `excluded` drops e.g. decertified platform devices."""
        skip = set(excluded)
        return sorted(p for p in self.principals if p not in skip and self.can_read(p, scope, scope_id))

    def scopes(self) -> list[Scope]:
        """Every `org`/`wg` scope of the org, sorted (org first)."""
        return sorted(self.epochs)

    def epoch(self, scope: str, scope_id: str) -> int:
        """Current epoch of a scope (0 for an unknown scope)."""
        return self.epochs.get((scope, scope_id), 0)

    def readable_scopes(self, principal: str) -> list[Scope]:
        """Every scope the principal may read, sorted."""
        return [scope for scope in self.scopes() if self.can_read(principal, *scope)]

    def projection(self) -> dict[str, object]:
        """A JSON view of the state (vectors and the hub projections of 02-data-model.md section 2.2)."""
        owed = [{"scope": s, "scope_id": i, "user": u} for (s, i), u in sorted(self.agent_owed.items())]
        return {
            "org": self.org,
            "default_wg": self.default_wg,
            "private": self.private,
            "head": {"seq": self.seq, "hash": self.head},
            "members": [
                {
                    "principal_id": p.id,
                    "kind": p.kind,
                    "role": p.role,
                    "joined_seq": p.joined_seq,
                    "removed_seq": p.removed_seq,
                    "platform_seq": p.platform_seq,
                    "consented": p.consented,
                    **({"join_agent": p.join_agent} if p.join_agent is not None else {}),
                    **({"anchors": list(p.anchors)} if p.anchors else {}),
                    **(
                        {
                            "parent": p.parent,
                            "gen": p.gen,
                            "removed_with_user": p.removed_with_user,
                            "removed_by_owner": p.removed_by_owner,
                            **({"alongside": True} if p.alongside else {}),
                            **({"access": p.access} if p.access is not None else {}),
                            **({"via": list(p.via)} if p.via else {}),
                        }
                        if p.parent is not None
                        else {}
                    ),
                    **({"org_assigned_seq": self.org_assignments[p.id]} if p.id in self.org_assignments else {}),
                }
                for p in sorted(self.principals.values(), key=lambda p: p.id)
            ],
            "workgroups": [
                {
                    "wg_id": wg.id,
                    "is_default": wg.default,
                    "created_seq": wg.created_seq,
                    "archived_seq": wg.archived_seq,
                    "epoch": self.epoch(WG, wg.id),
                    "access": {p: a for p in sorted(self.principals) if (a := self.wg_access(p, wg.id)) is not None},
                    "inherited": [p for p in sorted(self.principals) if self.inherited(p, wg.id)],
                    "devices": [p for p in sorted(self.principals) if self.assigned(p, wg.id)],
                }
                for wg in sorted(self.workgroups.values(), key=lambda wg: wg.id)
            ],
            "org_epoch": self.epoch(ORG, self.org),
            "invites": [
                {
                    "invite_id": inv.invite_id,
                    "kind": inv.kind,
                    "seq": inv.seq,
                    "revoked_seq": inv.revoked_seq,
                    "accepted_seq": inv.accepted_seq,
                }
                for inv in sorted(self.invites.values(), key=lambda inv: inv.invite_id)
            ],
            "pending_rotation": [{"scope": s, "scope_id": i} for s, i in sorted(self.pending)],
            **({"agent_owed": owed} if owed else {}),
            **(
                {"support": [{"wg": wg, "access": a, "seq": seq} for wg, (a, seq) in sorted(self.support.items())]}
                if self.support
                else {}
            ),
        }
