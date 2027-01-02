"""U-HUB-personacts (timing, ADR-3726, ADR-3819, ADR-1191): every request of a person's acts on GitHub and every
statement of its jobs stays within the maximum on every single call, in the hub's process on a real PostgreSQL: the
page's read, also of a release, the act itself, one act alone, the name of the account and the one GitHub named, the
central executor's question and its answer, the release page with what the person may do, the release approval that
carries the act, and the approval that rolls out a release merged on GitHub.

Volume: `ROWS` pull requests of the measured repository with their mirrored rows, `ROWS` acts of the organization, a
tenth of them on the measured pull request, each with its answered device request, `MEMBERS` members of the organization
with a named account and its right in every kept repository, `ROWS` accounts of other people, the connected record of
each of them, for which GitHub named the account, `ROWS` pull requests the person named outside the kept repositories
and `ROWS` used confirmations of an act. The page of the open confirmations is full of acts. Each kind of call is
measured `CALLS` times after `WARM`; what a call needs is set up outside the timer. The statements of the jobs are timed
one by one."""

from __future__ import annotations

import itertools
import time
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.http import limits
from agent_hub.personacts import outside, rights, settle
from agent_hub.personacts.store import KIND, RUN_UNREAD, SHOWN
from agent_hub.stepconfirm.person import LIST_LIMIT
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import local_client, repo_id
from tests.platform.hub.personacts.support import (
    ACCOUNT,
    GITHUB,
    KEPT,
    NUMBER,
    Acts,
    conditions_of,
    named,
    reached,
    worked_out,
)
from tests.platform.hub.personacts.test_release_own import AGENT, MERGED, Release
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.release.support import NUMBER as RELEASED
from tests.platform.hub.release.test_release_timing import CALLS, _measure
from tests.platform.hub.stepconfirm.test_step_confirmation import Person, required

