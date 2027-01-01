"""ADR-418 and ADR-1892 as amended on 2026-12-23, the agent tool's side (`agent_platform.orgkas`, `kas_mailbox`,
`orgsubs`): the organization's KAS login against a small in-memory hub that keeps every record sealed and answers as
the hub does (`404` for anybody who is no active admin, version and epoch checks, the move in one step). The keys are
real: the organization's record opens with the organization's key only, which the hub double hands to the admins of
each epoch. A second admin who did not store the login shows and reveals it and runs the `--from-kas` dry run; a member,
a former admin and an admin of another organization get nothing; the rotation keeps it readable for the admins that
remain; the move loses nothing; no secret reaches an answer but the explicit reveal, an error, a log or the hub in
clear. The KAS API is mocked completely (`fakes/kas.py`)."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import secrets
from collections import defaultdict
from collections.abc import Callable
from copy import copy
from datetime import UTC, datetime, timedelta
from functools import cached_property, partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_hub.errors import ERROR_STATUSES
from agent_platform import (
    cli,
    commands,
    credentials,
    creds,
    devicereq,
    errors,
    identities,
    kas,
    kas_mailbox,
    orgkas,
    orgsubs,
    relay,
    resign,
    subscriptions,
    upkeep,
)
from agent_platform import hub as hub_client
from agent_platform.account import Account, LogUnverifiable
from agent_platform.errors import PlatformError
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.credential import new_header, open_credential, seal_credential
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, body_json, canonical, format_time
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.platform import verify_platform_log
from agent_runner.crypto.log.state import DEVICE
from agent_runner.crypto.log.verify import VerifiedLog, verify_log
from agent_runner.crypto.log.wraps import cred_readers

from .fakes import onelist
from .fakes.kas import PASSWORD, KasFake
from .fakes.kas import account as mail_account
from .test_identities import COMPANY

Json = dict[str, Any]
TS = "2026-12-23T12:00:00.000Z"
KAS_LOGIN = "w0000000"
SECRET = "KASCANARY-org-password-77"
"""The organization's KAS password: only the explicit reveal prints it."""
SUB = "claude_subscription"
OTHER_ORG = "01930001-0000-7000-8000-00000000beef"
BOTH: Json = {"org_kas": True, "org_subscriptions": True}
"""The switches of a hub with the organization's KAS login on: it needs both (`orgkas.org_kas_on`)."""
PLATFORM = verify_platform_log(v.platform_builder().entries, v.sig_pk("root")).state
"""The platform log with the identity anchors an `admit` is checked against (ADR-060)."""


def _builder() -> v.LogBuilder:
    """An org of `alice` (admin, founder), `carol` (a second admin), `bob` (member) and an assigned `device`."""
    builder = v.LogBuilder()
    builder.genesis()
    builder.invite_user("alice", "carol", role="admin")
    builder.accept("carol")
    builder.invite_user("alice", "bob")
    builder.accept("bob")
    builder.invite_device("alice", "device", [v.W0])
    builder.accept("device", "device")
    return builder


def refused(code: str, **detail: object) -> PlatformError:
    """A verified refusal of the hub, built by the real `agent_platform.hub.refused` with the status the hub answers
    for `code` (`agent_hub.errors.ERROR_STATUSES`), so every field of production - `status` included - is there."""
    return hub_client.refused(code, ERROR_STATUSES[code][0], detail=dict(detail))


class Hub:
    """The routes the commands call, with the records as the hub keeps them (module docstring)."""

    older = False
    """A hub before the one list of both providers (PR-3381): it refuses `list=one`."""

    def __init__(self, builder: v.LogBuilder) -> None:
        self.builder = builder
        self.log = verify_log(builder.entries, v.sig_pk("alice"), platform=PLATFORM)
        self.org = self.log.state.org
        self.others = defaultdict[str, VerifiedLog](partial(copy, self.log))
        """Every other organization a person names (`Person.org_log`) -> its log; as a rule one its members joined."""
        self.features: Json = dict(BOTH)
        """The switches of `GET /v1/config`: the organization's KAS login is on exactly while both are on (`on`)."""
        self.keys: dict[int, tuple[bytes, set[str]]] = {}
        """Epoch -> the organization's key and the recipients of the wraps the tool sent for it (`_rotate`): for the
        test's own checks only; a person's keys come from the signed wraps (`Person.org_cred_keys`)."""
        self.wraps: list[Json] = []
        """The wraps the tool sent, as `GET /v1/wraps` serves them, with the hub's `wrapped_by` (the sender)."""
        self.drawn = b""
        self.org_record: Json | None = None
        self.own: dict[str, Json] = {}
        """User -> the user's own `kas` record from before."""
        self.subs: dict[str, Json] = {}
        """The organization's subscriptions."""
        self.own_subs: dict[str, tuple[str, Json]] = {}
        """Record -> (owner, record) of the users' own subscriptions."""
        self.reveals: list[tuple[str, int]] = []
        self.deletes: list[tuple[str, int]] = []
        """(caller, version) of every delete of the organization's record the hub took."""
        self.sub_puts: list[tuple[str, str, str]] = []
        """(caller, record, owner) of every `PUT /v1/subscriptions/{id}`."""
        self.events: list[str] = []
        """The order of the takeover's steps: `provider` (a password set), `store`, `check` (a device request)."""
        self.calls: list[tuple[str, str, str]] = []
        self.refuse_reveal = False
        self.conflicts = 0
        """Moves refused as `version_conflict` before one is taken."""
        self.put_conflicts = 0
        """`PUT .../kas` refused as `version_conflict` before one is taken."""
        self.kas_answer: Any = None
        """In place of the answer of `GET .../kas`: an answer, or an exception to raise."""
        self.gone: set[str] = set()
        """Subscriptions the list names that are gone when read (`404`)."""
        self.unreadable: set[str] = set()
        """Subscriptions whose read the hub does not answer (`unavailable`)."""
        self.answers: dict[str, Json] = {}
        """The device's answers of `mailbox.check` by request ID (`boundary`; default valid)."""
        self.chosen: list[object] = []
        """The organization each device choice of the takeover named (`boundary`)."""
        self.session = False
        """The caller is an agent paired to a session: the hub's refusals of `agent_hub.credentials.orgkas` (`403
        human_only` on the routes of the KAS login and on the rotation while it is held, no `kas` item listed)."""
        self.before_write: list[Any] = []
        """Steps run once right before the next write of the KAS login or rotation is judged: another admin's change
        that lands between the caller's read and its write."""
        self.company: dict[str, Json] = {}
        """The organization's company GitHub records (`PUT /v1/github-identities/{id}` with `key`)."""
        self.unchecked: list[str] | None = None
        """The subscriptions the list names in `unchecked`; None: the answer of an older hub."""

    @cached_property
    def asks(self) -> Json:
        """What a hub that asks an agent for another act changes of its statement (`_statement`); a test sets it."""
        return {}

    @cached_property
    def proofs(self) -> dict[str, bytes]:
        """The open proofs of a reveal by an agent: the challenge of each (`_asked`, `_proven`)."""
        return {}

    @property
    def epoch(self) -> int:
        return max(self.keys, default=0)

    @property
    def on(self) -> bool:
        """The hub's rule (`agent_hub.credentials.routes.org_kas_on`): both switches on."""
        return all(self.features.get(name) is True for name in BOTH)

    @property
    def admins(self) -> set[str]:
        """The active admins by the verified log: the hub's right `org:admin`."""
        state = self.log.state
        return {principal for principal in state.principals if state.is_admin(principal)}

    def unassign_device(self) -> None:
        """Log entries of `alice` that take the device out of its workgroup: no reader of the key any more."""
        self.builder.add("device_unassign", "alice", device=v.pid("device"), wg=v.W0)
        self.builder.add("rotate", "alice", scope="wg", scope_id=v.W0, epoch=2)
        self.log = verify_log(self.builder.entries, v.sig_pk("alice"))

    def demote(self, label: str) -> None:
        """A log entry of `alice` that makes `label` a member: no admin and no reader of the key any more."""
        self.builder.add("role", "alice", subject=v.pid(label), role="member")
        self.log = verify_log(self.builder.entries, v.sig_pk("alice"))

    def _statement(self, caller: Person, body: Json, challenge: bytes) -> Json:
        """The statement of the hub for a reveal by an agent (`agent_hub.agents.proof.issue` with `orgkas.reveal_ask`),
        with what `self.asks` changes of it (a hub that asks for another act)."""
        content = canonical({"record_id": body["record_id"], "version": body["version"]})
        return {
            "act": "kas_reveal",
            "agent": caller.agent_id,
            "challenge": b64u_encode(challenge),
            "content": b64u_encode(hashlib.sha256(content).digest()),
            "expires": TS,
            "person": caller.user_id,
            "target": f"{self.org}/{body['record_id']}",
            **self.asks,
        }

    def _asked(self, caller: Person, body: Json) -> Json:
        proof_id, challenge = uuid7(), secrets.token_bytes(32)
        self.proofs[proof_id] = challenge
        return {"proof_id": proof_id, **self._statement(caller, body, challenge)}

    def _proven(self, caller: Person, body: Json) -> bool:
        """Whether the request carries the agent's signature over the statement of an open proof (used up here)."""
        proof = body.get("proof")
        if proof is None:
            return False
        challenge = self.proofs.pop(proof["proof_id"], None)
        if challenge is None:
            raise refused("challenge_mismatch")
        said = self._statement(caller, body, challenge)
        text = agent_crypto.act_text(
            act=said["act"],
            agent_id=said["agent"],
            challenge=challenge,
            content=b64u_decode(said["content"]),
            expires=said["expires"],
            person=said["person"],
            target=said["target"],
        )
        agent_crypto.verify_text(caller.agent.sig_public(), proof["signature"], text)
        return True

    def call(self, caller: Person, method: str, path: str, body: Any = None) -> Json:
        """The answer in the form the request asks for (`fakes.onelist`); `calls` names the paths without `list=one`."""
        plain, one = onelist.asked(path)
        if one and self.older:
            raise onelist.refusal()
        self.calls.append((caller.label, method, plain))
        answer = self._answer(caller, method, plain, body)
        if not one:
            return answer
        if plain == "/v1/me/subscriptions":
            return onelist.mine(answer, [], caller.user_id)
        return onelist.of_org(answer, self.org, sealed=plain.endswith("?records=sealed"))

    def _answer(self, caller: Person, method: str, path: str, body: Any) -> Json:  # noqa: PLR0911, PLR0912
        base = f"/v1/orgs/{self.org}"
        if (method, path) == ("GET", "/v1/config"):
            return {"features": dict(self.features)}
        if path.startswith("/v1/orgs/") and not (path.startswith(base) and caller.user_id in self.admins):
            raise refused("not_found")
        if path.startswith(f"{base}/kas"):
            if not self.on:  # the routes answer `404` while either switch is off
                raise refused("not_found")
            if self.session:
                raise refused("forbidden", reason="human_only")
            return self._kas(caller, method, path.removeprefix(f"{base}/kas"), body)
        if method == "GET" and path.split("?", maxsplit=1)[0] == f"{base}/subscriptions":
            rows = [self._meta(rid, self.subs[rid], self.org) for rid in self.subs]
            held = self.org_record is not None and not self.session
            records = [{"kind": "kas", "record": self.org_record}] if held else []
            listed: Json = {"subscriptions": rows, "program_records": records, "rotation_due": False}
            if self.unchecked is not None:  # an older hub sends none
                listed["unchecked"] = {"count": len(self.unchecked), "subscriptions": self.unchecked}
            if path.endswith("?records=sealed"):  # every record sealed as stored, in the same answer (ADR-1892 §6c)
                listed.update(records=[{"id": rid, "record": self.subs[rid]} for rid in self.subs], addresses=[])
            return listed
        if (method, path) == ("POST", f"{base}/credentials/rotate"):
            if self.session and self.org_record is not None:
                raise refused("forbidden", reason="human_only")
            return self._rotate(caller, body)
        if (method, path) == ("GET", "/v1/wraps"):
            return {"wraps": [dict(item) for item in self.wraps if item["recipient_id"] == caller.actor]}
        if method == "PUT" and path.startswith("/v1/subscriptions/"):
            return self._put_subscription(caller, path.rsplit("/", 1)[1], body)
        if (method, path) == ("GET", "/v1/me/credentials/kas"):
            if caller.user_id not in self.own:
                raise refused("not_found")
            return {"record": self.own[caller.user_id]}
        if (method, path) == ("GET", "/v1/me/credentials/openai_subscription"):
            raise refused("not_found")  # nobody here holds an own login of the second provider
        if (method, path) == ("PUT", "/v1/me/credentials/kas"):
            if self.on:
                raise refused("forbidden", reason="org_owned")
            self.own[caller.user_id] = body["record"]
            return {"version": body["record"]["header"]["version"]}
        if (method, path) == ("GET", "/v1/me/subscriptions"):
            mine = [(rid, rec) for rid, (owner, rec) in self.own_subs.items() if owner == caller.user_id]
            return {"subscriptions": [self._meta(rid, rec, caller.user_id) for rid, rec in mine]}
        if method == "GET" and path.startswith("/v1/subscriptions/"):
            rid = path.rsplit("/", 1)[1]
            if rid in self.unreadable:
                raise refused("unavailable")
            if rid in self.gone:
                raise refused("not_found")
            if rid in self.subs:
                return {"owner_id": self.org, "primary": False, "record": self.subs[rid]}
            owner, record = self.own_subs[rid]
            return {"owner_id": owner, "primary": False, "record": record}
        if (method, path) == ("GET", "/v1/me/mailboxes"):
            return {"mailboxes": []}
        if (method, path) == ("GET", "/v1/me/github-identities"):
            metas = [{**self._meta(rid, record, self.org), "owner_kind": "org"} for rid, record in self.company.items()]
            return {"identities": metas, "defaults": [], "choices": []}
        if method == "GET" and path.startswith("/v1/github-identities/"):
            rid = path.rsplit("/", 1)[1]
            return {"owner_id": self.org, "owner_kind": "org", "primary": False, "record": self.company[rid]}
        if method == "PUT" and path.startswith("/v1/github-identities/"):
            return self._put_company(caller, path.rsplit("/", 1)[1], body)
        raise AssertionError((method, path))

    def _put_company(self, caller: Person, rid: str, body: Json) -> Json:
        """A company record with the next epoch of the organization's key (`records.put_identity` with `key`): the
        epoch first (`version_conflict` with the expected one), then the rule of `records._new_org_epoch` - never while
        the organization's KAS login has an author that reads the key no more (`409 conflict` `org_rotate_first`)."""
        key = body["key"]
        if key["epoch"] != self.epoch + 1:
            raise refused("version_conflict", expected=self.epoch + 1)
        if self.org_record is not None:
            state = self.log.state
            persons = {r for r in cred_readers([state], self.org, frozenset()) if state.principals[r].kind != DEVICE}
            if self.org_record["header"]["author"] not in persons:
                raise refused("conflict", reason="org_rotate_first")
        recipients = set()
        for wrap in key["wraps"]:
            recipients.add(wrap["recipient_id"])
            self.wraps.append({**wrap, "wrapped_by": caller.actor})
        self.keys[key["epoch"]] = (self.drawn, recipients)
        self.company[rid] = body["record"]
        return {"version": body["record"]["header"]["version"]}

    def _delete(self, caller: Person, part: str) -> Json:
        """`DELETE .../kas?record_id=…&version=…`: the record the client read, by ID and version (`orgkas.delete` of
        the hub)."""
        query = dict(item.split("=", 1) for item in part.removeprefix("?").split("&")) if part else {}
        assert set(query) == {"record_id", "version"}, part
        stored = self.org_record
        if stored is None:
            raise refused("not_found")
        version = int(stored["header"]["version"])
        if (query["record_id"], query["version"]) != (stored["header"]["id"], str(version)):
            raise refused("version_conflict", expected=version)
        self.deletes.append((caller.label, version))
        self.org_record = None
        return {}

    def _kas(self, caller: Person, method: str, part: str, body: Any) -> Json:
        stored = self.org_record
        version = 0 if stored is None else int(stored["header"]["version"])
        if (method, part) == ("GET", ""):
            if isinstance(self.kas_answer, Exception):
                raise self.kas_answer
            if self.kas_answer is not None:
                return dict(self.kas_answer)
            if stored is None:
                raise refused("not_found")
            return {"record": stored, "updated_at": TS}
        if method == "DELETE":
            return self._delete(caller, part)
        if (method, part) == ("POST", "/reveal"):
            return self._reveal(caller, body)
        return self._kas_write(caller, method, part, body)

    def _reveal(self, caller: Person, body: Any) -> Json:
        """`POST .../kas/reveal`: the record the client opened, by ID and version; an agent with its own identity is
        answered the statement first and is recorded with its signature of it (`orgkas.reveal` of the hub)."""
        stored = self.org_record
        if self.refuse_reveal:
            raise refused("forbidden", reason="human_only")
        if stored is None:
            raise refused("not_found")
        version = int(stored["header"]["version"])
        if (body["record_id"], body["version"]) != (stored["header"]["id"], version):
            raise refused("version_conflict", expected=version)
        if caller.identity is None and not self._proven(caller, body):
            return {"proof": self._asked(caller, body)}
        self.reveals.append((caller.label, body["version"]))
        return {}

    def _kas_write(self, caller: Person, method: str, part: str, body: Any) -> Json:
        stored = self.org_record
        version = 0 if stored is None else int(stored["header"]["version"])
        steps, self.before_write = self.before_write, []
        for step in steps:
            step()
        header = body["record"]["header"]
        assert (header["owner"], header["kind"]) == (self.org, "kas")
        if header["epoch"] != self.epoch:
            raise refused("epoch_stale")  # `records.verify_record`: only the current epoch
        if (method, part) == ("PUT", ""):
            if self.put_conflicts:
                self.put_conflicts -= 1
                raise refused("version_conflict", expected=version)
            if body["expected_version"] != version:
                raise refused("version_conflict", expected=version)
            assert header["version"] == version + 1
            self.org_record = body["record"]
            return {"version": header["version"]}
        assert (method, part) == ("POST", "/move")
        if self.conflicts:
            self.conflicts -= 1
            raise refused("version_conflict", expected=0)
        own = self.own.get(caller.user_id)
        if own is None:
            raise refused("not_found")
        if body["expected_version"] != own["header"]["version"]:
            raise refused("version_conflict", expected=own["header"]["version"])
        if stored is not None:
            raise refused("conflict", reason="exists")
        assert (header["id"], header["version"]) == (own["header"]["id"], own["header"]["version"] + 1)
        # one step: the user's record disappears exactly when the organization's is stored
        self.org_record = body["record"]
        del self.own[caller.user_id]
        return {"version": header["version"]}

    def _put_subscription(self, caller: Person, rid: str, body: Json) -> Json:
        """`PUT /v1/subscriptions/{id}`: the next version of a subscription under its current owner, as the hub keeps
        it (the owner the header names must be the stored one, the version the next)."""
        header = body["record"]["header"]
        if rid in self.subs:
            stored, owner = self.subs[rid], self.org
        else:
            owner, stored = self.own_subs[rid]
        assert (header["owner"], header["version"]) == (owner, stored["header"]["version"] + 1), header
        assert body["expected_version"] == stored["header"]["version"]
        self.sub_puts.append((caller.label, rid, owner))
        self.events.append("store")
        if rid in self.subs:
            self.subs[rid] = body["record"]
        else:
            self.own_subs[rid] = (owner, body["record"])
        return {"version": header["version"]}

    def _rotate(self, caller: Person, body: Json) -> Json:
        steps, self.before_write = self.before_write, []
        for step in steps:
            step()
        if body["epoch"] != self.epoch + 1:
            raise refused("version_conflict", expected=self.epoch + 1)
        for record in body["records"]:
            header = record["header"]
            if header["kind"] == "kas":
                assert self.org_record is not None
                assert header["id"] == self.org_record["header"]["id"]
                self.org_record = record
            elif header["kind"] == "github":
                self.company[header["id"]] = record
            else:
                self.subs[header["id"]] = record
        # each person holds the epoch exactly when the tool sent a wrap of it for that person (as `GET /v1/wraps` would
        # hand it out); the hub's rule: the wraps reach every reader of the verified log
        recipients = set()
        for wrap in body["wraps"]:
            assert (wrap["scope"], wrap["scope_id"], wrap["epoch"]) == ("cred", self.org, body["epoch"])
            recipients.add(wrap["recipient_id"])
            self.wraps.append({**wrap, "wrapped_by": caller.actor})
        assert self.admins <= recipients
        self.keys[body["epoch"]] = (self.drawn, recipients)
        return {"epoch": body["epoch"], "records": len(body["records"])}

    @staticmethod
    def _meta(rid: str, record: Json, owner: str) -> Json:
        header = record["header"]
        return {
            "id": rid,
            "owner_id": owner,
            "created_at": TS,
            "updated_at": TS,
            "primary": False,
            "version": header["version"],
            "epoch": header["epoch"],
            "reading": None,
            "state": None,
            "need": None,
        }


