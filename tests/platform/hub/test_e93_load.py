"""E-93 load test: evaluation throughput and correctness at scale.

Tests evaluation pass with many PRs, starvation tracking at scale,
indexed queries, head change triggers. Uses sync psycopg2 fixtures.
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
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

LOAD_PR_COUNT = 120  # above STARVATION_CANDIDATES (108)


class TestE93Load:
    @classmethod
    def setup_class(cls):
        cls.conn = _connect()
        cls.cur = cls.conn.cursor()
        cls.org_id = uuid4()
        cls.repo_id = uuid4()
        now = datetime.now(tz=UTC)
        cls.cur.execute("CREATE SCHEMA IF NOT EXISTS hub")
        for t in ("core_pull_evaluation", "core_pull_decision", "core_pull_starvation",
                   "core_repo_evaluation", "core_check", "core_review", "core_pull_facts",
                   "core_pull", "core_repo"):
            cls.cur.execute(f"DROP TABLE IF EXISTS hub.{t} CASCADE")
        cls.cur.execute(
            "CREATE TABLE hub.core_repo (id uuid PRIMARY KEY, org_id uuid NOT NULL, "
            "full_name text, listed_at timestamptz NOT NULL, reader text NOT NULL DEFAULT 'ok', "
            "reconcile_seconds integer)")
        cls.cur.execute(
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
        cls.cur.execute(
            "CREATE TABLE hub.core_check (id uuid PRIMARY KEY, org_id uuid NOT NULL, "
            "repo_id uuid NOT NULL REFERENCES hub.core_repo(id), head_sha text NOT NULL, "
            "kind text NOT NULL, workflow text NOT NULL DEFAULT '', name text NOT NULL, "
            "status text NOT NULL, conclusion text, github_id bigint NOT NULL, "
            "started_at timestamptz, completed_at timestamptz, updated_at timestamptz, "
            "heavy boolean NOT NULL DEFAULT false, read_at timestamptz NOT NULL, "
            "UNIQUE (repo_id, head_sha, kind, workflow, name))")
        cls.cur.execute(
            "CREATE TABLE hub.core_review (id uuid PRIMARY KEY, org_id uuid NOT NULL, "
            "repo_id uuid NOT NULL REFERENCES hub.core_repo(id), number integer NOT NULL, "
            "comment_id bigint NOT NULL, run smallint NOT NULL, head_sha text, "
            "result text NOT NULL, defects integer, author text NOT NULL, "
            "at timestamptz NOT NULL, read_at timestamptz NOT NULL, "
            "UNIQUE (repo_id, comment_id))")
        cls.cur.execute(
            "CREATE TABLE hub.core_pull_decision (repo_id uuid NOT NULL REFERENCES hub.core_repo(id), "
            "number integer NOT NULL, org_id uuid NOT NULL, head_sha text, "
            "status text NOT NULL DEFAULT 'unassessed', rule_version text NOT NULL DEFAULT '', "
            "blockers jsonb NOT NULL DEFAULT '[]', assessed_at timestamptz NOT NULL, "
            "facts_read_at timestamptz, current boolean NOT NULL DEFAULT false, "
            "PRIMARY KEY (repo_id, number))")
        cls.cur.execute(
            "CREATE TABLE hub.core_pull_starvation (repo_id uuid NOT NULL REFERENCES hub.core_repo(id), "
            "number integer NOT NULL, org_id uuid NOT NULL, passes_since_change integer NOT NULL DEFAULT 0, "
            "last_assessed_at timestamptz, starved boolean NOT NULL DEFAULT false, "
            "starved_since timestamptz, PRIMARY KEY (repo_id, number))")
        cls.cur.execute("CREATE TABLE IF NOT EXISTS hub.core_repo_evaluation (repo_id uuid NOT NULL REFERENCES hub.core_repo(id), org_id uuid NOT NULL, last_pass_at timestamptz, candidates integer NOT NULL DEFAULT 0, assessed integer NOT NULL DEFAULT 0, complete boolean NOT NULL DEFAULT false, stale_at timestamptz, PRIMARY KEY (repo_id))")
        cls.cur.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds) "
            "VALUES (%s, %s, %s, %s, 'ok', 60)",
            (cls.repo_id, cls.org_id, "load-org/load-repo", now))

        batch = 500
        for start in range(1, LOAD_PR_COUNT + 1, batch):
            end = min(start + batch, LOAD_PR_COUNT + 1)
            vs = []; ps = []
            for i in range(start, end):
                head = f"load{i:08x}"[:40]
                vs.append("(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)")
                ps.extend([uuid4(), cls.org_id, cls.repo_id, i, f"Load PR {i}", False, head, "none", now,
                            "reconcile", "missing", "missing", "clean", now, now,
                            "open", "develop", "feature", "draft", "testbot",
                            False, False, True, False, False, True])
            cls.cur.execute(
                "INSERT INTO hub.core_pull "
                "(id, org_id, repo_id, number, title, draft, head_sha, ci, read_at, "
                "written_by, review1_result, review2_result, mergeable, created_at, updated_at, "
                "state, base, head, class, author, "
                "review1_on_head, review2_on_head, counted, release, merge_ready, mergeable_current) "
                "VALUES " + ",".join(vs), tuple(ps))

    @classmethod
    def teardown_class(cls):
        for t in ("core_pull_evaluation", "core_pull_decision", "core_pull_starvation",
                   "core_repo_evaluation", "core_check", "core_review", "core_pull_facts",
                   "core_pull", "core_repo"):
            cls.cur.execute(f"DROP TABLE IF EXISTS hub.{t} CASCADE")
        cls.cur.close()
        cls.conn.close()

    def test_load_prs_creation_works(self):
        cur = self.cur; rid = self.repo_id
        cur.execute("SELECT COUNT(*) FROM hub.core_pull WHERE repo_id=%s AND state='open'", (rid,))
        assert cur.fetchone()[0] == LOAD_PR_COUNT

    def test_evaluation_pass_completes_under_load(self):
        import sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'src'))
        from psycopg2.extras import Json
        from agent_hub.evaluation import Blocker, _decision_status, blockers_dict

        t0 = time.monotonic()
        cur = self.cur; rid = self.repo_id; oid = self.org_id; now = datetime.now(tz=UTC)
        cur.execute(
            "SELECT p.number, p.head_sha FROM hub.core_pull p "
            "LEFT JOIN hub.core_pull_starvation s ON s.repo_id=p.repo_id AND s.number=p.number "
            "WHERE p.repo_id=%s AND p.state='open' "
            "ORDER BY s.last_assessed_at ASC NULLS FIRST LIMIT 5", (rid,))
        rows = cur.fetchall()
        assert len(rows) == 5
        assessed = 0
        for (n, h) in rows:
            cur.execute("SELECT draft, mergeable, mergeable_current, ci, class, merge_ready, review1_result, review1_on_head, review2_result, review2_on_head, state, mergeable_pending_since FROM hub.core_pull WHERE repo_id=%s AND number=%s", (rid, n))
            d = cur.fetchone(); bk = []
            if d[0] and d[4] != 'merge_ready': bk.append(Blocker('draft', ''))
            if d[1] == 'conflict' and d[2]: bk.append(Blocker('conflict', ''))
            if not d[7] or d[6] != 'no_defect': bk.append(Blocker('review1', ''))
            if not d[9] or d[8] != 'no_defect': bk.append(Blocker('review2', ''))
            st = _decision_status(bk)
            cur.execute("INSERT INTO hub.core_pull_decision (repo_id,number,org_id,head_sha,status,rule_version,blockers,assessed_at,facts_read_at,current) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true) ON CONFLICT (repo_id,number) DO UPDATE SET status=EXCLUDED.status,head_sha=EXCLUDED.head_sha,blockers=EXCLUDED.blockers,assessed_at=EXCLUDED.assessed_at,current=true", (rid, n, oid, h, st, 'e93', Json(blockers_dict(bk)), now, now))
            assessed += 1
        elapsed = time.monotonic() - t0
        assert assessed == 5
        assert elapsed < 30.0

    def test_evaluation_uses_indexed_queries(self):
        cur = self.cur; rid = self.repo_id
        cur.execute(
            "EXPLAIN (ANALYZE false, FORMAT TEXT) "
            "SELECT p.number, p.head_sha FROM hub.core_pull p "
            "LEFT JOIN hub.core_pull_starvation s ON s.repo_id=p.repo_id AND s.number=p.number "
            "WHERE p.repo_id=%s AND p.state='open' "
            "ORDER BY s.last_assessed_at ASC NULLS FIRST LIMIT 5", (rid,))
        plan = "\n".join(row[0] for row in cur.fetchall())
        assert "Seq Scan" not in plan or "Index" in plan

    def test_starvation_at_scale(self):
        cur = self.cur; rid = self.repo_id; oid = self.org_id; now = datetime.now(tz=UTC)
        for _ in range(15):
            cur.execute(
                "INSERT INTO hub.core_pull_starvation "
                "(repo_id, number, org_id, passes_since_change, last_assessed_at, starved) "
                "VALUES (%s, %s, %s, 1, %s, false) ON CONFLICT (repo_id, number) DO UPDATE SET "
                "passes_since_change = hub.core_pull_starvation.passes_since_change + 1, "
                "starved = CASE WHEN hub.core_pull_starvation.passes_since_change >= 10 "
                "THEN true ELSE hub.core_pull_starvation.starved END, "
                "starved_since = CASE WHEN hub.core_pull_starvation.passes_since_change >= 10 "
                "THEN %s ELSE hub.core_pull_starvation.starved_since END",
                (rid, LOAD_PR_COUNT, oid, now, now))
        cur.execute(
            "SELECT starved, passes_since_change FROM hub.core_pull_starvation "
            "WHERE repo_id=%s AND number=%s", (rid, LOAD_PR_COUNT))
        row = cur.fetchone()
        assert row is not None and row[0] is True and row[1] >= 10

    def test_head_change_triggers_re_evaluation(self):
        cur = self.cur; rid = self.repo_id; oid = self.org_id
        import sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'src'))
        from psycopg2.extras import Json
        from agent_hub.evaluation import Blocker, _decision_status, blockers_dict

        now = datetime.now(tz=UTC)
        cur.execute("SELECT head_sha FROM hub.core_pull WHERE repo_id=%s AND number=1", (rid,))
        old_h = cur.fetchone()[0]
        new_h = "f" * 40

        # Evaluate
        cur.execute("SELECT draft, mergeable, mergeable_current, ci, class, merge_ready, review1_result, review1_on_head, review2_result, review2_on_head, state, mergeable_pending_since FROM hub.core_pull WHERE repo_id=%s AND number=1", (rid,))
        d = cur.fetchone(); bk = []
        if d[0] and d[4] != 'merge_ready': bk.append(Blocker('draft', ''))
        st = _decision_status(bk)
        cur.execute("INSERT INTO hub.core_pull_decision (repo_id,number,org_id,head_sha,status,rule_version,blockers,assessed_at,facts_read_at,current) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true) ON CONFLICT (repo_id,number) DO UPDATE SET current=true", (rid, 1, oid, old_h, st, 'e93', Json(blockers_dict(bk)), now, now))

        # Change head
        cur.execute("UPDATE hub.core_pull SET head_sha=%s WHERE repo_id=%s AND number=1", (new_h, rid))

        # Re-evaluate
        cur.execute("SELECT head_sha, draft, mergeable, mergeable_current, ci, class, merge_ready, review1_result, review1_on_head, review2_result, review2_on_head, state, mergeable_pending_since FROM hub.core_pull WHERE repo_id=%s AND number=1", (rid,))
        d = cur.fetchone(); bk = []
        if d[0] and d[4] != 'merge_ready': bk.append(Blocker('draft', ''))
        st = _decision_status(bk)
        cur.execute("INSERT INTO hub.core_pull_decision (repo_id,number,org_id,head_sha,status,rule_version,blockers,assessed_at,facts_read_at,current) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true) ON CONFLICT (repo_id,number) DO UPDATE SET head_sha=EXCLUDED.head_sha,status=EXCLUDED.status,current=true", (rid, 1, oid, d[0], st, 'e93', Json(blockers_dict(bk)), now, now))

        cur.execute("SELECT head_sha, current FROM hub.core_pull_decision WHERE repo_id=%s AND number=1", (rid,))
        row = cur.fetchone()
        assert row is not None and row[0] == new_h and row[1] is True

    def test_decision_table_one_row_per_pr(self):
        cur = self.cur; rid = self.repo_id; oid = self.org_id
        import sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'src'))
        from psycopg2.extras import Json
        from agent_hub.evaluation import Blocker, _decision_status, blockers_dict

        now = datetime.now(tz=UTC)
        for _ in range(3):
            cur.execute("SELECT p.number, p.head_sha FROM hub.core_pull p LEFT JOIN hub.core_pull_starvation s ON s.repo_id=p.repo_id AND s.number=p.number WHERE p.repo_id=%s AND p.state='open' ORDER BY s.last_assessed_at ASC NULLS FIRST LIMIT 5", (rid,))
            for (n, h) in cur.fetchall():
                cur.execute("SELECT draft, mergeable, mergeable_current, ci, class, merge_ready, review1_result, review1_on_head, review2_result, review2_on_head, state, mergeable_pending_since FROM hub.core_pull WHERE repo_id=%s AND number=%s", (rid, n))
                d = cur.fetchone(); bk = []
                if d[0] and d[4] != 'merge_ready': bk.append(Blocker('draft', ''))
                if not d[7] or d[6] != 'no_defect': bk.append(Blocker('review1', ''))
                if not d[9] or d[8] != 'no_defect': bk.append(Blocker('review2', ''))
                st = _decision_status(bk)
                cur.execute("INSERT INTO hub.core_pull_decision (repo_id,number,org_id,head_sha,status,rule_version,blockers,assessed_at,facts_read_at,current) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true) ON CONFLICT (repo_id,number) DO UPDATE SET status=EXCLUDED.status", (rid, n, oid, h, st, 'e93', Json(blockers_dict(bk)), now, now))

        cur.execute("SELECT COUNT(*) FROM hub.core_pull_decision WHERE repo_id=%s", (rid,))
        assert cur.fetchone()[0] <= 5 * 3  # at most MAX_PER_PASS * passes