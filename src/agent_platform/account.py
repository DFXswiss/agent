"""The paired account and what the tool verifies itself (11-agent-access.md section 8.3).

`Account.open` loads the state and the private keys. The account has one of two modes (ADR-082 sections 1, 2 and 7):

- **own** (every agent of a person): the state holds `user_ct`, the user's **public** keys and the delegation
  certificate sealed to the agent under `r`; the certificate must verify under those keys for this agent's keys and
  generation. The agent signs entries, events, wraps, requests and records with its own key, under its own ID
  (`actor` = the agent ID, `signer` = the agent's keys), and reads the wraps made to it;
- **user** (the registering agent of an account of an agent alone, and an agent paired before ADR-082 until it
  converts, `convert.py`): the state holds `bundle_ct`, the user's identity sealed to the agent under `r` (the
  authenticity comes from `k`, section 3); `actor` is the user and `signer` the identity.

`user_id` is always the user: owner, routes and rights (an agent's rights are its user's, `OrgState.acting`).
Everything the tool uses is verified like a browser verifies it:

- membership logs: L1-L8 (`verify_log`) against the founder named by genesis, accepted only when the user created the
  org, accepted an invitation into it or was admitted with its own keys (a `genesis`/`accept`/`admit` with the user's
  public keys: its `prev` chain pins every entry before it, so the founder is authenticated; a `genesis`/`accept`
  signed by an agent counts only while that agent is not revoked, `revoked_agents` over the verified logs), or when the
  log adds this agent (`agent_add`, whose certificate L5 checked) under the user's public keys; the served head must be
  the head of the verified entries;
- scope keys: only wraps to the actor that pass W1/W2 against the verified log (`check_wrap`); foreign wraps are
  ignored;
- the credential key `CK`: only wraps of the user's `CK` to the actor made by the user or by the actor itself, signed
  by its key (W1); a wrap made by another agent of the user (in a verified log) opens the records sealed under its
  epoch, but new records are never sealed under such an epoch, and a wrap of a former agent (one a verified log of the
  user's orgs revokes) only for an epoch not above the newest one the user, the actor or an active agent of the user
  wrapped (ADR-082 section 9.15);
- the platform log: against the platform root key received over the loopback (or `--platform-root-key`);
- profile events (names): the reader checks E1-E5 of every event against the verified log (`check_event`; admins only
  for org, workgroup and admin-given names; for own member names `ref == acting(author)`: the author or, for an agent,
  its user, ADR-082); events that fail are skipped. A member's name is its own `member.profile` (written by the member
  or by its agent, the newest wins), else the newest `member.name` of a current admin about it written during its
  current membership, else the name of the invitation its membership started with (ADR-073); only the own name is the
  account's (`display_name`).
"""

from __future__ import annotations

import contextlib
import copy
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform import refusals
from agent_platform.errors import PlatformError
from agent_platform.hub import AgentClient, segment
from agent_platform.kept import ANSWERS, WRAPS, Kept
from agent_platform.state import Home
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto import wrap as wrap_format
from agent_runner.crypto.encoding import b64u_decode, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.event import open_event
from agent_runner.crypto.keys import Identity
from agent_runner.crypto.log.entries import Head, check_extends
from agent_runner.crypto.log.events import check_event
from agent_runner.crypto.log.platform import PlatformState, VerifiedPlatformLog, verify_platform_log
from agent_runner.crypto.log.state import ORG, USER, WG, OrgState
from agent_runner.crypto.log.verify import VerifiedLog, verify_log
from agent_runner.crypto.log.wraps import CRED, WRAP_KEYS, check_cred_wrap, check_wrap, revoked_agents

PAGE = 1000
PLATFORM_LOG = "/v1/platform/log"
OWN, USER_MODE = "own", "user"
"""The two modes of an account (module docstring)."""
MEMBER_NAME = "member.name"
"""The kind of a name an admin gives to a member or an invitation (ADR-073)."""
KeyRing = dict[tuple[str, str, int], bytes]


def user_identity_only(account: Account) -> None:
    """A command that replaces or shows the provider's mail passwords runs only where the tool holds the user's own
    identity: the agent of an account of an agent alone (`invalid_argument` `owner_only` for every other one)."""
    if account.identity is None:
        raise PlatformError("invalid_argument", reason="owner_only")


def unverified(reason: str) -> PlatformError:
    """An answer of the hub that does not verify (`reason`: a crypto code or a fixed reason)."""
    return PlatformError("hub_refused", reason=reason)


def _unverified(error: PlatformError) -> bool:
    """The failure is an answer or a kept log that does not verify (`unverified`, `LogUnverifiable`), not a refusal of
    the hub, which names its `hub_error`, and not an unreachable hub."""
    return error.code == "hub_refused" and "hub_error" not in error.fields


class LogUnverifiable(PlatformError):
    """An org log whose entries the hub served but that does not verify (the web's blocked org), as opposed to a
    refusal or an unreachable hub, which says nothing about the log."""


@dataclass(frozen=True)
class CredEpochs:
    """The user's `CK` epochs the actor reads, split at the bound (`Account.cred_split`, ADR-082 section 9.15)."""

    kept: dict[int, tuple[bytes, bool]]
    """Epoch -> (key, sealable) of every epoch that opens."""
    beyond: set[int]
    """Epochs above the bound only former agents of the user wrapped, judged with every log of the user's orgs at hand:
    they open nothing, a record under one is deleted by the rotation."""
    unjudged: set[int]
    """Epochs above the bound while a log of the user's orgs is missing (an active agent only that log lists could
    raise the bound): they open nothing, and the rotation waits while there is one."""


