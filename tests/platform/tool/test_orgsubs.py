"""ADR-1892, the agent tool's side: `subscriptions org`, `subscriptions transfer` (to the organization, interrupted
and resumed, back) and `subscriptions org-rotate`, against a small in-memory hub that keeps the records as sealed and
checks what the hub checks for them (owner, version, epoch). The keys are real: a record moved to the organization
opens with the organization's key only, a rotated record with the new epoch only. Every test runs against a hub that
answers the one list of both providers (PR-3381) and against one before it."""

from __future__ import annotations

import base64
import json
import secrets
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from agent_hub.http.handlers import pointers
from agent_platform import orgsubs, subaddresses, sublist, subscriptions
from agent_platform.credentials import put_record
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_runner.crypto.credential import new_header, open_credential, seal_credential
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.state import ORG
from agent_runner.crypto.log.verify import VerifiedLog, verify_log
from agent_runner.crypto.subaddress import open_address, open_owner_address
from agent_runner.quota.program_account import AUTH_CLAIM
from tests.platform.kind_cases import KINDS, body_of, each_kind, own_mailboxes

from .fakes import onelist

Json = dict[str, Any]
KIND = "claude_subscription"
PROGRAM = "openai_subscription"
"""The second program's subscription kind, which an organization holds one primary record of (ADR-1882 as amended)."""
TS = "2026-12-21T12:00:00.000Z"


def _log() -> VerifiedLog:
    """An org of `alice` (admin), `bob` (member) and an assigned `device`."""
    builder = v.LogBuilder()
    builder.genesis()
    builder.invite_user("alice", "bob")
    builder.accept("bob")
    builder.invite_device("alice", "device", [v.W0])
    builder.accept("device", "device")
    return verify_log(builder.entries, v.sig_pk("alice"))


class OlderItemBody(BaseModel):
    """`agent_hub.subscriptions.routes.TransferItemBody` as it was before it took `expected_sig`."""

    model_config = ConfigDict(extra="forbid")
    record: Json | None = None
    expected_version: int | None = None
    failed: str | None = None
    use: Json | None = None


def _older_pointers(body: Json) -> list[str]:
    """What a hub from before `expected_sig` names in its refusal of `body`: the errors of its schema through the hub's
    own error handler, which adds the request part `body` in front as the framework does."""
    with pytest.raises(ValidationError) as refused:
        OlderItemBody.model_validate(body)
    return pointers([{**error, "loc": ("body", *error["loc"])} for error in refused.value.errors()])


class Hub:
    """The routes the commands call, with the records as the hub keeps them."""

    def __init__(self, org: str, user: str, *, older: bool = False) -> None:
        self.org, self.user = org, user
        self.older = older
        """A hub before the one list: it refuses `list=one`, and serves the user's own login of the second provider by
        its kind alone."""
        self.records: dict[str, Json] = {}
        self.owners: dict[str, str] = {}
        self.jobs: dict[str, Json] = {}
        self.org_epoch = 0
        self.calls: list[tuple[str, str]] = []
        self.fail_item: str | None = None
        self.company: dict[str, Json] = {}
        self.program: dict[str, Json] = {}
        """The organization's records of the second program's subscription kind (ADR-1882 as amended)."""
        self.program_rows: list[Any] | None = None
        """`program_records` of the answer as the hub sends it (None: a hub before ADR-1882 as amended, no field)."""
        self.parts: list[tuple[str, list[Json]]] = []
        """The parts of a rotation as they came, each with the ID of its rotation."""
        self.gone: set[str] = set()
        """Records the list names that are gone when read (`404 not_found`)."""
        self.named: dict[str, Json] = {}
        """The addresses the last item of each record brought (`address`, `addresses`)."""
        self.own_identity: Json | None = None
        """A GitHub identity of the user itself, which the rotation of the organization's key leaves out."""
        self.own_program: Json | None = None
        """The user's own primary record of the second program's subscription kind (`GET /v1/me/credentials/...`)."""
        self.further: dict[str, Json] = {}
        """The user's further records of that kind, which only a hub with the one list names."""
        self.knows_words = self.knows_signature = True
        """False: a hub from before `own_words`, or from before `expected_sig`, which refuses that field of an item."""
        self.first_primary = self.older_device = False
        """The user holds a primary record of the first program's kind; the user's one device has not announced
        `subscriptions.own_words`."""
        self.said: list[object] = []  # the `own_words` of each stored item, None for one without
        self.address_puts: list[tuple[str, Json]] = []
        """The addresses stored beside a record on their own (`PUT /v1/subscriptions/{id}/addresses`), by its ID."""
        self.uses: dict[str, Json | None] = {}
        """The `use` the last write of an item named, by record; None for an item without one."""
        self.renewal: Callable[[Json], Json] | None = None
        """A renewal the elected device stores while the program login moves: called at the item's write with the
        stored record (`renewals` times), it returns the renewed record, and the write is refused `version_conflict`."""
        self.renewals = 1
        self.conflicts: list[str] = []
        """The further subscriptions whose item's next write the hub refuses `version_conflict`, once per entry."""
        self.credential_error: str | None = None
        """The hub's refusal of the read that names the user's own login: `GET /v1/me/credentials/<program kind>`
        other than `not_found` at an older hub, the one list at another."""
        self.pending: str | None = None
        """The job whose pending item reserves the program login: a new start of it is `409 conflict` `duplicate`
        naming that job (`orgowned._reserve_program`)."""
        self.lose_start: PlatformError | None = None
        """The failure of the next job's start after the hub stored it (an answer lost or not verified)."""
        self.moved_meanwhile: str | None = None
        """A record whose item an earlier write moved: its failure is answered `done` (`orgowned.fail_item`)."""
        self.failed_meanwhile: tuple[str, str] | None = None
        """`(record, reason)`: an item another request ended `failed` with that reason (a new start's release, an
        earlier resume) just before this client's late failure, which the hub leaves as it is (`orgowned.fail_item`)."""

    def _identity(self, rid: str) -> Json:
        header = self.company[rid]["header"]
        return {
            "id": rid,
            "owner_id": self.org,
            "owner_kind": "org",
            "primary": False,
            "version": header["version"],
            "epoch": header["epoch"],
            "created_at": TS,
            "updated_at": TS,
        }

    def call(self, method: str, path: str, body: Any = None) -> Json:
        """The answer of the hub in the form the request asks for; `calls` names the paths without `list=one`, and not
        the request an older hub refuses for it."""
        plain, one = onelist.asked(path)
        if one and self.older:
            raise onelist.refusal()
        self.calls.append((method, plain))
        if (method, plain) == ("GET", "/v1/me/credentials"):
            return self._stored()
        answer = self._answer(method, plain, body)
        if not one:
            return answer
        if plain != "/v1/me/subscriptions":
            return onelist.of_org(answer, self.org, sealed=plain.endswith("?records=sealed"))
        if self.credential_error is not None:
            raise PlatformError("hub_refused", hub_error=self.credential_error)
        own: list[Json] = [{"record": record, "primary": False} for record in self.further.values()]
        if self.own_program is not None:
            own.append({"record": self.own_program})
        return onelist.mine(answer, own, self.user)

    def _second(self, rid: str) -> Json | None:
        """`GET /v1/subscriptions/{id}` of a record of the second program's kind, None for another ID."""
        for item in self.program_rows or []:
            if onelist.record_id(item["record"]) == rid:
                return {"owner_id": self.org, "primary": False, "record": item["record"]}
        if self.older:
            return None
        if rid in self.further:
            return {"owner_id": self.user, "primary": False, "record": self.further[rid]}
        if self.own_program is not None and onelist.record_id(self.own_program) == rid:
            return {"owner_id": self.user, "primary": True, "record": self.own_program}
        return None

    def _stored(self) -> Json:
        """The user's records with the time the hub stored each."""
        named = {"kind": PROGRAM, "version": 1, "epoch": 1, "updated_at": TS}
        return {"credentials": [] if self.own_program is None else [named]}

    def _start(self, body: Json) -> Json:
        """The start of a job (`POST .../subscription-transfers`)."""
        if not 1 <= len(body["subscriptions"]) <= 200:  # `orgowned.MAX_ITEMS`, both programs together
            raise PlatformError("hub_refused", hub_error="request_invalid", status=400)
        reserved = self.pending if body["filter"].startswith("program") else None
        logins = {*self.program, *self.further}
        if self.own_program is not None:
            logins.add(self.own_program["header"]["id"])
        for made, job in self.jobs.items():
            # `orgowned._reserve_program`: a program login with a pending item of another job
            if any(
                item["state"] == "pending" and item["subscription_id"] in logins & set(body["subscriptions"])
                for item in job["items"]
            ):
                reserved = made
        if reserved is not None:
            refused = PlatformError("hub_refused", hub_error="conflict", status=409, reason="duplicate")
            refused.detail = {"reason": "duplicate", "transfer_id": reserved}
            raise refused
        source, target = (self.user, self.org) if body["direction"] == "to_org" else (self.org, self.user)
        items = [
            {"subscription_id": rid, "from_owner": source, "to_owner": target, "state": "pending", "reason": None}
            for rid in body["subscriptions"]
        ]
        self.jobs[body["id"]] = {"transfer": {**body, "started_by": self.user}, "items": items}
        if self.lose_start is not None:
            lost, self.lose_start = self.lose_start, None
            raise lost
        return self.jobs[body["id"]]

    def _answer(self, method: str, path: str, body: Any) -> Json:  # noqa: PLR0911, PLR0912 - one answer per route
        base = f"/v1/orgs/{self.org}"
        if (method, path) == ("GET", f"/v1/me/credentials/{PROGRAM}"):
            if self.credential_error is not None:
                raise PlatformError("hub_refused", hub_error=self.credential_error)
            if self.own_program is None:
                raise PlatformError("hub_refused", hub_error="not_found")
            return {"record": self.own_program}
        if (method, path) == ("GET", f"/v1/me/credentials/{KIND}"):
            if not self.first_primary:
                raise PlatformError("hub_refused", hub_error="not_found")
            return {"record": {}}
        if (method, path) == ("GET", "/v1/me/devices"):
            features = [] if self.older_device else ["subscriptions.own_words"]
            return {"devices": [{"device_id": v.pid("device"), "features": features}]}
        if (method, path) == ("GET", "/v1/me/subscriptions"):
            return {"subscriptions": [self._meta(rid) for rid, owner in self.owners.items() if owner == self.user]}
        if method == "GET" and path in (f"{base}/subscriptions", f"{base}/subscriptions?records=sealed"):
            rows = [self._meta(rid) for rid, owner in self.owners.items() if owner == self.org]
            answer: Json = {"subscriptions": rows, "rotation_due": False}
            if self.program_rows is not None:
                answer["program_records"] = self.program_rows
            if path.endswith("?records=sealed"):
                # every record sealed as stored, and the addresses with the ones that are due (ADR-1892 section 6c)
                answer["records"] = [
                    {"id": row["id"], "record": self.records[row["id"]]} for row in rows if row["id"] not in self.gone
                ]
                answer["addresses"] = []
            return answer
        if method == "GET" and path.startswith("/v1/subscriptions/"):
            rid = path.rsplit("/", 1)[1]
            second = self._second(rid)
            if second is not None:
                return second
            if rid not in self.records or rid in self.gone:
                raise PlatformError("hub_refused", hub_error="not_found")
            return {"owner_id": self.owners[rid], "primary": False, "record": self.records[rid]}
        if (method, path) == ("POST", f"{base}/subscription-transfers"):
            return self._start(body)
        if method == "GET" and path.startswith(f"{base}/subscription-transfers/"):
            return self.jobs[path.rsplit("/", 1)[1]]
        if method == "PUT" and "/items/" in path:
            return self._item(path, body)
        if method == "PUT" and path.endswith("/addresses"):
            self.address_puts.append((path.split("/")[3], body))
            return {"written": len(body["addresses"]), "unchanged": 0}
        if (method, path) == ("GET", "/v1/me/github-identities"):
            identities = [self._identity(rid) for rid in self.company]
            if self.own_identity is not None:
                identities.append(self.own_identity)
            return {"identities": identities, "defaults": [], "choices": []}
        if method == "GET" and path.startswith("/v1/github-identities/"):
            rid = path.rsplit("/", 1)[1]
            return {"owner_id": self.org, "owner_kind": "org", "primary": False, "record": self.company[rid]}
        if method == "POST" and path.startswith(f"{base}/credentials/rotations/"):
            _, rotation, step = path.rsplit("/", 2)
            return self._rotation(rotation, step, body)
        if (method, path) == ("POST", f"{base}/credentials/rotate"):
            return self._rotated(body["epoch"], body["records"])
        raise AssertionError((method, path))

    def _rotated(self, epoch: int, records: list[Json]) -> Json:
        assert epoch == self.org_epoch + 1
        for record in records:
            kind = record["header"]["kind"]
            found = {"github": self.company, PROGRAM: self.program}.get(kind, self.records)
            found[record["header"]["id"]] = record
        self.org_epoch = epoch
        return {"epoch": epoch, "records": len(records)}

    def _rotation(self, rotation: str, step: str, body: Json) -> Json:
        """A step of a rotation in parts (`orgowned.put_rotation_records`, `orgowned.finish_rotation`)."""
        if step == "records":
            assert body["epoch"] == self.org_epoch + 1
            self.parts.append((rotation, body["records"]))
            return {"records": len(body["records"])}
        assert (step, {made for made, _part in self.parts}) == ("finish", {rotation})
        return self._rotated(body["epoch"], [record for _made, part in self.parts for record in part])

    def _meta(self, rid: str) -> Json:
        header = self.records[rid]["header"]
        return {
            "id": rid,
            "owner_id": self.owners[rid],
            "created_at": TS,
            "updated_at": header["ts"],
            "primary": False,
            "version": header["version"],
            "epoch": header["epoch"],
            "reading": None,
            "state": None,
            "need": None,
        }

    def _item(self, path: str, body: Json) -> Json:
        job_id, rid = path.split("/subscription-transfers/")[1].split("/items/")
        [item] = [found for found in self.jobs[job_id]["items"] if found["subscription_id"] == rid]
        if self.fail_item == rid:
            self.fail_item = None
            raise PlatformError("hub_refused", hub_error="unavailable")
        if "failed" in body:
            if self.moved_meanwhile == rid:
                item["state"] = "done"
                return {"state": "done"}
            if self.failed_meanwhile is not None and self.failed_meanwhile[0] == rid:
                item.update(state="failed", reason=self.failed_meanwhile[1])
            if item["state"] != "pending":
                return {"state": item["state"]}  # an item that is no longer pending stays as it is
            item.update(state="failed", reason=body["failed"])
            return {"state": "failed"}
        header = body["record"]["header"]
        assert (header["owner"], header["version"]) == (item["to_owner"], body["expected_version"] + 1)
        to_org = item["to_owner"] == self.org
        known = self.knows_signature and self.knows_words
        assert to_org or not known or isinstance(body.get("own_words"), bool)
        unknown = {"expected_sig": not self.knows_signature, "own_words": not self.knows_words}
        if any(refuses and field in body for field, refuses in unknown.items()):
            refused = PlatformError("hub_refused", hub_error="request_invalid", status=400)
            refused.detail = {"pointers": _older_pointers(body)}
            raise refused
        self.uses[rid] = body.get("use")
        self.said.append(body.get("own_words"))
        # a transfer names the account for the new owner and its members (ADR-1892 section 6e), else the hub refuses it
        assert body["address"]["epoch"] == header["epoch"]
        assert [address["org_id"] for address in body["addresses"]] == [self.org]
        self.named[rid] = {"address": body["address"], "addresses": body["addresses"]}
        if header["kind"] == PROGRAM:
            return self._program_item(item, body)
        if rid in self.conflicts:
            self.conflicts.remove(rid)
            raise PlatformError("hub_refused", hub_error="version_conflict")
        self.records[rid], self.owners[rid] = body["record"], item["to_owner"]
        item["state"] = "done"
        done = {"state": "done", "version": header["version"]}
        # a device with an older runner misreads a record of the first program with words of its owner
        misread = not to_org and self.older_device and body.get("own_words") is not False
        return {**done, "own_sessions": False} if misread else done

    def _program_item(self, item: Json, body: Json) -> Json:
        """The item of the program login (`orgowned.put_item`): one record, moved in place; a renewal stored meanwhile
        makes the write `version_conflict`."""
        to_org = item["to_owner"] == self.org
        rid = item["subscription_id"]
        stored = self.further.get(rid, self.own_program) if to_org else self.program.get(rid)
        assert stored is not None
        if self.renewal is not None:
            stored = self.renewal(stored)
            self.renewals -= 1
            if self.renewals <= 0:
                self.renewal = None
            if to_org:
                self.own_program = stored
            else:
                self.program[item["subscription_id"]] = stored
        if stored["header"]["version"] != body["expected_version"]:
            raise PlatformError("hub_refused", hub_error="version_conflict")
        record = body["record"]
        if to_org:
            self.program[rid] = record
            if self.further.pop(rid, None) is None:
                self.own_program = None
        else:
            if self.own_program is None and body.get("use") == {"pool": False, "orgs": []}:
                self.own_program = record
            else:  # beside the user's own login, or with a use that names somebody, it becomes a further one
                self.further[rid] = record
            del self.program[item["subscription_id"]]
        self.program_rows = [{"kind": PROGRAM, "record": found} for found in self.program.values()]
        item["state"] = "done"
        return {"state": "done", "version": record["header"]["version"]}


