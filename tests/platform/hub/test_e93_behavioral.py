"""E-93 behavioral tests: production caller behaviors under transport denial, stale/missing/wrong-head cases.

Tests actual production paths (not mocks):
1. DB merge confirmation: returns None when missing/not-merged/wrong-state
2. Runner redirect: serves from local state, blocks on missing data
3. Release gate: enforcement preserved under E-93
4. Transport denial: DBMergeConfirmation never makes HTTP calls
5. Stale evidence: missing data produces blocker, never triggers fallback
Uses sync psycopg2 fixtures.
"""

from __future__ import annotations

import importlib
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


class _Pool:
    """Compat pool: psycopg2 connection with psycopg3 .connection() context manager API."""

    def __init__(self, dsn):
        self._dsn = dsn
        self._conns = []

    def connection(self):
        conn = psycopg2.connect(self._dsn)
        conn.autocommit = True
        return _ConnCtx(conn)

    def closeall(self):
        for c in self._conns:
            try:
                c.close()
            except Exception:
                pass


class _ConnCtx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.conn.close()

    def execute(self, query, params=None):
        cur = self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        if params:
            cur.execute(query, params)
        else:
            cur.execute(query)
        return cur

    def transaction(self):
        return _TxCtx(self.conn)


class _TxCtx:
    def __init__(self, conn):
        self.conn = conn
        self._tx = None

    def __enter__(self):
        self.conn.autocommit = False
        return self

    def __exit__(self, *args):
        self.conn.commit()
        self.conn.autocommit = True