ROWS, MEMBERS = 20_000, 1_000
FIRST = 10_000
"""The numbers of the seeded pull requests, and the accounts of the seeded members, begin here."""
VOLUME = f"""
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, %(repo)s, %(first)s + n, 'Pull ' || n, 'dev', false, 'open', 'develop', 'feature-' || n,
  repeat('b', 40), %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'reconcile'
  FROM generate_series(1, %(rows)s) n;
INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha, head_repository_id,
  base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches, text_digest, fact_digest, as_of,
  written_at, source, author_id)
SELECT 900000000 + n, 'dfxswiss', %(github)s, %(first)s + n, 'open', false, false, 'feature-' || n, repeat('b', 40),
  %(github)s, 'develop', repeat('d', 40), '{{}}', '{{}}', %(now)s, false, '{{}}', sha256('a'), sha256('b'), %(now)s,
  %(now)s, 'read', 7 FROM generate_series(1, %(rows)s) n;
INSERT INTO hub.person_act (id, request_id, org_id, person_id, account_id, act, repo, number, base, head_sha, method,
  passed_over, role, role_read_at, created_at, written_at, outcome, outcome_at, state)
SELECT {V7}, {V7}, %(org)s, %(user)s, %(account)s, 'merge', %(name)s,
  CASE WHEN n %% 10 = 0 THEN %(number)s ELSE %(first)s + n END, 'develop', repeat('b', 40), 'squash', ARRAY['draft'],
  'write', t.at, t.at, t.at, 'done', t.at, 'done' FROM generate_series(1, %(rows)s) n
  CROSS JOIN LATERAL (SELECT %(now)s - n * interval '1 minute' AS at) t;
INSERT INTO hub.device_request (id, user_id, device_id, kind, state, envelope, created_at, expires_at)
SELECT a.request_id, a.person_id, %(device)s, 'github.person_act', 'answered', '{{}}', a.created_at,
  a.created_at + interval '15 minutes' FROM hub.person_act a ON CONFLICT DO NOTHING;
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
SELECT %(org)s, {V7}, 'user', 'member', 1 FROM generate_series(1, %(members)s);
INSERT INTO hub.github_account (user_id, account_id, named_at)
SELECT m.principal_id, %(first)s + row_number() OVER (), %(now)s FROM hub.org_member m
  WHERE m.org_id = %(org)s AND m.kind = 'user' ON CONFLICT DO NOTHING;
INSERT INTO hub.github_account (user_id, account_id, named_at)
SELECT {V7}, 900000 + n, %(now)s FROM generate_series(1, %(rows)s) n;
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,
  created_at, is_primary)
SELECT {V7}, a.user_id, 'github', 1, 1, '{{}}', '\\x00', sha512(a.user_id::text::bytea), %(now)s, 'user', %(now)s, true
  FROM hub.github_account a ON CONFLICT DO NOTHING;
UPDATE hub.github_account a SET confirmed_at = %(now)s, proof_account = a.account_id, proof_record = c.id,
  proof_sig = c.sig FROM hub.credential c WHERE c.owner_id = a.user_id AND c.kind = 'github' AND c.is_primary;
INSERT INTO hub.person_pull (person_id, org_id, repo, number, asked_at, read_at, outcome, account_id, role, state,
  draft, base, head, head_sha, node_id, conflict, word, waiting, frozen, methods, method, acts)
SELECT %(user)s, %(org)s, 'dfxswiss/example', n, t.at, t.at, 'read', %(account)s, 'admin', 'open', false, 'develop',
  'feature-' || n, repeat('b', 40), 'PR_node' || n, false, 'clean', false, false, ARRAY['merge', 'squash'], 'merge',
  '[{{"act": "merge", "refusal": null, "conditions": []}}]' FROM generate_series(1, %(rows)s) n
  CROSS JOIN LATERAL (SELECT %(now)s - n * interval '1 second' AS at) t;
INSERT INTO hub.step_confirmation (id, user_id, agent_id, method, route, target, request_sha256, created_at, expires_at,
  decided_at, outcome, proven_by, used_at, act, envelope)
SELECT {V7}, %(user)s, {V7}, 'POST', '/v1/orgs/{{org}}/person-acts', '/v1/x', sha256(n::text::bytea), %(now)s,
  %(now)s + interval '5 minutes', %(now)s, 'confirmed', 'AAAA', %(now)s, '{{}}', '{{}}'
  FROM generate_series(1, %(rows)s) n;
INSERT INTO hub.github_right (repo_id, account_id, org_id, role, read_at)
SELECT r.id, a.account_id, r.org_id, 'write', %(now)s FROM hub.core_repo r CROSS JOIN hub.github_account a
  WHERE a.account_id < 900000 ON CONFLICT DO NOTHING
"""
FACTS = """
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base, jsonb_build_object('fork', false, 'filling',
  (SELECT jsonb_agg(md5(p.number || '-' || i)) FROM generate_series(1, 120) i)), true, %(now)s, %(now)s
  FROM hub.core_pull p WHERE p.repo_id = %(repo)s ON CONFLICT (repo_id, number) DO NOTHING;
UPDATE hub.core_pull_facts SET facts = facts || jsonb_build_object('filling',
  (SELECT jsonb_agg(md5(i::text)) FROM generate_series(1, 1000) i))
  WHERE repo_id = %(repo)s AND number = %(number)s
"""
"""The kept facts of every pull request of the repository; those of the measured one are stored out of line."""
RELEASES = f"""
INSERT INTO hub.rules_release (id, org_id, repo_id, number, head_sha, person_id, account_id, role_read_at, released_at)
SELECT {V7}, %(org)s, %(repo)s, CASE WHEN n %% 10 = 0 THEN %(number)s ELSE %(first)s + n END,
  md5(n::text) || repeat('0', 8), %(user)s, %(account)s, %(now)s, %(now)s FROM generate_series(1, %(rows)s) n;
INSERT INTO hub.rules_release_scope (release_id, base, head_moves, org_id, released_at)
SELECT r.id, 'develop', 0, r.org_id, r.released_at FROM hub.rules_release r;
INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)
SELECT {V7}, %(org)s, %(repo)s, CASE WHEN n %% 20 = 0 THEN %(number)s ELSE %(first)s + n END, %(now)s, 'head',
  repeat('a', 40), repeat('b', 40), 'read' FROM generate_series(1, %(rows)s) n
"""
"""Releases of rules documents (ADR-4767) with what each counts for, and the pushes the hub saw: a tenth of the releases
and a twentieth of the pushes of the measured pull request."""
RELEASED_ROWS = ("hub.core_pull_facts", "hub.rules_release", "hub.rules_release_scope", "hub.core_pull_change")
SEEDED = (
    "hub.core_pull",
    "hub.gh_pull",
    "hub.person_act",
    "hub.device_request",
    "hub.org_member",
    "hub.credential",
    "hub.github_account",
    "hub.github_right",
    "hub.person_pull",
    "hub.step_confirmation",
)