class Account:
    """The parts of `agent_platform.account.Account` the commands use; `alice` is the user and actor."""

    rotated: bytes = b""

    def __init__(self, *, older: bool = False) -> None:
        self.log = _log()
        self.org = self.log.state.org
        self.user_id = self.actor = v.pid("alice")
        self.signer = v.identity("alice")
        self.hub = Hub(self.org, self.user_id, older=older)
        self.ck = {1: secrets.token_bytes(32)}
        self.ok: dict[int, bytes] = {}
        self.member_key = secrets.token_bytes(32)

    def me(self) -> Json:
        return {"orgs": [{"org_id": self.org}]}

    def keys(self, org: str) -> dict[Any, bytes]:
        """The key every member of the organization reads, at the epoch of its log."""
        assert org == self.org
        return {(ORG, org, self.log.state.epoch(ORG, org)): self.member_key}

    def call(self, method: str, path: str, body: Any = None) -> Json:
        return self.hub.call(method, path, body)

    def org_log(self, org: str) -> VerifiedLog:
        assert org == self.org
        return self.log

    def cred_keys(self) -> dict[int, bytes]:
        return dict(self.ck)

    def cred_key(self) -> tuple[int, bytes]:
        return max(self.ck), self.ck[max(self.ck)]

    def org_cred_keys(self, org: str) -> dict[int, bytes]:
        return dict(self.ok)

    def org_cred_key(self, org: str) -> tuple[int, bytes]:
        if not self.ok:
            raise PlatformError("unverifiable", reason="org_key_missing")
        return max(self.ok), self.ok[max(self.ok)]

    def key_of(self, principal: str) -> bytes:
        return self.signer.sig_public()

    def sibling_key(self, _author: object) -> None:
        return None

    def refresh_wraps(self) -> None:
        # the hub stored the new epoch with a wrap for the caller: the test hands it over as a client would read it;
        # before the tool drew any key (a second read of a missing epoch) nothing new arrives
        if hasattr(self, "rotated") and self.hub.org_epoch >= 1:
            self.ok[self.hub.org_epoch] = self.rotated

    def own(self, email: str | None, kind: str = "claude_subscription", **words: Any) -> str:
        """An own further subscription of `kind` with `email` (None: its record names no address; of the first program
        with its own mailbox), sealed under the user's `CK` at `ts`; with `login=False` as a logout leaves it, with
        `name=None` without a name."""
        login, ts = words.pop("login", True), words.pop("ts", TS)
        rid = uuid7()
        address = email or "none@example.com"
        body: Json = {"email": email, "kind": "oauth_login", "name": address.split("@", maxsplit=1)[0], "token": "t"}
        if kind == KIND:
            box = {"imap_host": "h", "imap_port": 993, "imap_user": "u", "imap_password": "p", "email": address}
            body["mailbox"] = box
        else:
            body["account_id"] = "acc"
            if email is None:
                del body["email"]  # the second program's contract knows no null here
        if not login:
            for name in ("token",) if kind == KIND else ("token", "kind", "account_id"):
                del body[name]
            if kind == PROGRAM:
                body["relogin"] = "logged_out"
        body.update(words)
        if body["name"] is None:
            del body["name"]
        fields = new_header(id=rid, owner=self.user_id, kind=kind, version=1, epoch=1, author=self.actor, ts=ts)
        record = seal_credential(self.ck[1], fields, body_json(body), self.signer.sig)
        if kind == PROGRAM:
            self.hub.further[rid] = record
        else:
            self.hub.records[rid], self.hub.owners[rid] = record, self.user_id
        return rid


@pytest.fixture(params=onelist.FORMS)
def account(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Account:
    """The account at a hub with the one list of both providers, and at one before it."""
    found = Account(older=request.param == "older-hub")
    real_token = secrets.token_bytes

    def token(size: int) -> bytes:
        # the new key the tool draws for the organization: kept, so `refresh_wraps` hands it back as the hub's wrap
        made = real_token(size)
        found.rotated = made
        return made

    monkeypatch.setattr(cast(Any, orgsubs).secrets, "token_bytes", token)
    return found


def _opened(account: Account, rid: str, key: bytes) -> Json:
    record = account.hub.further.get(rid) or account.hub.records[rid]
    return dict(json.loads(open_credential(key, record, account.signer.sig_public())))


each_further_kind = pytest.mark.parametrize(
    ("account", "subscription_kind"),
    [
        pytest.param(form, kind, id=f"{form}-{kind}")
        for form in onelist.FORMS
        for kind in KINDS
        if form != "older-hub" or kind == KIND
    ],
    indirect=["account"],
)
"""`each_kind` for a test of a further record, at each hub that can hold one of the kind: a hub before the one list
knows those of `KIND` alone. A case that skipped itself instead would leave its whole run without a result in the list
of test runs (`scripts/last_test_results.py`)."""


def _own_ids(account: Account) -> set[str]:
    """The user's further subscriptions of both programs."""
    return {*account.hub.further, *(rid for rid, owner in account.hub.owners.items() if owner == account.user_id)}


def _named(account: Account, rid: str, owner: str, keys: dict[int, bytes]) -> tuple[str, str]:
    """The addresses the last item of the record brought: the owner's one and the one of the organization's members."""
    found, [member] = account.hub.named[rid]["address"], account.hub.named[rid]["addresses"]
    epoch = found["epoch"]
    own = open_owner_address(keys[epoch], owner_id=owner, epoch=epoch, record_id=rid, sealed=found["sealed"])
    org, epoch = member["org_id"], member["epoch"]
    return own, open_address(account.member_key, org_id=org, epoch=epoch, record_id=rid, sealed=member["sealed"])


def _of_org_before(account: Account, rid: str) -> None:
    """The own further record as one of the organization from before the rule: no transfer moves one that names no
    account (ADR-1892 section 6e)."""
    hub, signer, epoch = account.hub, account.signer, max(account.ok)
    stored = hub.further.pop(rid, None) or hub.records[rid]
    body, kind = json.loads(open_credential(account.ck[1], stored, signer.sig_public())), stored["header"]["kind"]
    fields = new_header(id=rid, owner=account.org, kind=kind, version=2, epoch=epoch, author=account.actor, ts=TS)
    record = seal_credential(account.ok[epoch], fields, body_json(body), signer.sig)
    if kind == PROGRAM:
        hub.program[rid] = record
        hub.program_rows = [{"kind": PROGRAM, "record": found} for found in hub.program.values()]
    else:
        hub.records[rid], hub.owners[rid] = record, account.org


def _unnamed(rid: str) -> Json:
    """What an entry of a record from before says of it while nobody names its account."""
    return {
        "title": rid,
        "next": f"agent-platform subscriptions login --id {rid}",
    }


def test_a_transfer_moves_the_own_subscriptions_of_the_domain_and_back(account: Account) -> None:
    dfx, other = account.own("seat@example.com"), account.own("seat@elsewhere.org")
    args = SimpleNamespace(org=account.org, domain="@Example.com", dry_run=True, job=None, back=False)
    planned = orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    assert [(item["id"], item["provider"]) for item in planned["subscriptions"]] == [(dfx, "claude")]
    assert planned["dry_run"] is True
    assert account.hub.jobs == {}
    # the organization has no key yet: the first admin makes epoch 1 (no record), then the records move
    args.dry_run = False
    moved = orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in moved["moved"]] == [(dfx, "done")]
    assert account.hub.owners == {dfx: account.org, other: account.user_id}
    assert _opened(account, dfx, account.ok[1])["mailbox"]["imap_password"] == "p"
    assert _named(account, dfx, account.org, account.ok) == ("seat@example.com", "seat@example.com")
    account.hub.calls.clear()
    listed = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    assert [(row["id"], row["email"], row["status"], row["own_mailbox"]) for row in listed["subscriptions"]] == [
        (dfx, "seat@example.com", "logged_in", True)
    ]
    # its one name as the page's list of the organization names it, from one request - never a read per row
    assert listed["subscriptions"][0]["title"] == "seat@example.com"
    assert account.hub.calls == [("GET", f"/v1/orgs/{account.org}/subscriptions?records=sealed")]
    # back: the record comes back under the user's own key
    back = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=moved["transfer"]["id"], back=True)
    returned = orgsubs.transfer(account, back, None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in returned["moved"]] == [(dfx, "done")]
    assert account.hub.owners[dfx] == account.user_id
    assert _opened(account, dfx, account.ck[1])["email"] == "seat@example.com"
    assert _named(account, dfx, account.user_id, account.ck) == ("seat@example.com", "seat@example.com")


def test_a_record_from_before_whose_account_nobody_names_is_not_moved(account: Account) -> None:
    """ADR-1892 section 6e: a transfer names the account, so the item of a record without one ends `address_unknown`
    in both directions and both programs, and the record stays where it is."""
    _with_key(account)
    rid = uuid7()
    body = {"email": None, "kind": "setup_token", "name": "Old", "token": "t"}
    fields = new_header(id=rid, owner=account.user_id, kind=KIND, version=1, epoch=1, author=account.actor, ts=TS)
    account.hub.records[rid] = seal_credential(account.ck[1], fields, body_json(body), account.signer.sig)
    account.hub.owners[rid] = account.user_id
    failed = {"id": rid, "provider": None, "state": "failed", "reason": "address_unknown"}
    assert orgsubs.transfer(account, _one_args(account, rid), None)["moved"] == [failed]  # type: ignore[arg-type]
    assert account.hub.owners == {rid: account.user_id}
    login = _login()
    del login["email"]
    own = _own_program(account, login)
    account.hub.own_program = own
    [item] = orgsubs.transfer(account, _program_args(account), None)["moved"]  # type: ignore[arg-type]
    assert (item["state"], item["reason"], account.hub.own_program) == ("failed", "address_unknown", own)
    # the way back of such a record of the organization
    fields = new_header(id=rid, owner=account.org, kind=KIND, version=2, epoch=1, author=account.actor, ts=TS)
    account.hub.records[rid] = seal_credential(account.ok[1], fields, body_json(body), account.signer.sig)
    account.hub.owners[rid] = account.org
    back = orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    assert (back["moved"], account.hub.owners[rid], account.hub.named) == ([failed], account.org, {})


def _one_args(account: Account, rid: str, **changed: Any) -> SimpleNamespace:
    found = {"org": account.org, "id": rid, "domain": None, "dry_run": False, "job": None, "back": False}
    return SimpleNamespace(**{**found, **changed})