def _entries(page: Mapping[str, Any]) -> list[object]:
    items = page.get("entries")
    if not isinstance(items, list) or not all(isinstance(item, dict) and "entry" in item for item in items):
        raise unverified("response_invalid")
    return [item["entry"] for item in items]


def _wrap_record(item: Mapping[str, Any]) -> dict[str, Any]:
    return {key: item.get(key) for key in WRAP_KEYS}


@dataclass
class Names:
    """Verified profile names of an org (module docstring): `members` the name to show, `own` the members' own names,
    `sources` where a shown name comes from (`{"source": "own"|"admin"|"invitation", "by": admin or None}`),
    `invitations` the names admins gave to invitations (`{"name", "by"}`)."""

    org: str | None = None
    workgroups: dict[str, str] = field(default_factory=dict)
    members: dict[str, str] = field(default_factory=dict)
    own: dict[str, str] = field(default_factory=dict)
    # every own name a member gave itself in this org, oldest first (the newest is `own`)
    own_history: dict[str, list[str]] = field(default_factory=dict, repr=False)
    sources: dict[str, dict[str, str | None]] = field(default_factory=dict)
    invitations: dict[str, dict[str, str]] = field(default_factory=dict)
    given: dict[str, list[tuple[str, str, int]]] = field(default_factory=dict, repr=False)

    def resolve(self, state: OrgState) -> Names:
        """Fills `members`, `sources` and `invitations` from the own and the admin-given names against `state`."""

        def newest(ref: str, since: int) -> tuple[str, str] | None:
            valid = [(name, by) for name, by, lh in self.given.get(ref, []) if state.is_admin(by) and lh >= since]
            return valid[-1] if valid else None

        def give(member: str, found: tuple[str, str] | None, source: str) -> None:
            if found is not None and member not in self.members:
                self.members[member] = found[0]
                self.sources[member] = {"source": source, "by": found[1]}

        self.members = dict(self.own)
        self.sources = {member: {"source": "own", "by": None} for member in self.own}
        for invite in state.invites.values():
            named = newest(invite.invite_id, 0)
            if invite.kind == USER and named is not None:
                self.invitations[invite.invite_id] = {"name": named[0], "by": named[1]}
        users = [p for p in state.principals.values() if p.kind == USER]
        for user in users:
            give(user.id, newest(user.id, user.joined_seq), "admin")
        joined = {user.joined_seq: user.id for user in users}
        for invite in state.invites.values():
            member = None if invite.accepted_seq is None else joined.get(invite.accepted_seq)
            invited = self.invitations.get(invite.invite_id)
            if member is not None and invited is not None:
                give(member, (invited["name"], invited["by"]), "invitation")
        return self


def open_anchor(agent: Identity, state: dict[str, Any]) -> dict[str, str]:
    """The user's public keys and certificate of an own-identity state (`user_ct`), the certificate verified for this
    agent's keys and generation (`CryptoError` otherwise)."""
    agent_id, user_id = str(state["agent_id"]), str(state["user_id"])
    secret = b64u_decode(state["secret"], 32)
    anchor = agent_crypto.open_user(agent.kem, secret, agent_id, user_id, str(state["user_ct"]))
    # any form, also the one that names the kind of access (ADR-4880) and the one another agent signed (ADR-5003)
    agent_crypto.chained_access(
        b64u_decode(anchor["sig"], 32),
        anchor["cert"],
        state.get("chain"),
        agent_id=agent_id,
        pub=agent.public(),
        user_id=user_id,
        gen=state["gen"],
    )
    return anchor


