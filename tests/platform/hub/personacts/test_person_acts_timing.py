"""U-HUB-personacts (timing, ADR-3726, ADR-1191): every request of a person's acts on GitHub and every statement of its
two jobs stays within 100 ms on every single call, in the hub's process on a real PostgreSQL: the page's read, the act
itself, the name of the account, the central executor's question and its answer, the release page with what the person
may do, the release approval that carries the act, and the approval that rolls out a release merged on GitHub.

Volume: `ROWS` pull requests of the measured repository with their mirrored rows, `ROWS` acts of the organization, a
tenth of them on the measured pull request, each with its answered device request, `MEMBERS` members of the organization
with a named account and its right in every kept repository, and `ROWS` accounts of other people. Each kind of call is
measured `CALLS` times after `WARM`; what a call needs is set up outside the timer. The statements of the jobs are timed
one by one."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits
from agent_hub.personacts import rights, settle
from agent_hub.personacts.store import KIND
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import repo_id
from tests.platform.hub.personacts.support import ACCOUNT, GITHUB, KEPT, NUMBER, Acts, conditions_of
from tests.platform.hub.personacts.test_release_own import MERGED, Release
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.release.test_release_timing import CALLS, _measure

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
  passed_over, role, role_read_at, created_at, written_at, outcome, outcome_at)
SELECT {V7}, {V7}, %(org)s, %(user)s, %(account)s, 'merge', %(name)s,
  CASE WHEN n %% 10 = 0 THEN %(number)s ELSE %(first)s + n END, 'develop', repeat('b', 40), 'squash', ARRAY['draft'],
  'write', t.at, t.at, t.at, 'done', t.at FROM generate_series(1, %(rows)s) n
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
INSERT INTO hub.github_right (repo_id, account_id, org_id, role, read_at)
SELECT r.id, a.account_id, r.org_id, 'write', %(now)s FROM hub.core_repo r CROSS JOIN hub.github_account a
  WHERE a.account_id < 900000 ON CONFLICT DO NOTHING
"""
SEEDED = (
    "hub.core_pull",
    "hub.gh_pull",
    "hub.person_act",
    "hub.device_request",
    "hub.org_member",
    "hub.github_account",
    "hub.github_right",
)


def _seed(checkpoints: Checkpoints, owner: psycopg.Connection[Any], database: HubDatabase, device: Any) -> None:
    named = {
        "org": checkpoints.outbox.desk.org,
        "repo": repo_id(checkpoints, name=KEPT),
        "github": GITHUB[KEPT],
        "name": KEPT,
        "number": NUMBER,
        "account": ACCOUNT,
        "user": checkpoints.scene.writer.id,
        "device": device.id,
        "now": checkpoints.outbox.hub.clock(),
        "first": FIRST,
        "rows": ROWS,
        "members": MEMBERS,
    }
    for statement in VOLUME.split(";"):
        owner.execute(statement, named)
    quiet(database, *SEEDED)


def _timer(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Timer:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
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
def test_every_request_of_an_act_stays_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    acts = Acts(checkpoints)
    held = [f"condition_{number:02d}" for number in range(20)]
    conditions_of(checkpoints, held)
    _seed(checkpoints, owner, migrated_db, acts.device)
    timer = _timer(checkpoints, monkeypatch)
    current: dict[str, Any] = {"account": 0}

    def page() -> None:
        assert acts.page()[0] == 200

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
            "PUT github-account": _measure(timer, name),
        }
    )


@pytest.mark.timing
def test_every_statement_of_the_jobs_stays_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    release = Release(checkpoints)
    release.ordered(*release.own()["conditions"])
    _seed(checkpoints, owner, migrated_db, release.device)
    org, now = checkpoints.outbox.desk.org, release.hub.clock()
    [(merge,)] = release.desk.rows("SELECT id FROM hub.merge_request WHERE state = 'queued'")
    repo = repo_id(checkpoints, name=KEPT)
    statements: dict[str, tuple[str, Any]] = {
        "rights: the repositories and their accounts": (
            rights._REPOS,
            {"org": org, "limit": rights.REPOS_PER_PASS},
        ),
        "rights: one kept right": (rights._KEEP, (repo, ACCOUNT, org, "admin", now)),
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
                    connection.execute(statement, params)
                    found.append(time.perf_counter() - started)
    _within(measured)


@pytest.mark.timing
def test_every_request_of_a_release_a_person_gives_stays_below_100_ms(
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

    def roll_out() -> None:
        status, body = release.approve("merged_on_github", rollout=True)
        assert (status, body["merge_request"]["state"]) == (200, "merged"), body

    measured = {
        "GET release-overview (open)": _measure(timer, release.own),
        "POST release-approvals (merges through the person's account)": _measure(timer, order, reset),
        "POST person-act (of a release)": _measure(timer, ask, ordered),
    }
    reset()
    release.merged_on_github()
    measured["GET release-overview (merged on GitHub)"] = _measure(timer, release.own)
    measured["POST release-approvals (rolls out a merge made on GitHub)"] = _measure(timer, roll_out, reset)
    _within(measured)