def test_one_subscription_moves_by_its_id_and_back(account: Account) -> None:
    """`subscriptions transfer --id`: exactly that one moves, of the first program with everything its record holds and
    of the second one as `--program` does; `--back --id` brings it back without the job that moved it."""
    one, other = account.own("one@example.com"), account.own("two@example.com")
    planned = orgsubs.transfer(account, _one_args(account, one, dry_run=True), None)  # type: ignore[arg-type]
    assert (planned["dry_run"], planned["subscriptions"][0]["id"]) == (True, one)
    [shown] = planned["subscriptions"]
    assert (shown["email"], shown["provider"]) == ("one@example.com", "claude")
    assert account.hub.jobs == {}
    moved = orgsubs.transfer(account, _one_args(account, one), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in moved["moved"]] == [(one, "done")]
    assert account.hub.owners == {one: account.org, other: account.user_id}
    assert _opened(account, one, account.ok[1])["mailbox"]["imap_password"] == "p"
    returned = orgsubs.transfer(account, _one_args(account, one, back=True), None)  # type: ignore[arg-type]
    assert returned["transfer"]["direction"] == "to_user"
    assert account.hub.owners[one] == account.user_id
    # the own login of the second program, named by its ID alone
    account.hub.own_program = _own_program(account, _login())
    rid = account.hub.own_program["header"]["id"]
    assert orgsubs.transfer(account, _one_args(account, rid), None)["moved"][0]["state"] == "done"  # type: ignore[arg-type]
    assert set(account.hub.program) == {rid}
    orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    assert account.hub.program == {}


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_one_subscription_of_an_account_the_organization_holds_is_refused_by_its_id(
    account: Account, kind: str
) -> None:
    """One account, one record (ADR-1882 point 8) for `transfer --id`, alike for both providers: the dry run names the
    organization's subscription, the move is refused before any job, and what could not be compared - a record that does
    not open here, or a login without an address on either side - is named and never keeps the subscription back."""
    if account.hub.older and kind == PROGRAM:
        return  # a hub before the one list names no further record of the second provider
    _with_key(account)
    provider = "claude" if kind == KIND else "openai"

    def run(rid: str, **changed: Any) -> Json:
        return dict(orgsubs.transfer(account, _one_args(account, rid, **changed), None))  # type: ignore[arg-type]

    def unknown(rid: str, code: str) -> Json:
        return {"id": rid, "provider": provider, "unverifiable": code}

    held, twin = account.own("held@example.com", kind), account.own("Held@Example.com", kind)
    if kind == PROGRAM:
        account.hub.own_program = _own_program(account, _login())  # the primary one, which stays
    assert "not_compared" not in run(held)
    jobs = set(account.hub.jobs)
    [planned] = run(twin, dry_run=True)["subscriptions"]
    assert (planned["same_account_as"], "not_compared" in planned) == (held, False)
    with pytest.raises(PlatformError) as refused:
        run(twin)
    fields = refused.value.fields
    assert (refused.value.code, fields["reason"], fields["subscription_id"]) == (
        "invalid_argument",
        "same_account",
        held,
    )
    assert (set(account.hub.jobs), twin in _own_ids(account)) == (jobs, True)
    # without an address the account is unknown: not compared, never a duplicate, never refused
    nameless = account.own(None, kind)
    [planned] = run(nameless, dry_run=True)["subscriptions"]
    assert ("same_account_as" in planned, planned["not_compared"]) == (False, [unknown(held, "no_address")])
    moved = run(nameless)
    assert (moved["moved"][0]["state"], moved["not_compared"]) == ("failed", [unknown(held, "no_address")])
    _of_org_before(account, nameless)
    new = account.own("new@example.com", kind)
    assert run(new, dry_run=True)["subscriptions"][0]["not_compared"] == [unknown(nameless, "no_address")]
    by_domain = orgsubs.transfer(account, _domain_args(account, dry_run=True), None)  # type: ignore[arg-type]
    assert by_domain["not_compared"] == [unknown(nameless, "no_address")]
    # nor is one whose record does not open here compared; a failure of the job names it as well
    account.ok = {1: secrets.token_bytes(32)}
    account.hub.fail_item = new
    with pytest.raises(PlatformError) as stopped:
        run(new)
    named = {item["id"]: item["unverifiable"] for item in cast(Any, stopped.value.fields["not_compared"])}
    assert named == dict.fromkeys((held, nameless), "decrypt_failed")
    assert stopped.value.fields["transfer_id"] in set(account.hub.jobs) - jobs


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
@pytest.mark.parametrize("use", [None, {"pool": True, "orgs": []}])
def test_a_further_subscription_moves_with_its_use(account: Account, kind: str, use: Json | None) -> None:
    """Owner order of 2026-12-27: a further subscription of either program moves by its ID, both ways, and its item
    names the use its record holds sealed. Without one a record of the first program names the organization it moves
    to, since an older runner refuses one that names none, and that use ends on the way back; one of the second program
    names none there. A person's record without a use names the empty one. A hub before the one list holds no further
    record of the second program."""
    if account.hub.older and kind == PROGRAM:
        return
    _with_key(account)
    words = {} if use is None else {"use": use}
    rid, other = account.own("seat@example.com", kind, name=None, **words), account.own("other@example.com", kind)
    account.hub.own_program = _own_program(account, _login())
    planned = orgsubs.transfer(account, _one_args(account, rid, dry_run=True), None)  # type: ignore[arg-type]
    assert ([row["id"] for row in planned["subscriptions"]], account.hub.jobs) == ([rid], {})
    moved = orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in moved["moved"]] == [(rid, "done")]
    served = use or ({"pool": False, "orgs": [account.org]} if kind == KIND else None)
    assert account.hub.uses == {rid: served}
    assert _own_ids(account) == {other}
    held = account.hub.program[rid] if kind == PROGRAM else account.hub.records[rid]
    assert _open_org(account, held).get("use") == served
    back = orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in back["moved"]] == [(rid, "done")]
    assert account.hub.uses == {rid: use or {"pool": False, "orgs": []}}
    # no job is left behind
    assert [item["state"] for job in account.hub.jobs.values() for item in job["items"]] == ["done", "done"]
    assert _own_ids(account) == {rid, other}
    # without a name or a note the record holds no permission for the own sessions of the person
    assert _opened(account, rid, account.ck[1]).get("use") == use


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
@pytest.mark.parametrize("pool", [True, False])
def test_the_organizations_own_use_ends_when_a_record_comes_back(account: Account, kind: str, pool: bool) -> None:
    """A sealed use that names the organization alone is the organization's, for either program: back at the person a
    record without a name or a note names nobody. Any other use is the person's choice and stays."""
    if account.hub.older and kind == PROGRAM:
        return  # it holds no further record of the second program
    _with_key(account)
    account.hub.own_program = _own_program(account, _login())
    use = {"pool": pool, "orgs": [account.org]}
    rid = account.own("seat@example.com", kind, name=None, use=use)
    orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    assert account.hub.uses == {rid: use}
    orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    assert account.hub.uses == {rid: use if pool else {"pool": False, "orgs": []}}
    assert _opened(account, rid, account.ck[1]).get("use") == (use if pool else None)


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
@pytest.mark.parametrize("words", [{"name": "Seat"}, {"note": "reviews"}])
@pytest.mark.parametrize("measured", [False, True])
def test_a_token_entered_by_hand_keeps_no_named_record_from_serving_the_organization(
    account: Account, monkeypatch: pytest.MonkeyPatch, kind: str, words: Json, measured: bool
) -> None:
    """A login stored by its kind over a record with a name or a note and no use, then the move: the record of either
    program names the organization. Only one its owner set to nobody (`measured`) stays so."""
    if account.hub.older and kind == PROGRAM:
        return  # it holds no further record of the second program
    _with_key(account)
    nobody: Json = {"pool": False, "orgs": []}
    content: Json = {"name": None, **words, **({"use": nobody} if measured else {})}
    rid = account.own("seat@example.com", kind, **content)
    held, call = account.hub.further if kind == PROGRAM else account.hub.records, account.hub.call

    def by_kind(method: str, path: str, body: Any = None) -> Json:
        if path != f"/v1/me/credentials/{kind}":
            return call(method, path, body)
        if method == "PUT":
            held[rid] = body["record"]
        return {"record": held[rid], "version": held[rid]["header"]["version"]}

    monkeypatch.setattr(account.hub, "call", by_kind)
    token = {"token": "entered-by-hand", "email": "seat@example.com"}
    if kind == KIND:
        token["kind"] = "setup_token"
    assert put_record(account, kind, token)["version"] == 2  # type: ignore[arg-type]
    orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    moved = _open_org(account, account.hub.program[rid] if kind == PROGRAM else account.hub.records[rid])
    served = nobody if measured else {"pool": False, "orgs": [account.org]}
    assert (moved["token"], moved["use"], account.hub.uses) == ("entered-by-hand", served, {rid: served})


def _back_at_the_person(account: Account, rid: str) -> Json:
    """The body of the record at the person, where the second program's may be the login of the own sessions again."""
    own = account.hub.own_program
    if own is None or own["header"]["id"] != rid:
        return _opened(account, rid, account.ck[1])
    return dict(json.loads(open_credential(account.ck[1], own, account.signer.sig_public())))


def _beyond(account: Account, monkeypatch: pytest.MonkeyPatch) -> str:
    """The person is a member of one organization more than a single request names: its ID."""
    other = "0193002d-0000-7000-8000-0000000000d2"
    monkeypatch.setattr(subaddresses, "MAX_WRITE", 1)
    monkeypatch.setattr(subaddresses, "own_orgs", lambda _account: [account.org, other])
    monkeypatch.setattr(subaddresses, "_epoch", lambda _account, _org: 1)
    monkeypatch.setattr(subaddresses.Opener, "key", lambda _opener, _org, _epoch: account.member_key)
    return other


@pytest.mark.parametrize("stopped", [False, True])
def test_a_refused_address_does_not_stop_a_move_back(
    account: Account, monkeypatch: pytest.MonkeyPatch, *, stopped: bool
) -> None:
    """Review 1 of #4243: the other subscriptions move first, then the refusal names the one whose address is still due
    and the command that stores it. A failure that stops the job names it as well. A record that moved still says that
    it left the person's own sessions without a login, also when its address is due (Review 1 of #4261)."""
    other = _beyond(account, monkeypatch)
    account.hub.older_device = True
    first, second = sorted([account.own("a@example.com"), account.own("b@example.com")])
    moved = orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    call = account.hub.call

    def refusing(method: str, path: str, body: Any = None) -> Json:
        if path == f"/v1/subscriptions/{first}/addresses":
            raise PlatformError("hub_refused", hub_error="forbidden")
        return call(method, path, body)

    monkeypatch.setattr(account.hub, "call", refusing)
    account.hub.fail_item = second if stopped else None
    back = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=moved["transfer"]["id"], back=True)
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, back, None)  # type: ignore[arg-type]
    fields = refused.value.fields
    assert fields["addresses_incomplete"] == [{"id": first, "orgs": [other], "cause": "forbidden"}]
    assert not {"orgs", "cause", "failed"} & set(fields)
    named = [(item["id"], item["state"]) for item in cast(Any, fields["moved"])]
    assert named == [(record_id, "done") for record_id in ([first] if stopped else [first, second])]
    assert all(item["own_sessions"] is False for item in cast(Any, fields["moved"]))
    assert _own_ids(account) == ({first} if stopped else {first, second})
    assert [rid for rid, _body in account.hub.address_puts] == ([] if stopped else [second])
    if stopped:
        assert (fields["hub_error"], "reason" in fields) == ("unavailable", False)
    else:
        assert fields["reason"] == "addresses_incomplete"
        assert "subscriptions addresses" in str(refused.value.to_json()["next"])
    states = [item["state"] for item in account.hub.jobs[str(fields["transfer_id"])]["items"]]
    assert states == ["done", "pending" if stopped else "done"]


@pytest.mark.parametrize("ending", ["refused", "stopped", "job-unread"])
def test_a_move_back_names_every_incomplete_record_with_its_cause_and_the_failed_items(
    account: Account, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """Review 1 of #4258: two records miss an address for different causes, and a third was deleted and created again
    for another account. The refusal names each with its own cause and the failed item with its reason, also when
    another failure ends the job or the job cannot be read again."""
    other = _beyond(account, monkeypatch)
    _with_key(account)
    hub = account.hub
    forbidden, stale, gone, last = sorted(account.own(f"{name}@example.com") for name in "abcd")
    moved = orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    fields = new_header(id=gone, owner=account.org, kind=KIND, version=3, epoch=1, author=account.actor, ts=TS)
    use = {"pool": False, "orgs": [account.org]}
    login = {"email": "other@example.com", "kind": "oauth_login", "name": "Other", "token": "other", "use": use}
    again = seal_credential(account.ok[1], fields, body_json(login), account.signer.sig)
    causes = {forbidden: "forbidden", stale: "version_conflict"}
    write, call = hub._item, hub.call

    def replaced(path: str, body: Json) -> Json:
        if path.endswith(gone) and "record" in body:
            hub.records[gone] = again
            raise PlatformError("hub_refused", hub_error="version_conflict")
        return write(path, body)

    def refusing(method: str, path: str, body: Any = None) -> Json:
        for record_id, cause in causes.items():
            if path == f"/v1/subscriptions/{record_id}/addresses":
                raise PlatformError("hub_refused", hub_error=cause)
        failed = [item for job in hub.jobs.values() for item in job["items"] if item["state"] == "failed"]
        if ending == "job-unread" and method == "GET" and "/subscription-transfers/" in path and failed:
            raise PlatformError("hub_unreachable")
        return call(method, path, body)

    monkeypatch.setattr(hub, "_item", replaced)
    monkeypatch.setattr(hub, "call", refusing)
    hub.fail_item = last if ending == "stopped" else None
    back = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=moved["transfer"]["id"], back=True)
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, back, None)  # type: ignore[arg-type]
    named = refused.value.fields
    assert named["addresses_incomplete"] == [
        {"id": record_id, "orgs": [other], "cause": cause} for record_id, cause in causes.items()
    ]
    assert named["failed"] == [{"id": gone, "provider": None, "state": "failed", "reason": "subscription_replaced"}]
    assert not {"orgs", "cause"} & set(named)
    done = [forbidden, stale, *([] if ending == "stopped" else [last])]
    assert [item["id"] for item in cast(Any, named["moved"])] == done
    assert named.get("reason") == (None if ending == "stopped" else "addresses_incomplete")
    assert (hub.records[gone], hub.owners[gone]) == (again, account.org)
    assert _own_ids(account) == {forbidden, stale, *([] if ending == "stopped" else [last])}


@each_further_kind
@pytest.mark.parametrize("failing", ["organizations", "addresses", "job"])
def test_a_failure_after_a_stored_move_never_hides_that_it_is_stored(
    account: Account, monkeypatch: pytest.MonkeyPatch, *, subscription_kind: str, failing: str
) -> None:
    """Review 2 of #4258: the organizations are read before the item is stored and not asked for again. A request that
    fails afterwards names the record that moved, and one whose address misses two organizations for two causes names
    each organization with its own."""
    other = _beyond(account, monkeypatch)
    keyless = "0193002d-0000-7000-8000-0000000000d3"
    hub, held = account.hub, account.member_key
    _with_key(account)
    hub.own_program = _own_program(account, _login())
    rid = account.own("seat@example.com", subscription_kind)
    orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    call = hub.call

    def moved_back() -> bool:
        return [item["state"] for item in list(hub.jobs.values())[-1]["items"]] == ["done"] and len(hub.jobs) == 2

    def organizations(_account: Any) -> list[str]:
        if moved_back():
            raise PlatformError("hub_unreachable")
        return [account.org, other, keyless] if failing == "addresses" else [account.org, other]

    def refusing(method: str, path: str, body: Any = None) -> Json:
        if failing == "addresses" and path == f"/v1/subscriptions/{rid}/addresses":
            raise PlatformError("hub_refused", hub_error="forbidden")
        if failing == "job" and method == "GET" and "/subscription-transfers/" in path and moved_back():
            raise PlatformError("hub_unreachable")
        return call(method, path, body)

    monkeypatch.setattr(subaddresses, "own_orgs", organizations)
    monkeypatch.setattr(subaddresses.Opener, "key", lambda _opener, org, _epoch: None if org == keyless else held)
    monkeypatch.setattr(hub, "call", refusing)
    if failing == "organizations":
        back = orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
        assert [(item["id"], item["state"]) for item in back["moved"]] == [(rid, "done")]
        assert [[item["org_id"] for item in sent["addresses"]] for _id, sent in hub.address_puts] == [[other]]
    else:
        with pytest.raises(PlatformError) as refused:
            orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
        fields = refused.value.fields
        assert [(item["id"], item["state"]) for item in cast(Any, fields["moved"])] == [(rid, "done")]
        assert fields["transfer_id"] == list(hub.jobs)[-1]
        due = [
            {"id": rid, "orgs": [other], "cause": "forbidden"},
            {"id": rid, "orgs": [keyless], "cause": "no_key"},
        ]
        expected = ("addresses_incomplete", due) if failing == "addresses" else (None, None)
        assert (fields.get("reason"), fields.get("addresses_incomplete")) == expected
    assert rid in _own_ids(account)


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
@pytest.mark.parametrize("words", [{"name": "Seat"}, {"note": "reviews"}])
@pytest.mark.parametrize("sealed", [True, False])
def test_a_named_record_comes_back_with_its_owners_permission(
    account: Account, kind: str, words: Json, sealed: bool
) -> None:
    """The permission for the own sessions becomes the organization's use on the way there, else the record would serve
    nobody there. Back at the person a named record holds the permission in place of the organization's use, and the
    item names the empty use, with which the hub may make it the login of the own sessions again."""
    if account.hub.older and kind == PROGRAM:
        return  # it holds no further record of the second program
    _with_key(account)
    own, theirs = ({"pool": False, "orgs": [owner]} for owner in (account.user_id, account.org))
    content: Json = {"name": None, **words, **({"use": own} if sealed else {})}
    rid = account.own("seat@example.com", kind, **content)
    orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    held = account.hub.program[rid] if kind == PROGRAM else account.hub.records[rid]
    served = theirs if sealed or kind == KIND else None
    assert (_open_org(account, held).get("use"), account.hub.uses) == (served, {rid: served})
    orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    assert _back_at_the_person(account, rid)["use"] == own
    assert account.hub.uses == {rid: {"pool": False, "orgs": []}}


@pytest.mark.parametrize(
    ("kind", "beside"),
    [(KIND, "primary"), (PROGRAM, "primary"), (KIND, "older device")],
)
def test_a_named_record_that_comes_back_as_a_further_one_names_nobody(account: Account, kind: str, beside: str) -> None:
    """Review 1 of #4174: beside the person's primary record, and for the first program while a device of the person is
    older, a named record stays a further one. Its sealed body names nobody: with the person's permission there, the
    next name of it would release it to the own sessions. Its item names no use, so the hub keeps it a further one
    also when the primary record is gone by then (Review 2 of #4261)."""
    if account.hub.older and kind == PROGRAM:
        return  # it holds no further record of the second program
    _with_key(account)
    account.hub.older_device = beside == "older device"
    if beside == "primary":
        if kind == PROGRAM:
            account.hub.own_program = _own_program(account, _login())
        else:
            account.hub.first_primary = True
    rid = account.own("seat@example.com", kind, use={"pool": False, "orgs": [account.user_id]})
    orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    body = _opened(account, rid, account.ck[1])
    assert (body["name"], "use" in body) == ("seat", False)
    assert account.hub.uses == {rid: None}
    assert rid in _own_ids(account)