def _seed(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    database: HubDatabase,
    device: Any,
    *,
    name: str = KEPT,
    number: int = NUMBER,
    more: str = "",
) -> None:
    """The volume around pull request `number` of `name`, and the statements of `more` after it."""
    named = {
        "org": checkpoints.outbox.desk.org,
        "repo": repo_id(checkpoints, name=name),
        "github": GITHUB[name],
        "name": name,
        "number": number,
        "account": ACCOUNT,
        "user": checkpoints.scene.writer.id,
        "device": device.id,
        "now": checkpoints.outbox.hub.clock(),
        "first": FIRST,
        "rows": ROWS,
        "members": MEMBERS,
    }
    for statement in [*VOLUME.split(";"), *filter(None, more.split(";"))]:
        owner.execute(statement, named)
    quiet(database, *SEEDED)


@pytest.fixture(autouse=True)
def unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    """No limit of requests, from before the first request on: the bucket of a caller keeps the size it was made with,
    and the scene's browser already stores the person's record."""
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)


def _timer(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Timer:
    app = checkpoints.outbox.hub.app
    timer = Timer(app.middleware_stack)
    monkeypatch.setattr(app, "middleware_stack", timer)
    return timer


def _within(measured: dict[str, list[float]]) -> None:
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [round(v * 1000, 1) for v in found if v >= BOUND_SECONDS] for name, found in measured.items()}
    assert not any(over.values()), {name: found for name, found in over.items() if found}


@pytest.mark.timing
def test_every_request_of_an_act_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    acts = Acts(checkpoints)
    held = [f"condition_{number:02d}" for number in range(20)]
    conditions_of(checkpoints, held)
    _seed(checkpoints, owner, migrated_db, acts.device)
    worked_out(acts.hub)
    timer = _timer(checkpoints, monkeypatch)
    current: dict[str, Any] = {"account": 0}
    [(act,)] = acts.desk.rows("SELECT id FROM hub.person_act WHERE person_id = %s LIMIT 1", acts.writer.id)

    def page() -> None:
        assert acts.page(fresh=False)[0] == 200

    def one() -> None:
        assert acts.writer.browser.get(f"/v1/orgs/{acts.org}/person-acts/{act}").status_code == 200

    def check() -> None:
        current["check"] = acts.check()

    def prove() -> None:
        current["account"] = ACCOUNT + 1 if current["account"] == ACCOUNT else ACCOUNT
        path = f"/v1/device/requests/{current['check']}/github-account"
        body = {"account_id": current["account"], "record_sig": acts.record["sig"]}
        sent = checkpoints.client(acts.device).post(path, json=body)
        assert (sent.status_code, sent.json()) == (200, {})

    def seal() -> None:
        current["sealed"] = acts.sealed()

    def order() -> None:
        status, body = acts.ask("merge", *held, sealed=current["sealed"])
        assert (status, body["act"]["state"]) == (200, "waiting"), body

    def name() -> None:
        current["account"] = ACCOUNT + 1 if current["account"] == ACCOUNT else ACCOUNT
        sent = acts.writer.browser.put("/v1/me/github-account", json={"account_id": current["account"]})
        assert sent.status_code == 200

    def ordered() -> None:
        current["request"] = acts.ordered("merge", *held)

    def ask() -> None:
        assert acts.may(current["request"])[1]["state"] == "write"

    def written() -> None:
        ordered()
        ask()
        client = checkpoints.client(acts.device)
        assert client.get(f"/v1/device/requests/{current['request']}").status_code == 200
        envelope = acts.sealer.response(acts.device, acts.writer, current["request"], KIND, final=True)
        current["answer"] = {"envelope": envelope, "outcome": "done"}

    def answer() -> None:
        client = checkpoints.client(acts.device)
        sent = client.post(f"/v1/device/requests/{current['request']}/responses", json=current["answer"])
        assert sent.status_code == 200, sent.text

    _within(
        {
            "GET person-acts": _measure(timer, page),
            "POST person-acts": _measure(timer, order, seal),
            "POST person-act (lets the write happen)": _measure(timer, ask, ordered),
            "POST device response with the outcome": _measure(timer, answer, written),
            "GET person-acts of one act": _measure(timer, one),
            "PUT github-account": _measure(timer, name),
            "POST github-account (GitHub named it)": _measure(timer, prove, check),
        }
    )


