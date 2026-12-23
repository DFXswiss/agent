"""ADR-418 and ADR-1892 as amended on 2026-12-23, the agent tool's side (`agent_platform.orgkas`, `kas_mailbox`,
`orgsubs`): the organization's KAS login against a small in-memory hub that keeps every record sealed and answers as
the hub does (`404` for anybody who is no active admin, version and epoch checks, the move in one step). The keys are
real: the organization's record opens with the organization's key only, which the hub double hands to the admins of
each epoch. A second admin who did not store the login shows and reveals it and runs the `--from-kas` dry run; a member,
a former admin and an admin of another organization get nothing; the rotation keeps it readable for the admins that
remain; the move loses nothing; no secret reaches an answer but the explicit reveal, an error, a log or the hub in
clear. The KAS API is mocked completely (`fakes/kas.py`)."""

from __future__ import annotations

import json
import logging
import secrets
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_platform import devicereq, kas, kas_mailbox, orgkas, orgsubs, relay
from agent_platform.errors import PlatformError
from agent_runner.crypto.credential import new_header, open_credential, seal_credential
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.verify import VerifiedLog, verify_log

from .fakes.kas import PASSWORD, KasFake
from .fakes.kas import account as mail_account

Json = dict[str, Any]
TS = "2026-12-23T12:00:00.000Z"
KAS_LOGIN = "w0000000"
SECRET = "KASCANARY-org-password-77"
"""The organization's KAS password: only the explicit reveal prints it."""
SUB = "claude_subscription"
OTHER_ORG = "01930001-0000-7000-8000-00000000beef"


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
    """A verified refusal of the hub as `agent_platform.hub.refused` builds it."""
    error = PlatformError("hub_refused", hub_error=code)
    error.detail = dict(detail)
    return error


class Hub:
    """The routes the commands call, with the records as the hub keeps them (module docstring)."""

    def __init__(self, builder: v.LogBuilder) -> None:
        self.builder = builder
        self.log = verify_log(builder.entries, v.sig_pk("alice"))
        self.org = self.log.state.org
        self.features: Json = {"org_kas": True}
        self.keys: dict[int, tuple[bytes, set[str]]] = {}
        """Epoch -> the organization's key and the recipients of the wraps the tool sent for it (`_rotate`)."""
        self.drawn = b""
        self.org_record: Json | None = None
        self.own: dict[str, Json] = {}
        """User -> the user's own `kas` record from before."""
        self.subs: dict[str, Json] = {}
        """The organization's subscriptions."""
        self.own_subs: dict[str, tuple[str, Json]] = {}
        """Record -> (owner, record) of the users' own subscriptions."""
        self.reveals: list[tuple[str, int]] = []
        self.calls: list[tuple[str, str, str]] = []
        self.refuse_reveal = False
        self.conflicts = 0

    @property
    def epoch(self) -> int:
        return max(self.keys, default=0)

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

    def call(self, caller: Person, method: str, path: str, body: Any = None) -> Json:  # noqa: PLR0911, PLR0912
        self.calls.append((caller.label, method, path))
        base = f"/v1/orgs/{self.org}"
        if (method, path) == ("GET", "/v1/config"):
            return {"features": dict(self.features)}
        if path.startswith("/v1/orgs/") and not (path.startswith(base) and caller.user_id in self.admins):
            raise refused("not_found")
        if path.startswith(f"{base}/kas"):
            return self._kas(caller, method, path.removeprefix(f"{base}/kas"), body)
        if (method, path) == ("GET", f"{base}/subscriptions"):
            rows = [self._meta(rid, self.subs[rid], self.org) for rid in self.subs]
            records = [] if self.org_record is None else [{"kind": "kas", "record": self.org_record}]
            return {"subscriptions": rows, "program_records": records, "rotation_due": False}
        if (method, path) == ("POST", f"{base}/credentials/rotate"):
            return self._rotate(body)
        if (method, path) == ("GET", "/v1/me/credentials/kas"):
            if caller.user_id not in self.own:
                raise refused("not_found")
            return {"record": self.own[caller.user_id]}
        if (method, path) == ("PUT", "/v1/me/credentials/kas"):
            if self.features.get("org_kas"):
                raise refused("forbidden", reason="org_owned")
            self.own[caller.user_id] = body["record"]
            return {"version": body["record"]["header"]["version"]}
        if (method, path) == ("GET", "/v1/me/subscriptions"):
            mine = [(rid, rec) for rid, (owner, rec) in self.own_subs.items() if owner == caller.user_id]
            return {"subscriptions": [self._meta(rid, rec, caller.user_id) for rid, rec in mine]}
        if method == "GET" and path.startswith("/v1/subscriptions/"):
            rid = path.rsplit("/", 1)[1]
            if rid in self.subs:
                return {"owner_id": self.org, "primary": False, "record": self.subs[rid]}
            owner, record = self.own_subs[rid]
            return {"owner_id": owner, "primary": False, "record": record}
        if (method, path) == ("GET", "/v1/me/mailboxes"):
            return {"mailboxes": []}
        if (method, path) == ("GET", "/v1/me/github-identities"):
            return {"identities": [], "defaults": [], "choices": []}
        raise AssertionError((method, path))

    def _kas(self, caller: Person, method: str, part: str, body: Any) -> Json:  # noqa: PLR0912 - one per route
        stored = self.org_record
        version = 0 if stored is None else int(stored["header"]["version"])
        if (method, part) == ("GET", ""):
            if stored is None:
                raise refused("not_found")
            return {"record": stored, "updated_at": TS}
        if (method, part) == ("DELETE", ""):
            if stored is None:
                raise refused("not_found")
            self.org_record = None
            return {}
        if (method, part) == ("POST", "/reveal"):
            if self.refuse_reveal:
                raise refused("forbidden", reason="human_only")
            if stored is None:
                raise refused("not_found")
            if body["version"] != version:
                raise refused("version_conflict", expected=version)
            self.reveals.append((caller.label, body["version"]))
            return {}
        header = body["record"]["header"]
        assert (header["owner"], header["kind"], header["epoch"]) == (self.org, "kas", self.epoch)
        if (method, part) == ("PUT", ""):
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

    def _rotate(self, body: Json) -> Json:
        assert body["epoch"] == self.epoch + 1
        for record in body["records"]:
            header = record["header"]
            if header["kind"] == "kas":
                assert self.org_record is not None
                assert header["id"] == self.org_record["header"]["id"]
                self.org_record = record
            else:
                self.subs[header["id"]] = record
        # each person holds the epoch exactly when the tool sent a wrap of it for that person (as `GET /v1/wraps` would
        # hand it out); the hub's rule: the wraps reach every reader of the verified log
        recipients = set()
        for wrap in body["wraps"]:
            assert (wrap["scope"], wrap["scope_id"], wrap["epoch"]) == ("cred", self.org, body["epoch"])
            recipients.add(wrap["recipient_id"])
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
        self.ck = {1: secrets.token_bytes(32)}

    def call(self, method: str, path: str, body: Any = None) -> Json:
        return self.hub.call(self, method, path, body)

    def me(self) -> Json:
        return {"orgs": self.orgs}

    def org_log(self, org: str) -> VerifiedLog:
        assert org == self.hub.org
        return self.hub.log

    def org_cred_keys(self, _org: str) -> dict[int, bytes]:
        return {epoch: key for epoch, (key, readers) in self.hub.keys.items() if self.user_id in readers}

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