@pytest.mark.parametrize("words", [{}, {"name": "Mine"}, {"note": "seat"}, {"use": {"pool": True, "orgs": []}}])
def test_the_way_back_says_whether_the_record_holds_words_of_its_owner(account: Account, words: Json) -> None:
    """The hub cannot read the sealed body: the item of the way back says whether it holds a name, a note or a use, the
    one to the organization says nothing. What the hub answers for the own sessions is in the entry."""
    _with_key(account)
    account.hub.older_device = True
    content: Json = {"name": None, **words}
    rid = account.own("seat@example.com", **content)
    moved = orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    back = orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    assert account.hub.said == [None, bool(words)]
    assert "own_sessions" not in moved["moved"][0]
    assert back["moved"][0].get("own_sessions") is (False if words else None)


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_a_hub_from_before_the_word_of_the_way_back_still_moves_the_record(account: Account, kind: str) -> None:
    """`own_words` is left out for it, the signature never (`sublist.put_over`)."""
    if account.hub.older and kind == PROGRAM:
        return  # it holds no further record of the second program
    _with_key(account)
    rid = account.own("seat@example.com", kind)
    orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    account.hub.knows_words = False
    back = orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    assert (back["moved"][0]["state"], account.hub.said) == ("done", [None, None])


def test_a_move_back_stores_the_address_for_every_organization_of_the_person(
    account: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The item names the most organizations one request takes; the person's others follow, bound to the moved record.
    A move to the organization names that one alone."""
    other = _beyond(account, monkeypatch)
    rid = account.own("seat@example.com")
    orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    assert account.hub.address_puts == []
    orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    [(record_id, sent)] = account.hub.address_puts
    held = account.hub.records[rid]
    assert (record_id, sent["version"], sent["sig"]) == (rid, held["header"]["version"], held["sig"])
    assert ([item["org_id"] for item in sent["addresses"]], "address" in sent) == ([other], False)


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_a_hub_that_does_not_compare_the_signature_moves_nothing(account: Account, kind: str) -> None:
    """A record removed and created again under its ID has the same version: a move without the signature could take the
    login of another account. The item stays pending, so the job goes on once the hub is updated."""
    if account.hub.older and kind == PROGRAM:
        return  # it holds no further record of the second program
    _with_key(account)
    account.hub.own_program = _own_program(account, _login())
    rid = account.own("seat@example.com", kind)
    account.hub.knows_signature = False
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields["reason"]) == ("hub_refused", sublist.SIGNATURE_OUTDATED)
    assert (account.hub.uses, rid in _own_ids(account)) == ({}, True)
    [job] = account.hub.jobs.values()
    assert [item["state"] for item in job["items"]] == ["pending"]
    account.hub.knows_signature = True
    args = _one_args(account, rid, id=None, job=job["transfer"]["id"])
    assert orgsubs.transfer(account, args, None)["moved"][0]["state"] == "done"  # type: ignore[arg-type]


@each_further_kind
def test_the_use_for_the_own_sessions_ends_with_the_move(account: Account, subscription_kind: str) -> None:
    """ADR-1882, "Built: the clients name the own sessions in a use": no session of an organization is the person's own,
    so the moved record names the person no more. One of the own sessions alone serves the organization; other places
    stay."""
    _with_key(account)
    account.hub.own_program = _own_program(account, _login())
    served, other = {"pool": False, "orgs": [account.org]}, uuid7()
    for named, moved in (([account.user_id], served), ([other, account.user_id], {"pool": False, "orgs": [other]})):
        rid = account.own(f"seat-{len(named)}@example.com", subscription_kind, use={"pool": False, "orgs": named})
        orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
        assert account.hub.uses[rid] == moved
        held = account.hub.program[rid] if subscription_kind == PROGRAM else account.hub.records[rid]
        assert _open_org(account, held)["use"] == moved


@each_further_kind
def test_a_record_an_older_tool_moved_keeps_only_the_own_sessions(
    account: Account, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool from before left the person in the use at the organization. Back at the person the organization's own use
    ends beside it as it does alone, and the own sessions stay sealed; the item then names the empty use, as for every
    record with that permission alone. A use of further places is the person's choice."""
    _with_key(account)
    account.hub.own_program = _own_program(account, _login())
    me, org, other = account.user_id, account.org, uuid7()
    more = [me, org, other]
    cases: list[tuple[list[str], list[str], list[str]]]
    cases = [([me], [me], []), ([me, org], [me], []), ([org, me], [me], []), (more, more, more)]
    for number, (named, left, mirror) in enumerate(cases):
        use = {"pool": False, "orgs": named}
        rid = account.own(f"seat-{number}@example.com", subscription_kind, use=use)
        with monkeypatch.context() as before:
            before.setattr(orgsubs, "_seal_use", lambda *_args, **_how: None)
            orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
        assert account.hub.uses[rid] == use
        orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
        assert account.hub.uses[rid] == {"pool": False, "orgs": mirror}
        assert _opened(account, rid, account.ck[1])["use"] == {"pool": False, "orgs": left}


def test_another_refusal_of_an_item_is_passed_on(account: Account) -> None:
    """`sublist.put_over` names an outdated hub only where that hub does not know a field of a body with the signature:
    `/use` is a hub that knows the field and refuses this use."""
    assert _older_pointers({"record": {}, "expected_version": 1, "use": {}, "expected_sig": "s"}) == [""]
    signed: Json = {"use": {}, "expected_sig": "s"}
    refusals: list[tuple[Json, Json]] = [
        ({"pointers": ["/record"]}, signed),
        ({"pointers": ["/use"]}, signed),
        ({"pointers": ["", "/record"]}, signed),
        ({"pointers": [""]}, {"use": {}}),
        ({}, signed),
    ]
    for detail, item in refusals:
        calls: list[Json] = []

        def call(_method: str, _path: str, body: Any = None, *, seen: Any = calls, named: Any = detail) -> Json:
            seen.append(body)
            error = PlatformError("hub_refused", hub_error="request_invalid", status=400)
            error.detail = dict(named)
            raise error

        account.hub.call = call  # type: ignore[method-assign, assignment]
        with pytest.raises(PlatformError) as refused:
            sublist.put_over(account, "/v1/x", dict(item))  # type: ignore[arg-type]
        assert (refused.value.fields["hub_error"], len(calls)) == ("request_invalid", 1)


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_a_further_record_is_opened_by_its_own_kind_where_it_lies(account: Account, kind: str) -> None:
    """`_open` names the kind of the record it opened; one that is gone or lies at another owner is `not_found`."""
    if account.hub.older and kind == PROGRAM:
        return  # it holds no further record of the second program
    rid = account.own("seat@example.com", kind)
    caller: Any = account
    found, version, body, (_sig, ts) = orgsubs._open(caller, rid, None)
    assert (found, version, body["email"], ts) == (kind, 1, "seat@example.com", TS)
    for record_id, org in ((uuid7(), None), (rid, account.org)):
        with pytest.raises(subscriptions.Unverifiable) as refused:
            orgsubs._open(caller, record_id, org)
        assert refused.value.code == "not_found"


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_a_further_login_whose_renewal_is_due_is_not_moved(account: Account, kind: str) -> None:
    """Either program: the provider rotates the refresh token with the renewal. A login without one is never renewed,
    so it moves whatever its expiry is."""
    if account.hub.older and kind == PROGRAM:
        return  # it holds no further record of the second program
    _with_key(account)
    soon = _expiry(60)
    renewed: Json = {"refresh_token": "r1", "expires_at": soon}
    rid = account.own("seat@example.com", kind, **renewed)
    [planned] = orgsubs.transfer(account, _one_args(account, rid, dry_run=True), None)["subscriptions"]  # type: ignore[arg-type]
    assert (planned["renewal_due"], isinstance(planned["retry_after"], str)) == (True, True)
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    assert (refused.value.fields["reason"], account.hub.jobs) == ("renewal_due", {})
    kept = account.own("kept@example.com", kind, expires_at=soon)
    moved = orgsubs.transfer(account, _one_args(account, kept), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in moved["moved"]] == [(kept, "done")]


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_the_login_of_the_own_sessions_moves_by_its_id_and_back(
    account: Account, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """ADR-1882 as amended on 2026-12-29: `--id` of the primary record is no refusal for either program."""
    _with_key(account)
    if kind == PROGRAM:
        account.hub.own_program = _own_program(account, _login())
        rid = str(account.hub.own_program["header"]["id"])
    else:
        rid = account.own("mine@example.com")
    call = account.hub.call

    def primary(method: str, path: str, body: Any = None) -> Json:
        answer = call(method, path, body)
        mine = path == f"/v1/subscriptions/{rid}" and answer["owner_id"] == account.user_id
        return {**answer, "primary": True} if mine else answer

    monkeypatch.setattr(account.hub, "call", primary)
    planned = orgsubs.transfer(account, _one_args(account, rid, dry_run=True), None)  # type: ignore[arg-type]
    assert ([item["id"] for item in planned["subscriptions"]], account.hub.jobs) == ([rid], {})
    moved = orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in moved["moved"]] == [(rid, "done")]
    assert (_held(account), rid in _own_ids(account)) == (None, False)
    back = orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in back["moved"]] == [(rid, "done")]
    held = account.hub.own_program if kind == PROGRAM else account.hub.records[rid]
    assert held is not None
    assert (held["header"]["owner"], held["header"]["version"]) == (account.user_id, 3)


def test_a_refused_move_of_one_subscription_says_why(account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
    one = account.own("one@example.com")
    for changed in ({"job": uuid7()}, {"domain": "example.com"}, {"program": True}, {"back": True, "dry_run": True}):
        with pytest.raises(PlatformError) as refused:
            orgsubs.transfer(account, _one_args(account, one, **changed), None)  # type: ignore[arg-type]
        assert refused.value.fields["reason"] == "transfer"
    with pytest.raises(PlatformError) as gone:
        orgsubs.transfer(account, _one_args(account, uuid7()), None)  # type: ignore[arg-type]
    assert gone.value.code == "not_found"
    call = account.hub.call

    def refusing(method: str, path: str, body: Any = None) -> Json:
        if method != "POST":
            return call(method, path, body)
        error = PlatformError("hub_refused", hub_error="request_invalid", status=400)
        error.detail = {"pointers": ["/subscriptions"]}
        raise error

    monkeypatch.setattr(account.hub, "call", refusing)
    with pytest.raises(PlatformError) as foreign:
        orgsubs.transfer(account, _one_args(account, one, back=True), None)  # type: ignore[arg-type]
    assert foreign.value.fields["reason"] == "not_moved_by_you"
    assert "--back --id <id>" in str(foreign.value.to_json()["next"])
    # a record that does not open is named with its code, before any job
    monkeypatch.setattr(account.hub, "call", call)
    account.ck = {2: account.ck[1]}
    with pytest.raises(PlatformError) as unreadable:
        orgsubs.transfer(account, _one_args(account, one), None)  # type: ignore[arg-type]
    assert unreadable.value.fields["reason"] == "epoch_stale"
    assert account.hub.jobs == {}


def test_an_interrupted_transfer_goes_on_with_its_pending_items(account: Account) -> None:
    first, second = account.own("a@example.com"), account.own("b@example.com")
    account.ok = {1: secrets.token_bytes(32)}
    account.hub.org_epoch = 1
    account.hub.fail_item = sorted([first, second])[0]
    args = SimpleNamespace(org=account.org, domain="example.com", dry_run=False, job=None, back=False)
    with pytest.raises(PlatformError):
        orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    [job] = account.hub.jobs
    again = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=job, back=False)
    resumed = orgsubs.transfer(account, again, None)  # type: ignore[arg-type]
    assert {item["state"] for item in resumed["items"]} == {"done"}
    assert set(account.hub.owners.values()) == {account.org}


def test_a_record_that_does_not_open_is_named_and_its_item_ends_failed(account: Account) -> None:
    rid = account.own("c@example.com")
    account.ck = {1: secrets.token_bytes(32)}  # the record no longer opens with the user's key
    args = SimpleNamespace(org=account.org, domain="example.com", dry_run=False, job=None, back=False)
    found = orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    assert found["subscriptions"] == [{"id": rid, "provider": "claude", "unverifiable": "decrypt_failed"}]
    assert account.hub.jobs == {}
    # a job whose record stopped opening in between: the item ends failed with the reason
    job = uuid7()
    account.hub.call(
        "POST",
        f"/v1/orgs/{account.org}/subscription-transfers",
        {"id": job, "direction": "to_org", "filter": "", "subscriptions": [rid]},
    )
    assert orgsubs._move(account, account.org, job, rid, None) == {  # type: ignore[arg-type]
        "id": rid,
        "state": "failed",
        "reason": "decrypt_failed",
    }