@pytest.mark.timing
def test_every_request_of_an_act_outside_the_kept_repositories_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ask for a read, the page, the act an agent asks for - its first refusal, the person's confirmation with the
    sealed request, and the same request admitted -, the executor's question before and after the new read, and a re-run
    of a run the hub does not know."""
    acts = Acts(checkpoints)
    person = Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = local_client(checkpoints, acts.writer.id)
    _seed(checkpoints, owner, migrated_db, acts.device)
    timer = _timer(checkpoints, monkeypatch)
    pulls, orders = itertools.count(1), itertools.count(1)
    address = f"/v1/orgs/{acts.org}/person-acts"  # written out: `scripts/measure_response_time.py` finds the test by it
    current: dict[str, Any] = {}

    def name() -> None:
        body = {"repo": "DFXswiss/example", "number": next(pulls)}
        sent = acts.writer.browser.post(f"/v1/orgs/{acts.org}/person-pulls", json=body)
        assert sent.status_code == 200, sent.text
        # at most `outside.OPEN_ROWS` wait: the pass of the job, outside the timer's next call
        owner.execute("UPDATE hub.person_pull SET waiting = false WHERE waiting")

    def page() -> None:
        assert acts.page(fresh=False, repo="DFXswiss/example", number=7)[0] == 200

    def ordered_read(age: str) -> None:
        number = next(orders)
        current["asked"] = acts.ordered("close", repo="DFXswiss/example", number=number, head_sha="b" * 40)
        owner.execute(
            "UPDATE hub.person_pull SET read_at = %s - %s::interval WHERE repo = 'dfxswiss/example' AND number = %s",
            (acts.hub.clock(), age, number),
        )

    def ask_new() -> None:
        assert acts.may(current["asked"])[1]["state"] == "write"

    def ask_old() -> None:
        assert acts.may(current["asked"])[1]["reason"] == "read_awaited"

    def seal() -> None:
        current["sealed"] = acts.sealed()

    def again() -> None:
        sent = acts.ask("rerun", RUN_UNREAD, repo="DFXswiss/example", run_id=99, sealed=current["sealed"])
        assert sent[0] == 200, sent

    def fresh() -> None:
        current["body"] = {
            "act": "close",
            "repo": "DFXswiss/example",
            "number": next(orders),
            "base": "develop",
            "head_sha": "b" * 40,
            "account_id": ACCOUNT,
            "passed_over": [],
            "request": None,
        }

    def asks() -> None:
        current["id"] = required(agent.post(address, json=current["body"]))

    def asked() -> None:
        fresh()
        asks()
        current["confirm"] = {"assertion": person.assertion(), "request": acts.sealed()}

    def confirm() -> None:
        path = f"/v1/me/step-confirmations/{current['id']}/confirm"
        assert acts.writer.browser.post(path, json=current["confirm"]).status_code == 200

    def confirmed() -> None:
        asked()
        confirm()

    def admitted() -> None:
        sent = agent.post(address, json=current["body"])
        assert sent.status_code == 200, sent.text

    _within(
        {
            "POST person-pulls": _measure(timer, name),
            "GET person-acts (outside)": _measure(timer, page),
            "POST person-acts (an agent asks)": _measure(timer, asks, fresh),
            "POST step-confirmation confirm (an act)": _measure(timer, confirm, asked),
            "POST person-acts (confirmed)": _measure(timer, admitted, confirmed),
            "POST person-act (outside, a new read)": _measure(timer, ask_new, lambda: ordered_read("1 second")),
            "POST person-act (outside, awaits a read)": _measure(timer, ask_old, lambda: ordered_read("1 minute")),
            "POST person-acts (a re-run outside)": _measure(timer, again, seal),
        }
    )


@pytest.mark.timing
def test_the_release_of_rules_documents_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An admin's release (ADR-4767) beside the kept releases of every other pull request and of older heads of the
    measured one, each time the first of its head, the same one again, and one refused for the missing right."""
    acts = Acts(checkpoints, role="admin")
    _seed(checkpoints, owner, migrated_db, acts.device, more=FACTS + ";" + RELEASES)
    quiet(migrated_db, *RELEASED_ROWS)
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || jsonb_build_object('rules_files', 'only') WHERE number = %s",
        (NUMBER,),
    )
    timer = _timer(checkpoints, monkeypatch)
    # written out: `scripts/measure_response_time.py` finds the test by it
    address = f"/v1/orgs/{acts.org}/pulls/DFXswiss/services/{NUMBER}/rules-release"
    heads = itertools.count(1)
    current: dict[str, Any] = {}

    def moved() -> None:
        current["head"] = f"{next(heads):040x}"
        for table in ("core_pull", "core_pull_facts"):
            owner.execute(f"UPDATE hub.{table} SET head_sha = %s WHERE number = %s", (current["head"], NUMBER))

    def given() -> None:
        sent = acts.writer.browser.post(address, json={"head_sha": current["head"]})
        assert sent.status_code == 200, sent.text

    def refused() -> None:
        sent = acts.writer.browser.post(address, json={"head_sha": current["head"]})
        assert sent.json()["detail"] == {"reason": rights.MISSING}, sent.text

    measured = {
        "POST rules-release": _measure(timer, given, moved),
        "POST rules-release (again)": _measure(timer, given),
    }
    owner.execute("UPDATE hub.github_right SET role = 'write' WHERE account_id = %s", (ACCOUNT,))
    measured["POST rules-release (no admin)"] = _measure(timer, refused)
    # an admin of the organization, whose installation reaches as many repositories as the hub reads of one
    reached(checkpoints, *(f"dfxswiss/repo-{n:03d}" for n in range(999)), "dfxswiss/services")
    owner.execute("UPDATE hub.org_member SET role = 'admin' WHERE principal_id = %s", (acts.writer.id,))
    measured["POST rules-release (an admin of the organization)"] = _measure(timer, given, moved)
    _within(measured)


