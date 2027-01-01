"""Helpers of the suites of a person's acts on GitHub (ADR-3726): a person with a named GitHub account and the right the
hub read for it, a pull request as the reader and the mirror keep it, the routes and a central executor."""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

from psycopg.types.json import Jsonb

from agent_hub.automerge.hubfacts import GITHUB_MERGE
from agent_hub.crypto import agent as agent_format
from agent_hub.db.pool import transaction
from agent_hub.merging import requests
from agent_hub.personacts import offers, settle
from agent_hub.personacts.store import KIND
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.credentials.support import Desk as Sealer
from tests.platform.hub.merging.support import HEAD, repo_id
from tests.platform.hub.merging.support import pull as kept_pull
from tests.platform.hub.model_credentials.test_store import executor as central_executor
from tests.platform.hub.orgs.support import Actor


def settled_meanwhile(monkeypatch: Any, hub: Any) -> list[int]:
    """Interleave the two transactions of a rollout and the settlement (follow-up of #4452, point 1): the next release
    approvals of the person, right after their unlocked read whether the waiting request gives way
    (`merging.requests.gives_way`), let the settlement of the persons' acts run in a transaction of its own and commit
    (`personacts.settle.settle`), as its job would at that very moment. How many requests each of those settlements
    ended, in their order."""
    ended: list[int] = []
    original = requests.gives_way

    def gives_way(connection: Any, merge_request: Any) -> bool:
        found = original(connection, merge_request)
        with transaction(hub.pool) as other:
            ended.append(settle.settle(other, hub.clock()))
        return found

    monkeypatch.setattr(requests, "gives_way", gives_way)
    return ended


REPO, KEPT = "DFXswiss/services", "dfxswiss/services"
GITHUB = {KEPT: 5001, "dfxswiss/agent": 5002}
"""GitHub's repository IDs of the kept repositories."""
ACCOUNT, AUTHOR = 101, 202
NUMBER = 41


def mirrored(
    checkpoints: Checkpoints,
    number: int,
    *,
    name: str = KEPT,
    head: str = HEAD,
    base: str = "develop",
    merge_sha: str | None = None,
) -> None:
    """The pull request as the mirror keeps it, by the account `AUTHOR`; merged as `merge_sha` when that is given."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_repo SET github_id = %s WHERE full_name = %s", GITHUB[name], name)
    state = "open" if merge_sha is None else "closed"
    desk.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha,"
        " head_repository_id, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_digest, fact_digest, as_of, written_at, source, author_id, merge_sha) VALUES (%s, 'dfxswiss', %s, %s,"
        " %s, %s, false, 'feature', %s, %s, %s, %s, '{}', '{}', now(), false, '{}', sha256('a'), sha256('b'), now(),"
        " now(), 'read', %s, %s) ON CONFLICT (id, owner) DO UPDATE SET state = EXCLUDED.state,"
        " merged = EXCLUDED.merged, merge_sha = EXCLUDED.merge_sha",
        GITHUB[name] * 10_000 + number,
        GITHUB[name],
        number,
        state,
        merge_sha is not None,
        head,
        GITHUB[name],
        base,
        "d" * 40,
        AUTHOR,
        merge_sha,
    )


def connect(sealer: Sealer, person: Actor, *, version: int = 1, record_id: str | None = None) -> Any:
    """The person's browser stores their `github` record (`version` of `record_id`, else of a new one); the record."""
    if (person.id, 1) not in sealer.keys:
        sealer.ck(person, 1)
    record = sealer.record(person, version=version, record_id=record_id)
    sent = sealer.put(person, record, version - 1)
    assert sent.status_code == 200, sent.text
    return record


def named(checkpoints: Checkpoints, user: str, account: int = ACCOUNT, *, confirmed: bool = False) -> None:
    """The person's client named `account`; with `confirmed` GitHub named it to an executor for the token of the record
    the person has connected now (`connect`)."""
    now = checkpoints.outbox.hub.clock()
    desk = checkpoints.outbox.desk
    present = "SELECT id, sig FROM hub.credential WHERE owner_id = %s AND kind = 'github' AND is_primary"
    record, signature = desk.rows(present, user)[0] if confirmed else (None, None)
    desk.execute(
        "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at, proof_account, proof_record,"
        " proof_sig) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (user_id) DO UPDATE SET"
        " account_id = EXCLUDED.account_id, confirmed_at = EXCLUDED.confirmed_at,"
        " proof_account = EXCLUDED.proof_account, proof_record = EXCLUDED.proof_record,"
        " proof_sig = EXCLUDED.proof_sig",
        user,
        account,
        now,
        now if confirmed else None,
        account if confirmed else None,
        record,
        signature,
    )


