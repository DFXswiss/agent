"""ADR-1892, the agent tool's side: `subscriptions org`, `subscriptions transfer` (to the organization, interrupted
and resumed, back) and `subscriptions org-rotate`, against a small in-memory hub that keeps the records as sealed and
checks what the hub checks for them (owner, version, epoch). The keys are real: a record moved to the organization
opens with the organization's key only, a rotated record with the new epoch only."""

from __future__ import annotations

import json
import secrets
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import orgsubs
from agent_platform.errors import PlatformError
from agent_runner.crypto.credential import new_header, open_credential, seal_credential
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.verify import VerifiedLog, verify_log

Json = dict[str, Any]
KIND = "claude_subscription"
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


class Hub:
    """The routes the commands call, with the records as the hub keeps them."""

    def __init__(self, org: str, user: str) -> None:
        self.org, self.user = org, user
        self.records: dict[str, Json] = {}
        self.owners: dict[str, str] = {}
        self.jobs: dict[str, Json] = {}
        self.org_epoch = 0
        self.calls: list[tuple[str, str]] = []
        self.fail_item: str | None = None
        self.company: dict[str, Json] = {}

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

    def call(self, method: str, path: str, body: Any = None) -> Json:  # noqa: PLR0911 - one answer per route
        self.calls.append((method, path))
        base = f"/v1/orgs/{self.org}"
        if (method, path) == ("GET", "/v1/me/subscriptions"):
            return {"subscriptions": [self._meta(rid) for rid, owner in self.owners.items() if owner == self.user]}
        if (method, path) == ("GET", f"{base}/subscriptions"):
            rows = [self._meta(rid) for rid, owner in self.owners.items() if owner == self.org]
            return {"subscriptions": rows, "rotation_due": False}
        if method == "GET" and path.startswith("/v1/subscriptions/"):
            rid = path.rsplit("/", 1)[1]
            if rid not in self.records:
                raise PlatformError("hub_refused", hub_error="not_found")
            return {"owner_id": self.owners[rid], "primary": False, "record": self.records[rid]}
        if (method, path) == ("POST", f"{base}/subscription-transfers"):
            source, target = (self.user, self.org) if body["direction"] == "to_org" else (self.org, self.user)
            items = [
                {"subscription_id": rid, "from_owner": source, "to_owner": target, "state": "pending", "reason": None}
                for rid in body["subscriptions"]
            ]
            self.jobs[body["id"]] = {"transfer": {**body, "started_by": self.user}, "items": items}
            return self.jobs[body["id"]]
        if method == "GET" and path.startswith(f"{base}/subscription-transfers/"):
            return self.jobs[path.rsplit("/", 1)[1]]
        if method == "PUT" and "/items/" in path:
            return self._item(path, body)
        if (method, path) == ("GET", "/v1/me/github-identities"):
            return {"identities": [self._identity(rid) for rid in self.company], "defaults": [], "choices": []}
        if method == "GET" and path.startswith("/v1/github-identities/"):
            rid = path.rsplit("/", 1)[1]
            return {"owner_id": self.org, "owner_kind": "org", "primary": False, "record": self.company[rid]}
        if (method, path) == ("POST", f"{base}/credentials/rotate"):
            assert body["epoch"] == self.org_epoch + 1
            for record in body["records"]:
                found = self.company if record["header"]["kind"] == "github" else self.records
                found[record["header"]["id"]] = record
            self.org_epoch = body["epoch"]
            return {"epoch": body["epoch"], "records": len(body["records"])}
        raise AssertionError((method, path))

    def _meta(self, rid: str) -> Json:
        header = self.records[rid]["header"]
        return {
            "id": rid,
            "owner_id": self.owners[rid],
            "created_at": TS,
            "updated_at": TS,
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
            item.update(state="failed", reason=body["failed"])
            return {"state": "failed"}
        header = body["record"]["header"]
        assert (header["owner"], header["version"]) == (item["to_owner"], body["expected_version"] + 1)
        self.records[rid], self.owners[rid] = body["record"], item["to_owner"]
        item["state"] = "done"
        return {"state": "done", "version": header["version"]}


class Account:
    """The parts of `agent_platform.account.Account` the commands use; `alice` is the user and actor."""

    rotated: bytes = b""

    def __init__(self) -> None:
        self.log = _log()
        self.org = self.log.state.org
        self.user_id = self.actor = v.pid("alice")
        self.signer = v.identity("alice")
        self.hub = Hub(self.org, self.user_id)
        self.ck = {1: secrets.token_bytes(32)}
        self.ok: dict[int, bytes] = {}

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
        # the hub stored the new epoch with a wrap for the caller: the test hands it over as a client would read it
        self.ok[self.hub.org_epoch] = self.rotated

    def own(self, email: str) -> str:
        """An own further subscription with `email` (and its own mailbox), sealed under the user's `CK`."""
        rid = uuid7()
        body: Json = {"email": email, "kind": "oauth_login", "name": email.split("@", maxsplit=1)[0], "token": "t"}
        body["mailbox"] = {"imap_host": "h", "imap_port": 993, "imap_user": "u", "imap_password": "p", "email": email}
        fields = new_header(id=rid, owner=self.user_id, kind=KIND, version=1, epoch=1, author=self.actor, ts=TS)
        self.hub.records[rid] = seal_credential(self.ck[1], fields, body_json(body), self.signer.sig)
        self.hub.owners[rid] = self.user_id
        return rid


@pytest.fixture
def account(monkeypatch: pytest.MonkeyPatch) -> Account:
    found = Account()
    real_token = secrets.token_bytes

    def token(size: int) -> bytes:
        # the new key the tool draws for the organization: kept, so `refresh_wraps` hands it back as the hub's wrap
        made = real_token(size)
        found.rotated = made
        return made

    monkeypatch.setattr("agent_platform.orgsubs.secrets.token_bytes", token)
    return found


def _opened(account: Account, rid: str, key: bytes) -> Json:
    return dict(json.loads(open_credential(key, account.hub.records[rid], account.signer.sig_public())))


def test_a_transfer_moves_the_own_subscriptions_of_the_domain_and_back(account: Account) -> None:
    dfx, other = account.own("seat@example.com"), account.own("seat@elsewhere.org")
    args = SimpleNamespace(org=account.org, domain="@Example.com", dry_run=True, job=None, back=False)
    planned = orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    assert [item["id"] for item in planned["subscriptions"]] == [dfx]
    assert planned["dry_run"] is True
    assert account.hub.jobs == {}
    # the organization has no key yet: the first admin makes epoch 1 (no record), then the records move
    args.dry_run = False
    moved = orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in moved["moved"]] == [(dfx, "done")]
    assert account.hub.owners == {dfx: account.org, other: account.user_id}
    assert _opened(account, dfx, account.ok[1])["mailbox"]["imap_password"] == "p"
    listed = orgsubs.org_list(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    assert [(row["id"], row["email"], row["status"], row["own_mailbox"]) for row in listed["subscriptions"]] == [
        (dfx, "seat@example.com", "logged_in", True)
    ]
    # back: the record comes back under the user's own key
    back = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=moved["transfer"]["id"], back=True)
    returned = orgsubs.transfer(account, back, None)  # type: ignore[arg-type]
    assert [(item["id"], item["state"]) for item in returned["moved"]] == [(dfx, "done")]
    assert account.hub.owners[dfx] == account.user_id
    assert _opened(account, dfx, account.ck[1])["email"] == "seat@example.com"