@pytest.mark.timing
def test_the_open_confirmations_of_acts_stay_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person's list full of acts, each as long as the contract lets it be: as the browser reads it and as one
    page with its total, and the refusal of one of them."""
    acts = Acts(checkpoints)
    Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = local_client(checkpoints, acts.writer.id)
    _seed(checkpoints, owner, migrated_db, acts.device)
    timer = _timer(checkpoints, monkeypatch)
    numbers = itertools.count(1)
    held = [f"failed: {number:03d} {'x' * 100}" for number in range(73)]  # just below `ASKED_CHARS`
    current: dict[str, Any] = {}

    def opened() -> None:
        body = {
            "act": "merge",
            "repo": "DFXswiss/example",
            "number": next(numbers),
            "base": "b" * 200,
            "head_sha": "b" * 40,
            "method": "squash",
            "account_id": ACCOUNT,
            "passed_over": held,
            "request": None,
        }
        current["id"] = required(agent.post(f"/v1/orgs/{acts.org}/person-acts", json=body))

    def listed() -> None:
        found = acts.writer.browser.get("/v1/me/step-confirmations").json()
        assert (len(found["confirmations"]), found["cut"]) == (LIST_LIMIT, True)
        assert all(item["act"]["passed_over"] == held for item in found["confirmations"])

    def paged() -> None:
        found = acts.writer.browser.get("/v1/me/step-confirmations", params={"limit": LIST_LIMIT}).json()
        assert (len(found["confirmations"]), found["total"]) == (LIST_LIMIT, LIST_LIMIT + 1)

    def decline() -> None:
        sent = acts.writer.browser.post(f"/v1/me/step-confirmations/{current['id']}/decline", json={})
        assert (sent.status_code, sent.json()["outcome"]) == (200, "declined")

    for _ in range(LIST_LIMIT + 1):
        opened()
    _within(
        {
            "GET step-confirmations (acts alone)": _measure(timer, listed),
            "GET step-confirmations (a page of acts)": _measure(timer, paged),
            "POST step-confirmation decline (an act)": _measure(timer, decline, opened),
        }
    )


@pytest.mark.timing
def test_every_statement_of_the_jobs_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    release = Release(checkpoints)
    release.ordered(*release.own()["conditions"])
    _seed(checkpoints, owner, migrated_db, release.device)
    org, now = checkpoints.outbox.desk.org, release.hub.clock()
    # GitHub named every account just now (`VOLUME`), and the writer's is another one than their pull requests were
    # read for
    named(checkpoints, checkpoints.scene.writer.id, ACCOUNT + 1, confirmed=True)
    quiet(migrated_db, "hub.github_account")
    [(merge,)] = release.desk.rows("SELECT id FROM hub.merge_request WHERE state = 'queued'")
    repo = repo_id(checkpoints, name=KEPT)
    kept = {
        "state": "open",
        "draft": False,
        "base": "develop",
        "head": "feature-7",
        "head_sha": "b" * 40,
        "node_id": "PR_node7",
        "conflict": False,
        "word": "blocked",
        "author_id": 7,
        "methods": ["merge", "squash"],
        "method": "squash",
        "ruled": ["merge"],
        "outcome": "read",
        "account": ACCOUNT,
        "role": "write",
        "frozen": True,
        "acts": Jsonb([{"act": "merge", "refusal": None, "conditions": ["frozen", "github_blocked"]}]),
        "person": checkpoints.scene.writer.id,
        "org": org,
        "repo": "dfxswiss/example",
        "number": 7,
        "read_at": now,
    }
    statements: dict[str, tuple[str, Any]] = {
        "rights: the repositories and their accounts": (rights._REPOS, {"org": org}),
        "rights: one kept right": (rights._KEEP, (repo, ACCOUNT, org, "admin", now)),
        "pulls: what waits": (outside._DUE, outside.after((now - outside.WAITS, UUID(int=0), UUID(int=0), "", 0))),
        "pulls: one kept read": (outside._KEEP, kept),
        "pulls: another proven account": (outside._AGAIN, outside.anew(now)),
        "pulls: a read nobody made": (outside._ENDED, {"waits": now + outside.WAITS}),
        "pulls: what holds no more": (
            outside._MOVES,
            {"oldest": now - rights.MAX_AGE, "limit": outside.REFRESH_ROWS},
        ),
        "pulls: one judged again": (outside._JUDGED, {**kept, "stale": True}),
        "settle: the waiting merges": (settle.DUE, (settle.PER_PASS,)),
        "settle: a merge": (settle._MERGED, (MERGED, now, now, merge)),
        "settle: a refusal": (settle._REFUSED, ("act_refused", "act_refused", now, now, merge)),
    }
    measured: dict[str, list[float]] = {}
    with release.hub.pool.connection() as connection:
        for name, (statement, params) in statements.items():
            found = measured.setdefault(name, [])
            for _ in range(CALLS):
                with connection.transaction(force_rollback=True):
                    started = time.perf_counter()
                    ran = connection.execute(statement, params)
                    found.append(time.perf_counter() - started)
                    if statement == outside._AGAIN:
                        assert ran.rowcount == outside.REFRESH_ROWS
    _within(measured)


@pytest.mark.timing
def test_the_page_of_a_release_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person's acts on `staging` -> `main` of DFXswiss/agent, read and asked for: beside the others these answers
    read whether the kept facts call it a fork's, and the workgroup it is approved in. The volume is of that repository,
    with the kept facts of each of its pull requests (`FACTS`)."""
    release = Release(checkpoints)
    worked_out(release.hub)
    _seed(checkpoints, owner, migrated_db, release.device, name=AGENT, number=RELEASED, more=FACTS)
    quiet(migrated_db, "hub.core_pull_facts")
    timer = _timer(checkpoints, monkeypatch)
    browser, scene = release.writer.browser, checkpoints.scene
    pull = {"repo": "DFXswiss/agent", "number": RELEASED}

    def whole(sent: Any) -> None:
        assert sent.status_code == 200, sent.text
        assert (sent.json()["release_wg"], len(sent.json()["newest"])) == (str(scene.wg), SHOWN)

    def page() -> None:
        whole(browser.get(f"/v1/orgs/{scene.org}/person-acts", params=pull))

    def name() -> None:
        whole(browser.post(f"/v1/orgs/{scene.org}/person-pulls", json=pull))

    _within(
        {
            "GET person-acts (of a release)": _measure(timer, page),
            "POST person-pulls (of a release)": _measure(timer, name),
        }
    )