def test_the_rotation_seals_every_record_under_the_next_epoch(account: Account) -> None:
    rid = account.own("d@example.com")
    args = SimpleNamespace(org=account.org, domain="example.com", dry_run=False, job=None, back=False)
    orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    # a company GitHub record of the organization, written by its admin under epoch 1
    company = uuid7()
    fields = new_header(id=company, owner=account.org, kind="github", version=1, epoch=1, author=account.actor, ts=TS)
    account.hub.company[company] = seal_credential(
        account.ok[1], fields, body_json({"login": "acme"}), account.signer.sig
    )
    rotated = orgsubs.org_rotate(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    # without a KAS login of the organization the answer of before (no `kinds`, ADR-418 as amended)
    assert rotated == {"org_id": account.org, "epoch": 2, "records": 2}
    header = account.hub.records[rid]["header"]
    assert (header["epoch"], header["version"]) == (2, 3)
    assert _opened(account, rid, account.ok[2])["email"] == "d@example.com"
    sealed = account.hub.company[company]
    assert (sealed["header"]["epoch"], sealed["header"]["version"]) == (2, 2)
    assert json.loads(open_credential(account.ok[2], sealed, account.signer.sig_public())) == {"login": "acme"}


@each_further_kind
@pytest.mark.parametrize("before", ["2999-01-01T00:00:00.000Z", TS], ids=["ahead", "past"])
def test_a_move_and_a_rotation_sign_no_subscription_before_the_version_they_replace(
    account: Account, subscription_kind: str, before: str
) -> None:
    """Review 1 of #4265: a subscription of a clock that ran ahead keeps its time on the way to the organization, back
    and with a new key; one of the past, and a record of another kind, has the own time."""
    hub = account.hub
    _with_key(account)
    rid = account.own("seat@example.com", subscription_kind, ts=before)
    company = uuid7()
    fields = new_header(
        id=company, owner=account.org, kind="github", version=1, epoch=1, author=account.actor, ts=before
    )
    hub.company[company] = seal_credential(account.ok[1], fields, body_json({"login": "acme"}), account.signer.sig)

    def signed(version: int) -> None:
        held = [found.get(rid) for found in (hub.further, hub.program, hub.records)]
        [record] = [found for found in (*held, hub.own_program) if found is not None]
        header = record["header"]
        assert header["version"] == version
        assert header["ts"] == before if before != TS else header["ts"] > TS

    for version, back in ((2, False), (3, True), (4, False)):
        orgsubs.transfer(account, _one_args(account, rid, back=back), None)  # type: ignore[arg-type]
        signed(version)
    assert _rotate(account) == {"org_id": account.org, "epoch": 2, "records": 2}
    signed(5)
    assert TS < hub.company[company]["header"]["ts"] < "2999"


def _program(
    account: Account,
    *,
    author: str = "alice",
    epoch: int = 1,
    owner: str | None = None,
    kind: str = PROGRAM,
    plain: bytes | None = None,
    rid: str | None = None,
    version: int = 1,
    ts: str = TS,
) -> Json:
    """The organization's sealed record of the second program's subscription (ADR-1882 as amended), as the hub keeps
    it: `author` signs it, under the organization's key of `epoch` (a fresh key for an epoch the account does not
    hold); `plain` replaces its body."""
    rid = rid or uuid7()
    fields = new_header(
        id=rid, owner=owner or account.org, kind=kind, version=version, epoch=epoch, author=v.pid(author), ts=ts
    )
    key = account.ok.get(epoch) or secrets.token_bytes(32)
    body = plain if plain is not None else body_json({"token": "t", "refresh_token": "r", "kind": "oauth_login"})
    return seal_credential(key, fields, body, v.identity(author).sig)


def _jwt(claims: Json) -> str:
    """An access token as the provider issues it: a JWT whose payload carries `claims` (its signature is not read)."""

    def part(value: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part(claims)}.c2ln"


OPENED: Json = {"name": None, "note": None, "email": None, "own_mailbox": False}
"""What `subscriptions org` says beside it of a record that opened and names nothing."""


def _row(rid: str, *, provider: str, primary: bool) -> Json:
    """What `subscriptions org` says of every row, before its record is opened."""
    row: Json = {"id": rid, "provider": provider, "primary": primary, "version": 1}
    return {**row, "state": None, "need": None, "failure": None}


@pytest.mark.parametrize("case", ["address", "no_address", "kept", "logged_out", "not_logged_in", "author", "epoch"])
def test_the_organizations_program_login_is_opened_and_titled_in_the_list(account: Account, case: str) -> None:
    # finding 7 of the second review of #2312: the same opener, token reader and naming as every other row; `bob` is a
    # member who reads no credential key of the organization
    _with_key(account)
    bodies = {
        "address": {"token": _jwt({"email": "org-gpt@example.com"}), "kind": "oauth_login"},
        "no_address": {"token": "pasted-token", "kind": "oauth_login"},
        "kept": {"token": "pasted-token", "email": "kept@example.com"},
        "logged_out": {"relogin": "logged_out", "email": "kept@example.com"},
        "not_logged_in": {"relogin": "renewal_refused"},
    }
    plain = body_json(bodies[case]) if case in bodies else None
    record = _program(
        account,
        author="bob" if case == "author" else "alice",
        epoch=2 if case == "epoch" else 1,
        plain=plain,
    )
    rid = record["header"]["id"]
    account.hub.program_rows = [{"kind": PROGRAM, "record": record}]
    listed = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    [found] = listed["subscriptions"]
    # the fields of every row, whatever its provider (PR-3381)
    expected: Json = {**_row(rid, provider="openai", primary=True), **OPENED}
    if case == "address":
        expected.update(status="logged_in", title="org-gpt@example.com", email="org-gpt@example.com")
    elif case == "no_address":
        # from before: nobody names its account, so it needs a login (ADR-1892 section 6e)
        expected.update(status="login_needed", **_unnamed(rid))
    elif case in ("kept", "logged_out"):
        # Review 2 of #2748: the stored address of an undecodable token names its reason, a logged-out login none
        expected.update(title="kept@example.com", email="kept@example.com")
        expected.update(
            {"status": "logged_in", "address_fallback": "token_unreadable"}
            if case == "kept"
            else {"status": "not_logged_in"}
        )
    elif case == "not_logged_in":
        expected.update(status="not_logged_in", **_unnamed(rid))
    else:
        # an epoch above every one the caller holds is a key not held yet (`org_key_missing` of the shared opener,
        # `orgsubs.opened_org_record`, ADR-418 as amended on 2026-12-23); `epoch_stale` stays for an older one not held
        code = "author_not_writer" if case == "author" else "org_key_missing"
        expected = _row(rid, provider="openai", primary=True)
        expected.update(unverifiable=code, title=rid)
    assert found == expected
    # never a secret of the record
    assert "pasted-token" not in json.dumps(found)


@each_kind()
def test_the_organizations_list_reads_a_login_by_the_same_rule(account: Account, subscription_kind: str) -> None:
    """A field a later version added is passed over and any mailbox of `mailbox.json` is taken; one of another kind's
    contract and a value the own contract does not allow are refused, for both kinds."""
    _with_key(account)
    own = body_of(subscription_kind)
    foreign: Json = {KIND: {"account_id": "account-1"}, PROGRAM: {"rate_limit_tier": "tier-1"}}[subscription_kind]
    cases: dict[str, Json] = {
        "exact": {},
        "grown": {"added_later": "a-later-value"},
        "grown inside": {"use": {"pool": False, "orgs": [], "added_later": "a-later-value"}},
        "foreign": foreign,
        "forbidden": {"token": 5},
        "ending": {"login_ends_at": "2026-12-26T06:00:00.000Z"},
        "no mailbox": {"mailbox": {**own_mailboxes()["basic"], "imap_port": 0}},
    }
    boxed: dict[str, Json] = {f"mailbox {name}": {"mailbox": box} for name, box in own_mailboxes().items()}
    cases.update(boxed)

    def shown(changed: Json) -> Json:
        record = _program(account, kind=subscription_kind, plain=body_json({**own, **changed}))
        if subscription_kind == PROGRAM:
            account.hub.program_rows = [{"kind": PROGRAM, "record": record}]
        else:
            rid = record["header"]["id"]
            account.hub.records, account.hub.owners = {rid: record}, {rid: account.org}
        listed = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
        [row] = listed["subscriptions"]
        return dict(row)

    found = {case: shown(changed) for case, changed in cases.items()}
    refused = {case for case in cases if found[case].get("unverifiable") == "params_invalid"}
    assert refused == {"foreign", "forbidden", "no mailbox"}
    assert {found[case]["status"] for case in cases if case not in refused} == {found["exact"]["status"]}
    assert {case for case in cases if found[case].get("own_mailbox")} == set(boxed)
    ends = {case: found[case]["login_ends_at"] for case in cases if "login_ends_at" in found[case]}
    assert ends == {"ending": "2026-12-26T06:00:00.000Z"}
    assert "a-later-value" not in json.dumps(found)


def _with_key(account: Account) -> None:
    """The organization's key of epoch 1, held by the account and the hub."""
    account.ok = {1: secrets.token_bytes(32)}
    account.hub.org_epoch = 1


def _gap(account: Account) -> Json:
    """A record under epoch 1 while the caller holds epoch 2 only: an older epoch it lacks (`epoch_stale`)."""
    account.ok = {2: account.ok[1]}
    account.hub.org_epoch = 2
    return _program(account, epoch=1)


def test_a_rotation_of_more_records_uploads_them_in_parts(account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
    """Beyond `ROTATED_AT_ONCE` records the tool uploads them in parts and then switches the key once; every record is
    sealed under the next epoch, none left out and none twice."""
    ids = [account.own(f"{n}@example.com") for n in range(5)]
    args = SimpleNamespace(org=account.org, domain="example.com", dry_run=False, job=None, back=False)
    orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    monkeypatch.setattr(orgsubs, "ROTATED_AT_ONCE", 4)
    monkeypatch.setattr(orgsubs, "PART_RECORDS", 2)
    account.hub.calls.clear()  # the transfer made the first epoch, a rotation in one request without a record
    assert _rotate(account) == {"org_id": account.org, "epoch": 2, "records": 5}
    assert [len(part) for _rotation, part in account.hub.parts] == [2, 2, 1]
    assert sorted(record["header"]["id"] for _rotation, part in account.hub.parts for record in part) == sorted(ids)
    base = f"/v1/orgs/{account.org}/credentials/"
    sent = [path.removeprefix(base) for method, path in account.hub.calls if method == "POST" and path.startswith(base)]
    rotation = account.hub.parts[0][0]
    assert sent == [f"rotations/{rotation}/records"] * 3 + [f"rotations/{rotation}/finish"]
    assert all(account.hub.records[rid]["header"]["epoch"] == 2 for rid in ids)


@pytest.mark.parametrize("room", [0, -1], ids=["exactly_the_bound", "one_character_more"])
def test_a_rotation_with_much_ciphertext_uploads_it_in_parts(
    account: Account, monkeypatch: pytest.MonkeyPatch, room: int
) -> None:
    """Few records whose ciphertext together passes `PART_BYTES` go in parts as well: the hub takes no more of it in one
    request. Exactly the bound still goes in one."""
    ids = [account.own(f"{n}@example.com") for n in range(3)]
    args = SimpleNamespace(org=account.org, domain="example.com", dry_run=False, job=None, back=False)
    orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    total = sum(len(account.hub.records[rid]["ct"]) for rid in ids)  # as long again under the next key
    monkeypatch.setattr(orgsubs, "PART_BYTES", total + room)
    account.hub.calls.clear()
    assert _rotate(account) == {"org_id": account.org, "epoch": 2, "records": 3}
    assert [len(part) for _rotation, part in account.hub.parts] == ([2, 1] if room else [])
    rotated = [path for method, path in account.hub.calls if method == "POST" and path.endswith("/credentials/rotate")]
    assert len(rotated) == (0 if room else 1)
    assert all(account.hub.records[rid]["header"]["epoch"] == 2 for rid in ids)


def test_a_part_keeps_to_the_size_of_a_request() -> None:
    records = [{"ct": "x" * size} for size in (10, 10, 25, 5, 40, 1)]
    before, orgsubs.PART_BYTES = orgsubs.PART_BYTES, 30
    try:
        parts = [[len(record["ct"]) for record in part] for part in orgsubs._parts(records)]
    finally:
        orgsubs.PART_BYTES = before
    assert parts == [[10, 10], [25, 5], [40], [1]]  # a record larger than the bound goes alone
    assert list(orgsubs._parts([])) == []


def _rotate(account: Account) -> Json:
    return orgsubs.org_rotate(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]


@pytest.mark.parametrize("records", [None, ["sealed", 7, None, ["x"]]], ids=["not_a_list", "no_object"])
def test_sealed_records_out_of_form_name_each_row_as_gone(
    account: Account, monkeypatch: pytest.MonkeyPatch, records: Any
) -> None:
    """Review 1 of #2354: `records` of the answer that is no list, or whose elements are no objects, gives no sealed
    record; every row of the organization is then named as one removed since the list was read, never opened."""
    _with_key(account)
    rid = account.own("seat@example.com")
    account.hub.owners[rid] = account.org
    answered = account.hub.call

    def call(method: str, path: str, body: Any = None) -> Json:
        answer = answered(method, path, body)
        if "records=sealed" in path:
            answer["records"] = records
        return answer

    monkeypatch.setattr(account.hub, "call", call)
    listed = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    assert listed == {
        "org_id": account.org,
        "providers": {"claude": 1},
        "subscriptions": [
            {
                **_row(rid, provider="claude", primary=False),
                "unverifiable": "not_found",
                "title": rid,
            }
        ],
        "rotation_due": False,
    }


def test_the_list_and_the_rotation_take_the_organizations_subscription_of_the_second_program(account: Account) -> None:
    """`subscriptions org` shows the organization's record of the second program in the one list, opened and titled by
    the address its token names, never its secret; `subscriptions org-rotate` seals it again with the next
    version under the new epoch. A hub without the field `program_records` (before ADR-1882 as amended) is read as
    before."""
    _with_key(account)
    record = _program(account)
    rid = record["header"]["id"]
    account.hub.program[rid] = record
    account.hub.program_rows = [{"kind": PROGRAM, "record": record}, {"kind": PROGRAM, "record": "sealed"}]
    listed = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    assert "kas" not in listed  # no KAS login of the organization: the answer of before
    # finding 7 of the second review of #2312: opened and titled, a malformed record never reported as logged in
    # (an older hub names nothing of a record whose header cannot be read)
    nameless = "unknown" if account.hub.older else onelist.NAMELESS
    assert listed["subscriptions"] == [
        {
            **_row(rid, provider="openai", primary=True),
            **OPENED,
            "status": "login_needed",
            **_unnamed(rid),
        },
        {
            **_row(nameless, provider="openai", primary=True),
            "version": None if account.hub.older else 1,
            "unverifiable": "header_invalid",
            "title": nameless,
        },
    ]
    # how many of the list each provider has; the row's own `provider` is the hub's
    assert listed["providers"] == {"openai": 2}
    account.hub.program_rows = [{"kind": PROGRAM, "record": record, "provider": "named-by-the-hub"}]
    named = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    assert named["providers"] == {"named-by-the-hub": 1}
    account.hub.program_rows = [{"kind": PROGRAM, "record": {"header": "sealed"}}]
    shown = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    [broken] = shown["subscriptions"]
    assert (broken["unverifiable"], broken["title"]) == ("header_invalid", nameless)
    assert "status" not in broken
    account.hub.program_rows = [{"kind": PROGRAM, "record": record}]
    assert _rotate(account) == {"org_id": account.org, "epoch": 2, "records": 1}
    sealed = account.hub.program[rid]
    assert (sealed["header"]["epoch"], sealed["header"]["version"]) == (2, 2)
    assert json.loads(open_credential(account.ok[2], sealed, account.signer.sig_public()))["token"] == "t"
    # a hub before the field: the list and the rotation as before
    account.hub.program_rows = None
    assert orgsubs.org_list(account, SimpleNamespace(org=account.org), None)["subscriptions"] == []  # type: ignore[arg-type]
    assert _rotate(account) == {"org_id": account.org, "epoch": 3, "records": 0}


@pytest.mark.parametrize(
    ("row", "code"),
    [
        ("other owner", "header_invalid"),
        ("other kind", "header_invalid"),
        ("no header", "header_invalid"),
        ("member", "author_not_writer"),
        ("newer epoch", "org_key_missing"),
        ("gap epoch", "epoch_stale"),
        ("forged", "signature_invalid"),
        ("list", "params_invalid"),
    ],
)
def test_a_program_record_that_does_not_open_stops_the_rotation(account: Account, row: str, code: str) -> None:
    """`org-rotate` is all or nothing (the hub's `rotate_org`): a record of the second program it cannot open - a
    header of another owner or kind, a header that is no object, an author that is no reader of the organization's key
    (a member), an epoch above every one the caller holds (`org_key_missing`, also after the wraps are read again), a
    record whose sealed body does not open, a body that is no object - stops it with the reason, before anything is
    sent."""
    _with_key(account)
    made: dict[str, Callable[[], Json]] = {
        "other owner": lambda: _program(account, owner=v.pid("bob")),
        "other kind": lambda: _program(account, kind=KIND),
        "no header": lambda: {"header": None},
        "member": lambda: _program(account, author="bob"),
        "newer epoch": lambda: _program(account, epoch=7),
        "gap epoch": lambda: _gap(account),
        "forged": lambda: {**_program(account), "ct": _program(account)["ct"]},
        "list": lambda: _program(account, plain=b"[1]"),
    }
    record = made[row]()
    account.hub.program_rows = [{"kind": PROGRAM, "record": record}]
    with pytest.raises(PlatformError) as refused:
        _rotate(account)
    assert refused.value.fields.get("reason") == code
    assert ("POST", f"/v1/orgs/{account.org}/credentials/rotate") not in account.hub.calls


def test_the_list_names_a_subscription_that_is_gone_or_does_not_open(account: Account) -> None:
    """`subscriptions org`: a subscription of the organization the hub lists but no longer serves (`404`) is shown as
    `unverifiable` `not_found`, one that does not open with the organization's key with its reason; the others are
    shown as before. The rotation leaves a GitHub identity of another owner (the user's own) out."""
    _with_key(account)
    for email in ("gone@example.com", "sealed@example.com"):
        rid = account.own(email)
        account.hub.owners[rid] = account.org
    gone, sealed = list(account.hub.owners)
    account.hub.gone.add(gone)
    listed = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    shown = {row["id"]: row.get("unverifiable") for row in listed["subscriptions"]}
    assert shown[gone] == "not_found"
    assert shown[sealed] == "header_invalid"  # still the user's own record: its header names another owner
    titles = {row["id"]: row["title"] for row in listed["subscriptions"]}
    assert titles == {gone: gone, sealed: sealed}
    # the rotation reads only the organization's records: no subscription here, and the user's own identity is skipped
    account.hub.owners.clear()
    account.hub.own_identity = {
        **{"id": uuid7(), "owner_id": account.user_id, "owner_kind": "user", "primary": True},
        **{"version": 1, "epoch": 1, "created_at": TS, "updated_at": TS},
    }
    assert _rotate(account) == {"org_id": account.org, "epoch": 2, "records": 0}


def test_a_subscription_under_an_epoch_above_every_held_one_is_org_key_missing(account: Account) -> None:
    """`subscriptions.open_own` with an organization (the module docstring of `orgsubs`): a record under an epoch above
    every one the caller holds is `org_key_missing` (the admin who made that epoch left, or it has not arrived), one
    under an older epoch the caller lacks stays `epoch_stale`; the user's own records keep `epoch_stale`."""
    rid = account.own("e@example.com")
    args = SimpleNamespace(org=account.org, domain="example.com", dry_run=False, job=None, back=False)
    orgsubs.transfer(account, args, None)  # type: ignore[arg-type]

    def sealed_under(epoch: int) -> None:
        fields = new_header(id=rid, owner=account.org, kind=KIND, version=9, epoch=epoch, author=account.actor, ts=TS)
        plain = body_json({"email": "e@example.com", "kind": "oauth_login", "name": "e"})
        account.hub.records[rid] = seal_credential(secrets.token_bytes(32), fields, plain, account.signer.sig)

    def shown() -> object:
        listed = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
        return listed["subscriptions"][0].get("unverifiable")

    sealed_under(7)
    assert shown() == "org_key_missing"
    account.ok = {2: account.ok[1]}
    sealed_under(1)
    assert shown() == "epoch_stale"
    own = account.own("f@example.com")
    account.ck = {2: account.ck[1]}
    with pytest.raises(subscriptions.Unverifiable) as stale:
        subscriptions.open_own(account, own, account.hub.call("GET", f"/v1/subscriptions/{own}"), account.ck)  # type: ignore[arg-type]
    assert stale.value.code == "epoch_stale"


def test_refused_arguments_and_a_missing_key(account: Account) -> None:
    for domain in ("", "a b", "x@y"):
        args = SimpleNamespace(org=account.org, domain=domain, dry_run=True, job=None, back=False)
        with pytest.raises(PlatformError):
            orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    no_domain = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=None, back=False)
    with pytest.raises(PlatformError):
        orgsubs.transfer(account, no_domain, None)  # type: ignore[arg-type]
    no_job = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=None, back=True)
    with pytest.raises(PlatformError):
        orgsubs.transfer(account, no_job, None)  # type: ignore[arg-type]
    with pytest.raises(PlatformError):
        orgsubs.org_rotate(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    none_left = SimpleNamespace(org=account.org, domain="example.com", dry_run=False, job=None, back=False)
    nothing = orgsubs.transfer(account, none_left, None)  # type: ignore[arg-type]
    assert nothing["subscriptions"] == []
    assert account.hub.jobs == {}


# --- the subscription login of the second program (ADR-1882 amendment of 2026-12-23) ------------------------------


def _expiry(seconds: float) -> str:
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    # the contract's `time`: milliseconds and `Z`
    found = datetime.now(UTC) + timedelta(seconds=seconds)
    return found.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _login(refresh: str = "r1", *, expires_in: float = 6 * 3600) -> Json:
    return {
        "token": f"t-{refresh}",
        "refresh_token": refresh,
        "account_id": "acc",
        "expires_at": _expiry(expires_in),
        "kind": "oauth_login",
        "email": "program@example.com",
    }


def _own_program(account: Account, body: Json, *, version: int = 1, rid: str | None = None) -> Json:
    """The user's own record of the second program's login, sealed under the user's `CK` (the device's login of it is
    signed by the device; here the user, whose key the reader's rule takes as well)."""
    fields = new_header(
        id=rid or uuid7(), owner=account.user_id, kind=PROGRAM, version=version, epoch=1, author=account.actor, ts=TS
    )
    return seal_credential(account.ck[1], fields, body_json(body), account.signer.sig)


def _held(account: Account) -> Json | None:
    """The person's own record of the program login as the hub holds it now (read afresh: the commands change it)."""
    return account.hub.own_program


def _program_args(account: Account, **changed: Any) -> SimpleNamespace:
    found = {"org": account.org, "domain": None, "dry_run": False, "job": None, "back": False, "program": True}
    return SimpleNamespace(**{**found, **changed})


def _open_org(account: Account, record: Json) -> Json:
    epoch = int(record["header"]["epoch"])
    return dict(json.loads(open_credential(account.ok[epoch], record, account.signer.sig_public())))


def test_the_program_login_moves_to_the_organization_without_a_new_login_and_back(account: Account) -> None:
    """`subscriptions transfer --program`: the dry run names the login and moves nothing; the move seals the one record
    under the organization's key with the same ID and the next version - afterwards the person holds no record of the
    kind, so there are never two live copies of the login -, `subscriptions org` lists it under the organization, and
    `--back --job` brings the same record back under the person's `CK`."""
    _with_key(account)
    own = _own_program(account, _login())
    rid = own["header"]["id"]
    account.hub.own_program = own
    planned = orgsubs.transfer(account, _program_args(account, dry_run=True), None)  # type: ignore[arg-type]
    assert planned == {
        "org_id": account.org,
        "program": True,
        "dry_run": True,
        "subscriptions": [{"id": rid, "kind": PROGRAM, "provider": "openai", "version": 1, "renewal_due": False}],
    }
    assert account.hub.jobs == {}
    moved = orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"], item["version"]) for item in moved["moved"]] == [(rid, "done", 2)]
    assert _held(account) is None
    record = account.hub.program[rid]
    assert (record["header"]["owner"], record["header"]["id"], record["header"]["version"]) == (account.org, rid, 2)
    assert _open_org(account, record)["refresh_token"] == "r1"
    assert _named(account, rid, account.org, account.ok) == ("program@example.com", "program@example.com")
    listed = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    [moved_login] = listed["subscriptions"]
    assert {key: moved_login[key] for key in ("id", "provider", "version", "status")} == {
        "id": rid,
        "provider": "openai",
        "version": 2,
        "status": "logged_in",
    }
    assert "unverifiable" not in moved_login
    # the way back: the same record under the person's own key again
    back = _program_args(account, program=False, back=True, job=moved["transfer"]["id"])
    returned = orgsubs.transfer(account, back, None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"], item["version"]) for item in returned["moved"]] == [(rid, "done", 3)]
    assert account.hub.program == {}
    again = _held(account)
    assert again is not None
    assert (again["header"]["owner"], again["header"]["id"]) == (account.user_id, rid)
    opened = json.loads(open_credential(account.ck[1], again, account.signer.sig_public()))
    assert opened["refresh_token"] == "r1"
    assert _named(account, rid, account.user_id, account.ck) == ("program@example.com", "program@example.com")


def test_a_renewal_during_the_move_is_moved_with_it(account: Account) -> None:
    """The elected device renews the login while it moves (the provider rotated the refresh token): the hub refuses the
    item's write `version_conflict`, the tool opens the renewed version and seals that one, so the organization's
    record holds the new refresh token and the person's record is gone - no copy keeps the replaced token."""
    _with_key(account)
    own = _own_program(account, _login("r1"))
    rid = own["header"]["id"]
    account.hub.own_program = own

    def renew(stored: Json) -> Json:
        return _own_program(account, _login("r2"), version=int(stored["header"]["version"]) + 1, rid=rid)

    account.hub.renewal = renew
    moved = orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"], item["version"]) for item in moved["moved"]] == [(rid, "done", 3)]
    assert _held(account) is None
    assert _open_org(account, account.hub.program[rid])["refresh_token"] == "r2"
    puts = [call for call in account.hub.calls if call[0] == "PUT"]
    assert len(puts) == 2  # the refused write, then the renewed version


def test_a_failure_after_the_start_names_the_job_and_it_resumes_without_a_second_copy(account: Account) -> None:
    """Review 2 of #2266: the job exists once its start answered, so a refusal after it (here the item's write is
    unavailable) names its `transfer_id`; `--job <transfer_id>` moves the one record, and the person holds none
    afterwards - never two live copies, and no second job."""
    _with_key(account)
    own = _own_program(account, _login())
    rid = own["header"]["id"]
    account.hub.own_program = own
    account.hub.fail_item = rid
    with pytest.raises(PlatformError) as stopped:
        orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    job = stopped.value.fields["transfer_id"]
    assert (stopped.value.code, stopped.value.fields["hub_error"], list(account.hub.jobs)) == (
        "hub_refused",
        "unavailable",
        [job],
    )
    assert stopped.value.to_json()["transfer_id"] == job
    assert (_held(account), account.hub.program) == (own, {})
    resumed = orgsubs.transfer(account, _program_args(account, program=False, job=job), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"], item["version"]) for item in resumed["moved"]] == [(rid, "done", 2)]
    assert _held(account) is None
    assert list(account.hub.program) == [rid]
    assert list(account.hub.jobs) == [job]


def test_a_stopped_way_back_names_its_job_and_resumes_and_a_repeat_names_it_too(account: Account) -> None:
    """Review 1 of #2266 at 42adb1d: the way back (`--back --job <forward>`) starts a job of its own, so a refusal
    after its start (here the item's write is unavailable) names that back job's `transfer_id`; a repeated
    `--back --job <forward>` while its item is pending starts nothing (`transfer_pending` naming the back job), and
    `--job <back>` brings the one record back - never two live copies."""
    _with_key(account)
    own = _own_program(account, _login())
    rid = own["header"]["id"]
    account.hub.own_program = own
    forward = orgsubs.transfer(account, _program_args(account), None)["transfer"]["id"]  # type: ignore[arg-type]
    assert (_held(account), list(account.hub.program)) == (None, [rid])
    account.hub.fail_item = rid
    back_args = _program_args(account, program=False, back=True, job=forward)
    with pytest.raises(PlatformError) as stopped:
        orgsubs.transfer(account, back_args, None)  # type: ignore[arg-type]
    back = str(stopped.value.fields["transfer_id"])
    assert back != forward
    assert account.hub.jobs[back]["transfer"]["direction"] == "to_user"
    assert stopped.value.to_json()["transfer_id"] == back
    with pytest.raises(PlatformError) as again:
        orgsubs.transfer(account, back_args, None)  # type: ignore[arg-type]
    assert (again.value.code, again.value.fields) == (
        "invalid_argument",
        {"reason": "transfer_pending", "transfer_id": back},
    )
    assert len(account.hub.jobs) == 2
    resumed = orgsubs.transfer(account, _program_args(account, program=False, job=back), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"], item["version"]) for item in resumed["moved"]] == [(rid, "done", 3)]
    returned = _held(account)
    assert returned is not None
    assert (returned["header"]["owner"], account.hub.program) == (account.user_id, {})
    # `--back --job` takes only the caller's own job towards the organization: the back job itself is refused
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, _program_args(account, program=False, back=True, job=back), None)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "transfer")
    # and a job whose item never moved has nothing to bring back: no job is started
    account.hub.jobs[forward]["items"][0]["state"] = "failed"
    nothing = orgsubs.transfer(account, back_args, None)  # type: ignore[arg-type]
    assert (nothing, len(account.hub.jobs)) == ({"org_id": account.org, "subscriptions": []}, 2)


def test_a_start_of_a_login_with_a_pending_job_names_that_job(account: Account) -> None:
    """A login with a pending item of an earlier job that can still finish (`409 conflict` `duplicate` with its
    `transfer_id`): the tool starts nothing more and names the job to go on with (`transfer_pending`, next step
    `--job <transfer_id>`); another refusal of the start is passed on as it is."""
    _with_key(account)
    account.hub.own_program = _own_program(account, _login())
    account.hub.pending = "01a2a281-0000-7000-8000-000000000001"
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields) == (
        "invalid_argument",
        {"reason": "transfer_pending", "transfer_id": account.hub.pending},
    )
    assert "--job <transfer_id>" in str(refused.value.to_json()["next"])
    assert account.hub.jobs == {}
    account.hub.pending = None
    account.hub.credential_error = None

    def conflict(_method: str, _path: str, _body: Any = None) -> Json:
        raise PlatformError("hub_refused", hub_error="conflict", status=409, reason="exists")

    original = account.hub.call
    account.hub.call = lambda method, path, body=None: (  # type: ignore[method-assign]
        conflict(method, path, body) if method == "POST" else original(method, path, body)
    )
    with pytest.raises(PlatformError) as passed:
        orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    assert (passed.value.code, passed.value.fields["reason"]) == ("hub_refused", "exists")
    assert "transfer_id" not in passed.value.fields


def test_a_login_whose_renewal_is_due_is_not_moved(account: Account) -> None:
    """A login whose access token the elected device renews within `RENEW_BEFORE_S` plus `MOVE_MARGIN_S` is not moved:
    a renewal written after the move to the former owner would be lost and leave the moved record with a dead refresh
    token. The dry run names it with the time after which it moves; the move refuses `renewal_due` before any job."""
    from agent_runner.quota import renewal  # noqa: PLC0415

    assert orgsubs.RENEW_BEFORE_S == renewal.RENEW_BEFORE_S
    _with_key(account)
    account.hub.own_program = _own_program(account, _login(expires_in=orgsubs.RENEW_BEFORE_S + 60))
    planned = orgsubs.transfer(account, _program_args(account, dry_run=True), None)  # type: ignore[arg-type]
    [entry] = planned["subscriptions"]
    assert entry["renewal_due"] is True
    assert isinstance(entry["retry_after"], str)
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "renewal_due")
    step = NEXT_FOR_REASON["invalid_argument", "renewal_due"]  # both ways that refuse it
    assert all(way in step for way in ("--program", "--id <subscription_id>"))
    assert account.hub.jobs == {}
    assert _held(account) is not None