def right(checkpoints: Checkpoints, role: str, account: int = ACCOUNT, *, name: str = KEPT, at: Any = None) -> None:
    """The role GitHub gives `account` in the repository, read `at` (now)."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.github_right (repo_id, account_id, org_id, role, read_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (repo_id, account_id) DO UPDATE SET role = EXCLUDED.role, read_at = EXCLUDED.read_at,"
        " expired_at = NULL",
        repo_id(checkpoints, name=name),
        account,
        checkpoints.outbox.desk.org,
        role,
        at or checkpoints.outbox.hub.clock(),
    )


def conditions_of(checkpoints: Checkpoints, blockers: Sequence[str], *, state: str | None = "clean") -> None:
    """What the hub keeps of the head of `NUMBER`: the platform's own conditions and GitHub's word on the merge."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    repo = repo_id(checkpoints, name=KEPT)
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, %s) ON CONFLICT (repo_id, number) DO UPDATE"
        " SET facts = EXCLUDED.facts",
        repo,
        NUMBER,
        desk.org,
        HEAD,
        Jsonb({} if state is None else {GITHUB_MERGE: {"mergeable": state == "clean", "state": state}}),
        now,
        now,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, verdict, blockers, rule_version,"
        " assessed_at) VALUES (%s, %s, %s, %s, 'blocked', %s, 'v1', %s) ON CONFLICT (repo_id, number) DO UPDATE"
        " SET blockers = EXCLUDED.blockers",
        repo,
        NUMBER,
        desk.org,
        HEAD,
        list(blockers),
        now,
    )


def worked_out(hub: Any) -> None:
    """The jobs that work out what the pages show ran once (KONZEPT E-101)."""
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=hub.config)
    settle.collect(context)
    offers.run_job(context)


def renewal(hub: Any, person: Actor, agent_id: str) -> dict[str, str]:
    """The renewal of the full access of an agent as its person's client signs it (ADR-4880)."""
    with hub.pool.connection() as connection:
        found = connection.execute("SELECT gen, sig_pub FROM hub.agent WHERE id = %s", (agent_id,)).fetchone()
    return agent_format.sign_fresh(
        person.identity.sig,
        agent_id=agent_id,
        agent_sig=bytes(found[1]),
        gen=found[0],
        issued_at=hub.clock(),
        user_id=person.id,
    )


def renew(hub: Any, person: Actor, agent_id: str) -> None:
    """The person's client renews the full access of their agent (ADR-4880)."""
    sent = person.browser.put(f"/v1/me/agents/{agent_id}/renewal", json=renewal(hub, person, agent_id))
    assert sent.status_code == 200, sent.text