@pytest.mark.timing
def test_every_request_of_a_release_a_person_gives_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = Release(checkpoints, confirmed=True)
    _seed(checkpoints, owner, migrated_db, release.device)
    timer = _timer(checkpoints, monkeypatch)
    conditions = release.own()["conditions"]
    current: dict[str, Any] = {}

    def reset() -> None:
        owned = "release_id IN (SELECT id FROM hub.release_request)"
        for table in ("release_approval", "release_approval_again"):
            owner.execute(f"ALTER TABLE hub.{table} DISABLE TRIGGER {table}_no_change")
            owner.execute(f"DELETE FROM hub.{table} WHERE {owned}")
            owner.execute(f"ALTER TABLE hub.{table} ENABLE TRIGGER {table}_no_change")
        owner.execute("DELETE FROM hub.person_act WHERE release_id IS NOT NULL")
        owner.execute("UPDATE hub.release_request SET state = 'open', merge_request_id = NULL")
        owner.execute(
            "UPDATE hub.merge_request SET state = 'cancelled', merge_sha = NULL, ended_at = now(),"
            " idempotency_key = 'old-' || replace(id::text, '-', '') WHERE idempotency_key LIKE 'release-%'"
        )
        current["sealed"] = release.sealed()

    def order() -> None:
        status, body = release.approve(*conditions, sealed=current["sealed"])
        assert (status, body["state"]) == (200, "ordered"), body
        current["request"] = str(current["sealed"]["header"]["id"])

    def ordered() -> None:
        reset()
        order()

    def ask() -> None:
        assert release.may(current["request"])[1]["state"] == "write"

    def own() -> None:
        release.own(fresh=False)

    def roll_out() -> None:
        status, body = release.approve("merged_on_github", rollout=True)
        assert (status, body["merge_request"]["state"]) == (200, "merged"), body

    measured = {
        "GET release-overview (open)": _measure(timer, own),
        "POST release-approvals (merges through the person's account)": _measure(timer, order, reset),
        "POST person-act (of a release)": _measure(timer, ask, ordered),
    }
    reset()
    release.merged_on_github()
    worked_out(release.hub)
    measured["GET release-overview (merged on GitHub)"] = _measure(timer, own)
    measured["POST release-approvals (rolls out a merge made on GitHub)"] = _measure(timer, roll_out, reset)
    _within(measured)