def test_the_program_move_without_an_own_login_or_with_other_arguments_is_refused(account: Account) -> None:
    with pytest.raises(PlatformError) as missing:
        orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    assert missing.value.fields["reason"] == "program_missing"
    for changed in ({"domain": "example.com"}, {"job": uuid7()}, {"back": True, "job": uuid7()}):
        with pytest.raises(PlatformError) as refused:
            orgsubs.transfer(account, _program_args(account, **changed), None)  # type: ignore[arg-type]
        assert refused.value.fields["reason"] == "transfer"
    assert account.hub.jobs == {}


# --- Review 2 of #2227: every branch of the program move -----------------------------------------------------------


@pytest.mark.parametrize(
    ("expires_at", "due"),
    [(None, None), (17, None), ("not a time", None), ("2026-12-21T12:00:00Z", "2026-12-21T12:00:00+00:00")],
)
def test_the_expiry_of_a_login_that_names_none_or_a_malformed_one_is_no_renewal_due(
    expires_at: Any, due: str | None
) -> None:
    """`_expires` / `_renewal_due`: an absent, non-text or malformed `expires_at` names no expiry, so nothing is due; a
    past expiry is due with that time, but only of a login with a refresh token: no other one is renewed."""
    from datetime import datetime  # noqa: PLC0415

    body: Json = {} if expires_at is None else {"expires_at": expires_at}
    now = datetime.fromisoformat("2026-12-21T12:00:00+00:00").timestamp()
    expected = None if due is None else datetime.fromisoformat(due).timestamp()
    assert orgsubs._renewal_due({**body, "refresh_token": "r1"}, now) == expected
    for unrenewed in (body, {**body, "refresh_token": None}):
        assert orgsubs._renewal_due(unrenewed, now) is None


def _sealed_own(
    account: Account,
    *,
    owner: str | None = None,
    kind: str = PROGRAM,
    epoch: int = 1,
    author: str = "alice",
    plain: bytes | None = None,
) -> Json:
    """The person's own record of the program login, sealed like `_own_program` but with each part replaceable."""
    fields = new_header(
        id=uuid7(), owner=owner or account.user_id, kind=kind, version=1, epoch=epoch, author=v.pid(author), ts=TS
    )
    key = account.ck.get(epoch) or secrets.token_bytes(32)
    body = plain if plain is not None else body_json(_login())
    return seal_credential(key, fields, body, v.identity(author).sig)