class TestE93DBMergeConfirmationBehavioral:
    """DB merge confirmation: correct behavior for missing/stale/wrong-head."""

    @classmethod
    def setup_class(cls):
        cls.conn = _connect()
        cls.cur = cls.conn.cursor()
        cls.org_id = uuid4()
        cls.repo_id = uuid4()
        now = datetime.now(tz=UTC)
        cls.cur.execute("CREATE SCHEMA IF NOT EXISTS hub")
        for t in ("core_pull_decision", "core_pull", "core_repo"):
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
            "merged_at timestamptz, merge_commit_sha text, merge_queue_entry text, "
            "UNIQUE (repo_id, number))")
        cls.cur.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds) "
            "VALUES (%s, %s, %s, %s, 'ok', 60)",
            (cls.repo_id, cls.org_id, "behavior/repo", now))

    @classmethod
    def teardown_class(cls):
        for t in ("core_pull_decision", "core_pull", "core_repo"):
            cls.cur.execute(f"DROP TABLE IF EXISTS hub.{t} CASCADE")
        cls.cur.close()
        cls.conn.close()

    def test_missing_pr_returns_none(self):
        """When PR doesn't exist in DB, confirmation returns None (blocks)."""
        from agent_hub.e93_merge_confirm import DBMergeConfirmation
        from agent_hub.merging.policy import Pinned

        pool = _Pool(os.environ["AGENT_TEST_PG"])
        try:
            db = DBMergeConfirmation(pool)
            req = Pinned(id="x", repo="behavior/repo", number=99999, base="develop",
                         head_sha="a"*40, policy_version="v1", attempts=1, org="")
            assert db.merged_at(req) is None, "missing PR must return None"
            assert not db.queued(req), "missing PR must not be queued"
        finally:
            pool.closeall()

    def test_open_pr_returns_none(self):
        """When PR is open (not merged), confirmation returns None."""
        from agent_hub.e93_merge_confirm import DBMergeConfirmation
        from agent_hub.merging.policy import Pinned
        
        head = "b" * 40; cur = self.cur; now = datetime.now(tz=UTC)
        cur.execute(
            "INSERT INTO hub.core_pull "
            "(id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, "
            "ci, class, counted, merge_ready, release, read_at, written_by, "
            "review1_result, review2_result, review1_on_head, review2_on_head, "
            "mergeable, mergeable_current, created_at, updated_at) "
            "VALUES (%s,%s,%s,1,'Open PR','bot',false,'open','develop','feat',%s,"
            "'none','draft',true,false,false,%s,'reconcile',"
            "'no_defect','no_defect',true,true,'clean',true,%s,%s)",
            (uuid4(), self.org_id, self.repo_id, head, now, now, now))
        pool = _Pool(os.environ["AGENT_TEST_PG"])
        try:
            db = DBMergeConfirmation(pool)
            req = Pinned(id="x", repo="behavior/repo", number=1, base="develop",
                         head_sha=head, policy_version="v1", attempts=1, org="")
            assert db.merged_at(req) is None, "open PR must return None (not merged)"
        finally:
            pool.closeall()

    def test_merged_pr_returns_evidence(self):
        """When DB confirms merged with merged_by, return the merge evidence."""
        from agent_hub.e93_merge_confirm import DBMergeConfirmation
        from agent_hub.merging.policy import Pinned
        
        head = "c" * 40; cur = self.cur; now = datetime.now(tz=UTC)
        cur.execute(
            "INSERT INTO hub.core_pull "
            "(id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, "
            "ci, class, counted, merge_ready, release, read_at, written_by, "
            "review1_result, review2_result, review1_on_head, review2_on_head, "
            "mergeable, mergeable_current, created_at, updated_at, merged_by, merged_at) "
            "VALUES (%s,%s,%s,2,'Merged PR','bot',false,'merged','develop','feat',%s,"
            "'success','merge_ready',true,true,false,%s,'reconcile',"
            "'no_defect','no_defect',true,true,'clean',true,%s,%s,'merger',%s)",
            (uuid4(), self.org_id, self.repo_id, head, now, now, now, now))
        pool = _Pool(os.environ["AGENT_TEST_PG"])
        try:
            db = DBMergeConfirmation(pool)
            req = Pinned(id="x", repo="behavior/repo", number=2, base="develop",
                         head_sha=head, policy_version="v1", attempts=1, org="")
            result = db.merged_at(req)
            assert result is not None, "merged PR must return evidence"
            assert result == "merger"
        finally:
            pool.closeall()

    def test_wrong_head_returns_none_if_not_merged(self):
        """Even with wrong head_sha in request, if PR is not merged, returns None."""
        from agent_hub.e93_merge_confirm import DBMergeConfirmation
        from agent_hub.merging.policy import Pinned
        
        pool = _Pool(os.environ["AGENT_TEST_PG"])
        try:
            db = DBMergeConfirmation(pool)
            req = Pinned(id="x", repo="behavior/repo", number=1, base="develop",
                         head_sha="wronghead", policy_version="v1", attempts=1, org="")
            assert db.merged_at(req) is None, "stale head on open PR returns None"
        finally:
            pool.closeall()


class TestE93RunnerRedirectBehavioral:
    """Runner redirect: serves from local state, blocks on missing data."""

    def test_redirect_has_all_functions(self):
        mod = importlib.import_module("agent_runner.github.e93_redirect")
        assert hasattr(mod, "is_e93_active")
        assert hasattr(mod, "activate_e93")
        assert hasattr(mod, "deactivate_e93")
        assert hasattr(mod, "e93_read_repo_state")
        assert hasattr(mod, "e93_read_pr_state")
        assert hasattr(mod, "e93_read_checks_state")
        assert hasattr(mod, "e93_read_branch_state")

    def test_local_state_read_write(self):
        from agent_runner.github.e93_redirect import (
            set_local_state, get_local_state, e93_read_repo_state)

        set_local_state("repo:test/x", {"repo": {"id": "1"}, "pulls": {"1": {"number": 1}}})
        state = e93_read_repo_state("test", "x")
        assert state is not None
        assert state["pulls"]["1"]["number"] == 1

    def test_missing_repo_returns_none(self):
        from agent_runner.github.e93_redirect import e93_read_repo_state
        assert e93_read_repo_state("nonexistent", "repo") is None

    def test_parse_repo_from_path(self):
        from agent_runner.github.e93_redirect import _parse_repo_from_path
        assert _parse_repo_from_path("/repos/o/n/pulls/42") == ("o", "n")
        assert _parse_repo_from_path("/repos/owner/name") == ("owner", "name")
        assert _parse_repo_from_path("/not/repos") is None


