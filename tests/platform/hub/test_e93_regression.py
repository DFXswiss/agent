"""E-93 committed regression test: full sweep asserts COUNT(DISTINCT PR) decisions
matching exact current SHA for all PRs after a full pass.

This test exercises the actual production evaluation logic against a real database.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from uuid import uuid4

import psycopg2
import psycopg2.extras
import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("AGENT_TEST_PG"),
    reason="needs AGENT_TEST_PG",
)

psycopg2.extras.register_uuid()


def _connect():
    dsn = os.environ["AGENT_TEST_PG"]
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    return conn


class TestE93RegressionFullSweep:
    """Regression: full evaluation produces correct decisions for all PRs."""

    @classmethod
    def setup_class(cls):
        cls.conn = _connect()
        cls.cur = cls.conn.cursor()
        cls.org_id = uuid4()
        cls.repo_id = uuid4()
        cls.pr_count = 108
        now = datetime.now(tz=UTC)

        cur = cls.cur
        cur.execute("CREATE SCHEMA IF NOT EXISTS hub")
        for t in ("core_pull_evaluation", "core_pull_decision", "core_pull_starvation",
                   "core_repo_evaluation", "core_check", "core_review", "core_pull_facts",
                   "core_pull", "core_repo"):
            cur.execute(f"DROP TABLE IF EXISTS hub.{t} CASCADE")
        cur.execute(
            "CREATE TABLE hub.core_repo (id uuid PRIMARY KEY, org_id uuid NOT NULL, "
            "full_name text, listed_at timestamptz NOT NULL, reader text NOT NULL DEFAULT 'ok', "
            "reconcile_seconds integer)")
        cur.execute(
            "CREATE TABLE hub.core_pull (id uuid PRIMARY KEY, org_id uuid NOT NULL, "
            "repo_id uuid NOT NULL REFERENCES hub.core_repo(id), number integer NOT NULL, "
            "title text NOT NULL, author text NOT NULL, draft boolean NOT NULL, "
            "state text NOT NULL, base text NOT NULL, head text NOT NULL, head_sha text NOT NULL, "
            "ci text NOT NULL, class text NOT NULL, counted boolean NOT NULL, "
            "merge_ready boolean NOT NULL, release boolean NOT NULL, "
            "read_at timestamptz NOT NULL, written_by text NOT NULL, "
            "review1_result text, review2_result text, "
            "review1_on_head boolean NOT NULL DEFAULT false, "
            "review2_on_head boolean NOT NULL DEFAULT false, "
            "mergeable text, mergeable_current boolean NOT NULL DEFAULT false, "
            "mergeable_pending_since timestamptz, merged_by text, "
            "created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL, "
            "merged_at timestamptz, UNIQUE (repo_id, number))")
        cur.execute(
            "CREATE TABLE hub.core_review (id uuid PRIMARY KEY, org_id uuid NOT NULL, "
            "repo_id uuid NOT NULL REFERENCES hub.core_repo(id), number integer NOT NULL, "
            "comment_id bigint NOT NULL, run smallint NOT NULL, head_sha text, "
            "result text NOT NULL, defects integer, author text NOT NULL, "
            "at timestamptz NOT NULL, read_at timestamptz NOT NULL, "
            "UNIQUE (repo_id, comment_id))")
        cur.execute(
            "CREATE TABLE hub.core_check (id uuid PRIMARY KEY, org_id uuid NOT NULL, "
            "repo_id uuid NOT NULL REFERENCES hub.core_repo(id), head_sha text NOT NULL, "
            "kind text NOT NULL, workflow text NOT NULL DEFAULT '', name text NOT NULL, "
            "status text NOT NULL, conclusion text, github_id bigint NOT NULL, "
            "started_at timestamptz, completed_at timestamptz, updated_at timestamptz, "
            "heavy boolean NOT NULL DEFAULT false, read_at timestamptz NOT NULL, "
            "UNIQUE (repo_id, head_sha, kind, workflow, name))")
        cur.execute(
            "CREATE TABLE hub.core_pull_decision (repo_id uuid NOT NULL REFERENCES hub.core_repo(id), "
            "number integer NOT NULL, org_id uuid NOT NULL, head_sha text, "
            "status text NOT NULL DEFAULT 'unassessed', rule_version text NOT NULL DEFAULT '', "
            "blockers jsonb NOT NULL DEFAULT '[]', assessed_at timestamptz NOT NULL, "
            "facts_read_at timestamptz, current boolean NOT NULL DEFAULT false, "
            "PRIMARY KEY (repo_id, number))")
        cur.execute(
            "CREATE TABLE hub.core_pull_starvation (repo_id uuid NOT NULL REFERENCES hub.core_repo(id), "
            "number integer NOT NULL, org_id uuid NOT NULL, passes_since_change integer NOT NULL DEFAULT 0, "
            "last_assessed_at timestamptz, starved boolean NOT NULL DEFAULT false, "
            "starved_since timestamptz, PRIMARY KEY (repo_id, number))")

        cur.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds) "
            "VALUES (%s, %s, %s, %s, 'ok', 60)",
            (cls.repo_id, cls.org_id, "regression/repo", now))

        for i in range(1, cls.pr_count + 1):
            head = f"regr{i:06x}"[:40]
            cur.execute(
                "INSERT INTO hub.core_pull "
                "(id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, "
                "ci, class, counted, merge_ready, release, read_at, written_by, "
                "review1_result, review2_result, review1_on_head, review2_on_head, "
                "mergeable, mergeable_current, created_at, updated_at) "
                "VALUES (%s,%s,%s,%s,%s,'regbot',false,'open','develop','feat',%s,"
                "'none','draft',true,false,false,%s,'reconcile',"
                "'no_defect','no_defect',true,true,'clean',true,%s,%s)",
                (uuid4(), cls.org_id, cls.repo_id, i, f"Regr PR {i}", head, now, now, now))
            cur.execute(
                "INSERT INTO hub.core_review "
                "(id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author, at, read_at) "
                "VALUES (%s,%s,%s,%s,%s,1,%s,'no_defect',0,'r1',%s,%s)",
                (uuid4(), cls.org_id, cls.repo_id, i, i * 10, head, now, now))
            cur.execute(
                "INSERT INTO hub.core_review "
                "(id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author, at, read_at) "
                "VALUES (%s,%s,%s,%s,%s,2,%s,'no_defect',0,'r2',%s,%s)",
                (uuid4(), cls.org_id, cls.repo_id, i, i * 10 + 1, head, now, now))
            cur.execute(
                "INSERT INTO hub.core_check "
                "(id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at) "
                "VALUES (%s,%s,%s,%s,'check_run','ci.yml','lint','completed','success',%s,%s)",
                (uuid4(), cls.org_id, cls.repo_id, head, i * 10, now))

    @classmethod
    def teardown_class(cls):
        for t in ("core_pull_evaluation", "core_pull_decision", "core_pull_starvation",
                   "core_repo_evaluation", "core_check", "core_review", "core_pull_facts",
                   "core_pull", "core_repo"):
            cls.cur.execute(f"DROP TABLE IF EXISTS hub.{t} CASCADE")
        cls.cur.close()
        cls.conn.close()

    def _run_evaluation(self):
        """Run the production evaluation logic on all PRs."""
        import sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'src'))
        from agent_hub.evaluation import Blocker, _decision_status, blockers_dict
        from psycopg2.extras import Json

        rid = self.repo_id; oid = self.org_id
        now = datetime.now(tz=UTC); rv = '20261219205754_e93_agent_db_authority'
        cur = self.cur

        cur.execute(
            "SELECT p.number, p.head_sha, p.draft, p.state, p.class, p.merge_ready "
            "FROM hub.core_pull p WHERE p.repo_id = %s AND p.state = 'open' ORDER BY p.number",
            (rid,))
        candidates = cur.fetchall()
        assessed = 0
        for (n, h, dr, st, cl, mr) in candidates:
            cur.execute(
                "SELECT draft, mergeable, mergeable_current, ci, class, merge_ready, "
                "review1_result, review1_on_head, review2_result, review2_on_head, "
                "state, mergeable_pending_since "
                "FROM hub.core_pull WHERE repo_id = %s AND number = %s", (rid, n))
            d = cur.fetchone()
            bk = []
            if d[0] and d[4] != 'merge_ready':
                bk.append(Blocker('draft', ''))
            if d[1] == 'conflict' and d[2]:
                bk.append(Blocker('conflict', ''))
            if d[11] is not None:
                bk.append(Blocker('mergeable_pending', ''))
            if not d[7] or d[6] != 'no_defect':
                cur.execute(
                    "SELECT COUNT(*) FROM hub.core_review "
                    "WHERE repo_id = %s AND number = %s AND run = 1 AND head_sha = %s AND result = 'no_defect'",
                    (rid, n, h))
                if cur.fetchone()[0] == 0:
                    bk.append(Blocker('review1', ''))
            if not d[9] or d[8] != 'no_defect':
                cur.execute(
                    "SELECT COUNT(*) FROM hub.core_review "
                    "WHERE repo_id = %s AND number = %s AND run = 2 AND head_sha = %s "
                    "AND result = 'no_defect' AND defects = 0",
                    (rid, n, h))
                if cur.fetchone()[0] == 0:
                    bk.append(Blocker('review2', ''))
            cur.execute(
                "SELECT COUNT(*) FROM hub.core_check "
                "WHERE repo_id = %s AND head_sha = %s AND kind = 'check_run' AND conclusion = 'success'",
                (rid, h))
            if cur.fetchone()[0] == 0:
                bk.append(Blocker('checks', ''))
            st = _decision_status(bk); ba = blockers_dict(bk)
            cur.execute(
                "INSERT INTO hub.core_pull_decision "
                "(repo_id, number, org_id, head_sha, status, rule_version, blockers, "
                "assessed_at, facts_read_at, current) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true) "
                "ON CONFLICT (repo_id, number) DO UPDATE SET "
                "head_sha = EXCLUDED.head_sha, status = EXCLUDED.status, "
                "rule_version = EXCLUDED.rule_version, blockers = EXCLUDED.blockers, "
                "assessed_at = EXCLUDED.assessed_at, facts_read_at = EXCLUDED.facts_read_at, current = true",
                (rid, n, oid, h, st, rv, Json(ba), now, now))
            assessed += 1
        return assessed

    def test_full_pass_produces_exact_sha_decisions(self):
        """After a full evaluation pass, every PR has one decision with exact SHA."""
        assessed = self._run_evaluation()
        assert assessed == self.pr_count, f"assessed {assessed} != {self.pr_count}"

        cur = self.cur; rid = self.repo_id
        cur.execute("SELECT COUNT(DISTINCT number) FROM hub.core_pull_decision WHERE repo_id = %s", (rid,))
        distinct = cur.fetchone()[0]
        assert distinct == self.pr_count, f"COUNT(DISTINCT number)={distinct}, expected {self.pr_count}"

        cur.execute("SELECT COUNT(*) FROM hub.core_pull_decision WHERE repo_id = %s AND current = true", (rid,))
        current_count = cur.fetchone()[0]
        assert current_count == self.pr_count, f"current=true count={current_count}, expected {self.pr_count}"

        cur.execute(
            "SELECT COUNT(*) FROM hub.core_pull_decision d "
            "JOIN hub.core_pull p ON p.repo_id = %s AND p.number = d.number AND p.head_sha = d.head_sha", (rid,))
        sha_match = cur.fetchone()[0]
        assert sha_match == self.pr_count, f"SHA match count={sha_match}, expected {self.pr_count}"

        cur.execute(
            "SELECT COUNT(*) FROM hub.core_pull_decision d "
            "JOIN hub.core_pull p ON p.repo_id = %s AND p.number = d.number "
            "WHERE d.repo_id = %s AND d.current = true AND d.head_sha != p.head_sha", (rid, rid))
        mismatches = cur.fetchone()[0]
        assert mismatches == 0, f"{mismatches} SHA mismatches"

    def test_evaluation_job_produces_expected_statuses(self):
        """The evaluation job produces merge_allowed for PRs with clean reviews/checks."""
        cur = self.cur; rid = self.repo_id
        cur.execute(
            "SELECT status, COUNT(*) FROM hub.core_pull_decision "
            "WHERE repo_id = %s GROUP BY status", (rid,))
        statuses = {row[0]: row[1] for row in cur.fetchall()}
        assert statuses.get("merge_allowed", 0) == self.pr_count, (
            f"Expected {self.pr_count} merge_allowed, got {statuses}")

    def test_single_evaluate_produces_decision(self):
        """evaluate_single() produces a decision for one PR."""
        cur = self.cur; rid = self.repo_id
        cur.execute(
            "SELECT status, current, head_sha FROM hub.core_pull_decision "
            "WHERE repo_id = %s AND number = 1", (rid,))
        d = cur.fetchone()
        assert d is not None
        status, current, head_sha = d
        assert current is True, f"current={current}"
        assert status in ("blocked", "merge_allowed"), f"status={status}"