def test_an_interrupted_transfer_goes_on_with_its_pending_items(account: Account) -> None:
    first, second = account.own("a@example.com"), account.own("b@example.com")
    account.ok = {1: secrets.token_bytes(32)}
    account.hub.org_epoch = 1
    account.hub.fail_item = sorted([first, second])[0]
    args = SimpleNamespace(org=account.org, domain="example.com", dry_run=False, job=None, back=False)
    with pytest.raises(PlatformError):
        orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    [job] = account.hub.jobs
    resume = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=job, back=False)
    resumed = orgsubs.transfer(account, resume, None)  # type: ignore[arg-type]
    assert {item["state"] for item in resumed["items"]} == {"done"}
    assert set(account.hub.owners.values()) == {account.org}


def test_a_record_that_does_not_open_is_named_and_its_item_ends_failed(account: Account) -> None:
    rid = account.own("c@example.com")
    account.ck = {1: secrets.token_bytes(32)}  # the record no longer opens with the user's key
    args = SimpleNamespace(org=account.org, domain="example.com", dry_run=False, job=None, back=False)
    found = orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    assert found["subscriptions"] == [{"id": rid, "unverifiable": "decrypt_failed"}]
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
    assert rotated == {"org_id": account.org, "epoch": 2, "records": 2}
    header = account.hub.records[rid]["header"]
    assert (header["epoch"], header["version"]) == (2, 3)
    assert _opened(account, rid, account.ok[2])["email"] == "d@example.com"
    sealed = account.hub.company[company]
    assert (sealed["header"]["epoch"], sealed["header"]["version"]) == (2, 2)
    assert json.loads(open_credential(account.ok[2], sealed, account.signer.sig_public())) == {"login": "acme"}


def test_refused_arguments_and_a_missing_key(account: Account) -> None:
    for domain in ("", "a b", "x@y"):
        args = SimpleNamespace(org=account.org, domain=domain, dry_run=True, job=None, back=False)
        with pytest.raises(PlatformError):
            orgsubs.transfer(account, args, None)  # type: ignore[arg-type]
    neither = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=None, back=False)
    with pytest.raises(PlatformError):
        orgsubs.transfer(account, neither, None)  # type: ignore[arg-type]
    back_without_job = SimpleNamespace(org=account.org, domain=None, dry_run=False, job=None, back=True)
    with pytest.raises(PlatformError):
        orgsubs.transfer(account, back_without_job, None)  # type: ignore[arg-type]
    with pytest.raises(PlatformError):
        orgsubs.org_rotate(account, SimpleNamespace(org=account.org), None)  # type: ignore[arg-type]
    by_domain = SimpleNamespace(org=account.org, domain="example.com", dry_run=False, job=None, back=False)
    nothing = orgsubs.transfer(account, by_domain, None)  # type: ignore[arg-type]
    assert nothing["subscriptions"] == []
    assert account.hub.jobs == {}