@dataclass
class Account:
    """The paired agent: state, keys, the user's public keys (and in mode "user" the opened identity) and a signed
    client."""

    home: Home
    state: dict[str, Any]
    agent: Identity
    identity: Identity | None
    """The user's identity (mode "user" only)."""
    client: AgentClient
    user_pub: dict[str, str] = field(default_factory=dict)
    """The user's public keys `{kem, sig}` (b64u)."""
    cert: str = ""
    """The delegation certificate (mode "own")."""
    platform_root: str | None = None
    _wraps: list[dict[str, Any]] | None = None
    _platform: VerifiedPlatformLog | None = None
    _logs: dict[str, VerifiedLog] = field(default_factory=dict)
    _learned: KeyRing = field(default_factory=dict)
    _former: dict[str, bytes] | None = None
    _siblings: dict[str, bytes] | None = None
    _reads: dict[str, dict[str, Any]] | None = None
    """The answers of `GET` requests within `cached_reads` (None: every request goes to the hub)."""
    _kept: Kept | None = None
    """What the hub answered earlier commands, within `kept_reads` until the first write (None: not used)."""
    _unique_names: dict[str, str] | None = None
    """Organization -> unique name for its addresses (`unique_name`; None: the profile was not read yet)."""
    before_write: bool = False
    """Within `fresh_reads`: the reads are the re-read right before a write, so a hub that refuses to read a kind of
    ADR-455 (`request_invalid`) is `hub_outdated`, never "no data" a write would build on."""

    @classmethod
    def open(cls, home: Home, platform_root: str | None = None) -> Account:
        state = home.load()
        try:
            agent_id, user_id = str(state["agent_id"]), str(state["user_id"])
            origin, hub_key = str(state["hub"]), b64u_decode(state["hub_key"]["public_key"], 32)
            secret = b64u_decode(state["secret"], 32)
            agent = home.load_keys(agent_id, state.get("key_store"))
            identity: Identity | None = None
            cert = ""
            if "user_ct" in state:
                anchor = open_anchor(agent, state)
                user_pub, cert = {"kem": anchor["kem"], "sig": anchor["sig"]}, anchor["cert"]
            else:
                identity = agent_crypto.open_identity(agent.kem, secret, agent_id, user_id, str(state["bundle_ct"]))
                user_pub = identity.public()
        except (KeyError, TypeError, ValueError, CryptoError):
            raise PlatformError("state_damaged") from None

        def revoked() -> None:
            home.revoked_state(state)  # journals the deletion of the revoked state first (ADR-082 9.14)

        client = AgentClient(origin, agent_id, agent, hub_key, on_revoked=revoked)
        root = platform_root or cast(str | None, state.get("platform_root_key"))
        return cls(home, state, agent, identity, client, user_pub, cert, root)

    @property
    def user_id(self) -> str:
        """The user: owner, routes and rights."""
        return str(self.state["user_id"])

    @property
    def agent_id(self) -> str:
        return str(self.state["agent_id"])

    @property
    def mode(self) -> str:
        """`own` (the agent's own identity) or `user` (it holds the user's identity)."""
        return USER_MODE if self.identity is not None else OWN

    @property
    def actor(self) -> str:
        """The cryptographic actor: who authors entries, events, wraps, requests and records (and receives wraps)."""
        return self.user_id if self.identity is not None else self.agent_id

    @property
    def signer(self) -> Identity:
        """The keys of the actor."""
        return self.identity if self.identity is not None else self.agent

    @property
    def origin(self) -> str:
        return str(self.state["hub"])

    @property
    def sig_public(self) -> str:
        """The user's signing key (b64u)."""
        return self.user_pub["sig"]

    def user_sig_public(self) -> bytes:
        return b64u_decode(self.user_pub["sig"], 32)

    def user_kem_public(self) -> bytes:
        return b64u_decode(self.user_pub["kem"], 32)

    def agent_member(self) -> dict[str, object]:
        """The `agent` member of the user's `genesis`/`accept` in mode "own" (the agent signs the entry; ADR-082
        section 1; `alongside`: the user's other agents stay, ADR-432), else nothing."""
        if self.identity is not None:
            return {}
        gen = int(self.state["gen"])
        member = {"id": self.agent_id, "pub": self.agent.public(), "gen": gen, "cert": self.cert, "alongside": True}
        return {"agent": {**member, **self.stated_access()}}

    def stated_access(self) -> dict[str, object]:
        """`access` as an entry states it beside this agent's certificate (mode "own"): the kind the certificate names
        (ADR-4880), and the `chain` of an agent another agent of the user confirmed (ADR-5003); nothing for a
        certificate that names no kind or is not the user's. A log refuses an entry that says anything else than its
        certificate."""
        chain = self.state.get("chain")
        try:
            access = agent_crypto.chained_access(
                self.user_sig_public(),
                self.cert,
                chain,
                agent_id=self.agent_id,
                pub=self.agent.public(),
                user_id=self.user_id,
                gen=int(self.state["gen"]),
            )
        except CryptoError:
            return {}
        if access is None:
            return {}
        return {"access": access} if chain is None else {"access": access, "chain": chain}

    def confirming_chain(self) -> list[dict[str, object]]:
        """The chain of an agent this one confirms with its own key (mode "own", ADR-5003): its own and itself last.
        `not_own_account` for an agent whose certificate does not prove full access: one connected before ADR-4880 is
        connected again first, the agent of a session confirms none."""
        if self.stated_access().get("access") != agent_crypto.ACCESS_FULL:
            raise PlatformError("not_own_account", reason="access_unproven")
        itself = {"cert": self.cert, "gen": int(self.state["gen"]), "id": self.agent_id, "pub": self.agent.public()}
        return [*(self.state.get("chain") or []), itself]

    def key_of(self, principal: str) -> bytes:
        """The signing key of the user (`principal` is the user) or else of the actor (callers name one of the two;
        `author_key` checks every other principal)."""
        return self.user_sig_public() if principal == self.user_id else self.signer.sig_public()

    def former_agents(self) -> dict[str, bytes]:
        """Agent ID -> signing key of every other agent of the user in the verified logs of the user's orgs (also a
        removed or superseded one; L5 checked its certificate under the user's key), read once per run."""
        if self._former is not None:
            return self._former
        found: dict[str, bytes] = {}
        for log in self.user_logs():
            for principal in log.state.principals.values():
                if principal.parent == self.user_id and principal.id != self.actor:
                    found[principal.id] = b64u_decode(principal.sig, 32)
        self._former = found
        return found

    def sibling_key(self, author: object) -> bytes | None:
        """The signing key of `author` when it is another active agent of the user that no verified log of the user's
        orgs revokes (ADR-432: a user has any number of agents, each one a writer of the user's records, as the web
        client's `activeAgentKey`); None for anybody else."""
        if not isinstance(author, str) or author == self.actor:
            return None
        if self._siblings is None:
            states = [log.state for log in self.user_logs()]
            revoked = revoked_agents(states)
            self._siblings = {
                agent.id: b64u_decode(agent.sig, 32)
                for state in states
                for agent in state.agents_of(self.user_id)
                if agent.id != self.actor and agent.id not in revoked
            }
        return self._siblings.get(author)

    def user_logs(self) -> list[VerifiedLog]:
        """The verified logs of the orgs `GET /v1/me` lists; an org whose log the hub refuses or that does not verify
        is left out, and no log at all when the hub refuses `GET /v1/me`."""
        return self._user_logs()[0]

    def all_user_logs(self) -> list[VerifiedLog] | None:
        """The verified logs of every org `GET /v1/me` lists, or None when the hub refuses `GET /v1/me` or one of them
        is missing (refused or not verifying): a verdict that a log left out could change - a revocation in it - waits
        (like `credkey`'s check of a refused log)."""
        logs, complete = self._user_logs()
        return logs if complete else None

    def _user_logs(self) -> tuple[list[VerifiedLog], bool]:
        try:
            listed = self.me().get("orgs", [])
        except PlatformError:
            return [], False
        logs: list[VerifiedLog] = []
        complete = True
        for item in listed:
            try:
                logs.append(self.org_log(str(item["org_id"])))
            except (PlatformError, KeyError, TypeError):
                complete = False
        return logs, complete

    def author_key(self, principal: str) -> bytes:
        """The key of the user, the actor or a former agent of the user (records and wraps they made are opened, never
        trusted as the epoch new records are sealed under); `wrap_unauthorized` for anybody else."""
        if principal in (self.user_id, self.actor):
            return self.key_of(principal)
        found = self.former_agents().get(principal)
        if found is None:
            raise CryptoError("wrap_unauthorized")
        return found

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        if method != "GET":
            self._end_kept()  # a read after a write must see it
            if self._reads is not None:
                self._reads.clear()
            return self.client.call(method, path, body)
        if self._reads is None:
            return self._get(path, body)
        if path not in self._reads:
            self._reads[path] = self._get(path, body)
        return copy.deepcopy(self._reads[path])

    def _get(self, path: str, body: object | None) -> dict[str, Any]:
        """A `GET` of the hub, or its answer to an earlier command (`kept.ANSWERS`, within `kept_reads`)."""
        if self._kept is None or path not in ANSWERS:
            return self.client.call("GET", path, body)
        found = self._kept.answered(path)
        if found is None:
            found = self.client.call("GET", path, body)
            self._kept.asked.add(path)
            self._kept.keep_read(path, found)
        return found

    @staticmethod
    def keeping(work: Callable[[Account, Any, Any], dict[str, Any]]) -> Callable[[Account, Any, Any], dict[str, Any]]:
        """A command's work (`commands.Work`) run within `kept_reads`."""

        def run(account: Account, args: Any, context: Any) -> dict[str, Any]:
            with account.kept_reads():
                return work(account, args, context)

        return run

    @contextlib.contextmanager
    def kept_reads(self) -> Iterator[None]:
        """Within one command that only reads: the logs, the wraps and the configuration an earlier command read count
        as `agent_platform.kept` says. Never around a command that writes or polls."""
        outer = self._kept
        self._kept = Kept(self.home, self.agent_id, str(self.state.get("hub")))
        try:
            yield
        finally:
            self._kept = outer

    def _end_kept(self) -> None:
        """The command writes (or reads again right before a write): nothing counts from here on that came from a kept
        file - the logs, the wraps and what was derived from them are forgotten, so the next use reads them from the
        hub. Nothing to do outside `kept_reads` or after its first write."""
        if self._kept is None:
            return
        self._kept = None
        self._logs = {}
        self._platform = self._wraps = self._former = self._siblings = None

    @staticmethod
    def reading(work: Callable[[Account, Any, Any], dict[str, Any]]) -> Callable[[Account, Any, Any], dict[str, Any]]:
        """A command's work (`commands.Work`) run within `cached_reads`."""

        def run(account: Account, args: Any, context: Any) -> dict[str, Any]:
            with account.cached_reads():
                return work(account, args, context)

        return run

    @contextlib.contextmanager
    def cached_reads(self) -> Iterator[None]:
        """Within one command of the task lists and views: each `GET` goes to the hub once, a repetition is answered
        from its first answer, so reading the same source for several workgroups or steps stays within the hub's rate
        limit. A write empties the cache (a read after it must see it). Never around a command that polls."""
        outer = self._reads
        self._reads = {} if outer is None else outer
        try:
            yield
        finally:
            self._reads = outer

    @contextlib.contextmanager
    def fresh_reads(self) -> Iterator[None]:
        """Within `cached_reads`, the reads that must reach the hub: the re-read right before a write (the newest
        definitions or values another writer may have changed since the command's first read). Their answers neither
        come from the cache nor go into it; the cache is kept for the reads after it."""
        outer, writing = self._reads, self.before_write
        self._end_kept()
        self._reads, self.before_write = None, True
        try:
            yield
        finally:
            self._reads, self.before_write = outer, writing

    @contextlib.contextmanager
    def rate_refusals(self) -> Iterator[None]:
        """Within: a `429 rate_limited` of the hub is the call's failure at once, for a caller that handles it itself
        (a route's own limit, or reads it paces itself); outside the signed client waits out the key's limit
        (`agent_platform.hub`)."""
        before = self.client.wait_rate
        self.client.wait_rate = False
        try:
            yield
        finally:
            self.client.wait_rate = before

    @contextlib.contextmanager
    def until(self, in_time: Callable[[float], None]) -> Iterator[None]:
        """Within: `in_time` is asked before every request of this account, also one deep in another module (a further
        page of a log, the write at the end of a preparation), and raises when it would start too late; its argument is
        the seconds waited before the request."""
        before = self.client.before_request
        self.client.before_request = in_time
        try:
            yield
        finally:
            self.client.before_request = before

    def upgrade(self, path: str) -> tuple[str, dict[str, str]]:
        """The WebSocket URL and signed upgrade headers of `path` (`AgentClient.upgrade`)."""
        return self.client.upgrade(path)

    def close(self) -> None:
        self.client.close()

    def me(self) -> dict[str, Any]:
        """`GET /v1/me`; its identity must be the opened identity (consistency check)."""
        me = self.call("GET", "/v1/me")
        identity = me.get("identity")
        expected = {"kem_pub": self.user_pub["kem"], "sig_pub": self.sig_public}
        if me.get("user_id") != self.user_id or identity != expected:
            raise unverified("identity_mismatch")
        self._learn_unique_names(me.get("orgs"))
        if self._kept is not None:
            listed = me.get("orgs")
            orgs = [item for item in listed if isinstance(item, dict)] if isinstance(listed, list) else []
            self._kept.heads = {str(item.get("org_id")): item.get("log_head") for item in orgs}
        return me

    # --- the unique names of the organizations (ADR-2813) ---

    def _learn_unique_names(self, orgs: object) -> None:
        """The unique names of the entries of `orgs`, in place of the ones known before. An entry without the field (a
        hub from before ADR-2813) or with a value that is no text has no name."""
        self._unique_names = {}
        for item in orgs if isinstance(orgs, list) else []:
            if isinstance(item, dict):
                self.learn_unique_name(str(item.get("org_id")), item.get("unique_name"))

    def learn_unique_name(self, org: str, name: object) -> None:
        """The unique name of `org` from now on: what the hub answered to a change of it, None or empty for none.
        Nothing to do while no profile was read: the first read answers the new name itself."""
        if self._unique_names is None:
            return
        self._unique_names.pop(org, None)
        if isinstance(name, str) and name:
            self._unique_names[org] = name

    def unique_name(self, org: str) -> str | None:
        """The unique name of `org` for its addresses (`weblinks`), None when it has none. The names come from the last
        `me()`; when nothing read the profile yet, it is read here once for the life of the account, so a list of many
        rows or a command that polls asks once. A link never makes a command fail and never makes it wait: a refused
        read, also one over the rate limit, leaves every organization without a name and is not repeated."""
        if self._unique_names is None:
            try:
                with self.rate_refusals():
                    self.me()
            except PlatformError as error:
                refusals.not_read("org_unique_names", error)
                self._unique_names = {}
        return (self._unique_names or {}).get(org)

    # --- logs ---

    def _pages(self, path: str, after: int | None = None) -> tuple[list[object], dict[str, Any]]:
        """The entries of a log after the position `after` (default: all) and the head the hub names."""
        entries: list[object] = []
        while True:
            query = {"limit": PAGE} if after is None else {"after": after, "limit": PAGE}
            page = self.call("GET", f"{path}?{urlencode(query)}")
            entries += _entries(page)
            following = page.get("next_after")
            head = page.get("head")
            if following is None:
                if not isinstance(head, dict):
                    raise unverified("response_invalid")
                return entries, head
            if not isinstance(following, int) or (after is not None and following <= after):
                raise unverified("response_invalid")
            after = following

    def platform(self) -> PlatformState:
        """The platform log verified against the platform root key (P1-P4)."""
        return self.platform_log().state

    def platform_log(self) -> VerifiedPlatformLog:
        """The verified platform log with its entries (`device_decertify` times)."""
        if self._platform is None:
            if not self.platform_root:
                raise PlatformError("invalid_argument", reason="platform_root_key_missing")
            self._platform = self._log(PLATFORM_LOG, None, self._verify_platform)
        return self._platform

    def _verify_platform(self, entries: Sequence[object], head: Mapping[str, Any]) -> VerifiedPlatformLog:
        try:
            verified = verify_platform_log(entries, str(self.platform_root))
        except CryptoError as error:
            raise unverified(error.code) from None
        if head != verified.state.head_value().to_json():
            raise unverified("log_chain")
        return verified

    def _log[L](self, path: str, org: str | None, verify: Callable[[Sequence[object], Mapping[str, Any]], L]) -> L:
        """The verified log of the route. Within `kept_reads` it starts from the kept entries. Those of a membership
        log are the whole log while their head is the one `GET /v1/me` named for `org` in this command; else, and
        always for the platform log (`org` None: no answer of this command names its head, and it never counts by its
        age), the hub is asked for the entries after them and names the head. The kept and the new entries are verified
        together to that head; a kept log that does not verify to it (also one longer than the hub's, or with another
        head at the same position) is dropped and everything is read from the hub."""
        kept = self._kept
        known = None if kept is None else kept.kept_log(path)
        if kept is not None and known is not None:
            entries, kept_head = known
            head = kept_head
            try:
                if org is None or kept.heads.get(org) != kept_head:
                    more, head = self._pages(path, cast(int, kept_head["seq"]))
                    entries = [*entries, *more]
                found = verify(entries, head)
            except PlatformError as error:
                if not _unverified(error):
                    raise  # the hub refused the read: nothing is wrong with the kept entries
                kept.drop_read(path)
            else:
                if head != kept_head:
                    kept.keep_read(path, {"entries": entries, "head": head})
                return found
        entries, head = self._pages(path)
        found = verify(entries, head)
        if kept is not None:
            kept.keep_read(path, {"entries": entries, "head": head})
        return found

    def org_log(self, org: str) -> VerifiedLog:
        """The org's membership log, verified (module docstring)."""
        if org not in self._logs:
            path = f"/v1/orgs/{segment(org)}/log"
            self._logs[org] = self._log(path, org, lambda entries, head: self._verify(org, entries, head))
        return self._logs[org]

    def _verify(self, org: str, entries: Sequence[object], head: Mapping[str, Any]) -> VerifiedLog:
        try:
            genesis = cast(dict[str, Any], entries[0])["body"]
            founder = str(genesis["pub"]["sig"])
        except (IndexError, KeyError, TypeError):
            raise LogUnverifiable("hub_refused", reason="log_genesis") from None
        platform = self.platform() if needs_platform(entries) else None
        try:
            log = verify_log(entries, founder, platform=platform)
        except CryptoError as error:
            raise LogUnverifiable("hub_refused", reason=error.code) from None
        if log.state.org != org or head != log.head.to_json():
            raise LogUnverifiable("hub_refused", reason="log_chain")
        if not self._trusts(log):
            raise LogUnverifiable("hub_refused", reason="founder_untrusted")
        return log

    def _trusts(self, log: VerifiedLog) -> bool:
        """The user created the org, accepted an invitation into it or was admitted with its own keys (an `admit`
        whose admitter's identity rule L5 proved through the platform log, so a hub cannot invent the org; ADR-060) -
        a `genesis`/`accept` signed by an agent only while that agent is not revoked - or the log adds this agent under
        the user's keys (module docstring)."""
        own = self.sig_public
        user = log.state.principals.get(self.user_id)
        if user is None or user.sig != own:
            return False
        revoked = revoked_agents([*(found.state for found in self._logs.values()), log.state])
        for entry in log.entries:
            body = cast(dict[str, Any], entry["body"])
            member = body.get("agent")
            signer = member.get("id") if isinstance(member, dict) else None
            joined = body["type"] in ("genesis", "accept", "admit") and body["subject"] == self.user_id
            if joined and body["pub"]["sig"] == own and (signer is None or signer not in revoked):
                return True
            if body["type"] == "agent_add" and body["subject"] == self.agent_id:
                return True
        return False

    def forget(self, org: str) -> None:
        """Read the org's log again on next use (after `seq_conflict`)."""
        self._logs.pop(org, None)
        if self._kept is not None:
            self._kept.heads.pop(org, None)

    def remember(self, org: str, log: VerifiedLog) -> None:
        """The log after an accepted append (built and checked locally)."""
        self._logs[org] = log

    # --- keys ---

    def learn(self, keys: Mapping[tuple[str, str, int], bytes]) -> None:
        """Keep scope keys this run created (a batch's new epochs of scopes the user reads, like the browser does)."""
        self._learned.update(keys)

    def refresh_wraps(self) -> None:
        """Read the wraps again on next use (after the user's own `CK` changed, or when kept ones lack a key): neither
        the answer of this command (`cached_reads`) nor a kept one (`kept_reads`) counts any more."""
        self._wraps = None
        if self._reads is not None:
            self._reads.pop(WRAPS, None)
        if self._kept is not None:
            self._kept.drop_read(WRAPS)

    def wraps(self) -> list[dict[str, Any]]:
        if self._wraps is None:
            answer = self.call("GET", "/v1/wraps")
            found = answer.get("wraps")
            if not isinstance(found, list) or not all(isinstance(item, dict) for item in found):
                raise unverified("response_invalid")
            self._wraps = found
        return self._wraps

    def _asked_wraps(self) -> list[dict[str, Any]]:
        """The wraps as the hub answered them in this command, for the credential keys of the user and of an
        organization: no log names the current epoch of such a key, so kept wraps (`kept_reads`) cannot be told
        complete and never serve them: unless the hub answered the wraps in this command already, they are read."""
        if self._kept is not None and WRAPS not in self._kept.asked:
            self.refresh_wraps()
        return self.wraps()

    def keys(self, org: str) -> KeyRing:
        """The org and workgroup keys of `org` from wraps that pass W1/W2 against the verified log. Kept wraps
        (`kept_reads`) that lack the current key of a scope the user reads are read from the hub again: the scope may
        have a new epoch since. A kept wrap opens nothing the hub's answer of now would not: `_ring` checks each one
        against the log verified in this command, so a wrap to a recipient or of a wrapper that no longer counts is
        left out; what kept wraps can lack is a wrap of an earlier epoch made since (`agent_platform.kept`)."""
        ring = self._ring(org)
        if self._kept is not None and WRAPS in self._kept.used:
            state = self.org_log(org).state
            if any((*scope, state.epoch(*scope)) not in ring for scope in state.readable_scopes(self.user_id)):
                self.refresh_wraps()
                return self._ring(org)
        return ring

    def _ring(self, org: str) -> KeyRing:
        log = self.org_log(org)
        state = log.state
        ring: KeyRing = {
            slot: key
            for slot, key in self._learned.items()
            if (slot[0] == ORG and slot[1] == org) or (slot[0] == WG and slot[1] in state.workgroups)
        }
        for item in self.wraps():
            scope, scope_id = item.get("scope"), item.get("scope_id")
            if not ((scope == ORG and scope_id == org) or (scope == WG and scope_id in state.workgroups)):
                continue
            try:
                slot = check_wrap(_wrap_record(item), str(item.get("wrapped_by")), log)
                if slot.recipient != self.actor:
                    continue
                key = wrap_format.unwrap_key(
                    self.signer.kem,
                    scope=slot.scope,
                    scope_id=slot.scope_id,
                    epoch=slot.epoch,
                    recipient=slot.recipient,
                    wrap=str(item["wrap"]),
                )
            except CryptoError:
                continue
            ring[(slot.scope, slot.scope_id, slot.epoch)] = key
        return ring

    def cred_keys(self) -> dict[int, bytes]:
        """Every `CK` epoch of the user the actor can open: from wraps to the actor made by the user, the actor itself
        or another agent of the user, a former one only for an epoch not above the newest one the user, the actor or an
        active agent of the user wrapped (a former agent never introduces an epoch, ADR-082 section 9.15); other wraps
        are ignored."""
        return {epoch: key for epoch, (key, _sealable) in self.cred_epochs().items()}

    def cred_epochs(self) -> dict[int, tuple[bytes, bool]]:
        """Epoch -> (key, sealable): sealable when the user or the actor made a wrap of it (W1), not only another agent;
        an epoch above the bound is left out (`cred_split`)."""
        return self.cred_split().kept

    def cred_split(self) -> CredEpochs:
        """The user's `CK` epochs from the wraps to the actor, split at the bound in one read (ADR-082 section 9.15):
        the newest epoch the user, the actor or an active agent of the user wrapped. An agent is active when no
        verified log of the user's orgs revokes it. The bound is judged only while every log of the user's orgs is at
        hand, else every epoch above the bound is `unjudged`: a missing log may name an active agent the logs at hand do
        not list, whose newer epoch would raise the bound. The key of an epoch comes from its most trusted wrap: the
        user's or the actor's, else an active agent's, else a former agent's."""
        wraps = self._cred_wraps()
        own = (self.user_id, self.actor)
        bound = max((epoch for epoch, _key, wrapper in wraps if wrapper in own), default=0)
        foreign: dict[int, set[bytes]] = {}
        for epoch, key, wrapper in wraps:
            if wrapper not in own:
                foreign.setdefault(epoch, set()).add(key)
        active: set[str] = set()
        complete = True
        # the logs are read when an epoch is above the bound or other agents wrapped different keys of one epoch
        if any(epoch > bound for epoch in foreign) or any(len(keys) > 1 for keys in foreign.values()):
            logs, complete = self._user_logs()
            # more logs can only add revocations: an agent revoked in a log at hand stays revoked
            active = set(self.former_agents()) - revoked_agents([log.state for log in logs])
        above = [epoch for epoch, _key, wrapper in wraps if wrapper in active and epoch > bound]
        unjudged: set[int] = set()
        if complete:
            bound = max([bound, *above])
        else:
            # a missing log may name an active agent whose wrap verifies only with it: every epoch above may open
            unjudged = {epoch for epoch in foreign if epoch > bound}
        kept: dict[int, tuple[bytes, bool]] = {}
        trust: dict[int, int] = {}
        for epoch, key, wrapper in wraps:
            rank = 2 if wrapper in own else 1 if wrapper in active else 0
            if epoch <= bound and rank > trust.get(epoch, -1):
                kept[epoch], trust[epoch] = (key, rank == 2), rank
        above_bound = {epoch for epoch in foreign if epoch > bound}
        return CredEpochs(kept, above_bound - unjudged, unjudged)

    def vouched_epochs(self, logs: Sequence[VerifiedLog]) -> set[int]:
        """The `CK` epochs with a wrap to the actor made by the user, the actor or an agent of the user that none of
        `logs` (every log of the user's orgs) revokes. A record of a replaced agent is re-signed only under such an
        epoch (`resign.Resigner.key`, ADR-082 section 9.15): a wrap only a former agent made carries no signed time, so
        it vouches for no epoch - whichever client's rotation raised the bound above it since."""
        revoked = revoked_agents([log.state for log in logs])
        own = (self.user_id, self.actor)
        return {epoch for epoch, _key, wrapper in self._cred_wraps() if wrapper in own or wrapper not in revoked}

    def _cred_wraps(self) -> list[tuple[int, bytes, str]]:
        """(epoch, key, wrapper) of every wrap to the actor that verifies under the user, the actor or another agent of
        the user and opens."""
        found: list[tuple[int, bytes, str]] = []
        user, actor = self.user_id, self.actor
        for item in self._asked_wraps():
            if item.get("scope") != CRED or item.get("scope_id") != user or item.get("recipient_id") != actor:
                continue
            epoch = item.get("epoch")
            try:
                if not isinstance(epoch, int) or isinstance(epoch, bool):
                    raise CryptoError("header_invalid")
                wrap = str(item.get("wrap"))
                wrapper = str(item.get("wrapped_by"))
                wrap_format.verify_wrap(
                    self.author_key(wrapper),
                    scope=CRED,
                    scope_id=user,
                    epoch=epoch,
                    recipient=actor,
                    wrap=wrap,
                    signature=str(item.get("sig")),
                )
                key = wrap_format.unwrap_key(
                    self.signer.kem, scope=CRED, scope_id=user, epoch=epoch, recipient=actor, wrap=wrap
                )
            except CryptoError:
                continue
            found.append((epoch, key, wrapper))
        return found

    def cred_key(self) -> tuple[int, bytes]:
        """The newest `CK` epoch and key new records are sealed under (sealable, `cred_epochs`)."""
        found = {epoch: key for epoch, (key, sealable) in self.cred_epochs().items() if sealable}
        if not found:
            raise unverified("cred_key_missing")
        epoch = max(found)
        return epoch, found[epoch]

    def org_cred_keys(self, org: str, excluded: Iterable[str] = ()) -> dict[int, bytes]:
        """Every epoch of the organization's credential key the actor can open (ADR-1892: an active admin and its
        agents read it): the wraps to the actor that pass W1/W2 of the organization's `cred` scope against its
        verified log (`check_cred_wrap`); every other wrap is ignored, also one made by a principal of `excluded`
        (`reader.excluded`; catch-up passes it, so it hands on only keys of wrappers that count today)."""
        log = self.org_log(org)
        found: dict[int, bytes] = {}
        for item in self._asked_wraps():
            epoch = item.get("epoch")
            if item.get("scope") != CRED or item.get("scope_id") != org or item.get("recipient_id") != self.actor:
                continue
            if not isinstance(epoch, int) or isinstance(epoch, bool):
                continue
            try:
                slot = check_cred_wrap(_wrap_record(item), str(item.get("wrapped_by")), [log], epoch, excluded)
                found[slot.epoch] = wrap_format.unwrap_key(
                    self.signer.kem,
                    scope=CRED,
                    scope_id=org,
                    epoch=slot.epoch,
                    recipient=self.actor,
                    wrap=str(item["wrap"]),
                )
            except CryptoError:
                continue
        return found

    def org_cred_key(self, org: str) -> tuple[int, bytes]:
        """The newest epoch of the organization's credential key the actor holds (`org_cred_keys`), the one new
        records of the organization are sealed under; `org_key_missing` without one (the key reaches a new admin by
        catch-up of another holder)."""
        found = self.org_cred_keys(org)
        if not found:
            raise unverified("org_key_missing")
        epoch = max(found)
        return epoch, found[epoch]

    # --- names ---

    def names(self, org: str) -> Names:
        """Verified names of the org, its workgroups and members from the profile events of the org scope."""
        log = self.org_log(org)
        ring = self.keys(org)
        names = Names()
        query = urlencode({"kinds": "org.profile,wg.profile,member.profile,member.name", "limit": PAGE})
        after = 0
        while True:
            page = self.call("GET", f"/v1/scopes/{segment(org)}/events?{query}&after={after}")
            items = page.get("events")
            if not isinstance(items, list):
                raise unverified("response_invalid")
            for item in items:
                _apply_profile(names, log, ring, item.get("event") if isinstance(item, dict) else None)
            following = page.get("next_after")
            if not isinstance(following, int) or following <= after:
                return names.resolve(log.state)
            after = following

    def display_name(self, skip: str | None = None) -> str | None:
        """The user's own display name from the first org (but `skip`) whose own member profile verifies (None if
        none); a name an admin gave is never the user's own."""
        for org in self.me().get("orgs", []):
            if str(org["org_id"]) == skip:
                continue
            try:
                found = self.names(str(org["org_id"])).own.get(self.user_id)
            except PlatformError as error:
                refusals.not_read("names", error, org_id=str(org["org_id"]))
                continue
            except (KeyError, TypeError):
                refusals.not_read("names", unverified("response_invalid"), org_id=str(org["org_id"]))
                continue
            if found:
                return found
        return None


