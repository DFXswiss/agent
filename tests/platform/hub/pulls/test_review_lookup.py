"""The two forms of the test which review columns only the other source holds (`agent_hub.pulls.review_source`): the one
lookup of `join_once` answers what the lookups per run of `join` answer, on a real PostgreSQL."""

from __future__ import annotations

from itertools import product
from typing import Any
from uuid import UUID

import pytest

from agent_hub.pulls import review_source
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase

ORG = UUID("01a2742e-0000-7000-8000-0000000000aa")
HEAD, OLD = "b" * 40, "c" * 40
COLUMNS = ((HEAD, "no_defect"), (HEAD, "defects"), (OLD, "no_defect"), (None, "no_defect"), (HEAD, None), (None, None))
"""The head and the result a run's columns name."""
ROWS = ((), ("comment",), ("record",), ("comment", "record"))
"""The sources of the run's rows, each clean at `HEAD`."""


@pytest.mark.parametrize("coordinated", [True, False])
def test_one_lookup_answers_what_the_lookups_per_run_answer(migrated_db: HubDatabase, coordinated: bool) -> None:
    cases = list(product(COLUMNS, ROWS))
    with migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")  # the rows alone, without what the triggers derive
        row = admin.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, coordinated)"
            " VALUES (gen_random_uuid(), %s, 'dfxswiss/lookup', %s, %s) RETURNING id",
            (ORG, FIXED_NOW, coordinated),
        ).fetchone()
        assert row is not None
        # every case of Review 1 beside every case of Review 2
        for number, runs in enumerate(product(cases, cases), start=1):
            values: dict[str, Any] = {"org": ORG, "repo": row[0], "number": number, "now": FIXED_NOW, "head": HEAD}
            for run, ((head, result), sources) in enumerate(runs, start=1):
                values |= {f"head{run}": head, f"result{run}": result}
                for source in sources:
                    comment = number * 10 + run if source == "comment" else None
                    admin.execute(
                        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, record_id, run,"
                        " head_sha, result, defects, author, at, read_at) VALUES (gen_random_uuid(), %s, %s, %s, %s,"
                        " CASE WHEN %s THEN gen_random_uuid() END, %s, %s, 'no_defect', 0, 'author', %s, %s)",
                        (ORG, row[0], number, comment, comment is None, run, HEAD, FIXED_NOW, FIXED_NOW),
                    )
            admin.execute(
                "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base,"
                " head, head_sha, created_at, updated_at, changed_at, ci, class, counted, merge_ready, release,"
                " read_at, written_by, review1_head_sha, review1_result, review2_head_sha, review2_result) VALUES"
                " (gen_random_uuid(), %(org)s, %(repo)s, %(number)s, 'A', 'author', false, '{}', 'open', 'develop',"
                " 'feature', %(head)s, %(now)s, %(now)s, %(now)s, 'success', 'waiting', true, false, false, %(now)s,"
                " 'reconcile', %(head1)s, %(result1)s, %(head2)s, %(result2)s)",
                values,
            )
        for records in (True, False):
            answers = [
                admin.execute(
                    "SELECT p.number, h.review1_hidden, h.review2_hidden FROM hub.core_repo r"
                    f" JOIN hub.core_pull p ON p.repo_id = r.id{joined} ORDER BY p.number",
                    review_source.params(records, FIXED_NOW),
                ).fetchall()
                for joined in (review_source.join(), review_source.join_once())
            ]
            assert answers[0] == answers[1]
            assert len(answers[0]) == len(cases) ** 2
            # both answers of each run are among the cases
            assert {found[1:] for found in answers[0]} == set(product((True, False), repeat=2))