def store(who: Person, password: str = SECRET) -> Json:
    return orgkas.store(cast(Any, who), _args(login=KAS_LOGIN), password + "\n")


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
    assert orgkas.delete(cast(Any, carol), _args()) == {"org_id": hub.org, "kind": "kas", "deleted": True}
    with pytest.raises(PlatformError) as gone:
        orgkas.show(cast(Any, alice), _args())
    assert gone.value.fields["reason"] == "org_kas_missing"


def test_the_reveal_is_only_for_the_persons_own_identity(hub: Hub) -> None:
    alice = person(hub, "alice")
    store(alice)
    agent = person(hub, "alice", agent=True)
    with pytest.raises(PlatformError) as local:
        orgkas.reveal(cast(Any, agent), _args())
    assert local.value.to_json()["reason"] == "owner_only"
    # the hub's own refusal of an agent: the password is never printed
    hub.refuse_reveal = True
    with pytest.raises(PlatformError) as remote:
        orgkas.reveal(cast(Any, alice), _args())
    assert (remote.value.fields["reason"], remote.value.fields["hub_error"]) == ("human_only", "forbidden")
    _no_secret(json.dumps(remote.value.to_json()), json.dumps(local.value.to_json()))
    assert hub.reveals == []
    # a session never runs the reveal or the move (`agent_platform.relay`)
    for words in (["credentials", "reveal-kas"], ["credentials", "move-kas", "--org", hub.org]):
        assert relay.refused_in_session(words)
    assert not relay.refused_in_session(["credentials", "show-kas"])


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
    alone = Person(hub, "alice", [{"org_id": uuid7(), "role": "admin", "private": True}])
    with pytest.raises(PlatformError) as missing:
        orgkas.resolve_org(cast(Any, alone), None)
    assert missing.value.fields["reason"] == "kas_org_missing"
    assert orgkas.resolve_org(cast(Any, alone), OTHER_ORG) == OTHER_ORG