class Person:
    """The parts of `agent_platform.account.Account` the commands use, for one person of the log (`label`)."""

    def __init__(self, hub: Hub, label: str, orgs: list[Json], *, agent: bool = False) -> None:
        self.hub, self.label, self.orgs = hub, label, orgs
        self.user_id = self.actor = v.pid(label)
        self.signer = v.identity(label)
        self.identity: object | None = None if agent else self.signer
        self.agent_id = uuid7()
        self.agent = v.identity(f"{label}-agent")
        """The agent's own keys (`Account.agent`): what an agent with its own identity proves an act with."""
        self.ck = {1: secrets.token_bytes(32)}

    def call(self, method: str, path: str, body: Any = None) -> Json:
        return self.hub.call(self, method, path, body)

    def me(self) -> Json:
        return {"orgs": self.orgs}

    def org_log(self, org: str) -> VerifiedLog:
        return self.hub.log if org == self.hub.org else self.hub.others[org]

    def all_user_logs(self) -> list[VerifiedLog]:
        """Every log of the person's organizations (`resign.Resigner`): the one organization's."""
        return [self.hub.log]

    def wraps(self) -> list[Json]:
        """The real read (`Account.wraps`): an answer of another shape is `hub_refused` `response_invalid`."""
        return Account.wraps(cast(Any, SimpleNamespace(_wraps=None, call=self.call)))

    def org_cred_keys(self, org: str) -> dict[int, bytes]:
        """The real rule (`Account.org_cred_keys`): each wrap to this person checked against the verified log
        (`check_cred_wrap`: W1/W2 of the organization's `cred` scope) and unwrapped with the person's own key."""
        return Account.org_cred_keys(cast(Any, self), org)

    def org_cred_key(self, org: str) -> tuple[int, bytes]:
        found = self.org_cred_keys(org)
        if not found:
            raise PlatformError("hub_refused", reason="org_key_missing")
        return max(found), found[max(found)]

    def cred_keys(self) -> dict[int, bytes]:
        return dict(self.ck)

    def cred_key(self) -> tuple[int, bytes]:
        return 1, self.ck[1]

    def key_of(self, _principal: str) -> bytes:
        return self.signer.sig_public()

    def sibling_key(self, _author: object) -> None:
        return None

    def former_agents(self) -> dict[str, bytes]:
        return {}

    def refresh_wraps(self) -> None:
        return None

    def forget(self, _org: str) -> None:
        return None

    def close(self) -> None:
        return None


def _team(org: str, role: str) -> Json:
    return {"org_id": org, "role": role, "private": False}


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    found = Hub(_builder())
    real = secrets.token_bytes

    def drawn(size: int) -> bytes:
        # the new key the tool draws for the organization: the hub double hands it to the admins of its epoch
        made = real(size)
        found.drawn = made
        return made

    monkeypatch.setattr(cast(Any, orgsubs).secrets, "token_bytes", drawn)
    return found


def person(hub: Hub, label: str, role: str = "admin", **options: Any) -> Person:
    return Person(hub, label, [_team(hub.org, role), {"org_id": uuid7(), "role": "admin", "private": True}], **options)


@pytest.fixture
def kas_api(monkeypatch: pytest.MonkeyPatch) -> KasFake:
    fake = KasFake()
    monkeypatch.setattr(kas, "client", lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)))
    monkeypatch.setattr(kas, "sleep", fake.pauses.append)
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    return fake


def _args(**given: Any) -> Any:
    return SimpleNamespace(**{"org": None, **given})


def store(who: Person, password: str = SECRET, org: str | None = None) -> Json:
    return orgkas.store(cast(Any, who), _args(login=KAS_LOGIN, org=org), password + "\n")


def _opened(hub: Hub, epoch: int) -> Json:
    assert hub.org_record is not None
    author = hub.org_record["header"]["author"]
    label = next(name for name in ("alice", "carol", "bob") if v.pid(name) == author)
    plain = open_credential(hub.keys[epoch][0], hub.org_record, v.identity(label).sig_public())
    return dict(json.loads(plain))


def _own_record(who: Person, password: str = SECRET) -> Json:
    """A person's own `kas` record from before, sealed under the person's `CK`."""
    fields = new_header(id=uuid7(), owner=who.user_id, kind="kas", version=1, epoch=1, author=who.actor, ts=TS)
    record = seal_credential(who.ck[1], fields, body_json({"login": KAS_LOGIN, "password": password}), who.signer.sig)
    who.hub.own[who.user_id] = record
    return record


def _no_secret(*texts: str) -> None:
    for text in texts:
        assert SECRET not in text


# --- store, show and reveal ---