@pytest.mark.parametrize(
    ("row", "code"),
    [
        ("other owner", "header_invalid"),
        ("other kind", "params_invalid"),  # opened as the kind its signed header names, whose contract it breaks
        ("no header", "header_invalid"),
        ("member", "author_not_writer"),
        ("old epoch", "epoch_stale"),
        ("forged", "signature_invalid"),
        ("list", "params_invalid"),
    ],
)
def test_an_own_login_that_does_not_open_is_unverifiable_before_any_job(
    account: Account, monkeypatch: pytest.MonkeyPatch, row: str, code: str
) -> None:
    """Review 2 of #2227: the refusals of an own login reach the person as `unverifiable` with the code (as
    `org-rotate` answers them), never as an internal error; no job is started and nothing of the login is printed."""
    monkeypatch.setattr(subscriptions, "device_keys", lambda _account, _author: None)  # `bob` is no device
    _with_key(account)
    # the first provider's contract requires the field `email` of every record, the second provider's does not
    unnamed = {name: value for name, value in _login().items() if name != "email"}
    made: dict[str, Callable[[], Json]] = {
        "other owner": lambda: _sealed_own(account, owner=v.pid("bob")),
        "other kind": lambda: _sealed_own(account, kind=KIND, plain=body_json(unnamed)),
        "no header": lambda: {"header": None},
        "member": lambda: _sealed_own(account, author="bob"),
        "old epoch": lambda: _sealed_own(account, epoch=7),
        "forged": lambda: {**_sealed_own(account), "ct": _sealed_own(account)["ct"]},
        "list": lambda: _sealed_own(account, plain=b"[1]"),
    }
    account.hub.own_program = made[row]()
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    if row == "no header" and account.hub.older:
        code = "response_invalid"  # an older hub names nothing of the record beside its header, so the row has no form
    # the answer `org-rotate` gives for a record that does not verify (`account.unverified`), never `internal`
    assert (refused.value.code, refused.value.fields.get("reason")) == ("hub_refused", code)
    assert "t-r1" not in json.dumps(refused.value.to_json())
    assert account.hub.jobs == {}


def test_a_refusal_of_the_lookup_other_than_not_found_is_passed_on(account: Account) -> None:
    """A hub refusal of the person's record other than `not_found` (here `unavailable`) is no missing login: it is
    passed on, by the transfer and by the lookup of the own login (`_primary_program`)."""
    _with_key(account)
    account.hub.credential_error = "unavailable"
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    assert refused.value.fields["hub_error"] == "unavailable"
    with pytest.raises(PlatformError):
        orgsubs._primary_program(account)  # type: ignore[arg-type]
    assert account.hub.jobs == {}


def test_program_names_the_primary_login_and_else_a_further_one(account: Account) -> None:
    """`_primary_program`, the subscription `--program` moves: none without one, the primary one before a further one
    the list names first, a further one when no other is there. A hub before the one list knows the
    primary one alone."""
    caller: Any = account
    assert orgsubs._primary_program(caller) is None
    further = _own_program(account, _login())
    account.hub.further = {further["header"]["id"]: further}
    assert orgsubs._primary_program(caller) == (None if account.hub.older else further["header"]["id"])
    account.hub.own_program = _own_program(account, _login())
    assert orgsubs._primary_program(caller) == account.hub.own_program["header"]["id"]


def test_a_further_login_of_the_second_provider_moves_by_its_id_and_its_domain(account: Account) -> None:
    """PR-3381: `--id` and `--domain` take a further subscription of either provider; the primary login beside it
    stays the user's. A hub before the one list names none."""
    _with_key(account)
    account.hub.own_program = _own_program(account, {**_login(), "email": "main@example.com"})
    first, second = (
        _own_program(account, {**_login(), "email": email}) for email in ("one@example.com", "two@example.com")
    )
    account.hub.further = {record["header"]["id"]: record for record in (first, second)}
    ids = list(account.hub.further)
    of_domain = SimpleNamespace(org=account.org, domain="example.com", dry_run=True, job=None, back=False)
    planned = orgsubs.transfer(account, of_domain, None)  # type: ignore[arg-type]
    if account.hub.older:
        assert planned["subscriptions"] == []
        return
    assert planned["subscriptions"] == [
        {"id": ids[0], "provider": "openai", "name": None, "email": "one@example.com"},
        # its token names no address, so the stored one decided that it is not of the first one's account
        {
            **{"id": ids[1], "provider": "openai", "name": None, "email": "two@example.com"},
            "address_fallback": "token_unreadable",
        },
    ]
    moved = orgsubs.transfer(account, _one_args(account, ids[0]), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in moved["moved"]] == [(ids[0], "done")]
    of_domain.dry_run = False
    rest = orgsubs.transfer(account, of_domain, None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in rest["moved"]] == [(ids[1], "done")]
    assert (set(account.hub.program), account.hub.further) == (set(ids), {})
    assert _held(account) is not None


def _domain_args(account: Account, *, dry_run: bool = False) -> SimpleNamespace:
    return SimpleNamespace(org=account.org, domain="example.com", dry_run=dry_run, job=None, back=False)


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_a_transfer_by_domain_leaves_out_a_second_login_of_an_account(account: Account, kind: str) -> None:
    """One account, one record (ADR-1882 point 8), for both providers: every match is compared before any job, with the
    organization's subscriptions and with the matches before it, ignoring case; the duplicates stay the user's and are
    named, the others move. A login of the other provider with the same address is of no account of this one."""
    if account.hub.older and kind == PROGRAM:
        return  # a hub before the one list names no further record of the second provider
    _with_key(account)
    held = account.own("held@example.com", kind)
    assert orgsubs.transfer(account, _one_args(account, held), None)["moved"][0]["state"] == "done"  # type: ignore[arg-type]
    again = account.own("Held@Example.com", kind)
    first, twin = account.own("new@example.com", kind), account.own("NEW@example.com", kind)
    other = None if account.hub.older else account.own("held@example.com", PROGRAM if kind == KIND else KIND)
    jobs = set(account.hub.jobs)
    planned = orgsubs.transfer(account, _domain_args(account, dry_run=True), None)  # type: ignore[arg-type]
    same = {item["id"]: item.get("same_account_as") for item in planned["subscriptions"]}
    expected = {again: held, first: None, twin: first, **({} if other is None else {other: None})}
    assert (same, set(account.hub.jobs)) == (expected, jobs)
    assert "not_compared" not in planned
    moved = orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    assert {item["id"]: item["state"] for item in moved["moved"]} == {
        rid: "done" for rid, named in expected.items() if named is None
    }
    assert {item["id"]: (item["reason"], item["same_account_as"]) for item in moved["left_out"]} == {
        again: ("same_account", held),
        twin: ("same_account", first),
    }
    assert _own_ids(account) == {again, twin}
    # nothing is left to move: no job, the entries say why
    jobs = set(account.hub.jobs)
    nothing = orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    assert {item["id"]: item["same_account_as"] for item in nothing["subscriptions"]} == {again: held, twin: first}
    assert set(account.hub.jobs) == jobs


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_a_pasted_token_is_compared_by_the_account_it_names(account: Account, kind: str) -> None:
    """Review 2 of #3378: the record of a pasted token holds no account ID, its token names the account. Two accounts
    with one address are no duplicate, by the ID and by the domain; one account still is, also beside a login whose
    record names it. A login of the first program names no account, so its address alone decides."""
    if account.hub.older and kind == PROGRAM:
        return  # a hub before the one list names no further record of the second provider
    _with_key(account)

    def pasted(name: str) -> str:
        """An own record of a token pasted by hand for the account `name`."""
        rid = account.own("seat@example.com", kind)
        if kind == PROGRAM:
            claims = {"email": "seat@example.com", AUTH_CLAIM: {"chatgpt_account_id": name}}
            account.hub.further[rid] = _own_program(account, {"token": _jwt(claims), "kind": "oauth_login"}, rid=rid)
        return rid

    def same(rid: str) -> object:
        args = _one_args(account, rid, dry_run=True)
        [entry] = orgsubs.transfer(account, args, None)["subscriptions"]  # type: ignore[arg-type]
        return entry.get("same_account_as")

    held = pasted("one")
    orgsubs.transfer(account, _one_args(account, held), None)  # type: ignore[arg-type]
    again, other, login = pasted("one"), pasted("two"), account.own("seat@example.com", kind)  # its record names "acc"
    apart = kind == PROGRAM
    assert [same(rid) for rid in (again, other, login)] == [held, *([None] * 2 if apart else [held] * 2)]
    twin = pasted("acc")
    planned = orgsubs.transfer(account, _domain_args(account, dry_run=True), None)  # type: ignore[arg-type]
    assert {item["id"]: item.get("same_account_as") for item in planned["subscriptions"]} == {
        again: held,
        other: None if apart else held,
        login: None if apart else held,
        twin: login if apart else held,
    }


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_a_transfer_by_domain_names_what_it_could_not_compare(account: Account, kind: str) -> None:
    """A record of the organization that does not open here may be of the same account: the dry run, the answer and a
    failure of the job name it with its provider and code, and the match moves."""
    if account.hub.older and kind == PROGRAM:
        return
    _with_key(account)
    held = account.own("held@example.com", kind)
    orgsubs.transfer(account, _one_args(account, held), None)  # type: ignore[arg-type]
    account.ok = {1: secrets.token_bytes(32)}  # the organization's record no longer opens with the held key
    rid = account.own("held@example.com", kind)
    provider = "claude" if kind == KIND else "openai"
    skipped = [{"id": held, "provider": provider, "unverifiable": "decrypt_failed"}]
    planned = orgsubs.transfer(account, _domain_args(account, dry_run=True), None)  # type: ignore[arg-type]
    assert planned["not_compared"] == skipped
    assert "same_account_as" not in planned["subscriptions"][0]
    account.hub.fail_item = rid
    with pytest.raises(PlatformError) as stopped:
        orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    assert stopped.value.fields["not_compared"] == skipped
    job = next(made for made, found in account.hub.jobs.items() if found["items"][0]["state"] == "pending")
    resumed = orgsubs.transfer(account, _resume_args(account, job), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in resumed["moved"]] == [(rid, "done")]


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_a_move_compares_no_record_without_a_login(account: Account, kind: str) -> None:
    """ADR-1882 point 8 for a logged-out record on either side, for both providers: it keeps its address but uses no
    quota, so it is no duplicate, is not named as not compared, moves itself and never displaces the live login."""
    if account.hub.older and kind == PROGRAM:
        return
    _with_key(account)

    def planned(rid: str) -> Json:
        args = _one_args(account, rid, dry_run=True)
        [entry] = orgsubs.transfer(account, args, None)["subscriptions"]  # type: ignore[arg-type]
        return dict(entry)

    def move(rid: str) -> object:
        return orgsubs.transfer(account, _one_args(account, rid), None)["moved"][0]["state"]  # type: ignore[arg-type]

    # the organization's records hold no login: one with the address, one without any
    assert move(account.own("seat@example.com", kind, login=False)) == "done"
    _of_org_before(account, account.own(None, kind, login=False))
    # an own one without a login lies before the live one of the same account, whose second login still stays
    out = account.own("seat@example.com", kind, login=False)
    live, twin = account.own("Seat@example.com", kind), account.own("SEAT@example.com", kind)
    assert not {"same_account_as", "not_compared"} & set(planned(live))
    by_domain = orgsubs.transfer(account, _domain_args(account, dry_run=True), None)  # type: ignore[arg-type]
    same = {item["id"]: item.get("same_account_as") for item in by_domain["subscriptions"]}
    assert (same, "not_compared" in by_domain) == ({out: None, live: None, twin: live}, False)
    moved = orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    assert {item["id"]: item["state"] for item in moved["moved"]} == {out: "done", live: "done"}
    assert {item["id"]: item["same_account_as"] for item in moved["left_out"]} == {twin: live}
    # nor is an own one without a login kept back by the live one the organization holds now; one that names no account
    # stays for that reason alone (ADR-1892 section 6e)
    for email, state in (("seat@example.com", "done"), (None, "failed")):
        late = account.own(email, kind, login=False)
        assert not {"same_account_as", "not_compared"} & set(planned(late))
        assert move(late) == state


def test_a_transfer_by_domain_leaves_out_a_login_whose_renewal_is_due(account: Account) -> None:
    """A match of either provider whose renewal is due stays with the time after which it moves, instead of stopping the
    job, and the others move; a login without a refresh token is never renewed and moves."""
    if account.hub.older:
        return
    _with_key(account)
    soon = _expiry(orgsubs.RENEW_BEFORE_S + 60)
    renewed: Json = {"refresh_token": "r1"}
    due, ready, kept = set(), set(), set()
    for kind in (KIND, PROGRAM):
        due.add(account.own("due@example.com", kind, expires_at=soon, **renewed))
        ready.add(account.own("ready@example.com", kind, expires_at=_expiry(6 * 3600), **renewed))
        kept.add(account.own("kept@example.com", kind, expires_at=soon))
    planned = orgsubs.transfer(account, _domain_args(account, dry_run=True), None)  # type: ignore[arg-type]
    assert {item["id"]: item.get("renewal_due") for item in planned["subscriptions"]} == {
        **dict.fromkeys(due, True),
        **dict.fromkeys(ready | kept),
    }
    moved = orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    assert {item["id"]: item["state"] for item in moved["moved"]} == dict.fromkeys(ready | kept, "done")
    left = {item["id"]: (item["reason"], isinstance(item["retry_after"], str)) for item in moved["left_out"]}
    assert left == dict.fromkeys(due, ("renewal_due", True))
    assert _own_ids(account) == due


def test_a_transfer_by_domain_of_more_than_one_job_holds_names_every_job(account: Account) -> None:
    """A person may hold 200 subscriptions of each provider, a job takes 200 of both together: the matches move in
    jobs of at most that many, `transfers` names each, and `--back --job` takes any of them."""
    if account.hub.older:
        return  # it names no further record of the second provider
    _with_key(account)
    ids = {account.own(f"{kind}-{n}@example.com", kind) for kind in (KIND, PROGRAM) for n in range(120)}
    moved = orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    jobs = [transfer["id"] for transfer in moved["transfers"]]
    assert jobs == list(account.hub.jobs)
    assert [len(account.hub.jobs[job]["items"]) for job in jobs] == [200, 40]
    assert moved["transfer"] == moved["transfers"][0]
    assert {item["id"]: item["state"] for item in moved["moved"]} == dict.fromkeys(ids, "done")
    assert {item["subscription_id"] for item in moved["items"]} == ids
    assert _own_ids(account) == set()
    last = {item["subscription_id"] for item in account.hub.jobs[jobs[1]]["items"]}
    back = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=jobs[1], back=True)
    orgsubs.transfer(account, back, None)  # type: ignore[arg-type]
    # the first one of the second provider back at a person without an own login becomes the primary one
    own = account.hub.own_program
    assert _own_ids(account) | ({own["header"]["id"]} if own is not None else set()) == last