# --- the rotation ---


def test_the_rotation_keeps_it_for_the_remaining_admins(hub: Hub) -> None:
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
    assert carol.org_cred_keys(hub.org) == {1: hub.keys[1][0]}  # the former admin holds the old epoch only
    listed = orgsubs.org_list(cast(Any, alice), SimpleNamespace(org=hub.org), cast(Any, None))
    assert listed["program_subscriptions"] == []  # the KAS login is no subscription
    assert listed["kas"] == {
        "id": hub.org_record["header"]["id"],
        "version": 2,
        "show": "agent-platform credentials show-kas",
    }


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
    assert 1 in carol.org_cred_keys(hub.org)  # the former admin holds the old epoch, never the new one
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
        "next": "agent-platform credentials move-kas",
    }
    assert "must_move" not in entries[1]
    stored = store(alice)
    assert stored["own_kas"] == {"version": 1, "next": "agent-platform credentials move-kas"}
    hub.features = {}
    off: list[Json] = [{"kind": "kas"}]
    orgkas.mark_own(cast(Any, alice), off)
    assert off == [{"kind": "kas"}]


# --- the switch off and an older hub ---


def test_switched_off_the_tool_behaves_as_before(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    hub.features = {}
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
        with pytest.raises(PlatformError) as off:
            command(cast(Any, alice), _args())
        assert off.value.fields["reason"] == "org_kas_off"
    dry = SimpleNamespace(id=None, all_missing=True, dry_run=True, wait=0, device=None, org=hub.org)
    with pytest.raises(PlatformError) as named:
        kas_mailbox.from_kas(cast(Any, alice), dry, cast(Any, None))
    assert named.value.fields["reason"] == "org_kas_off"
    # a hub with the switch on but without the routes (or no admin): a clean `not_found`
    hub.features = {"org_kas": True}
    with pytest.raises(PlatformError) as old:
        orgkas.show(cast(Any, person(hub, "bob", role="member")), _args())
    assert old.value.fields["reason"] == "org_kas_missing"


def test_a_refusal_of_the_hub_names_its_reason() -> None:
    assert orgkas._refusal(refused("forbidden", reason="org_owned")).fields["reason"] == "org_owned"
    assert orgkas._refusal(refused("conflict", reason="exists")).fields["reason"] == "org_kas_exists"
    assert orgkas._refusal(refused("not_found")).fields["reason"] == "org_kas_missing"
    other = refused("unavailable")
    assert orgkas._refusal(other) is other
    for reason in ("org_owned", "human_only", "org_kas_exists", "org_kas_off", "kas_unverifiable"):
        assert "agent-platform" in str(PlatformError("hub_refused", reason=reason).to_json()["next"])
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
    hub: Hub, kas_api: KasFake, caplog: pytest.LogCaptureFixture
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
    assert own not in rows  # the user's own subscription is no candidate of the organization's login
    assert kas_api.passwords == {}
    assert kas_api.actions() == ["KasAuth", "get_mailaccounts"]
    assert "own_kas" not in answer  # carol holds no own KAS login
    # an own KAS login from before is named with the command that moves it, in the dry run and in a run
    _own_record(carol, "KASCANARY-carols-own")
    hint = {"version": 1, "next": "agent-platform credentials move-kas"}
    assert kas_mailbox.from_kas(cast(Any, carol), dry, cast(Any, None))["own_kas"] == hint
    kas_api.accounts = []  # nothing matches: a run that changes nothing needs no device
    run = SimpleNamespace(id=None, all_missing=True, dry_run=False, wait=0, device=None, org=None)
    done = kas_mailbox.from_kas(cast(Any, carol), run, cast(Any, None))
    assert (done["dry_run"], done["own_kas"]) == (False, hint)
    assert "KASCANARY-carols-own" not in json.dumps(done)
    # an own subscription named on its own: the organization's login takes the organization's only
    named = SimpleNamespace(id=own, all_missing=False, dry_run=True, wait=0, device=None, org=None)
    with pytest.raises(PlatformError) as not_org:
        kas_mailbox.from_kas(cast(Any, carol), named, cast(Any, None))
    assert not_org.value.fields["reason"] == "kas_not_org"
    # only the person's own identity runs it
    with pytest.raises(PlatformError) as agent:
        kas_mailbox.from_kas(cast(Any, person(hub, "carol", agent=True)), dry, cast(Any, None))
    assert agent.value.fields["reason"] == "owner_only"
    for text in (json.dumps(answer), caplog.text, json.dumps(not_org.value.to_json())):
        assert PASSWORD not in text