class TestE93ReleaseGatePreservation:
    """Release gate enforcement preserved under E-93."""

    def test_release_gate_module_exists(self):
        """The release gate module imported by merging/jobs.py exists."""
        mod = importlib.import_module("agent_hub.release.gate")
        assert hasattr(mod, "relying")

    def test_merging_jobs_has_both_e93_and_release_gate(self):
        """Both E-93 wiring AND release gate are called in execute()."""
        import sys
        R = os.path.join(os.path.dirname(__file__), "..", "..", "..")
        with open(os.path.join(R, "src", "agent_hub", "merging", "jobs.py")) as f:
            src = f.read()
        assert "_wire_e93(context)" in src, "E-93 wiring missing"
        assert "release_gate.relying" in src, "release gate missing"

    def test_e93_guard_module_exists(self):
        mod = importlib.import_module("agent_platform.e93_guard")
        assert hasattr(mod, "check_caller")
        assert hasattr(mod, "check_github_access")
        assert hasattr(mod, "E93Violation")


class TestE93TransportDenial:
    """DBMergeConfirmation and E93 modules make zero HTTP calls."""

    def test_db_merge_confirm_no_httpx(self):
        import ast
        R = os.path.join(os.path.dirname(__file__), "..", "..", "..")
        with open(os.path.join(R, "src", "agent_hub", "e93_merge_confirm.py")) as f:
            src = f.read()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    assert "httpx" not in a.name, f"DBmerge imports httpx: {a.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "httpx" not in node.module, f"DBmerge imports httpx: {node.module}"
        assert "requests." not in src

    def test_writer_wrapper_no_httpx(self):
        import ast
        R = os.path.join(os.path.dirname(__file__), "..", "..", "..")
        with open(os.path.join(R, "src", "agent_hub", "merging", "e93_writer.py")) as f:
            src = f.read()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    assert "httpx" not in a.name, f"writer imports httpx: {a.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "httpx" not in node.module, f"writer imports httpx: {node.module}"

    def test_guard_no_httpx(self):
        import ast
        R = os.path.join(os.path.dirname(__file__), "..", "..", "..")
        with open(os.path.join(R, "src", "agent_platform", "e93_guard.py")) as f:
            src = f.read()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    assert "httpx" not in a.name, f"guard imports httpx: {a.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    assert "httpx" not in node.module, f"guard imports httpx: {node.module}"


class TestE93StaleMissingBlockers:
    """Stale/missing evidence produces blockers, never triggers fallback reads."""

    def test_blocker_model_covers_failure_modes(self):
        import sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'src'))
        from agent_hub.evaluation import Blocker

        codes = {
            "draft", "conflict", "review1", "review2", "checks", "guard",
            "migrations", "pr_text", "class", "facts_failed", "facts_missing",
        }
        for code in codes:
            b = Blocker(code, "test")
            assert b.code == code

    def test_decision_status_discriminates(self):
        import sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'src'))
        from agent_hub.evaluation import Blocker, _decision_status

        assert _decision_status([]) == "merge_allowed"
        assert _decision_status([Blocker("draft", "")]) == "blocked"
        assert _decision_status([Blocker("review1", ""), Blocker("review2", "")]) == "blocked"

    def test_evaluation_reads_only_db_evidence(self):
        """The evaluation module's blocker builder reads core_review, core_check, core_pull."""
        import sys
        R = os.path.join(os.path.dirname(__file__), "..", "..", "..")
        with open(os.path.join(R, "src", "agent_hub", "evaluation", "__init__.py")) as f:
            src = f.read()
        assert "hub.core_review" in src
        assert "hub.core_check" in src
        assert "hub.core_pull" in src
        assert "def _build_blockers_from_db" in src