def test_a_stopped_transfer_of_several_jobs_goes_on(account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failure names its job and the ones before it; `--job` ends that job, and the same command moves the rest."""
    monkeypatch.setattr(orgsubs, "JOB_MAX", 2)
    _with_key(account)
    ids = sorted(account.own(f"{n}@example.com") for n in range(5))
    account.hub.fail_item = ids[2]  # the first item of the second job of three
    with pytest.raises(PlatformError) as stopped:
        orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    first, second = account.hub.jobs
    assert (stopped.value.fields["transfer_id"], stopped.value.fields["transfers"]) == (second, [first])
    assert _own_ids(account) == set(ids[2:])
    resumed = orgsubs.transfer(account, _resume_args(account, second), None)  # type: ignore[arg-type]
    assert ([item["id"] for item in resumed["moved"]], "transfers" in resumed) == (ids[2:4], False)
    rest = orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    assert ([item["id"] for item in rest["moved"]], "transfers" in rest) == (ids[4:], False)
    # a failure of the first job names no other one
    again = account.own("again@example.com")
    account.hub.fail_item = again
    with pytest.raises(PlatformError) as alone:
        orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    assert "transfer_id" in alone.value.fields
    assert "transfers" not in alone.value.fields


@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_a_subscription_set_to_measure_only_serves_nobody_at_the_organization(account: Account, kind: str) -> None:
    """`use --measure` seals the empty use, which a move to the organization and back keeps, for both providers: only
    a record without any use serves the organization it moves to. Back at a person without a login of the own sessions
    it does not become that login, which its sealed use would refuse: the item names no use, so it stays a further
    one."""
    if account.hub.older and kind == PROGRAM:
        return
    _with_key(account)
    nobody = {"pool": False, "orgs": []}
    rid = account.own("seat@example.com", kind, use=nobody)
    orgsubs.transfer(account, _one_args(account, rid), None)  # type: ignore[arg-type]
    held = account.hub.program[rid] if kind == PROGRAM else account.hub.records[rid]
    assert (_open_org(account, held)["use"], account.hub.uses) == (nobody, {rid: nobody})
    orgsubs.transfer(account, _one_args(account, rid, back=True), None)  # type: ignore[arg-type]
    assert (_opened(account, rid, account.ck[1])["use"], account.hub.uses) == (nobody, {rid: None})
    assert (_own_ids(account), account.hub.own_program) == ({rid}, None)


def _started(account: Account, body: Json | None = None) -> tuple[str, str]:
    """A job towards the organization of the person's own program login, its item pending: (job, record ID)."""
    own = _own_program(account, body or _login())
    rid = own["header"]["id"]
    account.hub.own_program = own
    job = uuid7()
    account.hub.call(
        "POST",
        f"/v1/orgs/{account.org}/subscription-transfers",
        {"id": job, "direction": "to_org", "filter": "program", "subscriptions": [rid]},
    )
    return job, rid


def _resume_args(account: Account, job: str) -> SimpleNamespace:
    return SimpleNamespace(org=account.org, domain=None, dry_run=False, job=job, back=False, program=False)


def test_a_login_that_vanishes_or_changes_its_id_while_a_job_waits_ends_the_item_failed(account: Account) -> None:
    """`_open` during a resume: the person's record gone (another device deleted it) or replaced by a new
    login (another ID) - the item ends `failed` `not_found`; nothing else is moved."""
    _with_key(account)
    job, rid = _started(account)
    account.hub.own_program = _own_program(account, _login())  # a new login: another record ID
    assert orgsubs._move(account, account.org, job, rid, None) == {  # type: ignore[arg-type]
        "id": rid,
        "state": "failed",
        "reason": "not_found",
    }
    job, rid = _started(account)
    account.hub.own_program = None
    assert orgsubs._move(account, account.org, job, rid, None)["reason"] == "not_found"  # type: ignore[arg-type]
    assert account.hub.program == {}


def test_a_failure_of_an_item_that_moved_meanwhile_reports_it_done(account: Account) -> None:
    """Review 2 of #2266 at 9974eb5: the record does not open for the caller any more, and the hub answers the item's
    failure `done` - an earlier write moved it (`orgowned.fail_item`): the tool reports it done, with no failure
    reason, as the hub holds it."""
    _with_key(account)
    job, rid = _started(account)
    account.hub.own_program = _own_program(account, _login())  # the record no longer opens for this item
    account.hub.moved_meanwhile = rid
    assert orgsubs._move(account, account.org, job, rid, None) == {"id": rid, "state": "done"}  # type: ignore[arg-type]
    [item] = account.hub.jobs[job]["items"]
    assert (item["state"], item["reason"]) == ("done", None)


@each_further_kind
def test_a_late_failure_never_hides_that_another_transfer_moved_the_record(
    account: Account, subscription_kind: str
) -> None:
    """Review 2 of #4274: nobody names the account of the record here, and another transfer moved it before this one
    reports that. The hub answers its item `done`, and so does the command, also when only the job's final read says
    it."""
    _with_key(account)
    account.hub.own_program = _own_program(account, _login())
    rid, job = account.own(None, subscription_kind), uuid7()
    start = {"id": job, "direction": "to_org", "filter": "", "subscriptions": [rid]}
    account.hub.call("POST", f"/v1/orgs/{account.org}/subscription-transfers", start)
    account.hub.moved_meanwhile = rid
    resumed = orgsubs.transfer(account, _resume_args(account, job), None)  # type: ignore[arg-type]
    done = {"id": rid, "provider": None, "state": "done"}
    assert resumed["moved"] == [done]
    late = {"id": rid, "state": "failed", "reason": "address_unknown"}
    assert orgsubs._stored([late], resumed["items"]) == [done]


@pytest.mark.parametrize("earlier", ["released", "decrypt_failed"])
def test_a_late_failure_of_an_item_that_failed_meanwhile_reports_the_stored_reason(
    account: Account, earlier: str
) -> None:
    """Review 2 of #2266 at 7b4bf2a0, finding 10: the item is pending when the resume lists it, then another request
    ends it `failed` - a new start releases it (`released`) or an earlier resume recorded another error - before this
    resume's late `PUT {failed}` with its own error (`not_found`: the login changed its ID). The hub leaves the item as
    it is (`orgowned.fail_item`), and the tool reports the stored reason in `moved` as in `items`, never its own."""
    _with_key(account)
    job, rid = _started(account)
    account.hub.own_program = _own_program(account, _login())  # another record ID: the local error is `not_found`
    account.hub.failed_meanwhile = (rid, earlier)
    caller: Any = account
    resumed = orgsubs.transfer(caller, _resume_args(account, job), cast(Any, None))
    # an older hub's items name no provider: null, never a guess
    assert resumed["moved"] == [{"id": rid, "provider": None, "state": "failed", "reason": earlier}]
    [item] = resumed["items"]
    assert (item["state"], item["reason"], item["provider"]) == ("failed", earlier, None)


@pytest.mark.parametrize("named", ["openai", None])
def test_every_moved_subscription_names_the_provider_of_the_hubs_item(account: Account, named: str | None) -> None:
    """ADR-1882 as amended on 2026-12-27: `moved` names the `provider` of each entry as the job's items do. A resume of
    the finished job, which moves nothing, still names it in `items`: null from an older hub, which sends none."""
    _with_key(account)
    job, rid = _started(account)
    if named is not None:
        [item] = account.hub.jobs[job]["items"]
        item["provider"] = named
    resumed = orgsubs.transfer(account, _resume_args(account, job), None)  # type: ignore[arg-type]
    assert [(entry["id"], entry["provider"], entry["state"]) for entry in resumed["moved"]] == [(rid, named, "done")]
    again = orgsubs.transfer(account, _resume_args(account, job), None)  # type: ignore[arg-type]
    assert again["moved"] == []
    assert [(entry["subscription_id"], entry["provider"]) for entry in again["items"]] == [(rid, named)]


@pytest.mark.parametrize(
    ("lost", "code"),
    [
        (PlatformError("hub_unreachable"), "hub_unreachable"),  # the answer was lost
        (PlatformError("hub_timeout"), "hub_timeout"),  # the answer did not come in time
        (PlatformError("hub_refused", status=200), "hub_refused"),  # the answer did not verify (no `hub_error`)
    ],
)
def test_a_start_whose_answer_was_lost_names_the_attempted_job_on_both_ways(
    account: Account, lost: PlatformError, code: str
) -> None:
    """Review 2 of #2266 at 9974eb5: the hub stored the job but its answer was lost (or did not verify): the failure
    names the attempted `transfer_id` with `transfer_unconfirmed`, whose next step looks it up with `--job` without
    claiming it exists; `--job` then moves the one record - forward and on the way back. A verified refusal of the
    start stays as the hub gave it, with no job named."""
    _with_key(account)
    own = _own_program(account, _login())
    rid = own["header"]["id"]
    account.hub.own_program = own
    account.hub.lose_start = lost
    with pytest.raises(PlatformError) as forward:
        orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    job = str(forward.value.fields["transfer_id"])
    assert (forward.value.code, forward.value.fields["reason"], list(account.hub.jobs)) == (
        code,
        "transfer_unconfirmed",
        [job],
    )
    assert "--job <transfer_id>" in str(forward.value.to_json()["next"])
    assert "not_found" in str(forward.value.to_json()["next"])
    moved = orgsubs.transfer(account, _resume_args(account, job), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in moved["moved"]] == [(rid, "done")]
    account.hub.lose_start = PlatformError(lost.code, **lost.fields)
    with pytest.raises(PlatformError) as backward:
        orgsubs.transfer(account, _program_args(account, program=False, back=True, job=job), None)  # type: ignore[arg-type]
    back = str(backward.value.fields["transfer_id"])
    assert (backward.value.fields["reason"], account.hub.jobs[back]["transfer"]["direction"]) == (
        "transfer_unconfirmed",
        "to_user",
    )
    returned = orgsubs.transfer(account, _resume_args(account, back), None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in returned["moved"]] == [(rid, "done")]
    assert (_held(account) is not None, account.hub.program) == (True, {})
    # a verified refusal of a start: no job named
    account.hub.lose_start = PlatformError("hub_refused", hub_error="forbidden", status=403)
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, _program_args(account), None)  # type: ignore[arg-type]
    assert "transfer_id" not in refused.value.fields
    assert refused.value.fields.get("reason") != "transfer_unconfirmed"


def test_a_renewal_that_becomes_due_after_the_job_started_names_the_job_to_go_on_with(account: Account) -> None:
    """Review 2 of #2227: the renewal becomes due between the start and the item (forward), or before the item of the
    way back: the item stays pending, and the answer's next step names `--job <transfer_id>` of exactly that job, not
    a new forward transfer (which the hub would refuse `duplicate`)."""
    _with_key(account)
    job, rid = _started(account, _login(expires_in=orgsubs.RENEW_BEFORE_S + 60))
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(account, _resume_args(account, job), None)  # type: ignore[arg-type]
    shown = refused.value.to_json()
    assert (shown["reason"], shown["transfer_id"]) == ("renewal_due_job", job)
    assert "--job <transfer_id>" in str(shown["next"])
    assert "--program`" not in str(shown["next"])
    [item] = account.hub.jobs[job]["items"]
    assert item["state"] == "pending"
    # the renewal happened: the move goes on with the job and moves the login
    account.hub.own_program = _own_program(account, _login("r2"), version=2, rid=rid)
    moved = orgsubs.transfer(account, _resume_args(account, job), None)  # type: ignore[arg-type]
    assert [(entry["id"], entry["state"]) for entry in moved["moved"]] == [(rid, "done")]
    # the way back with a renewal due: the back job's item stays pending, the next step names that job
    version = int(account.hub.program[rid]["header"]["version"]) + 1
    fields = new_header(id=rid, owner=account.org, kind=PROGRAM, version=version, epoch=1, author=account.actor, ts=TS)
    near = body_json(_login("r3", expires_in=orgsubs.RENEW_BEFORE_S + 60))
    account.hub.program[rid] = seal_credential(account.ok[1], fields, near, account.signer.sig)
    account.hub.program_rows = [{"kind": PROGRAM, "record": account.hub.program[rid]}]
    back = _program_args(account, program=False, back=True, job=job)
    with pytest.raises(PlatformError) as stopped:
        orgsubs.transfer(account, back, None)  # type: ignore[arg-type]
    answer = stopped.value.to_json()
    assert answer["reason"] == "renewal_due_job"
    assert answer["transfer_id"] != job  # the back job, which `--job` resumes
    assert account.hub.jobs[str(answer["transfer_id"])]["transfer"]["direction"] == "to_user"


def test_a_second_version_conflict_is_passed_on(account: Account) -> None:
    """A renewal during the move is sealed again once (`_move`); a second `version_conflict` in a row is passed on, the
    item stays pending for `--job`."""
    _with_key(account)
    job, rid = _started(account)

    def renew(stored: Json) -> Json:
        return _own_program(account, _login("rn"), version=int(stored["header"]["version"]) + 1, rid=rid)

    account.hub.renewal, account.hub.renewals = renew, 2
    with pytest.raises(PlatformError) as refused:
        orgsubs._move(account, account.org, job, rid, None)  # type: ignore[arg-type]
    assert refused.value.fields["hub_error"] == "version_conflict"
    assert account.hub.jobs[job]["items"][0]["state"] == "pending"


def test_a_second_version_conflict_of_a_further_subscription_is_passed_on(account: Account) -> None:
    """A further subscription is sealed again once too; the second `version_conflict` in a row is passed on (its job
    goes on with `--job`)."""
    _with_key(account)
    rid = account.own("seat@example.com")
    job = uuid7()
    account.hub.call(
        "POST",
        f"/v1/orgs/{account.org}/subscription-transfers",
        {"id": job, "direction": "to_org", "filter": "", "subscriptions": [rid]},
    )
    account.hub.conflicts = [rid, rid, rid]
    with pytest.raises(PlatformError) as refused:
        orgsubs._move(account, account.org, job, rid, None)  # type: ignore[arg-type]
    assert refused.value.fields["hub_error"] == "version_conflict"
    assert account.hub.jobs[job]["items"][0]["state"] == "pending"
    assert orgsubs._move(account, account.org, job, rid, None)["state"] == "done"  # type: ignore[arg-type]


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("kind", [KIND, PROGRAM])
def test_a_record_created_again_under_the_id_is_never_moved(
    account: Account, monkeypatch: pytest.MonkeyPatch, kind: str, version: int
) -> None:
    """Review 2 of #4243, finding 2: between the read of a record and its write it is deleted and created again under
    its ID for another account, at the same or a higher version. The new one stays the person's, its item ends `failed`
    so that no later `--job` moves it, and the other record moves."""
    if account.hub.older and kind == PROGRAM:
        return  # a hub before the one list names no further record of the second provider
    _with_key(account)
    hub = account.hub
    first, second = account.own("first@example.com", kind), account.own("second@example.com", kind)
    fields = new_header(
        id=first, owner=account.user_id, kind=kind, version=version, epoch=1, author=account.actor, ts=TS
    )
    login = {"email": "other@example.com", "kind": "oauth_login", "name": "Other", "token": "other"}
    again = seal_credential(account.ck[1], fields, body_json(login), account.signer.sig)
    held = hub.further if kind == PROGRAM else hub.records
    write = hub._item

    def replaced(path: str, body: Json) -> Json:
        if path.endswith(first) and "record" in body:
            held[first] = again
            raise PlatformError("hub_refused", hub_error="version_conflict")
        return write(path, body)

    monkeypatch.setattr(hub, "_item", replaced)
    moved = orgsubs.transfer(account, _domain_args(account), None)  # type: ignore[arg-type]
    assert {item["id"]: (item["state"], item.get("reason")) for item in moved["moved"]} == {
        first: ("failed", "subscription_replaced"),
        second: ("done", None),
    }
    assert (held[first], _own_ids(account)) == (again, {first})
    [job] = hub.jobs
    resumed = orgsubs.transfer(account, _resume_args(account, job), None)  # type: ignore[arg-type]
    assert (resumed["moved"], held[first]) == ([], again)


def test_an_organization_record_that_does_not_open_ends_the_way_back_failed(account: Account) -> None:
    """`_open` on the way back: a record of the organization with a header of another owner is
    `header_invalid`, and none of the kind any more is `not_found`; each ends the item `failed`."""
    _with_key(account)
    job, rid = _started(account)
    orgsubs.transfer(account, _resume_args(account, job), None)  # type: ignore[arg-type]
    account.hub.program_rows = [{"kind": PROGRAM, "record": _program(account, owner=v.pid("bob"), rid=rid)}]
    back = uuid7()
    account.hub.call(
        "POST",
        f"/v1/orgs/{account.org}/subscription-transfers",
        {"id": back, "direction": "to_user", "filter": f"back={job}", "subscriptions": [rid]},
    )
    assert orgsubs._move(account, account.org, back, rid, account.user_id)["reason"] == "header_invalid"  # type: ignore[arg-type]
    account.hub.program_rows = []
    assert orgsubs._move(account, account.org, back, rid, account.user_id)["reason"] == "not_found"  # type: ignore[arg-type]