def test_a_second_admin_who_did_not_store_it_shows_and_reveals_it(hub: Hub, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    alice, carol = person(hub, "alice"), person(hub, "carol")
    stored = store(alice)
    # the organization had no key yet: the first admin made epoch 1, then stored the record under it
    assert stored == {"stored": True, "version": 1, "kind": "kas", "org_id": hub.org, "login": KAS_LOGIN}
    assert _opened(hub, 1) == {"login": KAS_LOGIN, "password": SECRET}
    shown = orgkas.show(cast(Any, carol), _args())
    assert shown["kas"] == {"login": KAS_LOGIN, "version": 1, "author": alice.user_id, "updated_at": TS}
    revealed = orgkas.reveal(cast(Any, carol), _args())
    assert revealed == {"org_id": hub.org, "login": KAS_LOGIN, "version": 1, "password": SECRET}
    # the hub recorded the reveal before the password was handed out
    assert hub.reveals == [("carol", 1)]
    assert hub.calls.index(("carol", "POST", f"/v1/orgs/{hub.org}/kas/reveal")) == len(hub.calls) - 1
    # the second admin replaces it like the first
    assert store(carol, "KASCANARY-org-password-77-new")["version"] == 2
    _no_secret(json.dumps(stored), json.dumps(shown), caplog.text, json.dumps(hub.org_record))
    # delete
    deleted = orgkas.delete(cast(Any, carol), _args())
    assert deleted == {"org_id": hub.org, "kind": "kas", "deleted": True, "version": 2}
    assert hub.deletes == [("carol", 2)]
    with pytest.raises(PlatformError) as gone:
        orgkas.show(cast(Any, alice), _args())
    assert gone.value.fields["reason"] == "org_kas_missing"


def test_an_agent_with_its_own_identity_reveals_it_on_its_own_proof(hub: Hub, caplog: pytest.LogCaptureFixture) -> None:
    """ADR-4749 D5: the person's agent is answered the statement, signs it with its own key and is shown the password
    only after the request with that proof recorded the reveal; the password is in the command's answer alone."""
    caplog.set_level(logging.DEBUG)
    alice = person(hub, "alice")
    store(alice)
    agent = person(hub, "alice", agent=True)
    revealed = orgkas.reveal(cast(Any, agent), _args())
    assert revealed == {"org_id": hub.org, "login": KAS_LOGIN, "version": 1, "password": SECRET}
    assert hub.reveals == [("alice", 1)]
    url = ("alice", "POST", f"/v1/orgs/{hub.org}/kas/reveal")
    assert hub.calls[-2:] == [url, url]  # the statement, then the proof: the reveal is the last call
    assert hub.proofs == {}
    _no_secret(caplog.text)


@pytest.mark.parametrize(
    "asks",
    [
        {"act": "kas_delete"},
        {"target": f"{OTHER_ORG}/01930001-0000-7000-8000-00000000c0de"},
        {"person": "01930001-0000-7000-8000-00000000c0de"},
        {"agent": "01930001-0000-7000-8000-00000000c0de"},
        {"content": "A" * 43},
        {"more": "field"},
    ],
)
def test_the_agent_signs_no_statement_but_the_one_of_its_own_reveal(hub: Hub, asks: Json) -> None:
    """A hub answer that names another act, target, person, agent or content, or a further field, is signed by
    nobody: `response_invalid`, no second request, no password."""
    alice = person(hub, "alice")
    store(alice)
    agent = person(hub, "alice", agent=True)
    hub.asks = asks
    with pytest.raises(PlatformError) as refused_once:
        orgkas.reveal(cast(Any, agent), _args())
    assert refused_once.value.fields["reason"] == "response_invalid"
    url = ("alice", "POST", f"/v1/orgs/{hub.org}/kas/reveal")
    assert hub.calls.count(url) == 1
    assert hub.reveals == []
    _no_secret(json.dumps(refused_once.value.to_json()))


def test_a_reveal_the_hub_refuses_prints_no_password(hub: Hub) -> None:
    """The hub's own refusal (the agent of an ordinary session, an agent without full access): `human_only`."""
    alice = person(hub, "alice")
    store(alice)
    hub.refuse_reveal = True
    for who in (alice, person(hub, "alice", agent=True)):
        with pytest.raises(PlatformError) as remote:
            orgkas.reveal(cast(Any, who), _args())
        assert (remote.value.fields["reason"], remote.value.fields["hub_error"]) == ("human_only", "forbidden")
        _no_secret(json.dumps(remote.value.to_json()))
    assert hub.reveals == []
    # the tool refuses neither in a session: the hub decides by the agent that asks (`agent_platform.relay`)
    for words in (["credentials", "reveal-kas"], ["credentials", "move-kas", "--org", hub.org]):
        assert not relay.refused_in_session(words)


SOCKET = "/run/agent/orch.sock"
"""The relay socket of session mode (`relay.relay_path`)."""


def test_a_reveal_names_the_record_it_opened_and_shows_nothing_after_a_delete_and_store_anew(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The login is deleted and stored anew (version 1 again, another record) between the tool's opening and its
    report: the report names the record it opened by ID, so the hub refuses it (`version_conflict`), nothing is
    audited and no password is printed; the next reveal names the new record."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice)
    opened_before = orgkas.opened

    def opened_then_replaced(account: Any, org: str, record: object) -> Any:
        found = opened_before(account, org, record)
        hub.org_record = None
        store(alice, "KASCANARY-org-password-new")
        return found

    monkeypatch.setattr(orgkas, "opened", opened_then_replaced)
    with pytest.raises(PlatformError) as refused_error:
        orgkas.reveal(cast(Any, carol), _args())
    found = refused_error.value.to_json()
    assert (found["error"], found["hub_error"]) == ("hub_refused", "version_conflict")
    assert hub.reveals == []
    _no_secret(json.dumps(found))
    monkeypatch.setattr(orgkas, "opened", opened_before)
    assert orgkas.reveal(cast(Any, carol), _args())["password"] == "KASCANARY-org-password-new"
    assert hub.reveals == [("carol", 1)]


def test_the_kas_commands_run_through_the_command_line(
    hub: Hub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`credentials show-kas`, `reveal-kas`, `move-kas` and `delete-kas` dispatched by the tool's command line
    (`cli.run`, the commands of `creds._register_kas`) with the switch on: one JSON object each with exit status 0, the
    password only in the output of `reveal-kas`; a refusal exits 1 with its reason."""
    alice = person(hub, "alice")
    store(alice)
    monkeypatch.setattr(commands.Context, "account", lambda _self, _args: alice)
    monkeypatch.setattr(upkeep, "around", lambda _account, run: run())

    def run(*argv: str) -> tuple[int, Json, str]:
        out = io.StringIO()
        code = cli.run(list(argv), {"AGENT_PLATFORM_HOME": str(tmp_path)}, io.StringIO(""), out)
        text = out.getvalue()
        return code, json.loads(text), text

    code, shown, text = run("credentials", "show-kas")
    assert (code, shown["ok"], shown["kas"]["login"]) == (0, True, KAS_LOGIN)
    _no_secret(text)
    code, revealed, text = run("credentials", "reveal-kas")
    assert (code, revealed["ok"], revealed["password"]) == (0, True, SECRET)
    assert hub.reveals == [("alice", 1)]
    code, removed, text = run("credentials", "delete-kas")
    assert (code, removed["ok"], hub.org_record) == (0, True, None)
    _no_secret(text)
    own = _own_record(alice)
    code, moved, text = run("credentials", "move-kas")
    assert (code, moved["ok"]) == (0, True)
    assert hub.org_record is not None
    assert hub.org_record["header"]["id"] == own["header"]["id"]
    _no_secret(text)
    assert run("credentials", "delete-kas")[0] == 0
    code, missing, text = run("credentials", "show-kas")
    assert (code, missing["ok"], missing["error"], missing["reason"]) == (1, False, "not_found", "org_kas_missing")
    # the refusal names the organization it is about in every command of its `next`
    assert (missing["org_id"], missing["next"].count(f"--org {hub.org}")) == (hub.org, 2)
    # the password exactly as stored, also its spaces, tab and line break: the JSON string of the answer keeps them
    spaced = "  two  spaces\tand\na line  "
    store(alice, spaced)
    code, revealed, text = run("credentials", "reveal-kas")
    assert (code, revealed["password"]) == (0, spaced)
    assert json.dumps(spaced) in text


def test_in_a_session_the_hub_decides_who_uses_the_kas_login(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-4749 D6: in a session the tool refuses no command of the organization's KAS login itself - it cannot tell
    the person's hosted orchestrator from the agent of another session -, so every one of them reaches the hub, which
    serves the hosted orchestrator like its person and refuses the agent of an ordinary session (`human_only`);
    nothing changes for that one. Only `subscriptions mailbox --from-kas` stays refused there: it calls the mail
    provider from the computer the tool runs on, which a session's guest does not reach. With the switch off `set-kas`
    stores the user's own login there as before, and without a KAS login the rotation runs there as before."""
    alice = person(hub, "alice")
    store(alice)
    for words in (
        ["credentials", "show-kas"],
        ["credentials", "reveal-kas", "--org", hub.org],
        ["credentials", "move-kas"],
        ["credentials", "delete-kas", "--org", hub.org],
        ["credentials", "set-kas", "--login", KAS_LOGIN],
        ["subscriptions", "org-rotate", "--org", hub.org],
    ):
        assert not relay.refused_in_session(words), words
    assert relay.refused_in_session(["subscriptions", "mailbox", "--from-kas", "--all-missing"])
    monkeypatch.setattr(relay, "relay_path", lambda: SOCKET)
    # the hosted orchestrator: the hub serves it, so every command runs in its session as for its person
    agent = person(hub, "alice", agent=True)
    assert orgkas.show(cast(Any, agent), _args())["kas"]["login"] == KAS_LOGIN
    assert orgkas.reveal(cast(Any, agent), _args())["password"] == SECRET
    assert store(alice, "another-password")["version"] == 2
    rotated = orgsubs.org_rotate(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert (rotated["epoch"], hub.epoch) == (2, 2)
    stored = hub.org_record
    # the agent of an ordinary session: the hub's rule (`agent_hub.credentials.orgkas.admit`)
    hub.session = True
    for command in (orgkas.show, orgkas.reveal, orgkas.delete):
        with pytest.raises(PlatformError) as refused_once:
            command(cast(Any, alice), _args())
        assert (refused_once.value.code, refused_once.value.detail) == ("hub_refused", {"reason": "human_only"})
    with pytest.raises(PlatformError) as set_kas:
        store(alice, "a-third-password")
    assert (set_kas.value.code, set_kas.value.fields["reason"]) == ("hub_refused", "human_only")
    with pytest.raises(PlatformError) as rotation:
        orgsubs.org_rotate(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert rotation.value.code == "not_in_session"
    assert relay.ORG_KAS_IN_SESSION in str(rotation.value.to_json()["next"])
    assert (hub.org_record, hub.epoch) == (stored, 2)
    assert hub.reveals == [("alice", 1)]
    # the hub alone keeps it from a session too: no `kas` item in the list, and its routes refuse it
    listed = orgsubs.org_list(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert "kas" not in listed
    with pytest.raises(PlatformError) as read:
        orgkas.fetch(cast(Any, alice), hub.org)
    assert (read.value.fields["hub_error"], read.value.detail) == ("forbidden", {"reason": "human_only"})
    # without the organization's KAS login the rotation runs in a session as before
    hub.org_record = None
    rotated = orgsubs.org_rotate(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert rotated == {"org_id": hub.org, "epoch": 3, "records": 0}
    # with the switch off `set-kas` stores the user's own login in a session as before
    hub.features = {}
    assert store(alice)["kind"] == "kas"
    assert alice.user_id in hub.own


def test_a_member_a_former_admin_and_an_admin_of_another_organization_get_nothing(hub: Hub, kas_api: KasFake) -> None:
    alice = person(hub, "alice")
    store(alice)
    bob = person(hub, "bob", role="member")
    stranger = Person(hub, "dave", [_team(OTHER_ORG, "admin")])
    carol = person(hub, "carol")
    hub.demote("carol")  # carol is no admin any more, by an entry of the verified log
    for who, args in ((bob, _args()), (carol, _args()), (stranger, _args(org=hub.org))):
        for command in (orgkas.show, orgkas.reveal, orgkas.delete):
            with pytest.raises(PlatformError) as refused_once:
                command(cast(Any, who), args)
            assert refused_once.value.fields.get("reason") == "org_kas_missing", (who.label, command)
        dry = SimpleNamespace(id=None, all_missing=True, dry_run=True, wait=0, device=None, org=args.org)
        with pytest.raises(PlatformError) as no_login:
            kas_mailbox.from_kas(cast(Any, who), dry, cast(Any, None))
        assert no_login.value.fields["reason"] == "org_kas_login_missing"
    assert hub.reveals == []
    assert kas_api.calls == []
    assert hub.org_record is not None


def test_the_organization_is_the_only_team_organization_or_named(hub: Hub) -> None:
    alice = person(hub, "alice")
    assert orgkas.resolve_org(cast(Any, alice), None) == hub.org  # the private organization is never the default
    both = Person(hub, "alice", [_team(hub.org, "admin"), _team(OTHER_ORG, "admin")])
    with pytest.raises(PlatformError) as ambiguous:
        orgkas.resolve_org(cast(Any, both), None)
    assert ambiguous.value.fields["reason"] == "kas_org_ambiguous"
    one_admin = Person(hub, "alice", [_team(hub.org, "admin"), _team(OTHER_ORG, "member")])
    assert orgkas.resolve_org(cast(Any, one_admin), None) == hub.org
    # several team organizations and an admin of none of them: no organization is the obvious one
    no_admin = Person(hub, "bob", [_team(hub.org, "member"), _team(OTHER_ORG, "member")])
    with pytest.raises(PlatformError) as none_admin:
        orgkas.resolve_org(cast(Any, no_admin), None)
    assert none_admin.value.fields["reason"] == "kas_org_ambiguous"
    # the only team organization is taken whatever the role there (the hub answers a member that is no admin `404`)
    member = Person(hub, "bob", [_team(OTHER_ORG, "member"), {"org_id": uuid7(), "role": "admin", "private": True}])
    assert orgkas.resolve_org(cast(Any, member), None) == OTHER_ORG
    alone = Person(hub, "alice", [{"org_id": uuid7(), "role": "admin", "private": True}])
    with pytest.raises(PlatformError) as missing:
        orgkas.resolve_org(cast(Any, alone), None)
    assert missing.value.fields["reason"] == "kas_org_missing"
    assert orgkas.resolve_org(cast(Any, alone), OTHER_ORG) == OTHER_ORG


@pytest.fixture
def admitted(hub: Hub) -> Hub:
    """The hub whose organization an admin added `dave` to as an admin (`admit`, ADR-060)."""
    builder = hub.builder.copy()
    builder.admit("alice", "dave", v.DAVE_CERT_SEQ, v.ALICE_CERT_SEQ, role="admin")
    hub.builder = builder
    hub.log = verify_log(builder.entries, v.sig_pk("alice"), platform=PLATFORM)
    return hub


@pytest.mark.parametrize("command", ["store", "move"])
def test_an_organization_the_user_did_not_join_itself_is_taken_only_by_name(admitted: Hub, command: str) -> None:
    """The user's only team organization is one an admin added it to: without `--org` the command is refused
    (`kas_org_unconfirmed`) before it reads or writes any record, and with `--org` it works as before."""
    dave = person(admitted, "dave")
    own = _own_record(dave)

    def run(**given: Any) -> Json:
        if command == "move":
            return orgkas.move(cast(Any, dave), _args(**given))
        return orgkas.store(cast(Any, dave), _args(login=KAS_LOGIN, **given), SECRET)

    with pytest.raises(PlatformError) as refusal:
        run()
    found = refusal.value.to_json()
    assert (found["error"], found["reason"]) == ("invalid_argument", "kas_org_unconfirmed")
    assert "--org <org_id>" in str(found["next"])
    _no_secret(json.dumps(found))
    assert {(method, path) for _who, method, path in admitted.calls} == {("GET", "/v1/config")}
    assert (admitted.org_record, admitted.wraps, admitted.own[dave.user_id]) == (None, [], own)
    # the list names no organization either: the person fills it in
    rows: list[Json] = [{"kind": "kas"}]
    orgkas.mark_own(cast(Any, dave), rows)
    assert rows[0]["next"] == "agent-platform credentials move-kas --org <org_id>"
    assert run(org=admitted.org)["org_id"] == admitted.org
    assert admitted.org_record is not None


def test_the_default_is_chosen_among_the_organizations_the_user_joined_itself(admitted: Hub) -> None:
    """A user who joined one team organization itself and was added to another as an admin: the one it joined is the
    default, whatever the order; an organization whose log the account does not trust counts as not joined, and a log
    that cannot be read is the command's failure, never another default."""
    alice = Person(admitted, "alice", [_team(OTHER_ORG, "admin"), _team(admitted.org, "admin")])
    dave = Person(admitted, "dave", [_team(admitted.org, "admin"), _team(OTHER_ORG, "admin")])
    with pytest.raises(PlatformError) as both:
        orgkas.resolve_org(cast(Any, alice), None)
    assert both.value.fields["reason"] == "kas_org_ambiguous"
    joined = v.LogBuilder()
    joined.genesis()
    joined.invite_user("alice", "dave", role="admin")
    joined.accept("dave")
    admitted.others[OTHER_ORG] = verify_log(joined.entries, v.sig_pk("alice"))
    assert orgkas.resolve_org(cast(Any, dave), None) == OTHER_ORG

    def failing(error: PlatformError) -> Any:
        def org_log(org: str) -> VerifiedLog:
            if org == admitted.org:
                raise error
            return Person.org_log(dave, org)

        return SimpleNamespace(user_id=dave.user_id, me=dave.me, org_log=org_log)

    untrusted = LogUnverifiable("hub_refused", reason="founder_untrusted")
    assert orgkas.resolve_org(failing(untrusted), None) == OTHER_ORG
    for error in (LogUnverifiable("hub_refused", reason="log_chain"), PlatformError("hub_unreachable")):
        with pytest.raises(PlatformError) as unread:
            orgkas.resolve_org(failing(error), None)
        assert unread.value is error


# --- the rotation ---


@pytest.mark.parametrize("form", onelist.FORMS)
def test_the_rotation_keeps_it_for_the_remaining_admins(hub: Hub, form: str) -> None:
    hub.older = form == "older-hub"
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice)
    assert carol.user_id in hub.keys[1][1]  # epoch 1 was wrapped for both admins
    hub.demote("carol")  # carol left by a log entry: alice rotates the organization's key
    rotated = orgsubs.org_rotate(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert rotated == {"org_id": hub.org, "epoch": 2, "records": 1, "kinds": {"kas": 1}}
    assert carol.user_id not in hub.keys[2][1]  # the tool sent no wrap of the new epoch to the former admin
    assert hub.org_record is not None
    assert (hub.org_record["header"]["epoch"], hub.org_record["header"]["version"]) == (2, 2)
    assert orgkas.reveal(cast(Any, alice), _args())["password"] == SECRET
    # the former admin received epoch 1 before it left, never epoch 2; its own tool no longer counts even its old wrap
    assert carol.user_id in hub.keys[1][1]
    assert carol.org_cred_keys(hub.org) == {}
    listed = orgsubs.org_list(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert (listed["subscriptions"], listed["providers"]) == ([], {})  # the KAS login is no subscription
    # ID and version only: no command is named, since `show-kas` is refused while the switch is off
    assert listed["kas"] == {"id": hub.org_record["header"]["id"], "version": 2}


def test_the_list_names_the_signature_checks_the_hub_has_not_made_yet(hub: Hub) -> None:
    alice, waiting, most = person(hub, "alice"), uuid7(), [uuid7() for _ in range(401)]
    for unchecked, named in ((None, None), ([], None), ([waiting], [waiting]), (most, most)):
        hub.unchecked = unchecked
        listed = orgsubs.org_list(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
        assert listed.get("unchecked") == named
        assert ("unchecked" in listed) is (named is not None)


@pytest.mark.parametrize(
    "unchecked",
    [
        None,
        "none",
        {},
        {"count": 0},
        {"subscriptions": []},
        {"count": 2, "subscriptions": [uuid7()]},
        {"count": False, "subscriptions": []},
        {"count": 1, "subscriptions": ["one"]},
        {"count": 402, "subscriptions": [uuid7() for _ in range(402)]},
        {"count": 0, "subscriptions": [], "more": True},
        {"count": 1, "subscriptions": [7]},
        {"count": 1, "subscriptions": "one"},
    ],
)
def test_a_malformed_list_of_open_checks_is_refused_like_every_malformed_answer(
    hub: Hub, monkeypatch: pytest.MonkeyPatch, unchecked: Any
) -> None:
    alice, answered = person(hub, "alice"), hub.call

    def malformed(caller: Person, method: str, path: str, body: Any = None) -> Json:
        answer = answered(caller, method, path, body)
        return {**answer, "unchecked": unchecked} if "records=sealed" in path else answer

    monkeypatch.setattr(hub, "call", malformed)
    with pytest.raises(PlatformError) as refusal:
        orgsubs.org_list(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert refusal.value.fields["reason"] == "response_invalid"


def test_a_kas_login_whose_author_left_is_read_and_rotated_by_the_remaining_admin(hub: Hub) -> None:
    """The admin who stored the KAS login is demoted by a log entry: it was a reader of the organization's key in an
    earlier state of the verified log, so the remaining admin still shows and reveals the record and rotates the key
    (`orgsubs.opened_org_record` with `former=True`); after the rotation the record is the remaining admin's under the
    new epoch, which the former admin cannot open."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    orgsubs.ensure_key(cast(Any, alice), hub.org)
    store(carol)  # carol stores it under epoch 1
    hub.demote("carol")
    assert orgkas.show(cast(Any, alice), _args())["kas"]["author"] == carol.user_id
    assert orgkas.reveal(cast(Any, alice), _args())["password"] == SECRET
    rotated = orgsubs.org_rotate(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert rotated["kinds"] == {"kas": 1}
    assert hub.org_record is not None
    assert (hub.org_record["header"]["author"], hub.org_record["header"]["epoch"]) == (alice.user_id, 2)
    assert orgkas.reveal(cast(Any, alice), _args())["password"] == SECRET
    # the former admin holds no key of the new epoch and the hub answers it nothing
    assert 2 not in carol.org_cred_keys(hub.org)
    with pytest.raises(PlatformError) as former:
        orgkas.show(cast(Any, carol), _args())
    assert former.value.fields["reason"] == "org_kas_missing"


def test_a_company_account_waits_for_the_rotation_while_the_kas_logins_author_left(hub: Hub) -> None:
    """A company account makes a new epoch of the organization's key without sealing the KAS login again, while a
    record of an author who left opens only under the newest epoch: so after the login's author left, the hub refuses
    the company account (`org_rotate_first`) and the tool names the rotation by an admin who stays. That admin
    rotates, then the company account is stored; the KAS login opens all along."""
    hub.features["org_subscriptions"] = True  # the admins get the wraps of every new epoch (ADR-1892)
    alice, carol = person(hub, "alice"), person(hub, "carol")
    orgsubs.ensure_key(cast(Any, alice), hub.org)  # an admin who stays made the epoch (else `org_key_missing`)
    store(carol)
    hub.demote("carol")
    before = (hub.epoch, dict(hub.company), hub.org_record)
    with pytest.raises(PlatformError) as caught:
        identities.store_company(cast(Any, alice), hub.org, dict(COMPANY), None)
    found = caught.value.to_json()
    assert (found["error"], found["reason"], found["org_id"]) == ("hub_refused", "org_rotate_first", hub.org)
    assert f"agent-platform subscriptions org-rotate --org {hub.org}" in str(found["next"])
    assert (hub.epoch, dict(hub.company), hub.org_record) == before
    assert orgkas.show(cast(Any, alice), _args())["kas"]["login"] == KAS_LOGIN
    rotated = orgsubs.org_rotate(cast(Any, alice), _args(org=hub.org), cast(Any, None))
    assert (rotated["epoch"], rotated["kinds"]) == (2, {"kas": 1})
    assert hub.org_record is not None
    assert hub.org_record["header"]["author"] == alice.actor
    stored = identities.store_company(cast(Any, alice), hub.org, dict(COMPANY), None)
    assert (stored["version"], stored["epoch"]) == (1, 3)
    assert orgkas.show(cast(Any, alice), _args())["kas"]["login"] == KAS_LOGIN
    assert _opened(hub, 2)["password"] == SECRET


def test_the_next_of_not_in_session_names_the_kas_refusals_whatever_the_switch_says(hub: Hub) -> None:
    """The second change of an existing answer whatever `org_kas` says (`agent_platform.orgsubs`, module docstring):
    the `next` of `not_in_session` is built without an account (`relay.not_in_session_next`), so it ends with
    `relay.ORG_KAS_IN_SESSION` - how a session reaches the KAS login, by the hub's decision - also while the switch is
    off, and building it calls the hub not at all. None of its commands is one the tool refuses in a session."""
    hub.features["org_kas"] = False
    found = str(PlatformError("not_in_session").to_json()["next"])
    assert found.endswith(relay.ORG_KAS_IN_SESSION)
    for command in ("show-kas", "reveal-kas", "move-kas", "delete-kas"):
        assert f"`{command}`" in relay.ORG_KAS_IN_SESSION
        assert ("credentials", command) not in relay.SESSION_REFUSED
    assert hub.calls == []


def test_a_kas_login_of_an_author_who_never_read_the_key_stays_refused(hub: Hub) -> None:
    """The acceptance of a former reader weakens nothing else: a record signed by a member who never was a reader of
    the organization's key does not open, also not for the rotation, and nothing is sent."""
    alice = person(hub, "alice")
    orgsubs.ensure_key(cast(Any, alice), hub.org)
    bob = v.pid("bob")
    fields = new_header(id=uuid7(), owner=hub.org, kind="kas", version=1, epoch=1, author=bob, ts=TS)
    body = body_json({"login": KAS_LOGIN, "password": SECRET})
    hub.org_record = seal_credential(hub.keys[1][0], fields, body, v.identity("bob").sig)
    with pytest.raises(PlatformError) as refused_read:
        orgkas.show(cast(Any, alice), _args())
    assert refused_read.value.fields["reason"] == "author_not_writer"
    with pytest.raises(PlatformError) as refused_rotation:
        orgsubs.org_rotate(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert refused_rotation.value.fields["reason"] == "author_not_writer"
    assert hub.epoch == 1


def _forged(hub: Hub, label: str, epoch: int, version: int) -> Json:
    """A `kas` record of the organization signed by `label` under the organization's key of `epoch`, as a hub could
    serve it."""
    assert hub.org_record is not None
    fields = new_header(
        id=hub.org_record["header"]["id"],
        owner=hub.org,
        kind="kas",
        version=version,
        epoch=epoch,
        author=v.pid(label),
        ts=TS,
    )
    body = body_json({"login": KAS_LOGIN, "password": "KASCANARY-forged"})
    return seal_credential(hub.keys[epoch][0], fields, body, v.identity(label).sig)


def _all_refused(hub: Hub, alice: Person) -> None:
    """show, reveal, the dry run of `--from-kas` and the rotation refuse the served record: `author_not_writer`."""
    for command in (orgkas.show, orgkas.reveal):
        with pytest.raises(PlatformError) as refused_read:
            command(cast(Any, alice), _args())
        assert refused_read.value.fields["reason"] == "author_not_writer", command
    dry = SimpleNamespace(id=None, all_missing=True, dry_run=True, wait=0, device=None, org=None)
    with pytest.raises(PlatformError) as refused_dry:
        kas_mailbox.from_kas(cast(Any, alice), dry, cast(Any, None))
    assert refused_dry.value.fields["reason"] == "author_not_writer"
    epoch = hub.epoch
    with pytest.raises(PlatformError) as refused_rotation:
        orgsubs.org_rotate(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert refused_rotation.value.fields["reason"] == "author_not_writer"
    assert hub.epoch == epoch
    assert hub.reveals == []


def test_a_former_admin_cannot_sign_under_an_older_epoch_after_the_rotation(hub: Hub, kas_api: KasFake) -> None:
    """After the former admin left and the key was rotated, a record it signs under an epoch it still holds (1) is not
    under the newest epoch the reading admin holds (2): the former-reader rule refuses it everywhere."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice)
    hub.demote("carol")
    orgsubs.org_rotate(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert hub.org_record is not None
    hub.org_record = _forged(hub, "carol", 1, int(hub.org_record["header"]["version"]) + 1)
    # the former admin received epoch 1 (it kept the key), never epoch 2
    assert (carol.user_id in hub.keys[1][1], carol.user_id in hub.keys[2][1]) == (True, False)
    _all_refused(hub, alice)
    assert kas_api.calls == []


def test_a_device_that_was_a_reader_never_writes_the_kas_login(hub: Hub, kas_api: KasFake) -> None:
    """A device reader that left (its workgroup unassigned by a log entry) is no former author of the KAS login, also
    under the newest epoch: no device writes the organization's record."""
    alice = person(hub, "alice")
    store(alice)
    assert v.pid("device") in hub.keys[1][1]  # the device held epoch 1
    hub.unassign_device()
    hub.org_record = _forged(hub, "device", 1, 2)
    _all_refused(hub, alice)
    assert kas_api.calls == []


def test_a_device_that_is_a_reader_now_never_writes_the_kas_login(hub: Hub) -> None:
    """A device assigned to a workgroup is a reader of the organization's key, but no author of its KAS login: its
    record is refused while it is assigned and after it was taken out."""
    alice = person(hub, "alice")
    store(alice)
    assert v.pid("device") in cred_readers([hub.log.state], hub.org)
    hub.org_record = _forged(hub, "device", 1, 2)
    _all_refused(hub, alice)
    hub.unassign_device()
    _all_refused(hub, alice)


def test_an_agent_its_user_revoked_never_writes_the_kas_login(hub: Hub, kas_api: KasFake) -> None:
    """An admin's agent is a reader of the organization's key and may write its KAS login; once its user revokes it in
    the verified log it is no former author either (`orgsubs.former_reader_key` skips the log's revoked agents), also
    under the newest epoch: every read refuses its record, nothing is revealed and the KAS API is never called."""
    alice = person(hub, "alice")
    store(alice)
    hub.builder.agent_add("carol", "bot", "carol", 1)  # carol's agent, a reader of the organization's key
    hub.log = verify_log(hub.builder.entries, v.sig_pk("alice"))
    assert v.pid("bot") in cred_readers([hub.log.state], hub.org)
    hub.org_record = _forged(hub, "bot", 1, 2)
    assert orgkas.show(cast(Any, alice), _args())["kas"]["author"] == v.pid("bot")  # its record while it is one
    hub.builder.add("remove", "carol", subject=v.pid("bot"))  # its user revokes it
    hub.log = verify_log(hub.builder.entries, v.sig_pk("alice"))
    _all_refused(hub, alice)
    assert kas_api.calls == []


def test_the_org_option_goes_only_with_from_kas(hub: Hub, boundary: list[tuple[str, Json, object]]) -> None:
    """`subscriptions mailbox --org` without `--from-kas` - with `--id` alone, `--clear` or `--check` - is
    `invalid_argument` `kas_org_option` before anything reaches the hub or a device."""
    alice = person(hub, "alice")
    for extra in ({}, {"clear": True}, {"check": True}):
        args = SimpleNamespace(
            **{
                "id": uuid7(),
                "org": hub.org,
                "from_kas": False,
                "all_missing": False,
                "dry_run": False,
                "clear": False,
                "check": False,
                "mailbox_host": None,
                "mailbox_port": None,
                "mailbox_user": None,
                "mailbox_email": None,
                "mailbox_password_stdin": False,
                "device": None,
                "wait": 0,
                **extra,
            }
        )
        with pytest.raises(PlatformError) as refused_option:
            subscriptions.mailbox(cast(Any, alice), args, cast(Any, None))
        assert (refused_option.value.code, refused_option.value.fields["reason"]) == (
            "invalid_argument",
            "kas_org_option",
        )
    assert (hub.calls, boundary, hub.chosen) == ([], [], [])


def test_the_remaining_admins_lose_the_key_when_the_admin_who_made_its_epoch_leaves(hub: Hub) -> None:
    """The key model's wrap rule (`check_cred_wrap`, W1/W2 of the organization's `cred` scope, vector
    `cred_org_removed_admin_is_no_wrapper`): a wrap counts only while its signer is a reader or an admin now. When the
    admin who made the epoch - and so signed every wrap of it - is demoted, every other reader's wrap of that epoch is
    refused: the remaining admin holds no key, so it neither shows, reveals nor rotates the KAS login (nor any other
    record of the organization). The pull request does not change this rule (ADR-1892, "Open questions")."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(carol)  # carol makes epoch 1 (its wraps signed by carol) and stores the login
    assert set(alice.org_cred_keys(hub.org)) == {1}
    assert orgkas.reveal(cast(Any, alice), _args())["password"] == SECRET
    hub.demote("carol")
    assert alice.org_cred_keys(hub.org) == {}  # carol's wrap to alice is refused now
    for command in (orgkas.show, orgkas.reveal):
        with pytest.raises(PlatformError) as no_key:
            command(cast(Any, alice), _args())
        assert no_key.value.fields["reason"] == "org_key_missing", command
    with pytest.raises(PlatformError) as no_rotation:
        orgsubs.org_rotate(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert no_rotation.value.fields["reason"] == "org_key_missing"
    assert hub.epoch == 1
    # the hint names both causes and the safe order (rotate by an admin who stays, before the removal)
    hint = str(no_rotation.value.to_json()["next"])
    assert "passes it on" in hint
    assert "removed or demoted" in hint
    # the rotation's own refusal names its organization in the command (`orgsubs.NAMED_FAILURES`), never the placeholder
    assert no_rotation.value.fields["org_id"] == hub.org
    assert f"an admin who stays runs `agent-platform subscriptions org-rotate --org {hub.org}` before" in hint
    assert "<org_id>" not in hint


def _mixed(hub: Hub) -> tuple[Person, Person]:
    """The mixed case of the key limit (ADR-1892, open questions): `alice` makes epoch 1 and stores the login, `carol`
    rotates to epoch 2 (signing every wrap of it and the login sealed again), then `carol` is demoted. Alice still holds
    epoch 1 (her own wraps), not epoch 2 (carol's wraps count for nobody now), while every record lies under epoch 2."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice)
    seat = _org_subscription(hub, alice, "seat@example.com")  # sealed again by carol's rotation, like the login
    orgsubs.org_rotate(cast(Any, carol), SimpleNamespace(org=hub.org), cast(Any, None))
    hub.demote("carol")
    assert set(alice.org_cred_keys(hub.org)) == {1}
    assert (hub.epoch, hub.org_record is not None and hub.org_record["header"]["epoch"]) == (2, 2)
    assert (hub.subs[seat]["header"]["epoch"], hub.subs[seat]["header"]["author"]) == (2, carol.actor)
    return alice, carol


def _reason(call: Any) -> object:
    with pytest.raises(PlatformError) as refused:
        call()
    return refused.value.fields.get("reason")


def test_a_remaining_admin_without_the_current_epoch_gets_org_key_missing_everywhere(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]]
) -> None:
    """The remaining admin holds epoch 1 while the login lies under epoch 2 (`_mixed`): show, reveal, the `--from-kas`
    dry run, the rotation, a new store and a move answer `org_key_missing` - never `epoch_stale` or
    `author_not_writer` - and nothing is revealed, rotated, stored or moved."""
    alice, _carol = _mixed(hub)
    before = hub.org_record
    assert _reason(lambda: orgkas.show(cast(Any, alice), _args())) == "org_key_missing"
    assert _reason(lambda: orgkas.reveal(cast(Any, alice), _args())) == "org_key_missing"
    assert hub.reveals == []
    dry = SimpleNamespace(id=None, all_missing=True, dry_run=True, wait=0, device=None, org=None)
    assert _reason(lambda: kas_mailbox.from_kas(cast(Any, alice), dry, cast(Any, None))) == "org_key_missing"
    rotate = SimpleNamespace(org=hub.org)
    sent = ("alice", "POST", f"/v1/orgs/{hub.org}/credentials/rotate")
    first = hub.calls.count(sent)  # alice's own first epoch, made by her store
    assert _reason(lambda: orgsubs.org_rotate(cast(Any, alice), rotate, cast(Any, None))) == "org_key_missing"
    assert hub.calls.count(sent) == first
    # a store is sealed under epoch 1, which the hub refuses as stale; no newer epoch reaches alice on the second read
    error = PlatformError("hub_refused", reason="org_key_missing").to_json()
    assert _reason(lambda: store(alice)) == "org_key_missing"
    assert hub.org_record is before
    assert hub.epoch == 2
    hub.org_record = None
    _own_record(alice)
    assert _reason(lambda: orgkas.move(cast(Any, alice), _args())) == "org_key_missing"
    assert alice.user_id in hub.own
    assert hub.org_record is None
    # an organization without any record: the rotation learns the current epoch from the hub's refusal
    hub.subs.clear()
    assert _reason(lambda: orgsubs.org_rotate(cast(Any, alice), rotate, cast(Any, None))) == "org_key_missing"
    assert hub.epoch == 2
    assert "subscriptions org-rotate" in str(error["next"])


def test_switched_off_only_the_key_case_of_the_subscription_commands_answers_otherwise(hub: Hub) -> None:
    """The one change of existing answers whatever `org_kas` says (`agent_platform.orgsubs`, module docstring): with the
    switch off, in the mixed case, `subscriptions org` names the subscription sealed again by the admin who left
    `org_key_missing` (before: `author_not_writer`), and `org-rotate` answers `org_key_missing`; a subscription of a
    foreign author stays `author_not_writer`, the KAS commands answer `org_kas_off` and `set-kas` stores the user's own
    record, as before."""
    alice, carol = _mixed(hub)
    hub.features["org_kas"] = False
    bob = person(hub, "bob", role="member")
    foreign = _org_subscription(hub, bob, "foreign@example.com", epoch=2)
    # a record that names the admin who left as its author but is signed by somebody else
    forged = uuid7()
    fields = new_header(id=forged, owner=hub.org, kind=SUB, version=1, epoch=2, author=carol.actor, ts=TS)
    plain = body_json({"email": "forged@example.com", "kind": "oauth_login", "name": "forged"})
    hub.subs[forged] = seal_credential(hub.keys[2][0], fields, plain, bob.signer.sig)
    listed = orgsubs.org_list(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    codes = {row["id"]: row.get("unverifiable") for row in listed["subscriptions"]}
    assert (codes.pop(foreign), codes.pop(forged)) == ("author_not_writer", "author_not_writer")
    assert list(codes.values()) == ["org_key_missing"]
    # the same record as any other record of the organization the rotation opens (its program and GitHub records)
    [seat] = codes
    readers = cred_readers([hub.log.state], hub.org, frozenset())
    with pytest.raises(subscriptions.Unverifiable) as missing:
        orgsubs.opened_org_record(hub.log, readers, alice.org_cred_keys(hub.org), hub.subs[seat])
    assert missing.value.code == "org_key_missing"
    hub.subs.pop(foreign)
    hub.subs.pop(forged)
    rotate = SimpleNamespace(org=hub.org)
    assert _reason(lambda: orgsubs.org_rotate(cast(Any, alice), rotate, cast(Any, None))) == "org_key_missing"
    assert _reason(lambda: orgkas.show(cast(Any, alice), _args())) == "org_kas_off"
    assert store(alice)["kind"] == "kas"
    assert alice.user_id in hub.own


def test_a_newer_epoch_from_an_admin_who_stays_is_a_concurrent_change_not_a_missing_key(hub: Hub) -> None:
    """A rotation by an admin who stays lands between the caller's read and its write: on the second read the caller
    holds the new epoch, so the hub's refusal keeps its answer (`epoch_stale` of the store, `version_conflict` of the
    rotation) and the next run works - a real concurrent change is never named `org_key_missing`."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice)
    rotate = SimpleNamespace(org=hub.org)
    hub.before_write = [lambda: orgsubs.org_rotate(cast(Any, carol), rotate, cast(Any, None))]
    with pytest.raises(PlatformError) as stale:
        store(alice, "KASCANARY-second")
    assert stale.value.fields["hub_error"] == "epoch_stale"
    assert set(alice.org_cred_keys(hub.org)) == {1, 2}
    assert store(alice, "KASCANARY-second")["version"] == 3
    hub.before_write = [lambda: orgsubs.org_rotate(cast(Any, carol), rotate, cast(Any, None))]
    with pytest.raises(PlatformError) as conflict:
        orgsubs.org_rotate(cast(Any, alice), rotate, cast(Any, None))
    assert (conflict.value.fields["hub_error"], conflict.value.detail["expected"]) == ("version_conflict", 4)
    assert orgsubs.org_rotate(cast(Any, alice), rotate, cast(Any, None))["epoch"] == 4


def test_the_hint_of_a_missing_organization_key_holds_with_the_switch_on_and_off() -> None:
    """`org_key_missing` comes from every record of the organization (`Account.org_cred_key`, `orgsubs.ensure_key`,
    `org_rotate`), also its subscriptions while `org_kas` or `org_subscriptions` is off: its hint names no KAS login
    and no switch."""
    hint = str(PlatformError("hub_refused", reason="org_key_missing").to_json()["next"])
    assert hint != str(PlatformError("hub_refused", reason="another_reason").to_json()["next"])
    assert "kas" not in hint.lower()
    assert "subscriptions org-rotate --org <org_id>" in hint


def test_the_kas_failures_of_an_organization_name_it_inside_their_commands() -> None:
    """`kas_refused` and `kas_incomplete` of an organization's path put the resolved `--org` into every command they
    name (`errors.NEXT_FOR_ORG`), never in a remark beside it; the user's own path names no organization; a text for
    the failure's reason still comes first."""
    org = OTHER_ORG
    refused_org = str(PlatformError("kas_refused", reason="kas_password_incorrect", org_id=org).to_json()["next"])
    assert f"`agent-platform credentials show-kas --org {org}`" in refused_org
    assert f"`agent-platform credentials set-kas --org {org} --login <login>`" in refused_org
    incomplete = str(PlatformError("kas_incomplete", failed=1, subscriptions=[], org_id=org).to_json()["next"])
    assert f"`agent-platform subscriptions mailbox --from-kas --org {org} --id <subscription_id>`" in incomplete
    for step in (refused_org, incomplete):
        assert "<org_id>" not in step
        assert "(the organization's" not in step
    own = str(PlatformError("kas_refused", reason="kas_password_incorrect").to_json()["next"])
    assert "`agent-platform credentials set-kas --login <login>`" in own
    assert "--org" not in own
    reasoned = PlatformError("hub_refused", reason="kas_takeover_running", org_id=org).to_json()["next"]
    assert reasoned == errors.NEXT_FOR_REASON[("hub_refused", "kas_takeover_running")].replace("<org_id>", org)


# The texts of the user's own path on develop before this change (`errors.NEXT` at 8ca3a37), copied byte for byte:
# ORG-KAS.md promises them unchanged, so the organization's reasons and commands live in `errors.NEXT_FOR_ORG` alone.
OWN_KAS_REFUSED = (
    "The KAS API of the mail provider refused the stored KAS login or answered in a form this tool does not read "
    "(see `reason`), so nothing was changed. Check the login with `agent-platform credentials list` and store it "
    "again with `agent-platform credentials set-kas --login <login>` (password on stdin); `unreachable` means "
    "the provider could not be reached: run the command again later."
)
OWN_KAS_INCOMPLETE = (
    "At least one subscription failed (see `subscriptions`: `result` `failed` with its `reason`); the others are "
    "done. `kas_<code>` with `password_replaced` false: the provider refused the new password, the mail account is "
    'unchanged; with `password_replaced` "unknown" (`kas_unreachable`, `kas_response_invalid`, `kas_fault`) the '
    "provider may have replaced it already, run the command again with `--id` to set a known one. `store_failed`: "
    "the password was replaced at the provider but not stored, run the command again with `--id`. `check_failed` "
    "or `check_unfinished`: the mailbox is stored but a device could not sign in to it yet; check it with "
    "`agent-platform subscriptions mailbox --id <subscription_id> --check`."
)


def test_the_kas_failures_of_the_users_own_path_keep_their_texts_of_before() -> None:
    assert errors.NEXT["kas_refused"] == OWN_KAS_REFUSED
    assert errors.NEXT["kas_incomplete"] == OWN_KAS_INCOMPLETE
    assert PlatformError("kas_refused", reason="kas_password_incorrect").to_json()["next"] == OWN_KAS_REFUSED
    assert PlatformError("kas_incomplete", failed=1, subscriptions=[]).to_json()["next"] == OWN_KAS_INCOMPLETE


# --- the move ---


def test_the_move_of_an_own_record_loses_nothing(hub: Hub) -> None:
    alice, carol = person(hub, "alice"), person(hub, "carol")
    own = _own_record(alice)
    orgsubs.ensure_key(cast(Any, alice), hub.org)
    hub.conflicts = 1  # a version written meanwhile: read again once
    moved = orgkas.move(cast(Any, alice), _args())
    assert moved == {"moved": True, "org_id": hub.org, "version": 2, "login": KAS_LOGIN}
    assert alice.user_id not in hub.own
    assert hub.org_record is not None
    assert hub.org_record["header"]["id"] == own["header"]["id"]
    # the second admin reads what alice moved, without alice typing the password again
    assert orgkas.reveal(cast(Any, carol), _args())["password"] == SECRET
    # a repeat (an answer lost) changes nothing and says so
    again = orgkas.move(cast(Any, alice), _args())
    assert again == {"moved": False, "org_id": hub.org, "reason": "no_own_kas", "kas": {"version": 2}}
    # while the organization holds one, carol's own record stays carol's
    theirs = _own_record(carol, "KASCANARY-carols-own")
    with pytest.raises(PlatformError) as exists:
        orgkas.move(cast(Any, carol), _args())
    assert (exists.value.fields["reason"], exists.value.fields["hub_error"]) == ("org_kas_exists", "conflict")
    assert hub.own[carol.user_id] == theirs
    _no_secret(json.dumps(moved), json.dumps(again), json.dumps(exists.value.to_json()))
    assert "KASCANARY-carols-own" not in json.dumps(exists.value.to_json())


def test_an_own_record_is_named_until_it_is_moved(hub: Hub) -> None:
    alice = person(hub, "alice")
    _own_record(alice)
    entries: list[Json] = [{"kind": "kas", "status": "verified", "login": KAS_LOGIN}, {"kind": "mailbox"}]
    orgkas.mark_own(cast(Any, alice), entries)
    assert entries[0] == {
        "kind": "kas",
        "status": "verified",
        "login": KAS_LOGIN,
        "must_move": True,
        "next": f"agent-platform credentials move-kas --org {hub.org}",
    }
    assert "must_move" not in entries[1]
    stored = store(alice)
    assert stored["own_kas"] == {"version": 1, "next": f"agent-platform credentials move-kas --org {hub.org}"}
    # without one organization the list cannot name, the command names the option to fill in
    two = Person(hub, "alice", [_team(hub.org, "admin"), _team(OTHER_ORG, "admin")])
    several: list[Json] = [{"kind": "kas"}]
    orgkas.mark_own(cast(Any, two), several)
    assert several[0]["next"] == "agent-platform credentials move-kas --org <org_id>"
    hub.features = {}
    off: list[Json] = [{"kind": "kas"}]
    orgkas.mark_own(cast(Any, alice), off)
    assert off == [{"kind": "kas"}]


def test_an_own_record_of_a_replaced_agent_names_the_repair_first_and_then_the_move(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An own `kas` record a replaced agent of the user wrote does not open (`author_not_writer`) until `credentials
    rotate --force` signs it again (ADR-082 section 9.14; the stub of `Resigner.key` stands for the replaced agent's
    key, as in `test_vault.py`): `credentials list` keeps that repair and names the move as the step after it, the move
    refuses with `kas_resign_first`, whose `next` orders both, and once the record is signed again under the user's
    name - what the forced rotation stores - the move succeeds and loses nothing."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    orgsubs.ensure_key(cast(Any, alice), hub.org)
    agent, replaced = uuid7(), v.identity("replaced-agent")
    monkeypatch.setattr(
        resign.Resigner, "key", lambda _self, author, _ts, _epoch: replaced.sig_public() if author == agent else None
    )
    fields = new_header(id=uuid7(), owner=alice.user_id, kind="kas", version=1, epoch=1, author=agent, ts=TS)
    secret_body = body_json({"login": KAS_LOGIN, "password": SECRET})
    hub.own[alice.user_id] = seal_credential(alice.ck[1], fields, secret_body, replaced.sig)
    move = f"agent-platform credentials move-kas --org {hub.org}"
    # the hint: the row of `credentials list` as `creds.credentials_list` builds it, then the move after the repair
    record = hub.own[alice.user_id]
    entries: list[Json] = [
        {
            "kind": "kas",
            "status": "unverifiable",
            "code": "author_not_writer",
            **resign.Resigner(cast(Any, alice)).hint(record),
        }
    ]
    assert entries[0]["next"] == resign.REPAIR
    orgkas.mark_own(cast(Any, alice), entries)
    assert entries[0] == {
        "kind": "kas",
        "status": "unverifiable",
        "code": "author_not_writer",
        "must_move": True,
        "next": f"{resign.REPAIR}; then {move}",
    }
    # the move before the repair: refused, nothing moved, and its `next` orders the forced rotation before the move
    with pytest.raises(PlatformError) as first:
        orgkas.move(cast(Any, alice), _args())
    refusal = first.value.to_json()
    assert (refusal["error"], refusal["reason"], refusal["org_id"]) == ("hub_refused", "kas_resign_first", hub.org)
    step = str(refusal["next"])
    assert step.index(f"`{resign.REPAIR}`") < step.index(f"`{move}`")
    assert alice.user_id in hub.own
    assert hub.org_record is None
    # the repair: the forced rotation signs the record again under the user's name
    hub.own[alice.user_id] = seal_credential(
        alice.ck[1], {**fields, "author": alice.actor, "version": 2}, secret_body, alice.signer.sig
    )
    moved = orgkas.move(cast(Any, alice), _args())
    assert moved == {"moved": True, "org_id": hub.org, "version": 3, "login": KAS_LOGIN}
    assert alice.user_id not in hub.own
    assert orgkas.reveal(cast(Any, carol), _args())["password"] == SECRET
    _no_secret(json.dumps(entries), json.dumps(refusal), json.dumps(moved))


def test_a_user_who_is_no_admin_is_never_told_to_move_an_own_record(hub: Hub) -> None:
    """Only an admin moves a login to the organization: for a member who is none the row of `credentials list` names
    an admin's `set-kas` and then the delete of the own record (after the repair a row names already), and `move-kas`
    is refused before the own record is read (`kas_not_admin`), its `next` naming steps that user can take."""
    bob = person(hub, "bob", role="member")
    own = _own_record(bob)
    step = (
        f"agent-platform credentials set-kas --login <login> --org {hub.org} (run by an admin of the organization); "
        "then agent-platform credentials delete --kind kas"
    )
    entries: list[Json] = [{"kind": "kas", "status": "verified"}, {"kind": "kas", "next": resign.REPAIR}]
    orgkas.mark_own(cast(Any, bob), entries)
    assert entries[0] == {"kind": "kas", "status": "verified", "must_move": True, "next": step}
    assert entries[1] == {"kind": "kas", "must_move": True, "next": f"{resign.REPAIR}; then {step}"}
    assert all("move-kas" not in str(entry["next"]) for entry in entries)
    hub.calls.clear()
    with pytest.raises(PlatformError) as refused:
        orgkas.move(cast(Any, bob), _args())
    found = refused.value.to_json()
    assert (found["error"], found["reason"], found["org_id"]) == ("invalid_argument", "kas_not_admin", hub.org)
    hint = str(found["next"])
    assert f"credentials set-kas --login <login> --org {hub.org}" in hint
    assert "agent-platform credentials delete --kind kas" in hint
    assert "agent-platform credentials rotate --force" in hint
    assert "move-kas" not in hint
    assert hub.own[bob.user_id] == own
    assert hub.org_record is None
    assert not any("/kas" in str(call) for call in hub.calls)
    # an admin of another team organization: the move it names goes there, and one to the organization it is only a
    # member of is refused alike
    other = Person(hub, "bob", [_team(hub.org, "member"), _team(OTHER_ORG, "admin")])
    rows: list[Json] = [{"kind": "kas"}]
    orgkas.mark_own(cast(Any, other), rows)
    assert rows[0]["next"] == f"agent-platform credentials move-kas --org {OTHER_ORG}"
    assert _reason(lambda: orgkas.move(cast(Any, other), _args(org=hub.org))) == "kas_not_admin"
    # several team organizations and an admin of none of them: no move named, the way of a user who is no admin
    none = Person(hub, "bob", [_team(hub.org, "member"), _team(OTHER_ORG, "member")])
    rows = [{"kind": "kas"}]
    orgkas.mark_own(cast(Any, none), rows)
    assert rows[0]["next"] == step.replace(f"--org {hub.org}", "--org <org_id>")


def test_credentials_list_keeps_its_rows_when_the_profile_cannot_be_read(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`GET /v1/me` is an ancillary read of `credentials list` (`orgkas.mark_own`), like the switch's: with the switch
    on and an own `kas` row, a failed read leaves the rows the ones of before and the command answers them; a list
    that reads the profile reads it once, for the organization and the admin role alike."""
    alice = person(hub, "alice")
    _own_record(alice, PASSWORD)
    real = hub.call

    def listing(caller: Person, method: str, path: str, body: Any = None) -> Json:
        if (method, path) == ("GET", "/v1/me/credentials"):
            hub.calls.append((caller.label, method, path))
            return {"credentials": [{"kind": "kas", "version": 1, "epoch": 1, "updated_at": TS}]}
        return real(caller, method, path, body)

    monkeypatch.setattr(hub, "call", listing)
    profile = alice.me
    reads: list[str] = []

    def failing() -> Json:
        reads.append("me")
        raise refused("unavailable")

    def counted() -> Json:
        reads.append("me")
        return profile()

    hub.features = {}
    before = creds.credentials_list(cast(Any, alice))
    assert [row["kind"] for row in before["credentials"]] == ["kas"]
    assert "must_move" not in before["credentials"][0]
    hub.features = dict(BOTH)
    monkeypatch.setattr(alice, "me", failing)
    assert creds.credentials_list(cast(Any, alice)) == before  # the rows of before, nothing raised
    assert reads == ["me"]
    reads.clear()
    hub.calls.clear()
    monkeypatch.setattr(alice, "me", counted)
    listed = creds.credentials_list(cast(Any, alice))["credentials"]
    assert listed == [
        {**before["credentials"][0], "must_move": True, "next": f"agent-platform credentials move-kas --org {hub.org}"}
    ]
    assert reads == ["me"]  # one `GET /v1/me` per list
    assert hub.calls.count(("alice", "GET", "/v1/config")) == 1
    _no_secret(json.dumps(before), json.dumps(listed))


def test_a_second_read_of_the_wraps_that_fails_keeps_the_answer_of_before(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second read of the wraps this change adds after a failure of before (`with_keys`, `key_behind`, `ensure_key`
    with `reread`) never fails the command in its place: when it fails, the first `org_key_missing` or the hub's
    refusal stays the answer."""
    alice = person(hub, "alice")

    def refresh() -> None:
        raise refused("unavailable")

    monkeypatch.setattr(alice, "refresh_wraps", refresh)
    missing = subscriptions.Unverifiable("org_key_missing")

    def read(_keys: dict[int, bytes]) -> None:
        raise missing

    monkeypatch.setattr(orgsubs, "_held", lambda _account, _org: {1: b"k" * 32})
    with pytest.raises(subscriptions.Unverifiable) as kept:
        orgsubs.with_keys(cast(Any, alice), hub.org, read)
    assert kept.value is missing  # the first answer, not the failed read of the wraps
    assert orgsubs.key_behind(cast(Any, alice), hub.org, 1) is False

    def raced(*_args: Any) -> None:  # another admin made the first epoch meanwhile
        raise refused("version_conflict")

    monkeypatch.setattr(orgsubs, "_rotate", raced)
    assert _reason(lambda: orgsubs.ensure_key(cast(Any, alice), hub.org, reread=True)) == "org_key_missing"


def test_every_own_kas_hint_names_a_step_the_caller_can_take(
    hub: Hub, kas_api: KasFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`set-kas`, `show-kas` and `--from-kas` name the own record by the rule of `credentials list` (`orgkas.own_step`):
    an admin its move, by the profile the command read to resolve the organization (one `GET /v1/me`; none with
    `--org`, where the hub's answer of the organization's route shows the admin); a member who is no admin gets none of
    these answers (the hub's `404` comes first), and the rule names that member an admin's `set-kas` and the delete; a
    record a replaced agent wrote names the repair first, and a repair check that fails names no hint."""
    alice, bob = person(hub, "alice"), person(hub, "bob", role="member")
    store(alice, PASSWORD)  # the password the mocked KAS API takes
    _own_record(alice, "KASCANARY-alices-own")
    _own_record(bob, "KASCANARY-bobs-own")
    move = f"agent-platform credentials move-kas --org {hub.org}"
    kas_api.accounts = []
    profile = alice.me
    reads: list[str] = []

    def counted() -> Json:
        reads.append("me")
        return profile()

    monkeypatch.setattr(alice, "me", counted)
    dry = {"id": None, "all_missing": True, "dry_run": True, "wait": 0, "device": None}
    runs: list[Callable[[str | None], Json]] = [
        lambda given: orgkas.store(cast(Any, alice), _args(login=KAS_LOGIN, org=given), PASSWORD + "\n"),
        lambda given: orgkas.show(cast(Any, alice), _args(org=given)),
        lambda given: kas_mailbox.from_kas(cast(Any, alice), SimpleNamespace(**dry, org=given), cast(Any, None)),
    ]
    for given in (None, hub.org):
        for run in runs:
            reads.clear()
            assert run(given)["own_kas"] == {"version": 1, "next": move}
            assert reads == ([] if given else ["me"])  # the profile read to resolve the organization, never again
    # a member who is no admin: every one of the three is refused before it answers, so no hint reaches that member;
    # the rule names steps the member can take
    for refused_run in [
        lambda: orgkas.store(cast(Any, bob), _args(login=KAS_LOGIN), PASSWORD + "\n"),
        lambda: orgkas.show(cast(Any, bob), _args()),
        lambda: kas_mailbox.from_kas(cast(Any, bob), SimpleNamespace(**dry, org=None), cast(Any, None)),
    ]:
        assert "own_kas" not in _failure(refused_run)
    step = (
        f"agent-platform credentials set-kas --login <login> --org {hub.org} (run by an admin of the organization); "
        "then agent-platform credentials delete --kind kas"
    )
    assert orgkas.own_hint(cast(Any, bob), hub.org, bob.me()) == {"own_kas": {"version": 1, "next": step}}
    # a record a replaced agent wrote: the repair first, then the move
    agent, replaced = uuid7(), v.identity("replaced-agent")
    monkeypatch.setattr(
        resign.Resigner, "key", lambda _self, author, _ts, _epoch: replaced.sig_public() if author == agent else None
    )
    fields = new_header(id=uuid7(), owner=alice.user_id, kind="kas", version=1, epoch=1, author=agent, ts=TS)
    secret_body = body_json({"login": KAS_LOGIN, "password": "KASCANARY-replaced"})
    hub.own[alice.user_id] = seal_credential(alice.ck[1], fields, secret_body, replaced.sig)
    shown = orgkas.show(cast(Any, alice), _args())
    assert shown["own_kas"] == {"version": 1, "next": f"{resign.REPAIR}; then {move}"}

    def unanswered(_self: Any, _record: object) -> dict[str, str]:
        raise refused("unavailable")

    monkeypatch.setattr(resign.Resigner, "hint", unanswered)
    assert "own_kas" not in orgkas.show(cast(Any, alice), _args())  # the show answers, without a hint
    assert "KASCANARY" not in json.dumps(shown)


# --- the switch off and an older hub ---


OFFS = pytest.mark.parametrize(
    "off", [{}, {"org_kas": True, "org_subscriptions": False}], ids=["org-kas-off", "org-subscriptions-off"]
)
"""The two ways the organization's KAS login is off: `org_kas` off, and `org_kas` on with `org_subscriptions` off - the
latter behaves exactly as the former (`orgkas.org_kas_on`, the one rule of hub, tool and web)."""


@OFFS
def test_switched_off_the_tool_behaves_as_before(hub: Hub, monkeypatch: pytest.MonkeyPatch, off: Json) -> None:
    hub.features = dict(off)
    alice = person(hub, "alice")
    written: list[str] = []

    def put_record(_account: Any, kind: str, body: Json, *_rest: Any) -> Json:
        written.append(kind)
        return {"stored": True, "version": 1}

    from agent_platform import creds  # noqa: PLC0415

    monkeypatch.setattr(creds, "put_record", put_record)
    _own_record(alice)
    # the answer of before, without any field of the organization's KAS login
    assert store(alice) == {"stored": True, "version": 1, "kind": "kas", "login": KAS_LOGIN}
    assert written == ["kas"]
    assert hub.org_record is None
    with pytest.raises(PlatformError) as named_org:
        orgkas.store(cast(Any, alice), _args(login=KAS_LOGIN, org=hub.org), SECRET)
    assert named_org.value.fields["reason"] == "org_kas_off"
    assert written == ["kas"]
    listed: list[Json] = [{"kind": "kas", "status": "verified", "login": KAS_LOGIN}]
    orgkas.mark_own(cast(Any, alice), listed)
    assert listed == [{"kind": "kas", "status": "verified", "login": KAS_LOGIN}]
    for command in (orgkas.show, orgkas.reveal, orgkas.move, orgkas.delete):
        with pytest.raises(PlatformError) as refused_off:
            command(cast(Any, alice), _args())
        assert refused_off.value.fields["reason"] == "org_kas_off"
    dry = SimpleNamespace(id=None, all_missing=True, dry_run=True, wait=0, device=None, org=hub.org)
    with pytest.raises(PlatformError) as named:
        kas_mailbox.from_kas(cast(Any, alice), dry, cast(Any, None))
    assert named.value.fields["reason"] == "org_kas_off"
    # a hub with the switch on but without the routes (or no admin): a clean `not_found`
    hub.features = dict(BOTH)
    with pytest.raises(PlatformError) as old:
        orgkas.show(cast(Any, person(hub, "bob", role="member")), _args())
    assert old.value.fields["reason"] == "org_kas_missing"


# The complete failures of the existing commands this change touches, as develop `8ca3a37` serializes the same raise
# (`PlatformError.to_json` of that tree, printed by a script there): every field, not only `next`.
DEV_HUB_REFUSED = "The hub refused the request or sent an answer that does not verify; see `hub_error`/`reason`."
DEV_KAS_ARGUMENT = {
    "ok": False,
    "error": "invalid_argument",
    "next": "The KAS login is 1 to 32 lower case letters and digits (`--login`), the password 1 to 1024 characters "
    "on stdin.",
    "reason": "kas",
}
DEV_KAS_MISSING = {
    "ok": False,
    "error": "invalid_argument",
    "next": "No KAS login is stored: store it once with `printf '%s' \"$KAS_PASSWORD\" | agent-platform credentials "
    "set-kas --login <login>`, then run the command again.",
    "reason": "kas_missing",
}
DEV_KAS_TARGET = {
    "ok": False,
    "error": "invalid_argument",
    "next": "`--all-missing` and `--dry-run` go only with `--from-kas`. Name exactly one target of `--from-kas`: "
    "`--id <subscription_id>` or `--all-missing`; no other mailbox option, `--clear` or `--check` goes with it.",
    "reason": "kas_target",
}
DEV_UNREACHABLE = {
    "ok": False,
    "error": "hub_unreachable",
    "next": "Check the network connection and the hub address, then run the command again.",
}


def _failure(call: Any) -> Json:
    with pytest.raises(PlatformError) as failed:
        call()
    return cast(Json, failed.value.to_json())


def test_switched_off_every_failure_of_the_existing_commands_is_the_one_of_before(  # noqa: PLR0915 - one comparison
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With `org_kas` off, the failures of `credentials set-kas`, `subscriptions mailbox --from-kas` of the user's own
    login and of `subscriptions org-rotate` outside the key case are field for field the ones of develop
    (`DEV_*`, `OWN_KAS_*`): no `org_id`, no `error_reason` of a `store_failed` row; `credentials list` keeps its answer
    when the switch cannot be read."""
    hub.features = {}
    alice = person(hub, "alice")
    assert _failure(lambda: orgkas.store(cast(Any, alice), _args(login="NOT-A-LOGIN"), SECRET)) == DEV_KAS_ARGUMENT
    # the handler sends no switch or credential request for an invalid login, as before (the account preparation of a
    # writing command, `upkeep.around`, runs before the handler in production as it did; this calls the handler)
    assert hub.calls == []
    assert _failure(lambda: kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))) == DEV_KAS_MISSING
    both = SimpleNamespace(id=uuid7(), all_missing=True, dry_run=False, wait=0, device=None, org=None)
    assert _failure(lambda: kas_mailbox.from_kas(cast(Any, alice), both, cast(Any, None))) == DEV_KAS_TARGET
    _own_record(alice)  # a password the mocked provider refuses
    assert _failure(lambda: kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))) == {
        "ok": False,
        "error": "kas_refused",
        "next": OWN_KAS_REFUSED,
        "reason": "kas_password_incorrect",
    }
    # a `store_failed` row: the record does not open any more when the mailbox is written
    _own_record(alice, PASSWORD)
    rid = _own_subscription(alice, "cy@example.org")
    kas_api.accounts = [mail_account("m0000003", "cy@example.org")]
    # the row's name as the unchanged `subscriptions list` gives it
    name = kas_mailbox.from_kas(cast(Any, alice), _dry(), cast(Any, None))["subscriptions"][0]["name"]
    original = kas.Kas.set_password

    def set_then_sealed_otherwise(self: Any, mail: Any, password: str) -> None:
        original(self, mail, password)
        owner, record = hub.own_subs[rid]
        version = int(record["header"]["version"]) + 1
        fields = new_header(id=rid, owner=owner, kind=SUB, version=version, epoch=1, author=alice.actor, ts=TS)
        plain = body_json({"email": "cy@example.org", "kind": "oauth_login", "name": "own"})
        hub.own_subs[rid] = (owner, seal_credential(alice.ck[1], fields, plain, v.identity("bob").sig))

    monkeypatch.setattr(kas.Kas, "set_password", set_then_sealed_otherwise)
    incomplete = _failure(lambda: kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None)))
    (row,) = incomplete["subscriptions"]
    assert list(row) == [
        "subscription_id",
        "provider",
        "name",
        "email",
        "mail_login",
        "imap_host",
        "result",
        "reason",
        "error",
        "password_replaced",
    ]
    assert incomplete == {
        "ok": False,
        "error": "kas_incomplete",
        "next": OWN_KAS_INCOMPLETE,
        "failed": 1,
        "subscriptions": [
            {
                "subscription_id": rid,
                "provider": "claude",
                "name": name,
                "email": "cy@example.org",
                "mail_login": "m0000003",
                "imap_host": f"{KAS_LOGIN}.kasserver.com",
                "result": "failed",
                "reason": "store_failed",
                "error": "hub_refused",
                "password_replaced": True,
            }
        ],
    }
    # `subscriptions org-rotate` outside the key case: a concurrent rotation and an unreachable hub
    carol = person(hub, "carol")
    orgsubs.ensure_key(cast(Any, alice), hub.org)
    rotate = SimpleNamespace(org=hub.org)
    hub.before_write = [lambda: orgsubs.org_rotate(cast(Any, carol), rotate, cast(Any, None))]
    concurrent = _failure(lambda: orgsubs.org_rotate(cast(Any, alice), rotate, cast(Any, None)))
    assert concurrent == {
        "ok": False,
        "error": "hub_refused",
        "next": DEV_HUB_REFUSED,
        "hub_error": "version_conflict",
        "status": 409,
    }
    real = hub.call

    def unreachable(caller: Person, method: str, path: str, body: Any = None) -> Json:
        if path.endswith("/credentials/rotate"):
            raise PlatformError("hub_unreachable")
        return real(caller, method, path, body)

    monkeypatch.setattr(hub, "call", unreachable)
    assert _failure(lambda: orgsubs.org_rotate(cast(Any, alice), rotate, cast(Any, None))) == DEV_UNREACHABLE

    # `credentials list`: a switch that cannot be read leaves the list as before
    asked: list[str] = []

    def no_config(caller: Person, method: str, path: str, body: Any = None) -> Json:
        asked.append(path)
        if path == "/v1/config":
            raise PlatformError("hub_unreachable")
        return real(caller, method, path, body)

    monkeypatch.setattr(hub, "call", no_config)
    hub.features = dict(BOTH)
    listed: list[Json] = [{"kind": "kas", "status": "verified", "login": KAS_LOGIN}]
    orgkas.mark_own(cast(Any, alice), listed)
    assert listed == [{"kind": "kas", "status": "verified", "login": KAS_LOGIN}]
    # `credentials set-kas`: the handler checks an invalid login before its first call, as before, so it reads no
    # switch; a valid one answers the failure of that read (the declared exception of ORG-KAS.md)
    asked.clear()
    assert _failure(lambda: orgkas.store(cast(Any, alice), _args(login="NOT-A-LOGIN"), SECRET)) == DEV_KAS_ARGUMENT
    assert asked == []
    assert _failure(lambda: orgkas.store(cast(Any, alice), _args(login=KAS_LOGIN), SECRET)) == DEV_UNREACHABLE
    assert asked == ["/v1/config"]
    # `subscriptions mailbox --from-kas`: its own checks of the arguments still come first
    assert _failure(lambda: kas_mailbox.from_kas(cast(Any, alice), both, cast(Any, None))) == DEV_KAS_TARGET


@pytest.mark.parametrize(
    "config",
    [
        {"features": None},
        {"features": ["org_kas"]},
        {"features": {"org_kas": "true"}},
        {"features": {"org_kas": 1}},
        {"features": {"org_kas": True, "org_subscriptions": "true"}},
        {"features": {"org_kas": False, "org_subscriptions": None}},
    ],
    ids=[
        "features-null",
        "features-list",
        "org_kas-text",
        "org_kas-number",
        "org_subscriptions-text",
        "org_subscriptions-null",
    ],
)
def test_a_malformed_switch_never_selects_the_users_own_path(
    hub: Hub, kas_api: KasFake, monkeypatch: pytest.MonkeyPatch, config: Json
) -> None:
    """Only an absent `features`, an absent `org_kas` or `org_subscriptions` or `false` is off
    (`contracts/api/config.response.json`); a present malformed value of either is `response_invalid` before any owner
    is chosen: `set-kas` writes no credential and `--from-kas` reaches no provider, although the caller still holds a
    personal KAS login that would open."""
    alice = person(hub, "alice")
    _own_record(alice, PASSWORD)
    own = hub.own[alice.user_id]
    hub.calls.clear()
    real = hub.call

    def malformed(caller: Person, method: str, path: str, body: Any = None) -> Json:
        if path == "/v1/config":
            hub.calls.append((caller.label, method, path))
            return dict(config)
        return real(caller, method, path, body)

    monkeypatch.setattr(hub, "call", malformed)
    for run in (lambda: store(alice), lambda: kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))):
        found = _failure(run)
        assert (found["error"], found["reason"]) == ("hub_refused", "response_invalid")
    assert hub.calls == [("alice", "GET", "/v1/config")] * 2  # nothing after the switch's read
    assert (kas_api.calls, hub.own[alice.user_id], hub.org_record) == ([], own, None)
    # absent and false stay off: the user's own login as before
    offs: list[Json] = [
        {},
        {"features": {}},
        {"features": {"org_kas": False}},
        {"features": {"org_kas": True}},
        {"features": {"org_kas": True, "org_subscriptions": False}},
        {"features": {"org_kas": False, "org_subscriptions": True}},
    ]
    for off in offs:
        config = off
        assert orgkas.org_kas_on(cast(Any, alice)) is False
    config = {"features": dict(BOTH)}
    assert orgkas.org_kas_on(cast(Any, alice)) is True


def test_a_refusal_of_the_hub_names_its_reason() -> None:
    assert orgkas._refusal(refused("forbidden", reason="org_owned")).fields["reason"] == "org_owned"
    assert orgkas._refusal(refused("conflict", reason="exists")).fields["reason"] == "org_kas_exists"
    assert orgkas._refusal(refused("not_found")).fields["reason"] == "org_kas_missing"
    other = refused("unavailable")
    assert orgkas._refusal(other) is other
    for reason in ("org_owned", "human_only", "org_kas_exists", "org_kas_off", "kas_unverifiable"):
        assert "agent-platform" in str(PlatformError("hub_refused", reason=reason).to_json()["next"])
    # every other command names it as well, for example an invitation of an admin from a session
    person = refused("forbidden", reason="human_only")
    assert person.fields["reason"] == "human_only"
    assert "makes nobody an admin" in str(person.to_json()["next"])
    # the advice to move an own login belongs to the organization's path only
    assert "move-kas" in str(PlatformError("invalid_argument", reason="org_kas_login_missing").to_json()["next"])
    assert "move-kas" not in str(PlatformError("invalid_argument", reason="kas_missing").to_json()["next"])


# --- subscriptions mailbox --from-kas ---


def _org_subscription(hub: Hub, author: Person, email: str, epoch: int = 1) -> str:
    rid = uuid7()
    body = {"email": email, "kind": "oauth_login", "name": email.split("@", maxsplit=1)[0]}
    fields = new_header(id=rid, owner=hub.org, kind=SUB, version=1, epoch=epoch, author=author.actor, ts=TS)
    hub.subs[rid] = seal_credential(hub.keys[epoch][0], fields, body_json(body), author.signer.sig)
    return rid


def _own_subscription(who: Person, email: str) -> str:
    rid = uuid7()
    body = {"email": email, "kind": "oauth_login", "name": "own"}
    fields = new_header(id=rid, owner=who.user_id, kind=SUB, version=1, epoch=1, author=who.actor, ts=TS)
    who.hub.own_subs[rid] = (who.user_id, seal_credential(who.ck[1], fields, body_json(body), who.signer.sig))
    return rid


def test_a_second_admin_runs_the_dry_run_with_the_organizations_login(
    hub: Hub, kas_api: KasFake, caplog: pytest.LogCaptureFixture, boundary: list[tuple[str, Json, object]]
) -> None:
    caplog.set_level(logging.DEBUG)
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)  # the password the mocked KAS API takes
    ada = _org_subscription(hub, alice, "ada@example.org")
    ben = _org_subscription(hub, alice, "ben@example.org")
    own = _own_subscription(carol, "cy@example.org")
    kas_api.accounts = [
        mail_account("m0000001", "ada@example.org"),
        mail_account("m0000002", "cy@example.org"),
    ]
    dry = SimpleNamespace(id=None, all_missing=True, dry_run=True, wait=0, device=None, org=None)
    answer = kas_mailbox.from_kas(cast(Any, carol), dry, cast(Any, None))
    rows = {row["subscription_id"]: row for row in answer["subscriptions"]}
    assert (answer["dry_run"], answer["kas_login"], answer["org_id"]) == (True, KAS_LOGIN, hub.org)
    assert (rows[ada]["result"], rows[ada]["mail_login"]) == ("planned", "m0000001")
    assert (rows[ben]["result"], rows[ben]["reason"]) == ("unchanged", "no_match")
    assert {row["provider"] for row in rows.values()} == {"claude"}
    assert own not in rows  # the user's own subscription is no candidate of the organization's login
    assert kas_api.passwords == {}
    assert kas_api.actions() == ["KasAuth", "get_mailaccounts"]
    assert "own_kas" not in answer  # carol holds no own KAS login
    # an own KAS login from before is named with the command that moves it, in the dry run and in a run
    _own_record(carol, "KASCANARY-carols-own")
    hint = {"version": 1, "next": f"agent-platform credentials move-kas --org {hub.org}"}
    assert kas_mailbox.from_kas(cast(Any, carol), dry, cast(Any, None))["own_kas"] == hint
    assert hub.chosen == []  # the dry run chooses no device and takes no reservation
    kas_api.accounts = []  # nothing matches: the run chose its device and reserved the login before it read the plan
    run = SimpleNamespace(id=None, all_missing=True, dry_run=False, wait=0, device=None, org=None)
    done = kas_mailbox.from_kas(cast(Any, carol), run, cast(Any, None))
    assert (done["dry_run"], done["own_kas"], hub.chosen) == (False, hint, [hub.org])
    assert (kas_api.passwords, "takeover" in _kas_body(hub, carol)) == ({}, False)  # nothing changed, released
    assert "KASCANARY-carols-own" not in json.dumps(done)
    # an own subscription named on its own: the organization's login takes the organization's only
    named = SimpleNamespace(id=own, all_missing=False, dry_run=True, wait=0, device=None, org=None)
    with pytest.raises(PlatformError) as not_org:
        kas_mailbox.from_kas(cast(Any, carol), named, cast(Any, None))
    assert not_org.value.fields["reason"] == "kas_not_org"
    # the person's agent with its own identity runs it like its person (ADR-4749 D5)
    by_agent = kas_mailbox.from_kas(cast(Any, person(hub, "carol", agent=True)), dry, cast(Any, None))
    assert (by_agent["dry_run"], by_agent["org_id"]) == (True, hub.org)
    for text in (json.dumps(answer), caplog.text, json.dumps(not_org.value.to_json())):
        assert PASSWORD not in text


# --- the organization's takeover: provider, store, device check ---

DEVICE_ID = "01930001-0000-7000-8000-0000000000d1"
RUN = SimpleNamespace(id=None, all_missing=True, dry_run=False, wait=0, device=None, org=None)


@pytest.fixture
def boundary(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Json, object]]:
    """The device boundary of the takeover: the device the hub prefers for the organization's key
    (`subscriptions._device` with `org`) and its `mailbox.check` (`submit`, `wait`); each request is kept with the
    organization it names, and the provider's password changes are put into the hub's order of events."""
    sent: list[tuple[str, Json, object]] = []

    def device(_account: Any, _device: Any, *, parallel: bool = False, org: object = None, **_rest: Any) -> Any:
        assert parallel
        hub.chosen.append(org)
        return DEVICE_ID, "keys", True

    def submit(_account: Any, target: Any, kind: str, body: Json, *_rest: Any, org: object = None) -> Json:
        assert target == (DEVICE_ID, "keys")
        sent.append((kind, dict(body), org))
        hub.events.append("check")
        return {"id": f"request-{len(sent)}"}

    def wait(_account: Any, prepared: Json, _seconds: int, _steps: Any) -> Json:
        return hub.answers.get(prepared["id"], {"step": "done", "valid": True})

    original = kas.Kas.set_password

    def set_password(self: Any, mail: Any, password: str) -> None:
        hub.events.append("provider")
        original(self, mail, password)

    monkeypatch.setattr(subscriptions, "_device", device)
    monkeypatch.setattr(kas_mailbox, "submit", submit)
    monkeypatch.setattr(kas_mailbox, "wait", wait)
    monkeypatch.setattr(kas.Kas, "set_password", set_password)
    return sent


def _org_body(hub: Hub, rid: str, reader: Person) -> Json:
    """The organization's subscription as `reader` opens it with its key from its signed wraps."""
    record = hub.subs[rid]
    keys = reader.org_cred_keys(hub.org)
    author = record["header"]["author"]
    label = next(name for name in ("alice", "carol") if v.pid(name) == author)
    plain = open_credential(keys[record["header"]["epoch"]], record, v.identity(label).sig_public())
    return dict(json.loads(plain))


def _transfer_back(hub: Hub, rid: str, who: Person) -> None:
    """A concurrent transfer of the organization's subscription back to `who` (sealed under `who`'s `CK`)."""
    version = int(hub.subs.pop(rid)["header"]["version"]) + 1
    body = {"email": "ada@example.org", "kind": "oauth_login", "name": "ada"}
    fields = new_header(id=rid, owner=who.user_id, kind=SUB, version=version, epoch=1, author=who.actor, ts=TS)
    hub.own_subs[rid] = (who.user_id, seal_credential(who.ck[1], fields, body_json(body), who.signer.sig))


def test_the_organizations_takeover_stores_the_mailbox_under_the_organizations_key(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], caplog: pytest.LogCaptureFixture
) -> None:
    """A second admin takes the mailboxes of the organization's subscriptions over: the provider's password first, then
    the own mailbox sealed under the organization's key (the hub's owner of the record), then the device's check that
    names the organization; a refused password and a failed check end their subscription `failed`, the others are
    done."""
    caplog.set_level(logging.DEBUG)
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    done = kas_mailbox.from_kas(cast(Any, carol), RUN, cast(Any, None))
    (row,) = done["subscriptions"]
    assert (row["subscription_id"], row["result"], done["org_id"]) == (ada, "set_checked", hub.org)
    assert hub.events == ["provider", "store", "check"]
    assert hub.chosen == [hub.org]  # a device that holds the organization's key
    assert boundary == [("mailbox.check", {"subscription_id": ada, "owner": hub.org}, hub.org)]
    assert hub.sub_puts == [("carol", ada, hub.org)]
    stored = _org_body(hub, ada, alice)  # the other admin opens it with the organization's key
    assert stored["mailbox"] == {
        "imap_host": f"{KAS_LOGIN}.kasserver.com",
        "imap_port": 993,
        "imap_user": "m0000001",
        "imap_password": kas_api.passwords["m0000001"],
        "email": "ada@example.org",
    }
    assert kas_api.passwords["m0000001"] not in json.dumps(done) + caplog.text
    # a second run: the mailbox is there, nothing changes
    hub.events.clear()
    again = kas_mailbox.from_kas(cast(Any, carol), RUN, cast(Any, None))
    assert (again["subscriptions"][0]["reason"], hub.events) == ("mailbox_present", [])


def test_a_refused_password_and_a_failed_check_end_their_subscription_failed(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]]
) -> None:
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    ben = _org_subscription(hub, alice, "ben@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org"), mail_account("m0000002", "ben@example.org")]
    order = [
        row["subscription_id"]
        for row in kas_mailbox.from_kas(cast(Any, alice), _dry(), cast(Any, None))["subscriptions"]
    ]
    first, second = order
    kas_api.faults["update_mailaccount"] = ["password_syntax_incorrect"]  # the first subscription's password
    hub.answers["request-1"] = {"step": "done", "valid": False}  # the second one's check
    with pytest.raises(PlatformError) as failed:
        kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    rows = {row["subscription_id"]: row for row in _rows(failed.value)}
    assert (failed.value.code, failed.value.fields["failed"]) == ("kas_incomplete", 2)
    assert (rows[first]["reason"], rows[first]["password_replaced"]) == ("kas_password_syntax_incorrect", False)
    assert (rows[second]["reason"], rows[second]["valid"]) == ("check_failed", False)
    assert "mailbox" not in _org_body(hub, first, alice)
    assert "mailbox" in _org_body(hub, second, alice)
    assert hub.events == ["provider", "provider", "store", "check"]
    assert {ada, ben} == {first, second}


def _rows(error: PlatformError) -> list[Json]:
    """The subscriptions of a `kas_incomplete` failure."""
    return cast(list[Json], error.fields["subscriptions"])


def _dry() -> Any:
    return SimpleNamespace(id=None, all_missing=True, dry_run=True, wait=0, device=None, org=None)


MOVED_TO = pytest.mark.parametrize("to_caller", [False, True], ids=["to-another-user", "to-the-caller"])
"""Where the concurrent transfer moves the subscription: to another user, whose key the caller lacks, or back to the
caller itself, whose own record would open - only the owner checks keep the takeover from it."""


def _own_body(hub: Hub, rid: str, who: Person) -> Json:
    """A user's own subscription as its owner opens it with its `CK`."""
    owner, record = hub.own_subs[rid]
    assert owner == who.user_id
    return dict(json.loads(open_credential(who.ck[1], record, who.signer.sig_public())))


@MOVED_TO
def test_a_transfer_back_before_the_password_changes_leaves_the_provider_untouched(
    hub: Hub,
    kas_api: KasFake,
    boundary: list[tuple[str, Json, object]],
    monkeypatch: pytest.MonkeyPatch,
    to_caller: bool,
) -> None:
    """The subscription goes back to a user between the selection and the takeover: it is checked once more right
    before the provider's password would change (`kas_mailbox._still_candidate`, its owner), so nothing is sent and
    nothing is written - also when that user is the caller, whose own record would open."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    original = kas.Kas.mail_accounts
    target = alice if to_caller else carol

    def listed_then_moved(self: Any) -> Any:
        found = original(self)
        _transfer_back(hub, ada, target)
        return found

    monkeypatch.setattr(kas.Kas, "mail_accounts", listed_then_moved)
    done = kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    assert (done["subscriptions"][0]["result"], done["subscriptions"][0]["reason"]) == (
        "unchanged",
        "candidate_changed",
    )
    assert kas_api.passwords == {}
    assert (hub.events, hub.sub_puts, boundary) == ([], [], [])
    assert "mailbox" not in _own_body(hub, ada, target)


@MOVED_TO
def test_a_transfer_back_after_the_password_changed_writes_nothing_into_the_users_record(
    hub: Hub,
    kas_api: KasFake,
    boundary: list[tuple[str, Json, object]],
    monkeypatch: pytest.MonkeyPatch,
    to_caller: bool,
) -> None:
    """The subscription goes back to a user right after the provider's password changed: the write is pinned to the
    organization (`subscriptions.change` with its owner, `owner_changed`), so the user's record gets no mailbox - also
    when that user is the caller, whose own record would open; the result is `store_failed` with `password_replaced`
    true."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    original = kas.Kas.set_password
    target = alice if to_caller else carol

    def set_then_moved(self: Any, mail: Any, password: str) -> None:
        original(self, mail, password)
        _transfer_back(hub, ada, target)

    monkeypatch.setattr(kas.Kas, "set_password", set_then_moved)
    with pytest.raises(PlatformError) as failed:
        kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    (row,) = _rows(failed.value)
    assert (row["result"], row["reason"], row["password_replaced"]) == ("failed", "store_failed", True)
    assert "m0000001" in kas_api.passwords
    assert (hub.sub_puts, boundary) == ([], [])
    assert "mailbox" not in _own_body(hub, ada, target)


@OFFS
def test_switched_off_the_takeover_of_the_users_own_subscription_is_the_one_of_before(
    hub: Hub,
    kas_api: KasFake,
    boundary: list[tuple[str, Json, object]],
    monkeypatch: pytest.MonkeyPatch,
    off: Json,
) -> None:
    """With `org_kas` off (or on with `org_subscriptions` off) the user's own KAS login takes the user's own
    subscriptions over as before: no second read of the record before the provider's password changes, the write under
    the record's current owner without a pinned owner, a mailbox another writer set meanwhile replaced as before, and
    the answer without any organization field."""
    hub.features = dict(off)
    alice = person(hub, "alice")
    _own_record(alice, PASSWORD)
    rid = _own_subscription(alice, "cy@example.org")
    kas_api.accounts = [mail_account("m0000003", "cy@example.org")]
    path = f"/v1/subscriptions/{rid}"

    def reads() -> int:
        return sum(call == ("alice", "GET", path) for call in hub.calls)

    kas_mailbox.from_kas(cast(Any, alice), _dry(), cast(Any, None))
    selection = reads()  # the reads of the selection alone
    hub.calls.clear()
    original = kas.Kas.set_password
    at_provider: list[int] = []

    def set_then_written_meanwhile(self: Any, mail: Any, password: str) -> None:
        at_provider.append(reads())
        original(self, mail, password)
        # another writer gives the record a mailbox in between: the write of before replaces it
        owner, record = hub.own_subs[rid]
        body = json.loads(open_credential(alice.ck[1], record, alice.signer.sig_public()))
        body["mailbox"] = {
            "imap_host": f"{KAS_LOGIN}.kasserver.com",
            "imap_port": 993,
            "imap_user": "other",
            "imap_password": "other-writer",
            "email": "cy@example.org",
        }
        version = int(record["header"]["version"]) + 1
        fields = new_header(id=rid, owner=owner, kind=SUB, version=version, epoch=1, author=alice.actor, ts=TS)
        hub.own_subs[rid] = (owner, seal_credential(alice.ck[1], fields, body_json(body), alice.signer.sig))

    monkeypatch.setattr(kas.Kas, "set_password", set_then_written_meanwhile)
    done = kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    (row,) = done["subscriptions"]
    assert sorted(done) == ["dry_run", "kas_login", "subscriptions"]  # no `org_id`, no `own_kas`
    assert (row["subscription_id"], row["result"]) == (rid, "set_checked")
    assert at_provider == [selection]  # no read of the record between the selection and the provider
    assert reads() == selection + 1  # the one read of the write
    assert hub.events == ["provider", "store", "check"]
    assert hub.chosen == [None]  # the user's own device choice
    assert boundary == [("mailbox.check", {"subscription_id": rid}, None)]
    assert hub.sub_puts == [("alice", rid, alice.user_id)]
    owner, record = hub.own_subs[rid]
    stored = json.loads(open_credential(alice.ck[1], record, alice.signer.sig_public()))
    assert (owner, stored["mailbox"]["imap_user"]) == (alice.user_id, "m0000003")
    assert stored["mailbox"]["imap_password"] == kas_api.passwords["m0000003"]


def _org_mailbox(hub: Hub, rid: str, author: Person) -> None:
    """The organization's subscription gets an own mailbox by another writer (its next version)."""
    record = hub.subs[rid]
    version = int(record["header"]["version"]) + 1
    box = {"imap_host": "h", "imap_port": 993, "imap_user": "u", "imap_password": "p", "email": "ada@example.org"}
    body = {"email": "ada@example.org", "kind": "oauth_login", "name": "ada", "mailbox": box}
    fields = new_header(id=rid, owner=hub.org, kind=SUB, version=version, epoch=1, author=author.actor, ts=TS)
    hub.subs[rid] = seal_credential(hub.keys[1][0], fields, body_json(body), author.signer.sig)


@pytest.mark.parametrize("change", ["gone", "sealed_otherwise"])
def test_a_candidate_gone_or_unreadable_before_the_password_changes_is_left_alone(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """`_still_candidate`: a subscription removed meanwhile, or one that no longer opens, is `candidate_changed`."""
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    original = kas.Kas.mail_accounts

    def listed_then_changed(self: Any) -> Any:
        found = original(self)
        if change == "gone":
            hub.gone.add(ada)
        else:
            hub.subs[ada] = {**hub.subs[ada], "ct": _forged(hub, "alice", 1, 9)["ct"]}
        return found

    monkeypatch.setattr(kas.Kas, "mail_accounts", listed_then_changed)
    done = kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    assert done["subscriptions"][0]["reason"] == "candidate_changed"
    assert kas_api.passwords == {}


def _org_address(hub: Hub, rid: str, author: Person, email: str) -> None:
    """A concurrent login of the organization's subscription replaced its address (its next version)."""
    record = hub.subs[rid]
    epoch = int(record["header"]["epoch"])
    version = int(record["header"]["version"]) + 1
    body = {"email": email, "kind": "oauth_login", "name": "ada"}
    fields = new_header(id=rid, owner=hub.org, kind=SUB, version=version, epoch=epoch, author=author.actor, ts=TS)
    hub.subs[rid] = seal_credential(hub.keys[epoch][0], fields, body_json(body), author.signer.sig)


@pytest.mark.parametrize(
    "case",
    [("eve@example.org", "candidate_changed"), ("ADA@Example.org", "set_checked")],
    ids=["another-address", "the-same-in-other-case"],
)
def test_an_address_replaced_before_the_password_changes_leaves_the_provider_untouched(
    hub: Hub,
    kas_api: KasFake,
    boundary: list[tuple[str, Json, object]],
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, str],
) -> None:
    """A login replaces the subscription's address between the selection and the takeover: the second read compares it
    with the matched one, ignoring case, so another address is `candidate_changed` and nothing is sent to the provider,
    while the same address in other case is still the candidate."""
    alice = person(hub, "alice")
    email, result = case
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    original = kas.Kas.mail_accounts

    def listed_then_relogged(self: Any) -> Any:
        found = original(self)
        _org_address(hub, ada, alice, email)
        return found

    monkeypatch.setattr(kas.Kas, "mail_accounts", listed_then_relogged)
    done = kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    (row,) = done["subscriptions"]
    if result == "candidate_changed":
        assert (row["result"], row["reason"]) == ("unchanged", "candidate_changed")
        assert (kas_api.passwords, hub.events, hub.sub_puts) == ({}, [], [])
        assert "mailbox" not in _org_body(hub, ada, alice)
    else:
        assert row["result"] == "set_checked"
        assert _org_body(hub, ada, alice)["mailbox"]["imap_user"] == "m0000001"


def test_an_address_replaced_after_the_password_changed_is_never_given_the_mailbox(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A login replaces the address right after the provider's password changed: every attempt of the write compares
    the address, so the record gets no mailbox - `store_failed` with `error_reason` `address_changed` and
    `password_replaced` true, and no device checks it."""
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    original = kas.Kas.set_password

    def set_then_relogged(self: Any, mail: Any, password: str) -> None:
        original(self, mail, password)
        _org_address(hub, ada, alice, "eve@example.org")

    monkeypatch.setattr(kas.Kas, "set_password", set_then_relogged)
    with pytest.raises(PlatformError) as failed:
        kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    (row,) = _rows(failed.value)
    assert (row["result"], row["reason"], row["error_reason"], row["password_replaced"]) == (
        "failed",
        "store_failed",
        "address_changed",
        True,
    )
    assert "m0000001" in kas_api.passwords
    assert (hub.sub_puts, boundary) == ([], [])
    assert "mailbox" not in _org_body(hub, ada, alice)


def test_a_failed_reread_fails_its_subscription_alone_and_the_next_ones_go_on(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three candidates; the hub does not answer the second one's read right before its takeover: that subscription is
    `failed` `reread_failed` (the error's code, `password_replaced` false, nothing sent for it), distinct from a
    confirmed change, and the first and the third are taken over; the command reports the full list."""
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    for name in ("ada", "ben", "cy"):
        _org_subscription(hub, alice, f"{name}@example.org")
    kas_api.accounts = [
        mail_account("m0000001", "ada@example.org"),
        mail_account("m0000002", "ben@example.org"),
        mail_account("m0000003", "cy@example.org"),
    ]
    planned = kas_mailbox.from_kas(cast(Any, alice), _dry(), cast(Any, None))["subscriptions"]
    order = [row["subscription_id"] for row in planned]
    logins = {row["subscription_id"]: row["mail_login"] for row in planned}
    first, middle, last = order
    original = kas.Kas.mail_accounts

    def listed_then_unreadable(self: Any) -> Any:
        found = original(self)
        hub.unreadable.add(middle)
        return found

    monkeypatch.setattr(kas.Kas, "mail_accounts", listed_then_unreadable)
    with pytest.raises(PlatformError) as failed:
        kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    rows = _rows(failed.value)
    assert [row["subscription_id"] for row in rows] == order
    assert failed.value.fields["failed"] == 1
    assert [row["result"] for row in rows] == ["set_checked", "failed", "set_checked"]
    assert (rows[1]["reason"], rows[1]["error"], rows[1]["password_replaced"]) == (
        "reread_failed",
        "hub_refused",
        False,
    )
    hub.unreadable.clear()
    assert "mailbox" in _org_body(hub, first, alice)
    assert "mailbox" not in _org_body(hub, middle, alice)
    assert "mailbox" in _org_body(hub, last, alice)
    assert set(kas_api.passwords) == {logins[first], logins[last]}


def test_a_mailbox_set_meanwhile_is_never_overwritten(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    original = kas.Kas.set_password

    def set_then_boxed(self: Any, mail: Any, password: str) -> None:
        original(self, mail, password)
        _org_mailbox(hub, ada, alice)

    monkeypatch.setattr(kas.Kas, "set_password", set_then_boxed)
    with pytest.raises(PlatformError) as failed:
        kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    (row,) = _rows(failed.value)
    assert (row["reason"], row["password_replaced"]) == ("store_failed", True)
    assert _org_body(hub, ada, alice)["mailbox"]["imap_password"] == "p"  # the other writer's mailbox stays
    assert hub.sub_puts == []


def test_an_organizations_subscription_that_is_gone_or_does_not_open_is_listed_so(hub: Hub, kas_api: KasFake) -> None:
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    gone = _org_subscription(hub, alice, "gone@example.org")
    broken = _org_subscription(hub, alice, "broken@example.org")
    hub.gone.add(gone)
    hub.subs[broken] = {**hub.subs[broken], "ct": _forged(hub, "alice", 1, 9)["ct"]}
    kas_api.accounts = [mail_account("m0000001", "broken@example.org")]
    answer = kas_mailbox.from_kas(cast(Any, alice), _dry(), cast(Any, None))
    rows = {row["subscription_id"]: row for row in answer["subscriptions"]}
    assert gone not in rows  # removed between the list and its read
    assert (rows[broken]["result"], rows[broken]["reason"]) == ("unchanged", "unverifiable")
    assert answer["unverifiable"] == [broken]
    assert answer["unverifiable_subscriptions"] == [{"id": broken, "provider": "claude"}]


# --- the tool's error branches of the organization's KAS login ---


def test_a_refused_or_malformed_answer_of_the_hub_is_named(hub: Hub) -> None:
    alice = person(hub, "alice")
    store(alice)
    hub.kas_answer = refused("unavailable")
    with pytest.raises(PlatformError) as unavailable:
        orgkas.show(cast(Any, alice), _args())
    assert unavailable.value.fields["hub_error"] == "unavailable"
    hub.kas_answer = {"record": "sealed", "updated_at": TS}
    with pytest.raises(PlatformError) as malformed:
        orgkas.show(cast(Any, alice), _args())
    assert malformed.value.fields["reason"] == "response_invalid"
    assert hub.org_record is not None
    hub.kas_answer = {"record": {**hub.org_record, "header": {**hub.org_record["header"], "owner": OTHER_ORG}}}
    with pytest.raises(PlatformError) as other_owner:
        orgkas.show(cast(Any, alice), _args())
    assert other_owner.value.fields["reason"] == "header_invalid"
    fields = new_header(id=uuid7(), owner=hub.org, kind="kas", version=1, epoch=1, author=alice.actor, ts=TS)
    no_login = seal_credential(hub.keys[1][0], fields, body_json({"login": "NOT A LOGIN"}), alice.signer.sig)
    hub.kas_answer = {"record": no_login, "updated_at": TS}
    with pytest.raises(PlatformError) as not_kas:
        orgkas.show(cast(Any, alice), _args())
    assert not_kas.value.fields["reason"] == "params_invalid"


def test_set_kas_refuses_a_malformed_login_and_reads_again_once_after_a_conflict(hub: Hub) -> None:
    alice = person(hub, "alice")
    for login, password in (("W0", SECRET), (KAS_LOGIN, "")):
        with pytest.raises(PlatformError) as malformed:
            orgkas.store(cast(Any, alice), _args(login=login), password)
        assert malformed.value.fields["reason"] == "kas"
        assert password == "" or password not in json.dumps(malformed.value.to_json())
    hub.put_conflicts = 1
    assert store(alice)["version"] == 1  # a version written meanwhile: read again once
    hub.put_conflicts = 2
    with pytest.raises(PlatformError) as twice:
        store(alice, "KASCANARY-other")
    assert twice.value.fields["hub_error"] == "version_conflict"


def test_the_move_names_an_own_record_that_does_not_open_and_a_second_conflict(hub: Hub) -> None:
    alice = person(hub, "alice")
    orgsubs.ensure_key(cast(Any, alice), hub.org)
    # an own record that opens but holds no KAS login
    fields = new_header(id=uuid7(), owner=alice.user_id, kind="kas", version=1, epoch=1, author=alice.actor, ts=TS)
    hub.own[alice.user_id] = seal_credential(alice.ck[1], fields, body_json({"login": "x"}), alice.signer.sig)
    with pytest.raises(PlatformError) as not_kas:
        orgkas.move(cast(Any, alice), _args())
    assert not_kas.value.fields["reason"] == "kas_unverifiable"
    _own_record(alice)
    alice.ck = {1: secrets.token_bytes(32)}  # the own record no longer opens on this computer
    with pytest.raises(PlatformError) as sealed:
        orgkas.move(cast(Any, alice), _args())
    assert sealed.value.fields["reason"] == "kas_unverifiable"
    _own_record(alice)
    hub.conflicts = 2
    with pytest.raises(PlatformError) as twice:
        orgkas.move(cast(Any, alice), _args())
    assert twice.value.fields["hub_error"] == "version_conflict"
    assert alice.user_id in hub.own  # nothing moved


def test_a_member_makes_no_key_and_an_admin_without_one_learns_that_it_exists(hub: Hub) -> None:
    """`orgsubs.ensure_key`: a member is no admin (`not_admin`, nothing stored); an admin whose wraps have not
    reached it yet finds the organization's epoch at the hub and gets `org_key_missing` (catch-up of another holder)."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    with pytest.raises(PlatformError) as member:
        store(person(hub, "bob", role="member"))
    assert member.value.code == "not_admin"
    store(alice)
    hub.wraps = [item for item in hub.wraps if item["recipient_id"] != carol.user_id]
    with pytest.raises(PlatformError) as missing:
        store(carol)
    assert missing.value.fields["reason"] == "org_key_missing"
    assert orgsubs.former_reader_key(hub.log, hub.org, None) is None


class CachingPerson(Person):
    """A person whose wraps are read once and kept until `refresh_wraps`, as `Account.wraps` keeps them."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.cached: list[Json] | None = None
        self.refreshed = 0

    def wraps(self) -> list[Json]:
        if self.cached is None:
            self.cached = super().wraps()
        return self.cached

    def refresh_wraps(self) -> None:
        self.refreshed += 1
        self.cached = None


def _racing(hub: Hub, label: str) -> CachingPerson:
    return CachingPerson(hub, label, [_team(hub.org, "admin"), {"org_id": uuid7(), "role": "admin", "private": True}])


@pytest.mark.parametrize("command", ["store", "move"])
def test_two_admins_racing_for_the_first_key_both_use_the_winners_epoch(hub: Hub, command: str) -> None:
    """The organization has no epoch of its key: both admins draw a first one. The other admin's epoch 1 lands between
    carol's read of her wraps and her rotation, which the hub refuses (`version_conflict`); carol's KAS command reads
    her wraps again (`orgsubs.ensure_key` with `reread`), finds the epoch the winner wrapped for her and stores under it
    - no `org_key_missing`. The transfer keeps its answer of before (`org_key_missing` on the same race)."""
    alice, carol = person(hub, "alice"), _racing(hub, "carol")
    assert hub.epoch == 0
    assert carol.org_cred_keys(hub.org) == {}
    hub.before_write.append(lambda: orgsubs.ensure_key(cast(Any, alice), hub.org))
    if command == "store":
        done = store(carol)
        assert (done["stored"], done["version"]) == (True, 1)
    else:
        own = _own_record(carol)
        done = orgkas.move(cast(Any, carol), _args())
        assert (done["moved"], done["version"]) == (True, 2)
        assert hub.org_record is not None
        assert hub.org_record["header"]["id"] == own["header"]["id"]
        assert carol.user_id not in hub.own
    assert carol.refreshed >= 1
    # one epoch only - the winner's - and the record lies under it, opened by the winner as by carol
    assert hub.epoch == 1
    assert hub.org_record is not None
    assert hub.org_record["header"]["epoch"] == 1
    assert hub.calls.count(("carol", "POST", f"/v1/orgs/{hub.org}/credentials/rotate")) == 1
    assert _opened(hub, 1) == {"login": KAS_LOGIN, "password": SECRET}
    assert orgkas.reveal(cast(Any, alice), _args())["password"] == SECRET


def test_the_transfer_keeps_org_key_missing_when_it_loses_the_race_for_the_first_key(hub: Hub) -> None:
    alice, carol = person(hub, "alice"), _racing(hub, "carol")
    assert carol.org_cred_keys(hub.org) == {}
    hub.before_write.append(lambda: orgsubs.ensure_key(cast(Any, alice), hub.org))
    with pytest.raises(PlatformError) as missing:
        orgsubs.ensure_key(cast(Any, carol), hub.org)
    assert missing.value.fields["reason"] == "org_key_missing"
    assert hub.epoch == 1


# --- the reservation of the organization's login for one takeover (`kas_mailbox.Reservation`) ---


def _kas_body(hub: Hub, reader: Person) -> Json:
    """The organization's `kas` body as `reader` opens it (the reservation included)."""
    found = orgkas.current(cast(Any, reader), hub.org)
    assert found is not None
    return found[2]


def _reserve(hub: Hub, who: Person, left: timedelta) -> Json:
    """Another run's reservation of the organization's login that ends `left` from now (in the past when negative)."""
    found = orgkas.current(cast(Any, who), hub.org)
    assert found is not None
    version, header, body = found
    held = {"by": who.actor, "run": uuid7(), "until": format_time(orgkas.clock() + left)}
    orgkas.write_body(cast(Any, who), hub.org, header, version, {**body, "takeover": held})
    return held


def test_two_takeovers_at_once_never_replace_one_mailbox_password_twice(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two admins start `--from-kas` at once: the second, started while the first holds the reservation and is about to
    replace the provider's password, is refused before it sends anything to the provider (`kas_takeover_running`, with
    `until` and the organization in its `next`); the stored mailbox password is the provider's, and the first run
    releases the reservation at its end."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    original = kas.Kas.set_password
    second: list[PlatformError] = []

    def set_while_another_starts(self: Any, mail: Any, password: str) -> None:
        with pytest.raises(PlatformError) as refused_run:
            kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
        second.append(refused_run.value)
        original(self, mail, password)

    monkeypatch.setattr(kas.Kas, "set_password", set_while_another_starts)
    done = kas_mailbox.from_kas(cast(Any, carol), RUN, cast(Any, None))
    assert done["subscriptions"][0]["result"] == "set_checked"
    (refusal,) = second
    assert (refusal.code, refusal.fields["reason"], refusal.fields["org_id"]) == (
        "hub_refused",
        "kas_takeover_running",
        hub.org,
    )
    assert isinstance(refusal.fields["until"], str)
    assert f"--org {hub.org}" in str(refusal.to_json()["next"])
    assert hub.events == ["provider", "store", "check"]  # the second run sent nothing to the provider
    assert _org_body(hub, ada, alice)["mailbox"]["imap_password"] == kas_api.passwords["m0000001"]
    assert "takeover" not in _kas_body(hub, alice)


def test_a_live_reservation_refuses_and_one_that_ran_out_is_taken_over(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]]
) -> None:
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    held = _reserve(hub, alice, timedelta(minutes=10))
    with pytest.raises(PlatformError) as running:
        kas_mailbox.from_kas(cast(Any, carol), RUN, cast(Any, None))
    assert (running.value.fields["reason"], running.value.fields["until"]) == ("kas_takeover_running", held["until"])
    assert (hub.events, kas_api.passwords) == ([], {})
    assert _kas_body(hub, carol)["takeover"] == held  # the other run's reservation stays
    # `show-kas` names a running takeover, without a secret
    shown = orgkas.show(cast(Any, carol), _args())["kas"]
    assert shown["takeover"] == {"by": alice.actor, "until": held["until"]}
    # a run that stopped without ending: its reservation ran out, the next run takes it over
    _reserve(hub, alice, timedelta(minutes=-1))
    assert "takeover" not in orgkas.show(cast(Any, carol), _args())["kas"]
    done = kas_mailbox.from_kas(cast(Any, carol), RUN, cast(Any, None))
    assert done["subscriptions"][0]["result"] == "set_checked"
    assert "takeover" not in _kas_body(hub, carol)


@pytest.mark.parametrize("failure", ["provider", "store", "check", "crash"])
def test_the_reservation_is_released_after_every_failure(
    hub: Hub,
    kas_api: KasFake,
    boundary: list[tuple[str, Json, object]],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    if failure == "provider":
        kas_api.faults["update_mailaccount"] = ["password_syntax_incorrect"]
    if failure == "check":
        hub.answers["request-1"] = {"step": "done", "valid": False}
    if failure == "store":
        original = kas.Kas.set_password

        def set_then_boxed(self: Any, mail: Any, password: str) -> None:
            original(self, mail, password)
            _org_mailbox(hub, ada, alice)

        monkeypatch.setattr(kas.Kas, "set_password", set_then_boxed)
    if failure == "crash":

        def crashed(*_args: Any, **_kwargs: Any) -> Json:
            assert "takeover" in _kas_body(hub, alice)  # held while the subscription is taken over
            raise RuntimeError("stopped")

        monkeypatch.setattr(kas_mailbox, "_take_over", crashed)
    with pytest.raises((PlatformError, RuntimeError)):
        kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    assert "takeover" not in _kas_body(hub, alice)


def test_a_long_batch_renews_its_reservation_and_stops_once_it_is_lost(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each subscription takes six minutes: the reservation of thirty minutes is extended before a subscription once
    less than twenty-five are left, so it outlasts the batch; when the login is removed meanwhile, the check before the
    next subscription finds it lost and no further subscription is taken over (`failed` `takeover_lost`, nothing sent
    for it)."""
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    emails = ["ada@example.org", "ben@example.org", "cat@example.org"]
    for email in emails:
        _org_subscription(hub, alice, email)
    kas_api.accounts = [mail_account(f"m000000{index}", email) for index, email in enumerate(emails, 1)]
    start = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    now = [start]
    monkeypatch.setattr(orgkas, "clock", lambda: now[0])
    original = kas.Kas.set_password

    def six_minutes(self: Any, mail: Any, password: str) -> None:
        original(self, mail, password)
        now[0] += timedelta(minutes=6)

    monkeypatch.setattr(kas.Kas, "set_password", six_minutes)
    written: list[object] = []
    write = orgkas.write_body

    def kept(account: Any, org: str, header: Json, version: int, body: Json) -> int:
        written.append(body.get("takeover", {}).get("until"))
        return write(account, org, header, version, body)

    monkeypatch.setattr(orgkas, "write_body", kept)
    done = kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    assert [row["result"] for row in done["subscriptions"]] == ["set_checked"] * 3
    minutes = [30, 36, 42]  # taken at the start, extended before the second and the third subscription
    assert written == [*(format_time(start + timedelta(minutes=value)) for value in minutes), None]
    # lost: the login is removed after the first subscription; the check before the second one finds it gone
    store(alice, PASSWORD)
    for email in emails:
        _org_subscription(hub, alice, email.replace("@", "2@"))
    kas_api.accounts = [mail_account(f"m000001{index}", email.replace("@", "2@")) for index, email in enumerate(emails)]
    hub.events.clear()

    def six_minutes_then_removed(self: Any, mail: Any, password: str) -> None:
        six_minutes(self, mail, password)
        hub.org_record = None

    monkeypatch.setattr(kas.Kas, "set_password", six_minutes_then_removed)
    with pytest.raises(PlatformError) as lost:
        kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    taken = [row for row in _rows(lost.value) if row.get("result") != "unchanged"]
    assert [row["reason"] for row in taken if row["result"] == "failed"] == ["takeover_lost", "takeover_lost"]
    assert all(row["password_replaced"] is False for row in taken if row["result"] == "failed")
    assert hub.events.count("provider") == 1


def test_set_kas_keeps_a_running_reservation_and_the_dry_run_takes_none(hub: Hub, kas_api: KasFake) -> None:
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    held = _reserve(hub, carol, timedelta(minutes=10))
    store(alice, PASSWORD)  # a new login while carol's run holds the old one: the run keeps its reservation
    assert _kas_body(hub, alice)["takeover"] == held
    _reserve(hub, carol, timedelta(minutes=-1))
    store(alice, PASSWORD)  # one that ran out is dropped
    assert "takeover" not in _kas_body(hub, alice)
    assert hub.org_record is not None
    version = hub.org_record["header"]["version"]
    kas_mailbox.from_kas(cast(Any, alice), _dry(), cast(Any, None))
    assert (hub.org_record["header"]["version"], "takeover" in _kas_body(hub, alice)) == (version, False)


def test_a_failed_read_of_the_keys_never_drops_a_live_reservation(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new login while another run holds the stored one: the first read of the caller's key wraps is not answered,
    so the record cannot be opened for a passing reason - the store fails with the hub's code and sends no replacement
    (never one without the reservation); the next store, whose read succeeds, keeps the reservation."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    held = _reserve(hub, carol, timedelta(minutes=10))
    assert hub.org_record is not None
    version = hub.org_record["header"]["version"]
    put = ("alice", "PUT", f"/v1/orgs/{hub.org}/kas")
    puts = hub.calls.count(put)
    real = hub.call
    failures = [refused("unavailable")]

    def first_read_unanswered(caller: Person, method: str, path: str, body: Any = None) -> Json:
        if (method, path) == ("GET", "/v1/wraps") and failures:
            raise failures.pop()
        return real(caller, method, path, body)

    monkeypatch.setattr(hub, "call", first_read_unanswered)
    with pytest.raises(PlatformError) as failed:
        store(alice, "KASCANARY-new-login-password")
    assert (failed.value.code, failed.value.fields["hub_error"]) == ("hub_refused", "unavailable")
    assert failed.value.fields["org_id"] == hub.org
    assert (hub.org_record["header"]["version"], hub.calls.count(put)) == (version, puts)  # nothing sent
    assert _kas_body(hub, alice)["takeover"] == held
    assert store(alice, "KASCANARY-new-login-password")["version"] == version + 1
    body = _kas_body(hub, alice)
    assert (body["password"], body["takeover"]) == ("KASCANARY-new-login-password", held)


def test_every_failure_of_an_organizations_command_line_names_that_organization(
    hub: Hub, kas_api: KasFake, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every command of the organization's KAS login that fails for a reason of the organization, run through the
    tool's command line (`cli.run`) with `--org`: the printed failure names `org_id` and its `next` holds no
    `<org_id>` to fill in - the resolved organization stands in every command it names (the rotation's own
    `org_key_missing`, `kas_refused` and the reservation's refusal included)."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    caller = [alice]
    monkeypatch.setattr(commands.Context, "account", lambda _self, _args: caller[0])
    monkeypatch.setattr(upkeep, "around", lambda _account, run: run())

    def failed(*argv: str, stdin: str = "") -> tuple[str | None, str]:
        out = io.StringIO()
        code = cli.run([*argv, "--org", hub.org], {"AGENT_PLATFORM_HOME": str(tmp_path)}, io.StringIO(stdin), out)
        found = json.loads(out.getvalue())
        assert (code, found["ok"], found["org_id"]) == (1, False, hub.org), (argv, found)
        step = str(found["next"])
        assert "<org_id>" not in step, (argv, step)
        _no_secret(out.getvalue())
        return found.get("reason"), step

    assert failed("credentials", "set-kas", "--login", "NOT-A-LOGIN", stdin=SECRET)[0] == "kas"
    for command in ("show-kas", "reveal-kas", "delete-kas"):
        reason, step = failed("credentials", command)
        assert (reason, step.count(f"--org {hub.org}")) == ("org_kas_missing", 2), command
    reason, step = failed("subscriptions", "mailbox", "--from-kas", "--all-missing", "--dry-run")
    assert (reason, step.count(f"--org {hub.org}")) == ("org_kas_login_missing", 2)
    store(alice)  # a password the mocked provider refuses
    reason, step = failed("subscriptions", "mailbox", "--from-kas", "--all-missing", "--dry-run")
    assert reason == "kas_password_incorrect"
    assert f"`agent-platform credentials show-kas --org {hub.org}`" in step
    assert f"`agent-platform credentials set-kas --org {hub.org} --login <login>`" in step
    _own_record(alice)
    reason, step = failed("credentials", "move-kas")
    assert (reason, f"credentials delete-kas --org {hub.org}" in step) == ("org_kas_exists", True)
    _reserve(hub, carol, timedelta(minutes=10))
    reason, step = failed("credentials", "delete-kas")
    assert (reason, f"credentials show-kas --org {hub.org}" in step) == ("kas_takeover_running", True)
    # the rotation's own refusal: the admin who made the only epoch is demoted, alice holds no key of it
    hub.org_record = None
    hub.keys.clear()
    hub.wraps.clear()
    store(carol)
    hub.demote("carol")
    reason, step = failed("subscriptions", "org-rotate")
    assert (reason, f"subscriptions org-rotate --org {hub.org}" in step) == ("org_key_missing", True)
    for command in ("show-kas", "reveal-kas"):
        assert failed("credentials", command)[0] == "org_key_missing", command
    _reads_before_the_organizations_routes(hub, alice, monkeypatch, tmp_path)


def _reads_before_the_organizations_routes(
    hub: Hub, alice: Person, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The reads before the organization's own routes, through the command line with `--org`: a failing
    `GET /v1/config` or `GET /v1/me` names that organization too (`org_id`, no `<org_id>` left in `next`), and a
    malformed `--org` is refused before any request."""
    commands_of_org: list[tuple[tuple[str, ...], str]] = [
        (("credentials", "set-kas", "--login", KAS_LOGIN), SECRET),
        (("credentials", "show-kas"), ""),
        (("credentials", "reveal-kas"), ""),
        (("credentials", "delete-kas"), ""),
        (("credentials", "move-kas"), ""),
        (("subscriptions", "mailbox", "--from-kas", "--all-missing", "--dry-run"), ""),
    ]
    real = hub.call
    profiles: list[str] = []
    for failing in ("/v1/config", "/v1/me"):
        profiles.clear()

        def refused_read(caller: Person, method: str, path: str, body: Any = None, failing: str = failing) -> Json:
            if path == failing:
                raise PlatformError("hub_unreachable")
            return real(caller, method, path, body)

        def profile(failing: str = failing) -> Json:
            profiles.append("me")
            if failing == "/v1/me":
                raise PlatformError("hub_unreachable")
            return {"orgs": alice.orgs}

        monkeypatch.setattr(hub, "call", refused_read)
        monkeypatch.setattr(alice, "me", profile)
        for argv, stdin in commands_of_org:
            out = io.StringIO()
            code = cli.run([*argv, "--org", hub.org], {"AGENT_PLATFORM_HOME": str(tmp_path)}, io.StringIO(stdin), out)
            found = json.loads(out.getvalue())
            if failing == "/v1/config" or argv[1] == "move-kas":
                # the switch is read first by every command, the profile by `move-kas` alone (for the admin role)
                assert (code, found["error"], found.get("org_id")) == (1, "hub_unreachable", hub.org), (failing, argv)
            if code:
                assert found["org_id"] == hub.org, (failing, argv, found)
                assert "<org_id>" not in str(found["next"]), (failing, argv, found)
            _no_secret(out.getvalue())
        assert profiles == (["me"] if failing == "/v1/me" else []), failing  # none of the others reads the profile
    monkeypatch.setattr(hub, "call", real)
    hub.calls.clear()
    profiles.clear()
    for argv, stdin in commands_of_org:
        out = io.StringIO()
        code = cli.run([*argv, "--org", "not-an-org"], {"AGENT_PLATFORM_HOME": str(tmp_path)}, io.StringIO(stdin), out)
        assert (code, json.loads(out.getvalue())["error"]) == (1, "invalid_argument"), argv
    assert (hub.calls, profiles) == ([], [])  # a malformed `--org` sends no request


def test_every_hint_of_an_organizations_command_names_that_organization(hub: Hub) -> None:
    """A private organization beside a team organization, and several team organizations: a refusal of a command of
    one organization names that organization (`org_id`) and `--org <it>` in every command of its `next`, so a
    follow-up never resolves to another organization of the caller; the own login's move names it too."""
    private = Person(hub, "alice", [_team(OTHER_ORG, "admin"), {"org_id": hub.org, "role": "admin", "private": True}])
    orgkas.store(cast(Any, private), _args(login=KAS_LOGIN, org=hub.org), SECRET)
    _own_record(private)
    with pytest.raises(PlatformError) as exists:
        orgkas.move(cast(Any, private), _args(org=hub.org))
    found = exists.value.to_json()
    step = str(found["next"])
    assert (found["reason"], found["org_id"]) == ("org_kas_exists", hub.org)
    for command in ("show-kas", "delete-kas", "move-kas"):
        assert f"credentials {command} --org {hub.org}" in step
    assert "<org_id>" not in step
    assert orgkas.show(cast(Any, private), _args(org=hub.org))["own_kas"]["next"].endswith(f"--org {hub.org}")
    # several team organizations: the organization named, never one the tool would choose itself
    several = Person(hub, "carol", [_team(hub.org, "admin"), _team(OTHER_ORG, "admin")])
    hub.org_record = None
    for run in (orgkas.show, orgkas.delete):
        with pytest.raises(PlatformError) as missing:
            run(cast(Any, several), _args(org=hub.org))
        assert str(missing.value.to_json()["next"]).count(f"--org {hub.org}") == 2
    with pytest.raises(PlatformError) as login_missing:
        kas_mailbox.from_kas(cast(Any, several), SimpleNamespace(**{**vars(RUN), "org": hub.org}), cast(Any, None))
    assert login_missing.value.fields["reason"] == "org_kas_login_missing"
    assert str(login_missing.value.to_json()["next"]).count(f"--org {hub.org}") == 2
    with pytest.raises(PlatformError) as ambiguous:
        orgkas.show(cast(Any, several), _args())
    assert "--org <org_id>" in str(ambiguous.value.to_json()["next"])  # no organization to fill in
    for reason in ("org_key_missing", "org_rotate_first", "kas_takeover_running", "human_only", "org_owned"):
        step = str(PlatformError("hub_refused", reason=reason, org_id=hub.org).to_json()["next"])
        assert f"--org {hub.org}" in step, reason
        assert "<org_id>" not in step, reason


def test_the_reservation_reads_again_after_a_concurrent_write_and_never_removes_another_runs(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first write of the reservation meets a version written meanwhile (a store, a rotation) and is read again
    once; at its end a run removes only its own reservation, never one another run took over meanwhile."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    hub.put_conflicts = 1
    done = kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    assert (done["subscriptions"][0]["result"], hub.put_conflicts) == ("set_checked", 0)
    assert "takeover" not in _kas_body(hub, alice)
    # carol's run: its reservation is replaced meanwhile (another run after it ran out), so its end leaves that one
    _org_subscription(hub, alice, "ben@example.org")
    kas_api.accounts = [mail_account("m0000002", "ben@example.org")]
    original = kas.Kas.set_password
    taken: list[Json] = []

    def set_then_taken_over(self: Any, mail: Any, password: str) -> None:
        original(self, mail, password)
        taken.append(_reserve(hub, alice, timedelta(minutes=10)))

    monkeypatch.setattr(kas.Kas, "set_password", set_then_taken_over)
    kas_mailbox.from_kas(cast(Any, carol), RUN, cast(Any, None))
    assert _kas_body(hub, alice)["takeover"] == taken[0]


@pytest.mark.parametrize("change", ["replaced", "deleted_and_stored_anew"])
def test_the_run_works_with_the_login_it_reserved_never_one_opened_before(
    hub: Hub,
    kas_api: KasFake,
    boundary: list[tuple[str, Json, object]],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """While the run chooses its device - after it opened the login, before it reserves it -, another admin replaces
    login A by B, or deletes A and stores B anew: the run reserves B and works at the provider with B alone (every
    call of the provider names B, the mailbox names B's IMAP host); A is never sent."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, "KASCANARY-old-login-password")  # login A, which the mocked provider does not take
    _org_subscription(hub, alice, "ada@example.org")
    replacement = "w0000001"
    kas_api.login = replacement  # the provider takes only login B with its password
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    chosen = subscriptions._device

    def device_then_changed(*args: Any, **kwargs: Any) -> Any:
        found = chosen(*args, **kwargs)
        if change == "deleted_and_stored_anew":
            hub.org_record = None
        orgkas.store(cast(Any, carol), _args(login=replacement), PASSWORD + "\n")
        return found

    monkeypatch.setattr(subscriptions, "_device", device_then_changed)
    done = kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    assert (done["subscriptions"][0]["result"], done["kas_login"]) == ("set_checked", replacement)
    assert {params["kas_login"] for _method, params in kas_api.calls} == {replacement}
    assert "KASCANARY-old-login-password" not in json.dumps(kas_api.calls)
    stored = _org_body(hub, done["subscriptions"][0]["subscription_id"], alice)
    assert stored["mailbox"]["imap_host"] == f"{replacement}.kasserver.com"
    assert "takeover" not in _kas_body(hub, alice)  # released
    _no_secret(json.dumps(done))


@pytest.mark.parametrize(
    "case",
    [("set_checked", True), ("set_checked", False), ("store_failed", True), ("store_failed", False)],
    ids=["done-renewal", "done-check", "store_failed-renewal", "store_failed-check"],
)
def test_a_reservation_check_the_hub_does_not_answer_keeps_every_result_in_the_report(
    hub: Hub,
    kas_api: KasFake,
    boundary: list[tuple[str, Json, object]],
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, bool],
) -> None:
    """The read before the second subscription (a renewal, or a check while enough of the reservation is left) is not
    answered: the run stops there - nothing further is sent to the provider -, the first subscription keeps its result
    (also `store_failed` with `password_replaced` true, the warning about a password the provider replaced already),
    the second is `failed` `reservation_check_failed` with the hub's code and `password_replaced` false, and the
    command fails with the complete `kas_incomplete` report, whose `next` names the organization; the release is tried
    all the same (a failed release ends at `until`)."""
    first, renewal = case
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    rids = [_org_subscription(hub, alice, email) for email in ("ada@example.org", "ben@example.org")]
    kas_api.accounts = [mail_account("m0000001", "ada@example.org"), mail_account("m0000002", "ben@example.org")]
    planned = kas_mailbox.from_kas(cast(Any, alice), _dry(), cast(Any, None))["subscriptions"]
    order = [row["subscription_id"] for row in planned]
    assert set(order) == set(rids)
    now = [datetime(2026, 12, 23, 12, 0, tzinfo=UTC)]
    monkeypatch.setattr(orgkas, "clock", lambda: now[0])
    original = kas.Kas.set_password

    def set_then_unanswered(self: Any, mail: Any, password: str) -> None:
        original(self, mail, password)
        now[0] += timedelta(minutes=6 if renewal else 1)  # 24 or 29 minutes left: a renewal or a check
        if first == "store_failed":
            _org_mailbox(hub, order[0], alice)  # another admin set a mailbox meanwhile: the store fails
        hub.kas_answer = refused("unavailable")

    monkeypatch.setattr(kas.Kas, "set_password", set_then_unanswered)
    with pytest.raises(PlatformError) as failed:
        kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    error = failed.value
    assert (error.code, error.fields["failed"], error.fields["org_id"]) == (
        "kas_incomplete",
        1 if first == "set_checked" else 2,
        hub.org,
    )
    rows = {row["subscription_id"]: row for row in _rows(error)}
    assert [row["subscription_id"] for row in _rows(error)] == order
    done, left = rows[order[0]], rows[order[1]]
    if first == "set_checked":
        assert done["result"] == "set_checked"
    else:
        assert (done["result"], done["reason"], done["password_replaced"]) == ("failed", "store_failed", True)
    assert (left["result"], left["reason"], left["password_replaced"]) == ("failed", "reservation_check_failed", False)
    assert (left["error"], left["hub_error"]) == ("hub_refused", "unavailable")
    assert hub.events.count("provider") == 1  # nothing sent for the second subscription
    replaced = planned[0]["mail_login"]
    assert kas_api.passwords.keys() == {replaced}
    step = str(error.to_json()["next"])
    assert f"agent-platform subscriptions mailbox --from-kas --org {hub.org} --id <subscription_id>" in step
    assert "reservation_check_failed" in step
    assert "<org_id>" not in step
    _no_secret(json.dumps(error.to_json()))
    assert kas_api.passwords[replaced] not in json.dumps(error.to_json())


def test_a_reservation_of_another_form_is_no_kas_body() -> None:
    plain = {"login": KAS_LOGIN, "password": SECRET}
    held = {"by": uuid7(), "run": uuid7(), "until": TS}
    assert credentials.valid_kas({**plain, "takeover": held})
    shapes: list[object] = [[], {**held, "extra": 1}, {**held, "by": "x"}, {**held, "run": 7}, {**held, "until": "x"}]
    for bad in shapes:
        assert not credentials.valid_kas({**plain, "takeover": bad}), bad


KAS_FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "credentials" / "kas"


def test_the_tool_accepts_exactly_the_kas_bodies_of_the_contract() -> None:
    """Contract, tool and web client take the same set (the web's `kas.test.ts` reads the same fixtures): a
    reservation's `until` is a real calendar date - February 29 of 2028 and of 2000, never February 30, April 31,
    February 29 of 2100 or the year 0."""
    found = sorted(KAS_FIXTURES.glob("*/*.json"))
    assert {path.stem for path in found} >= {
        "takeover-leap-day",
        "takeover-leap-day-of-a-century",
        "takeover-february-30",
        "takeover-april-31",
        "takeover-leap-day-of-no-leap-year",
        "takeover-year-zero",
    }
    for path in found:
        body = json.loads(path.read_text(encoding="utf-8"))
        accepted = isinstance(body, dict) and credentials.valid_kas(body)
        assert accepted == (path.parent.name == "valid"), path.name


def _taken_over(hub: Hub, who: Person, *, released: bool) -> None:
    """Another run of `who` writes its own reservation over the record's (as one that took a run-out reservation
    over does), and with `released` removes it again (that run ended)."""
    _reserve(hub, who, timedelta(minutes=10))
    if released:
        found = orgkas.current(cast(Any, who), hub.org)
        assert found is not None
        version, header, body = found
        body.pop("takeover")
        orgkas.write_body(cast(Any, who), hub.org, header, version, body)


@pytest.mark.parametrize("meanwhile", ["stored_anew", "taken_over", "taken_over_and_released"])
@pytest.mark.parametrize("minutes", [1, 6], ids=["before-renewal", "at-renewal"])
@pytest.mark.usefixtures("boundary")
def test_a_reservation_lost_long_before_its_renewal_stops_the_run_at_the_next_subscription(
    hub: Hub,
    kas_api: KasFake,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: str,
    minutes: int,
) -> None:
    """A minute into the run, far from the renewal at twenty-five minutes left: the login is deleted and stored anew
    without a reservation, or another run writes its own reservation (and releases it again). The check before the
    next subscription finds no reservation of this run, so nothing further reaches the provider, every subscription
    left is `failed` `takeover_lost`, and the run never writes a reservation of its own again. Six minutes into the
    run the next step is the renewal itself, which only extends the run's own reservation and never writes a new
    one."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    emails = ["ada@example.org", "ben@example.org", "cat@example.org"]
    for email in emails:
        _org_subscription(hub, alice, email)
    kas_api.accounts = [mail_account(f"m000000{index}", email) for index, email in enumerate(emails, 1)]
    now = [datetime(2026, 12, 23, 12, 0, tzinfo=UTC)]
    monkeypatch.setattr(orgkas, "clock", lambda: now[0])
    original = kas.Kas.set_password

    def set_then_lost(self: Any, mail: Any, password: str) -> None:
        original(self, mail, password)
        now[0] += timedelta(minutes=minutes)
        if meanwhile == "stored_anew":
            hub.org_record = None
            store(carol, PASSWORD)
        else:
            _taken_over(hub, carol, released=meanwhile == "taken_over_and_released")

    monkeypatch.setattr(kas.Kas, "set_password", set_then_lost)
    with pytest.raises(PlatformError) as lost:
        kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    rows = _rows(lost.value)
    assert [row["result"] for row in rows] == ["set_checked", "failed", "failed"]
    assert [(row["reason"], row["password_replaced"]) for row in rows[1:]] == [("takeover_lost", False)] * 2
    assert hub.events.count("provider") == 1
    held = _kas_body(hub, carol).get("takeover")
    assert held is None or held["by"] == carol.actor  # never this run's reservation again


def test_a_run_that_waited_for_another_one_plans_under_its_reservation_and_finds_the_mailbox_in_use(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two subscriptions name one address, so one mail account matches both. Carol's run for the second one has
    chosen its device when alice's run for the first one goes through to its end; carol's run reads the subscriptions,
    the mailboxes in use and the mail accounts only after it took the reservation, so it finds the mailbox alice's
    run stored (`in_use`) and never replaces the password that mailbox holds."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    second = _org_subscription(hub, alice, "ADA@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    chosen = subscriptions._device
    others: list[Json] = []

    def device_then_another_run(account: Any, device: Any, **options: Any) -> Any:
        found = chosen(account, device, **options)
        if account is carol and not others:
            first = SimpleNamespace(**{**vars(RUN), "id": ada, "all_missing": False})
            others.append(kas_mailbox.from_kas(cast(Any, alice), first, cast(Any, None)))
        return found

    monkeypatch.setattr(subscriptions, "_device", device_then_another_run)
    named = SimpleNamespace(**{**vars(RUN), "id": second, "all_missing": False})
    answer = kas_mailbox.from_kas(cast(Any, carol), named, cast(Any, None))
    assert others[0]["subscriptions"][0]["result"] == "set_checked"
    assert (answer["subscriptions"][0]["result"], answer["subscriptions"][0]["reason"]) == ("unchanged", "in_use")
    assert hub.events.count("provider") == 1
    assert _org_body(hub, ada, alice)["mailbox"]["imap_password"] == kas_api.passwords["m0000001"]
    assert "takeover" not in _kas_body(hub, alice)


def test_a_run_started_while_another_one_reads_its_plan_is_refused_before_the_provider(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same two subscriptions of one address: alice's run for the first one starts while carol's run for the
    second reads the mail accounts of its plan. Carol's run holds the reservation already, so alice's is refused
    before anything reaches the provider (`kas_takeover_running`), and carol's plan stays true: one password set, for
    the second subscription, and the first one has no mailbox that a later password could lock out."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    ada = _org_subscription(hub, alice, "ada@example.org")
    second = _org_subscription(hub, alice, "ADA@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    read = kas.Kas.mail_accounts
    others: list[object] = []

    def read_while_another_starts(self: Any) -> Any:
        found = read(self)
        if not others:
            first = SimpleNamespace(**{**vars(RUN), "id": ada, "all_missing": False})
            try:
                others.append(kas_mailbox.from_kas(cast(Any, alice), first, cast(Any, None)))
            except PlatformError as error:
                others.append(error)
        return found

    monkeypatch.setattr(kas.Kas, "mail_accounts", read_while_another_starts)
    named = SimpleNamespace(**{**vars(RUN), "id": second, "all_missing": False})
    answer = kas_mailbox.from_kas(cast(Any, carol), named, cast(Any, None))
    [refusal] = others
    assert isinstance(refusal, PlatformError)
    assert refusal.fields["reason"] == "kas_takeover_running"
    assert answer["subscriptions"][0]["result"] == "set_checked"
    assert hub.events == ["provider", "store", "check"]
    assert _org_body(hub, second, alice)["mailbox"]["imap_password"] == kas_api.passwords["m0000001"]
    assert "mailbox" not in _org_body(hub, ada, alice)


def test_a_run_refused_after_it_reserved_the_login_releases_it(
    hub: Hub, kas_api: KasFake, boundary: list[tuple[str, Json, object]]
) -> None:
    """The plan is read under the reservation, so a refusal of the plan comes after it was taken: an own subscription
    named (`kas_not_org`) and an unknown one (`not_found`) release it, and nothing reached the provider."""
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    own = _own_subscription(alice, "cy@example.org")
    for named, reason in ((own, "kas_not_org"), (uuid7(), None)):
        run = SimpleNamespace(**{**vars(RUN), "id": named, "all_missing": False})
        with pytest.raises(PlatformError) as refused_run:
            kas_mailbox.from_kas(cast(Any, alice), run, cast(Any, None))
        assert (refused_run.value.fields.get("reason"), refused_run.value.fields["org_id"]) == (reason, hub.org)
        assert "takeover" not in _kas_body(hub, alice)
    assert (hub.chosen, kas_api.passwords) == ([hub.org, hub.org], {})


@pytest.mark.usefixtures("boundary")
def test_a_login_deleted_before_the_reservation_is_taken_is_missing_and_nothing_changes(
    hub: Hub, kas_api: KasFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run read the login and chose its device, and another admin deleted the login before the reservation was
    taken: the reservation finds no record (`invalid_argument` `org_kas_login_missing`), so nothing is planned and
    nothing reaches the provider."""
    alice = person(hub, "alice")
    store(alice, PASSWORD)
    _org_subscription(hub, alice, "ada@example.org")
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    chosen = subscriptions._device

    def device_then_deleted(account: Any, device: Any, **options: Any) -> Any:
        found = chosen(account, device, **options)
        hub.org_record = None
        return found

    monkeypatch.setattr(subscriptions, "_device", device_then_deleted)
    with pytest.raises(PlatformError) as missing:
        kas_mailbox.from_kas(cast(Any, alice), RUN, cast(Any, None))
    assert (missing.value.code, missing.value.fields["reason"]) == ("invalid_argument", "org_kas_login_missing")
    assert (hub.events, kas_api.passwords) == ([], {})


def test_delete_kas_removes_only_the_record_it_read_and_never_one_a_takeover_holds(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`credentials delete-kas` names the record it read by ID and version: a live reservation of a takeover refuses
    it before anything is sent; a version stored meanwhile, or a login deleted and stored anew, is the hub's
    `version_conflict` and nothing is deleted; a record that does not open here is removed by the ID and version its
    header names."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice)
    held = _reserve(hub, carol, timedelta(minutes=10))
    with pytest.raises(PlatformError) as running:
        orgkas.delete(cast(Any, alice), _args())
    found = running.value.to_json()
    assert (found["reason"], found["until"], found["org_id"]) == ("kas_takeover_running", held["until"], hub.org)
    assert (hub.org_record is not None, hub.deletes) == (True, [])
    _reserve(hub, carol, timedelta(minutes=-1))  # one that ran out holds nothing
    read = orgkas._held_by_run
    meanwhile: list[str] = []

    def then_written(account: Any, org: str, record: object) -> Any:
        held = read(account, org, record)
        # taken first: the store below reads the reservation through this double as well (`_kept`)
        case = meanwhile.pop() if meanwhile else None
        if case == "anew":
            hub.org_record = None  # then a new record, version 1
        if case is not None:
            store(carol, "KASCANARY-other")  # the next version of the same record, or the new one
        return held

    monkeypatch.setattr(orgkas, "_held_by_run", then_written)
    for case in ("stored", "anew"):
        meanwhile.append(case)
        with pytest.raises(PlatformError) as conflict:
            orgkas.delete(cast(Any, alice), _args())
        assert conflict.value.fields["hub_error"] == "version_conflict", case
        assert (hub.org_record is not None, hub.deletes) == (True, []), case
    record = hub.org_record
    assert record is not None
    version = record["header"]["version"]
    assert orgkas.delete(cast(Any, alice), _args()) == {
        "org_id": hub.org,
        "kind": "kas",
        "deleted": True,
        "version": version,
    }
    assert (hub.org_record, hub.deletes) == (None, [("alice", version)])
    # a record that does not open here (a device is no author of it): removed by its header's ID and version
    store(alice)
    hub.org_record = _forged(hub, "device", 1, 4)
    assert orgkas.delete(cast(Any, alice), _args())["version"] == 4
    assert hub.org_record is None


def test_delete_kas_stops_at_a_failure_that_is_no_refusal_of_the_record(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A header without an ID and version is refused (`header_invalid`); a read of the hub that fails while the record
    is opened is that failure, never a record without a reservation: nothing is deleted."""
    alice = person(hub, "alice")
    store(alice)
    assert hub.org_record is not None
    record = hub.org_record
    hub.kas_answer = {"record": {**record, "header": {**record["header"], "version": "2"}}, "updated_at": TS}
    with pytest.raises(PlatformError) as malformed:
        orgkas.delete(cast(Any, alice), _args())
    assert malformed.value.fields["reason"] == "header_invalid"
    hub.kas_answer = None

    def unanswered(*_args: Any) -> Any:
        raise refused("unavailable")

    monkeypatch.setattr(orgkas, "opened", unanswered)
    with pytest.raises(PlatformError) as failed:
        orgkas.delete(cast(Any, alice), _args())
    assert failed.value.fields["hub_error"] == "unavailable"
    assert (hub.org_record, hub.deletes) == (record, [])


OPEN_FAILURES = {
    "invalid-signed-response": "response_signature_invalid",
    "malformed-wraps": "response_invalid",
    "unverifiable-log": "log_chain",
}
"""Failures of obtaining what opens the organization's record, each with the reason the real client gives it: the
signed client's answer whose signature does not verify (`hub.Hub._request`: `hub_refused` with the transport's reason,
no `hub_error`), a wraps answer of another shape (`Account.wraps`: `response_invalid`) and a log that does not verify
(`Account._verify`: `LogUnverifiable`)."""


def _fail_once_while_opening(hub: Hub, who: Person, failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The next opening of the organization's record by `who` fails where it obtains the log or the wraps
    (`OPEN_FAILURES`), once."""
    if failure == "unverifiable-log":
        read_log = who.org_log
        pending = [LogUnverifiable("hub_refused", reason="log_chain")]

        def log(org: str) -> VerifiedLog:
            if pending:
                raise pending.pop()
            return read_log(org)

        monkeypatch.setattr(who, "org_log", log)
        return
    real = hub.call
    once = [failure]

    def call(caller: Person, method: str, path: str, body: Any = None) -> Json:
        if (method, path) == ("GET", "/v1/wraps") and caller is who and once:
            once.clear()
            if failure == "malformed-wraps":
                return {"wraps": {"epoch": 1}}
            raise PlatformError("hub_refused", reason="response_signature_invalid")
        return real(caller, method, path, body)

    monkeypatch.setattr(hub, "call", call)


@pytest.mark.parametrize("failure", list(OPEN_FAILURES))
def test_a_failure_of_reading_the_log_or_the_wraps_never_drops_or_deletes_a_live_reservation(
    hub: Hub, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """`set-kas` and `delete-kas` while another run holds the record: a failure of obtaining what opens it - an answer
    whose signature does not verify, a wraps answer of another shape, a log that does not verify - is no record that
    does not open (`orgkas.RecordUnopened`): the command answers that failure with the organization, and neither a
    replacement without the reservation nor a delete is sent; a following store keeps the reservation."""
    alice, carol = person(hub, "alice"), person(hub, "carol")
    store(alice, PASSWORD)
    held = _reserve(hub, carol, timedelta(minutes=10))
    record = hub.org_record
    assert record is not None
    base = f"/v1/orgs/{hub.org}/kas"

    def writes() -> list[tuple[str, str, str]]:
        return [call for call in hub.calls if call[1] in ("PUT", "DELETE") and call[2].startswith(base)]

    before = writes()
    # the organization is named: without `--org` its log is read before, to choose it (`orgkas.team_org`)
    commands_run: dict[str, Callable[[], object]] = {
        "set-kas": lambda: store(alice, "KASCANARY-new-login-password", hub.org),
        "delete-kas": lambda: orgkas.delete(cast(Any, alice), _args(org=hub.org)),
    }
    for command, run in commands_run.items():
        _fail_once_while_opening(hub, alice, failure, monkeypatch)
        with pytest.raises(PlatformError) as failed:
            run()
        assert not isinstance(failed.value, orgkas.RecordUnopened), command
        found = failed.value.to_json()
        assert (found["error"], found["reason"], found["org_id"]) == ("hub_refused", OPEN_FAILURES[failure], hub.org)
        assert "hub_error" not in found, command
        assert (hub.org_record, writes(), hub.deletes) == (record, before, []), command
    assert store(alice, "KASCANARY-new-login-password")["version"] == record["header"]["version"] + 1
    assert _kas_body(hub, alice)["takeover"] == held


def test_a_record_that_does_not_open_is_a_refusal_of_the_record_itself(hub: Hub) -> None:
    """The refusals of the record by `orgkas.opened` - its header, its author - are `RecordUnopened` with the reason of
    before, so `_held_by_run` reads no reservation from them and `delete-kas` removes such a record by its header."""
    alice = person(hub, "alice")
    store(alice)
    forged = _forged(hub, "device", 1, 4)
    with pytest.raises(orgkas.RecordUnopened) as author:
        orgkas.opened(cast(Any, alice), hub.org, forged)
    assert (author.value.code, author.value.fields) == ("hub_refused", {"reason": "author_not_writer"})
    with pytest.raises(orgkas.RecordUnopened) as header:
        orgkas.opened(cast(Any, alice), hub.org, {"header": {"owner": OTHER_ORG, "kind": "kas"}})
    assert header.value.to_json()["reason"] == "header_invalid"
    assert orgkas._held_by_run(cast(Any, alice), hub.org, forged) is None


def test_a_store_whose_read_of_the_own_login_fails_writes_nothing_and_says_so(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`set-kas` reads the caller's own login from before (its `own_kas`) before it writes: when that read fails, the
    command answers the failure and nothing is written, so a repeat never replaces a login another admin stored after a
    write this command could not report; once the read works, one write stores it and names the own login."""
    alice = person(hub, "alice")
    store(alice)
    _own_record(alice)
    assert hub.org_record is not None
    version = hub.org_record["header"]["version"]
    put = ("alice", "PUT", f"/v1/orgs/{hub.org}/kas")
    puts = hub.calls.count(put)
    real = hub.call

    def own_unanswered(caller: Person, method: str, path: str, body: Any = None) -> Json:
        if (method, path) == ("GET", "/v1/me/credentials/kas"):
            raise refused("unavailable")
        return real(caller, method, path, body)

    monkeypatch.setattr(hub, "call", own_unanswered)
    with pytest.raises(PlatformError) as failed:
        store(alice, "KASCANARY-new-login-password")
    assert (failed.value.code, failed.value.fields["hub_error"], failed.value.fields["org_id"]) == (
        "hub_refused",
        "unavailable",
        hub.org,
    )
    assert (hub.calls.count(put), hub.org_record["header"]["version"]) == (puts, version)
    monkeypatch.setattr(hub, "call", real)
    stored = store(alice, "KASCANARY-new-login-password")
    assert (stored["version"], hub.calls.count(put)) == (version + 1, puts + 1)
    assert stored["own_kas"] == {"version": 1, "next": f"agent-platform credentials move-kas --org {hub.org}"}