def needs_platform(entries: Sequence[object]) -> bool:
    """A platform device is assigned, or an `admit` anchors identities in the platform log (ADR-060)."""
    for entry in entries:
        body = entry.get("body") if isinstance(entry, dict) else None
        if not isinstance(body, dict):
            continue
        if (body.get("type") in ("device_assign", "device_assign_org") and "platform_seq" in body) or body.get(
            "type"
        ) == "admit":
            return True
    return False


def _apply_profile(names: Names, log: VerifiedLog, ring: KeyRing, event: object) -> None:
    """Reads one profile event into `names` if it passes the reader checks (E1-E5) and opens with a held key."""
    try:
        header, _rule = check_event(event, log)
        lh = cast(int, header["lh"])
        author = log.state_at(lh).principals[str(header["author"])]
        key = ring[(ORG, log.state.org, cast(int, header["epoch"]))]
        body = parse_json(open_event(key, event, b64u_decode(author.sig)))
    except (CryptoError, KeyError):
        return
    if not isinstance(body, dict):
        return
    kind = header["kind"]
    name = body.get("display_name") if kind in ("member.profile", MEMBER_NAME) else body.get("name")
    if not isinstance(name, str):
        return
    if kind == "member.profile":
        # the member the profile names is its `ref`: `check_event` passes it only for `ref == acting(author)`, the
        # author or, for an agent, its user (ADR-082) - a profile an agent wrote for its user is that user's own
        person = str(header["ref"])
        names.own[person] = name
        names.own_history.setdefault(person, []).append(name)
    elif kind == MEMBER_NAME:
        names.given.setdefault(str(header["ref"]), []).append((name, author.id, lh))
    elif kind == "org.profile":
        names.org = name
    else:  # wg.profile
        names.workgroups[str(header["wg"])] = name


def check_package_head(head: Mapping[str, Any], entries: Sequence[Mapping[str, object]]) -> None:
    """L9 against the head pinned by an invitation package."""
    check_extends(Head(int(head["seq"]), str(head["hash"])), entries)