class Acts:
    """The scene's writer with a connected account of role `write` in `REPO`, which GitHub named for their record
    (`record`, the one the executor opens), its open pull request `NUMBER` with no condition, and a central executor
    that carries out acts (`device`). `sealer`: the desk that holds the scene's credential keys already."""

    announced = ("central.requests", KIND)

    def __init__(self, checkpoints: Checkpoints, *, role: str | None = "write", sealer: Sealer | None = None) -> None:
        self.checkpoints = checkpoints
        self.desk, self.hub = checkpoints.outbox.desk, checkpoints.outbox.hub
        self.org = str(self.desk.org)
        self.writer = checkpoints.scene.writer
        self.sealer = sealer or Sealer(checkpoints.scene.world, checkpoints.outbox.fleet, checkpoints.scene)
        self.device = central_executor(self.sealer)
        self.announce([*self.announced])
        self.task = kept_pull(checkpoints, NUMBER, name=KEPT)
        self.set_pull(node_id="PR_node1")
        mirrored(checkpoints, NUMBER)
        conditions_of(checkpoints, ())
        self.record = connect(self.sealer, self.writer)
        if role is not None:
            named(checkpoints, self.writer.id, confirmed=True)
            right(checkpoints, role)

    @property
    def path(self) -> str:
        return f"/v1/orgs/{self.org}/person-acts"

    def announce(self, features: list[str]) -> None:
        self.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", features, self.device.id)

    def set_pull(self, **values: Any) -> None:
        for column, value in values.items():
            self.desk.execute(
                f"UPDATE hub.core_pull SET {column} = %s WHERE repo_id = %s AND number = %s",
                value,
                repo_id(self.checkpoints, name=KEPT),
                NUMBER,
            )

    def sealed(self, *, to: Actor | None = None, by: Actor | None = None, **header: Any) -> Any:
        return self.sealer.request(by or self.writer, to or self.device, KIND, **header)

    def page(self, actor: Any = None, *, fresh: bool = True, **query: Any) -> tuple[int, Any]:
        """The page after the next pass of the jobs; without `fresh` as they left it."""
        if fresh:
            worked_out(self.hub)
        browser = getattr(actor or self.writer, "browser", actor)
        return error(browser.get(self.path, params={"repo": REPO, "number": NUMBER, **query}))

    def shown(self, act: str, actor: Any = None) -> tuple[str | None, list[str]]:
        """What the page says of one act: its refusal and its conditions."""
        status, body = self.page(actor)
        assert status == 200, body
        [found] = [item for item in body["acts"] if item["act"] == act]
        return found["refusal"], found["conditions"]

    def ask(
        self, act: str = "merge", *over: str, actor: Any = None, sealed: Any = None, **body: Any
    ) -> tuple[int, Any]:
        """`POST …/person-acts`; `over` the conditions the person passes over."""
        sent: dict[str, Any] = {"act": act, "repo": REPO, "passed_over": list(over)}
        if act not in ("rerun", "dispatch"):
            sent |= {"number": NUMBER, "base": "develop", "head_sha": HEAD}
        if act == "merge":
            sent["method"] = "squash"
        sent["request"] = sealed or self.sealed()
        if body.get("request", sent["request"]) is None:  # an agent names the account the confirmation shows
            sent["account_id"] = ACCOUNT
        client = getattr(actor or self.writer, "browser", actor)
        return error(client.post(self.path, json={**sent, **body}))

    def ordered(self, act: str = "merge", *over: str, **body: Any) -> str:
        """An ordered act; the ID of its device request."""
        envelope = self.sealed()
        status, answer = self.ask(act, *over, sealed=envelope, **body)
        assert (status, answer["act"]["state"]) == (200, "waiting"), answer
        return str(envelope["header"]["id"])

    def may(
        self,
        request: str,
        account: int = ACCOUNT,
        device: Actor | None = None,
        *,
        record: Any = None,
        older: bool = False,
    ) -> tuple[int, Any]:
        """The executor's question whether it may write, with the account the record names it opened (`record`, else the
        writer's); an `older` executor names no record."""
        client = self.checkpoints.client(device or self.device)
        body = {"account_id": account} | ({} if older else {"record_sig": (record or self.record)["sig"]})
        return error(client.post(f"/v1/device/requests/{request}/person-act", json=body))

    def check(self, *, kind: str = "credential.check", device: Actor | None = None) -> str:
        """The writer asks a device to check their GitHub connection; the ID of the request."""
        envelope = self.sealer.request(self.writer, device or self.device, kind, body={"kind": "github"})
        sent = error(self.writer.browser.post("/v1/device-requests", json={"envelope": envelope}))
        assert sent[0] == 200, sent
        return str(envelope["header"]["id"])

    def prove(
        self, request: str, account: int = ACCOUNT, device: Actor | None = None, *, record: Any = None
    ) -> tuple[int, Any]:
        """The executor hands the hub the account GitHub named for the token of the writer's record, or of an earlier
        `record`."""
        client = self.checkpoints.client(device or self.device)
        body = {"account_id": account, "record_sig": (record or self.record)["sig"]}
        return error(client.post(f"/v1/device/requests/{request}/github-account", json=body))

    def disconnect(self) -> None:
        """The writer removes their GitHub connection."""
        sent = self.writer.browser.delete("/v1/me/credentials/github")
        assert sent.status_code == 200, sent.text

    def connect_again(self, *, version: int = 1) -> Any:
        """The writer stores another version of their record, or a new record after `disconnect`; the one before."""
        before = self.record
        kept = before["header"]["id"] if version > 1 else None
        self.record = connect(self.sealer, self.writer, version=version, record_id=kept)
        return before

    def answer(self, request: str, outcome: str | None, *, final: bool = True) -> tuple[int, Any]:
        client = self.checkpoints.client(self.device)
        assert client.get(f"/v1/device/requests/{request}").status_code == 200
        body: dict[str, Any] = {"envelope": self.sealer.response(self.device, self.writer, request, KIND, final=final)}
        if outcome is not None:
            body["outcome"] = outcome
        return error(client.post(f"/v1/device/requests/{request}/responses", json=body))

    def audit(self) -> list[tuple[Any, ...]]:
        """The `pr.person_act` rows: result, event, act, what was passed over, the role and the outcome."""
        found: list[tuple[Any, ...]] = self.desk.rows(
            "SELECT result, detail->>'event', detail->>'act', detail->>'passed_over', detail->>'role',"
            " detail->>'outcome' FROM hub.audit WHERE action = 'pr.person_act' ORDER BY seq"
        )
        return found


def reason(answer: tuple[int, Any]) -> tuple[int, str, Any]:
    """Status, error code and reason of a refusal."""
    status, body = answer
    return status, body["error"], (body.get("detail") or {}).get("reason")
