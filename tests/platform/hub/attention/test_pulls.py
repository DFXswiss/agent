"""U-HUB-attention (rule 6, `agent_hub.attention.pulls`): an idle task with open pull requests of its own shows "waiting
for the merge" only while a person's merge is all that is missing; every other lack is named. First the rule of one pull
request as a table, then the statement over real rows of `hub.pr_link`, `hub.pr_link_pull`, `hub.core_repo`,
`hub.core_pull` and `hub.core_pull_decision` through `store.refresh`, and the minute job that follows them."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.attention import jobs, pulls, store
from agent_hub.attention.derive import MERGE, PULL_LACKS, PULL_LATE, PULL_REPEATS
from agent_hub.attention.pulls import GAVE_UP, LINK_HOLDS, Outside, Pull, furthest, lack, lack_outside
from agent_hub.automerge import conditions, selfmerge
from agent_hub.coordinator import machine
from agent_hub.coordinator import noted as coordinator_noted
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.evaluation.hold import Hub
from agent_hub.features import PULL_RECORDS, PULL_RECORDS_ALL_REPOSITORIES, Switches
from agent_hub.http import maximum
from agent_hub.mergepolicy import engine
from agent_hub.openpulls import jobs as guard
from agent_hub.openpulls import noted
from agent_hub.pulls import review_source, told
from agent_hub.records import outside
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub import person_waits
from tests.platform.hub.attention.support import Situation, attention_frames
from tests.platform.hub.pulls.decisions import settle

HEAD, OLD_HEAD, BASE, MERGED_HEAD = "1" * 40, "2" * 40, "a" * 40, "3" * 40
NOW = datetime(2026, 12, 26, tzinfo=UTC)
REPO = "example-org/service"
WAITS = ("needs_decision", "merge")
CLEAN = {"review1": "no_defect", "review2": "no_defect"}
GREEN: dict[str, Any] = {**CLEAN, "ci": "success"}


def _codes(*codes: str) -> dict[str, Any]:
    """A decision of the head with these open conditions."""
    return {"verdict": "blocked", "codes": frozenset(codes)}


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"kept": False}, "pull_unread"),
        # a review or light checks the hub did not start: its own error before everything else
        ({"late": "light_missing", "draft": True, "conflict": True}, "pull_late_light_missing"),
        ({"late": "a_newer_cause"}, "pull_late_silent"),
        # what repeats without an end stands before the open step itself (ADR-4718)
        ({"late": "many_rounds", "draft": True}, "pull_many_rounds"),
        ({"late": "job_again", "conflict": True}, "pull_job_again"),
        # a draft first, then a conflict, then a failed check, whatever else holds
        ({"draft": True, "conflict": True, "ci": "failure", **CLEAN}, "pull_draft"),
        ({"conflict": True, "ci": "failure", **CLEAN}, "pull_conflict"),
        ({**CLEAN, "ci": "failure", "verdict": "person"}, "pull_checks_red"),
        # nothing is missing: who merges
        ({**GREEN, "verdict": "person"}, "merge"),
        # ... the hub also with that verdict under a person's merge order
        ({**GREEN, "verdict": "person", "hub_merges": True}, "pull_hub_merge"),
        ({**GREEN, "verdict": "merge"}, "merge"),
        ({**GREEN, "verdict": "merge", "hub_merges": True}, "pull_hub_merge"),
        # the decision named an open condition beside its verdict: not ready
        ({**GREEN, "verdict": "person", "codes": frozenset({"frozen"})}, "pull_held"),
        # a repository the hub only reads has no decision: the stored `merge_ready`
        ({**GREEN, "coordinated": False, "merge_ready": True}, "merge"),
        ({**GREEN, "coordinated": False}, "pull_undecided"),
        # ... which knows neither a reviewer who requests changes nor a label
        ({**GREEN, "coordinated": False, "merge_ready": True, "changes_requested": True}, "pull_review_defects"),
        ({**GREEN, "coordinated": False, "merge_ready": True, "waits": True}, "pull_person"),
        # a coordinated repository never goes by it
        ({**GREEN, "merge_ready": True}, "pull_undecided"),
        # without a decision both reviews are asked for
        ({"ci": "success"}, "pull_review_missing"),
        ({"ci": "success", "review1": "no_defect"}, "pull_review_missing"),
        ({"ci": "success", "review1": "invalid", "review2": "no_defect"}, "pull_review_missing"),
        ({"ci": "success", "review1": "no_defect", "review2": "defects"}, "pull_review_defects"),
        ({"ci": "success", "review1": "defects"}, "pull_review_defects"),
        # ... but no review of a release and no Review 2 that follows the merge
        ({"ci": "success", "release": True}, "pull_undecided"),
        ({"ci": "success", "review1": "no_defect", "review2_after": True}, "pull_undecided"),
        ({"ci": "success", "review2_after": True}, "pull_review_missing"),
        # ... but the merge blockers of one that is there
        ({"ci": "success", "review1": "no_defect", "review2": "defects", "review2_after": True}, "pull_review_defects"),
        ({"ci": "success", "review1": "no_defect", "blockers": 1, "review2_after": True}, "pull_review_defects"),
        # with a decision the reviews it names
        ({"ci": "success", **_codes("review1")}, "pull_review_missing"),
        ({"ci": "success", "review1": "no_defect", **_codes("review2")}, "pull_review_missing"),
        ({"ci": "success", "review1": "no_defect", "review2": "defects", **_codes("review2")}, "pull_review_defects"),
        ({"ci": "success", "release": True, **_codes("release_reviews")}, "pull_review_missing"),
        ({**GREEN, "blockers": 1, **_codes("merge_blockers")}, "pull_review_defects"),
        # a new head without a review record: the count of its blockers is unknown, the reviews are missing
        ({"ci": "success", **_codes("review1", "review2", "merge_blockers")}, "pull_review_missing"),
        ({**GREEN, **_codes("changes_requested")}, "pull_review_defects"),
        ({**GREEN, "changes_requested": True}, "pull_review_defects"),
        # a condition the newer row of the reader already answers names nothing missing
        ({**GREEN, **_codes("review2")}, "pull_undecided"),
        ({**GREEN, **_codes("merge_blockers")}, "pull_undecided"),
        # the checks
        ({**CLEAN, "ci": "pending"}, "pull_checks_running"),
        ({**CLEAN, "ci": "none"}, "pull_checks_missing"),
        ({**CLEAN, "ci": "none", **_codes("frozen")}, "pull_held"),
        ({**GREEN, **_codes("named_checks", "frozen")}, "pull_checks_missing"),
        # the words of the decision tell a failed check, a running one and a missing one apart
        ({**GREEN, **_codes("migrations"), "words": frozenset({"failure"})}, "pull_checks_red"),
        ({**GREEN, **_codes("release_gate"), "words": frozenset({"pending"})}, "pull_checks_running"),
        ({**GREEN, **_codes("checks"), "words": frozenset({"missing"})}, "pull_checks_missing"),
        # a check of GitHub's merge commit that is newer than the decision
        ({**GREEN, "merge_ci": "failure"}, "pull_checks_red"),
        ({**GREEN, "merge_ci": "pending"}, "pull_checks_running"),
        # what only keeps the hub from merging: a person merges it, unless something else is open
        ({**GREEN, **_codes("protected_path")}, "merge"),
        ({**GREEN, **_codes("fork", "protected_path"), "hub_merges": True}, "merge"),
        ({**GREEN, **_codes("base_not_allowed")}, "merge"),
        ({**GREEN, **_codes("protected_path", "frozen")}, "pull_held"),
        ({**GREEN, **_codes("protected_path", "facts")}, "pull_undecided"),
        ({"ci": "success", **_codes("protected_path", "review1")}, "pull_review_missing"),
        # the hub's own merge of the head was refused, or the link asks for more than the decision
        ({**GREEN, "verdict": "merge", "hub_merges": True, "attempt": GAVE_UP}, "merge"),
        ({**GREEN, "verdict": "merge", "hub_merges": True, "attempt": LINK_HOLDS}, "pull_held"),
        ({**GREEN, "verdict": "merge", "attempt": LINK_HOLDS}, "merge"),
        # the rest of the conditions
        ({**GREEN, **_codes("waits_for", "frozen"), "waits": True}, "pull_person"),
        ({**GREEN, "waits": True}, "pull_person"),
        # the wait ended since the decision
        ({**GREEN, **_codes("waits_for")}, "pull_undecided"),
        ({**GREEN, **_codes("facts")}, "pull_undecided"),
        (GREEN, "pull_undecided"),
    ],
)
def test_what_a_pull_request_lacks(fields: dict[str, Any], expected: str) -> None:
    assert lack(Pull(**fields)) == expected


CLEAR = {"head_sha": HEAD, "draft": False, "checks": "success", "mergeable": "clean", "base_ref": "develop"}


def _outside(**fields: Any) -> dict[str, Any]:
    """A finished pull request outside the core repositories, `fields` changed."""
    return {**CLEAN, "facts": CLEAR, **fields}


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        # without GitHub's state only the reviews are known
        ({"review1": "defects"}, "pull_review_defects"),
        ({"review1": "no_defect"}, "pull_review_missing"),
        (CLEAN, "pull_unread"),
        # GitHub names another head than the reviews
        (_outside(facts={**CLEAR, "head_sha": OLD_HEAD}), "pull_unread"),
        (_outside(facts={**CLEAR, "draft": True, "mergeable": "conflict"}), "pull_draft"),
        (_outside(facts={**CLEAR, "mergeable": "conflict", "checks": "failure"}), "pull_conflict"),
        (_outside(facts={**CLEAR, "checks": "failure"}, review1="defects"), "pull_checks_red"),
        (_outside(review2="defects"), "pull_review_defects"),
        (_outside(review2=None), "pull_review_missing"),
        (_outside(facts={**CLEAR, "checks": "pending"}), "pull_checks_running"),
        (_outside(facts={**CLEAR, "checks": "none"}), "pull_checks_missing"),
        # GitHub can show no check: clean reviews stand in for them and the hub ends the draft, or it is held
        (_outside(facts={**CLEAR, "checks": "none", "no_ci": "actions_off"}), "pull_undecided"),
        (_outside(facts={**CLEAR, "checks": "none", "no_ci": "no_workflow", "draft": True}), "pull_undecided"),
        (_outside(facts={**CLEAR, "checks": "none", "no_ci": "applies", "draft": True}), "pull_draft"),
        (_outside(facts={**CLEAR, "checks": "none", "no_ci": "unread:failed"}), "pull_checks_missing"),
        (
            _outside(facts={**CLEAR, "checks": "none", "no_ci": "actions_off", "draft": True}, review2=None),
            "pull_draft",
        ),
        (
            _outside(
                facts={**CLEAR, "checks": "none", "no_ci": "actions_off", "draft": True}, hold="held:guard_sets_ready"
            ),
            "pull_held",
        ),
        (_outside(facts=CLEAR, waits=True), "pull_person"),
        (_outside(facts={**CLEAR, "mergeable": "unknown"}), "pull_undecided"),
        # who merges it
        (_outside(), "pull_undecided"),
        (_outside(hold="read_failed"), "pull_undecided"),
        (_outside(hold="held:pr_text"), "pull_held"),
        (_outside(hold="held:not_admin"), "merge"),
        # what keeps only the hub from merging, as in a core repository
        (_outside(hold="held:protected_path"), "merge"),
        (_outside(hold="held:fork"), "merge"),
        (_outside(hold="held:base_not_allowed"), "merge"),
        # an earlier pull request is open again, whatever the hub held or asked before
        (_outside(hold="held:not_admin", earlier_open=True), "pull_held"),
        (_outside(request="refused", earlier_open=True), "pull_held"),
        (_outside(request="merged", earlier_open=True), "pull_hub_merge"),
        (_outside(request="queued"), "pull_hub_merge"),
        # its own merge happened: nobody waits for a person's until the hub reads it at GitHub
        (_outside(request="merged"), "pull_hub_merge"),
        (_outside(request="refused"), "merge"),
        # the refusal names what a person waits for as well, or only what keeps the hub from merging
        (_outside(request="refused", blockers=frozenset({"changes_requested", "fork"})), "pull_held"),
        (_outside(request="refused", blockers=frozenset({"protected_path"})), "merge"),
        # the build after the refusal: held, or finished and never asked a second time
        (_outside(request="refused", hold="held:pr_text"), "pull_held"),
        (_outside(request="refused", blockers=frozenset({"pr_text"}), hold="held:asked"), "merge"),
        (_outside(request="queued", hold="held:pr_text"), "pull_hub_merge"),
        # the base changed after the ask: no request of the new base, the hub asks no second time
        (_outside(hold="held:asked"), "merge"),
        (_outside(hold="held:release_base"), "merge"),
        (_outside(hold="held:changes_requested"), "pull_held"),
    ],
)
def test_what_a_pull_request_outside_the_core_repositories_lacks(fields: dict[str, Any], expected: str) -> None:
    assert lack_outside(Outside(head=HEAD, **fields)) == expected


def test_the_task_names_the_pull_request_furthest_from_its_merge() -> None:
    assert furthest([]) is None
    assert furthest([MERGE[1]]) == "merge"
    # one finished pull request beside an unfinished one: the task does not wait for the merge
    for code in PULL_LACKS:
        assert furthest(["merge", code]) == code
    assert furthest(["pull_checks_running", "pull_review_missing", "pull_hub_merge"]) == "pull_review_missing"
    assert furthest(reversed(PULL_LACKS)) == "pull_late_silent"


def test_every_cause_of_a_late_start_has_its_reason() -> None:
    assert {lack(Pull(late=cause)) for cause in machine.LATE_CAUSES} == set(PULL_LATE)
    assert {f"pull_late_{cause}" for cause in machine.LATE_CAUSES} == set(PULL_LATE)
    assert tuple(lack(Pull(late=reason)) for reason in machine.REPEATS) == PULL_REPEATS


class Pulls:
    """Pull requests of an idle task as the hub keeps them."""

    def __init__(self, situation: Situation) -> None:
        self.situation, self.desk = situation, situation.desk
        self.repos: dict[str, str] = {}
        self.links = 0
        self.open_task()

    def open_task(self) -> None:
        """An idle task of its own for the next links."""
        self.task = self.situation.insert_task(self.desk.wg, self.situation.scene.writer.id, state="idle")
        [(self.session,)] = self.desk.rows("SELECT id FROM hub.session WHERE task_id = %s", self.task)

    def repo(self, name: str = REPO, *, coordinated: bool = True) -> str:
        if name not in self.repos:
            self.repos[name] = uuid7()
            self.desk.execute(
                "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds,"
                " coordinated) VALUES (%s, %s, %s, %s, %s, 'ok', 60, %s)",
                self.repos[name],
                self.desk.org,
                name,
                1000 + len(self.repos),
                self.situation.hub.clock(),
                coordinated,
            )
        return self.repos[name]

    def link(
        self, number: int | None, *, name: str = REPO, state: str | None = None, read_error: str | None = None
    ) -> str:
        """An open link of the task's session, named as pull request `number` (None: not named yet); its tag."""
        self.links += 1
        tag, now = f"t{self.links:041d}A", self.situation.hub.clock()
        self.desk.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
            " VALUES (%s, 1, %s, %s, %s, %s)",
            self.desk.wg,
            tag,
            self.task,
            self.session,
            now + timedelta(milliseconds=self.links - 1000),
        )
        if number is not None:
            read = None if state is None else now
            self.desk.execute(
                "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at, state,"
                " github_at, read_at, read_error) VALUES (%s, 1, %s, %s, %s, %s, 'device', %s, %s, %s, %s, %s)",
                self.desk.wg,
                tag,
                self.desk.org,
                name,
                number,
                now,
                state,
                read,
                read,
                read_error,
            )
        return tag

    def pull(self, number: int, *, name: str = REPO, coordinated: bool = True, **columns: Any) -> str:
        """A finished pull request (both reviews clean at the head, green checks), `columns` changed, and its link."""
        now = self.situation.hub.clock()
        values: dict[str, Any] = {
            "id": uuid7(),
            "org_id": self.desk.org,
            "repo_id": self.repo(name, coordinated=coordinated),
            "number": number,
            "title": "A change",
            "author": "someone",
            "draft": False,
            "state": "open",
            "base": "develop",
            "head": "feature/x",
            "head_sha": HEAD,
            "created_at": now,
            "updated_at": now,
            "mergeable": "clean",
            "mergeable_head_sha": HEAD,
            "mergeable_base_sha": BASE,
            "mergeable_current": True,
            "ci": "success",
            "class": "waiting",
            "counted": True,
            "merge_ready": False,
            "release": False,
            "read_at": now,
            "written_by": "reconcile",
        }
        for run in (1, 2):
            values |= {
                f"review{run}_count": 1,
                f"review{run}_result": "no_defect",
                f"review{run}_head_sha": HEAD,
                f"review{run}_on_head": True,
            }
        values |= columns
        self.desk.execute(
            f"INSERT INTO hub.core_pull ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))})",
            *values.values(),
        )
        return self.link(number, name=name)

    def decide(
        self,
        number: int,
        verdict: str,
        *codes: str,
        head: str = HEAD,
        assessed: str | None = None,
        words: dict[str, str] | None = None,
    ) -> None:
        """The hub's decision of the pull request on the row as it is now, with the state words of its open rules."""
        rules = [["review1", "pass", "clean"], *([code, "fail", (words or {}).get(code)] for code in codes)]
        found = {"facts": "facts_waiting"}.get(codes[0], codes[0]) if codes else None
        hold = {} if found is None else {"hold": {"kind": "assessor", "found": {"code": found, "values": {}}}}
        self.desk.execute(
            "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers,"
            " rule_version, assessed_at, facts_built_at, rules, ready_sha, source_changed_at) SELECT p.repo_id,"
            f" p.number, %s, %s, %s, %s, %s, '{engine.VERSION}', %s, %s, %s, %s, p.changed_at FROM hub.core_pull p"
            " WHERE p.repo_id = %s AND p.number = %s ON CONFLICT (repo_id, number)"
            " DO UPDATE SET head_sha = excluded.head_sha, assessed_sha = excluded.assessed_sha,"
            " verdict = excluded.verdict, blockers = excluded.blockers, assessed_at = excluded.assessed_at,"
            " facts_built_at = excluded.facts_built_at, rules = excluded.rules,"
            f" source_changed_at = excluded.source_changed_at, {decide.READY_KEPT}",
            self.desk.org,
            head,
            assessed or head,
            verdict,
            list(codes),
            self.situation.hub.clock(),
            self.situation.hub.clock(),
            Jsonb({"head": head, "stage": "feature", "authorization": "person_order", "rules": rules, **hold}),
            decide.Decision(verdict, assessed or head, codes).ready(),
            self.repo(),
            number,
        )

    def facts(self, number: int = 1, *, merge_sha: str | None = None, **facts: Any) -> None:
        """The facts the hub built of the pull request's head as it is now, pushed at this moment."""
        now = self.situation.hub.clock()
        self.desk.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " merge_sha, built_at, source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, 'develop', %s,"
            " true, %s, %s, %s FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s ON CONFLICT"
            " (repo_id, number) DO UPDATE SET head_sha = excluded.head_sha, facts = excluded.facts,"
            " merge_sha = excluded.merge_sha, built_at = excluded.built_at",
            Jsonb({"head_at": now.isoformat(), "heavy_rows_v2": "success", **facts}),
            merge_sha,
            now,
            now,
            self.repo(),
            number,
        )

    def merge_check(self) -> None:
        """A check of GitHub's merge commit of pull request 1 that runs, read now."""
        now = self.situation.hub.clock()
        self.facts(merge_sha=MERGED_HEAD)
        self.desk.execute(
            "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id,"
            " read_at) VALUES (%s, %s, %s, %s, 'check_run', 'tests', 'in_progress', NULL, 9, %s)",
            uuid7(),
            self.desk.org,
            self.repo(),
            MERGED_HEAD,
            now,
        )

    def account(self) -> str:
        """A merge account of the organization the workgroup may use; its ID."""
        now, account = self.situation.hub.clock(), uuid7()
        writer = self.situation.scene.writer.id
        self.desk.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " created_at, is_primary, owner_kind) VALUES (%s, %s, 'github', 1, 1, '{}', %s, %s, %s, %s, false, 'org')",
            account,
            self.desk.org,
            bytes(40),
            bytes(64),
            now,
            now,
        )
        self.desk.execute(
            "INSERT INTO hub.auto_merge_release (wg_id, org_id, enabled, identity_id, set_by, set_at)"
            " VALUES (%s, %s, true, %s, %s, %s)",
            self.desk.wg,
            self.desk.org,
            account,
            writer,
            now,
        )
        return account

    def enable(self, account: str) -> None:
        self.desk.execute(
            "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at) VALUES (%s, %s, %s, %s)",
            account,
            self.desk.wg,
            self.situation.scene.writer.id,
            self.situation.hub.clock(),
        )

    def change(self, number: int, **columns: Any) -> None:
        """The reader writes the row anew: `changed_at` moves (by a trigger, also for a check)."""
        self.situation.hub.clock.advance(1)
        columns["read_at"] = columns["changed_at"] = self.situation.hub.clock()
        names = ", ".join(f"{name} = %s" for name in columns)
        self.desk.execute(
            f"UPDATE hub.core_pull SET {names} WHERE repo_id = %s AND number = %s",
            *columns.values(),
            self.repo(),
            number,
        )

    def freeze(self, frozen: bool = True) -> None:
        self.desk.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, %s, %s, now())"
            " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen",
            self.desk.org,
            frozen,
            self.situation.scene.admin.id,
        )

    def settle(self, **hub: Any) -> None:
        """What the job `evaluation.hold` stores now, on a hub of the fields `hub`."""
        with self.situation.hub.pool.connection() as connection, connection.transaction():
            settle(connection, self.situation.hub.clock(), Hub(**{"records": False, **hub}))

    def kind(self, **hub: Any) -> tuple[str, str] | None:
        """The record after a pass of the job `evaluation.hold` (`settle`) and a refresh of the task."""
        self.settle(**hub)
        self.situation.refresh(self.task)
        return self.situation.kind(self.task)


@pytest.fixture
def kept(situation: Situation) -> Pulls:
    return Pulls(situation)


@pytest.fixture
def hub_merges() -> Iterator[None]:
    """The switch `hub_self_merge` on, as `selfmerge.bind` keeps it (off in every test hub)."""
    before = selfmerge._BOUND[0]
    selfmerge._BOUND[0] = True
    yield
    selfmerge._BOUND[0] = before


def test_only_a_finished_pull_request_waits_for_the_merge(kept: Pulls) -> None:
    """The order of 2026-12-26: the record named the merge as soon as a pull request was open. Now each state names what
    is missing, and the last one the merge."""
    assert kept.kind() == ("done", "idle")
    kept.pull(1, draft=True, mergeable="conflict", ci="failure")
    assert kept.kind() == ("done", "pull_draft")
    kept.change(1, draft=False)
    assert kept.kind() == ("done", "pull_conflict")
    # GitHub's answer for an earlier head says nothing of this one
    kept.change(1, mergeable_head_sha=OLD_HEAD)
    assert kept.kind() == ("done", "pull_checks_red")
    kept.change(1, mergeable="clean", mergeable_head_sha=HEAD, ci="success", review2_result="defects")
    assert kept.kind() == ("done", "pull_review_defects")
    # a review of an earlier head is none of this one
    kept.change(1, review2_on_head=False, review2_head_sha=OLD_HEAD)
    assert kept.kind() == ("done", "pull_review_missing")
    kept.change(1, review2_result="no_defect", review2_on_head=True, review2_head_sha=HEAD, ci="pending")
    assert kept.kind() == ("done", "pull_checks_running")
    kept.change(1, ci="success")
    assert kept.kind() == ("done", "pull_undecided")
    kept.decide(1, "person")
    assert kept.kind() == WAITS


def test_a_review_the_hub_did_not_start_is_named(kept: Pulls) -> None:
    """The coordinator's state of the pull request at exactly the head, as the task's own one or one of its others."""
    kept.pull(1, draft=True)
    late = {"repo": REPO, "number": 1, "head": HEAD, "late": "merge_unknown"}
    kept.desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)"
        " VALUES (%s, 'coordinator', 1, 'on', %s, 'web', %s, %s)",
        kept.task,
        kept.situation.scene.writer.id,
        kept.situation.hub.clock(),
        Jsonb(late),
    )
    assert kept.kind() == ("done", "pull_late_merge_unknown")
    for state, named in (
        ({**late, "late": None}, "pull_draft"),
        ({**late, "head": OLD_HEAD}, "pull_draft"),
        ({**late, "repeats": "many_rounds"}, "pull_late_merge_unknown"),
        ({**late, "late": None, "repeats": "many_rounds"}, "pull_many_rounds"),
        ({**late, "late": None, "repeats": "many_rounds", "head": OLD_HEAD}, "pull_draft"),
        ({"repo": REPO, "number": 2, "head": HEAD, "others": {f"{REPO}#1": late}}, "pull_late_merge_unknown"),
    ):
        kept.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state), kept.task)
        assert kept.kind() == ("done", named)


def test_a_decision_counts_only_for_exactly_the_current_head(kept: Pulls) -> None:
    kept.pull(1)
    kept.decide(1, "person", head=OLD_HEAD)
    kept.pull(2)
    kept.decide(2, "person", assessed=OLD_HEAD)
    assert kept.kind() == ("done", "pull_undecided")


def test_an_old_count_of_blockers_says_nothing_of_a_new_head(kept: Pulls) -> None:
    """`hub.core_pull` keeps the count of the newest record when the head moves: only the records of the head count."""
    kept.pull(1, open_blockers=1, review1_on_head=False, review1_head_sha=OLD_HEAD, review1_result="defects")
    kept.decide(1, "wait", "review1", "merge_blockers")
    assert kept.kind() == ("done", "pull_review_missing")


def test_a_push_to_the_base_does_not_flip_a_finished_pull_request(kept: Pulls, published: MemoryPublisher) -> None:
    """The hub decides again after a push to the base: the record keeps its reason for `SETTLES`, then says that the
    decision is missing; what is really missing is named at once."""
    context, clock = kept.situation.hub.app.state.hub, kept.situation.hub.clock
    kept.pull(1)
    kept.facts(1)
    # never finished before: the missing decision is named, however new the row is
    assert kept.kind() == ("done", "pull_undecided")
    kept.decide(1, "person")
    assert kept.kind() == WAITS
    published.clear()
    kept.change(1, mergeable_current=False)
    assert jobs.recheck(context) == 0
    kept.decide(1, "unknown", "facts")
    assert jobs.recheck(context) == 0
    assert kept.kind() == WAITS
    assert attention_frames(published) == []
    kept.change(1, draft=True)
    assert kept.kind() == ("done", "pull_draft")
    kept.change(1, draft=False)
    kept.decide(1, "person")
    assert kept.kind() == WAITS
    kept.decide(1, "unknown", "facts")
    clock.advance(pulls.SETTLES.total_seconds() + 1)
    assert jobs.recheck(context) == 1
    assert kept.situation.kind(kept.task) == ("done", "pull_undecided")


def test_a_later_pull_request_never_takes_the_reason_of_an_earlier_one(kept: Pulls) -> None:
    """The record keeps `merge` over a push to the base only for the pull requests it spoke of, at the head the hub
    decided on; a new label is named at once."""
    kept.pull(1)
    kept.decide(1, "person")
    assert kept.kind() == WAITS
    kept.situation.hub.clock.advance(60)
    kept.pull(2)
    assert kept.kind() == ("done", "pull_undecided")
    kept.decide(2, "person")
    assert kept.kind() == WAITS
    person_waits.wait(kept.desk, number=2)
    kept.change(2)
    assert kept.kind() == ("done", "pull_person")
    person_waits.end(kept.desk, number=2)
    kept.change(2)
    kept.decide(2, "person")
    assert kept.kind() == WAITS
    # a new head the hub did not decide on yet, a release pull request without reviews to wait for
    kept.change(2, release=True, head_sha=OLD_HEAD)
    assert kept.kind() == ("done", "pull_undecided")


def test_a_later_head_never_takes_the_reason_of_an_earlier_one(kept: Pulls) -> None:
    """The hub decides on a new head before the record is written anew, but never finds it ready: `merge` spoke of the
    head before it. A head that was ready keeps it while the hub waits for GitHub's state."""
    kept.pull(1)
    kept.facts(1)
    kept.decide(1, "person")
    assert kept.kind() == WAITS
    for verdict, codes in (("unknown", ["facts"]), ("wait", ["not_mergeable"])):
        kept.change(1, mergeable_current=False)
        kept.decide(1, verdict, *codes)
        assert kept.kind() == WAITS
    kept.change(1, release=True, head_sha=OLD_HEAD)
    kept.decide(1, "unknown", "facts", head=OLD_HEAD)
    record = kept.desk.rows("SELECT category, reason, since FROM hub.task_attention WHERE task_id = %s", kept.task)
    # before the hub built the facts of the new head, and with them; the record stands as if it was not read since, so
    # its time lies after the push of the new head
    record = [(*record[0][:2], kept.situation.hub.clock() + timedelta(seconds=30))]
    for built in (False, True):
        kept.desk.execute(
            "UPDATE hub.task_attention SET category = %s, reason = %s, since = %s WHERE task_id = %s",
            *record[0],
            kept.task,
        )
        if built:
            kept.facts(1)
        assert kept.kind() == ("done", "pull_undecided")


def test_a_ready_head_of_a_fork_keeps_the_merge_over_a_push_to_the_base(kept: Pulls) -> None:
    """The facts of a fork's head name the time of their build, not of its push: only the decision says it was ready."""
    kept.pull(1)
    kept.decide(1, "blocked", "fork")
    assert kept.kind() == WAITS
    kept.change(1, mergeable_current=False)
    kept.facts(1)
    kept.decide(1, "wait", "not_mergeable", "fork")
    assert kept.kind() == WAITS


def test_a_ready_head_stands_until_the_hub_decides_again(kept: Pulls) -> None:
    """The last decision says itself that the head was ready; one that named an open condition never did."""
    kept.pull(1)
    kept.decide(1, "blocked", "protected_path")
    assert kept.kind() == WAITS
    kept.change(1, mergeable_current=False)
    assert kept.kind() == WAITS
    kept.decide(1, "wait", "frozen")
    kept.change(1, mergeable_current=True)
    assert kept.kind() == ("done", "pull_undecided")


def test_a_check_of_the_merge_commit_that_is_newer_than_the_decision(kept: Pulls) -> None:
    """A check of GitHub's merge commit moves no time of the row: a decision on older facts does not stand."""
    kept.pull(1)
    kept.decide(1, "person")
    assert kept.kind() == WAITS
    kept.situation.hub.clock.advance(5)
    kept.merge_check()
    assert kept.kind() == ("done", "pull_checks_running")
    kept.desk.execute("UPDATE hub.core_check SET status = 'completed', conclusion = 'failure'")
    assert kept.kind() == ("done", "pull_checks_red")
    kept.desk.execute("UPDATE hub.core_check SET conclusion = 'success'")
    assert kept.kind() == WAITS


def test_a_newer_check_that_runs_hides_no_failed_one_of_the_merge_commit(kept: Pulls) -> None:
    kept.pull(1)
    kept.merge_check()
    kept.desk.execute("UPDATE hub.core_check SET name = 'lint', status = 'completed', conclusion = 'failure'")
    kept.situation.hub.clock.advance(5)
    kept.decide(1, "wait", "checks", words={"checks": "failure"})
    assert kept.kind() == ("done", "pull_checks_red")
    kept.situation.hub.clock.advance(5)
    kept.merge_check()
    assert kept.kind() == ("done", "pull_checks_red")
    kept.desk.execute("UPDATE hub.core_check SET conclusion = 'success' WHERE name = 'lint'")
    assert kept.kind() == ("done", "pull_checks_running")


def test_the_decision_tells_a_failed_a_running_and_a_missing_check_apart(kept: Pulls) -> None:
    """The migrations of the head are judged apart from its checks: a failed judgement is no missing check."""
    kept.pull(1)
    for word, reason in (("failure", "red"), ("pending", "running"), ("missing", "missing")):
        kept.decide(1, "wait", "migrations", words={"migrations": word})
        assert kept.kind() == ("done", f"pull_checks_{reason}")


def test_migrations_the_hub_could_not_read_are_no_failed_ones(kept: Pulls) -> None:
    """The build keeps `failure` also for migrations it could not judge (`hubfacts.MIGRATIONS_UNREAD`): the hub waits
    for GitHub then, and a person's merge never stands beside it."""
    kept.pull(1)
    kept.facts(1, migrations_unread=True)
    for codes in (["migrations"], ["migrations", "protected_path"]):
        kept.decide(1, "wait", *codes, words={"migrations": "failure"})
        assert kept.kind() == ("done", "pull_undecided")
    kept.facts(1)
    assert kept.kind() == ("done", "pull_checks_red")


@pytest.mark.parametrize("code", ["checks", "checks_without_ci"])
def test_a_light_check_that_is_missing_or_runs_is_no_failed_one(kept: Pulls, code: str) -> None:
    """The hub's gate keeps the word `failure` for the checks also while a light check did not start or runs
    (`hubfacts._gate_holds`): only a check that failed at the head or at GitHub's merge commit is named red."""
    kept.pull(1, ci="none", review1_on_head=False, review1_head_sha=OLD_HEAD)
    kept.decide(1, "wait", "review1", code, words={code: "failure"})
    assert kept.kind() == ("done", "pull_review_missing")
    for ci, reason in (("none", "missing"), ("success", "missing"), ("pending", "running"), ("failure", "red")):
        kept.change(1, ci=ci, review1_on_head=True, review1_head_sha=HEAD)
        kept.decide(1, "wait", code, words={code: "failure"})
        assert kept.kind() == ("done", f"pull_checks_{reason}")
    # a check of the merge commit the decision knows already: red only while it is one that failed
    kept.change(1, ci="success")
    kept.merge_check()
    kept.desk.execute("UPDATE hub.core_check SET status = 'completed', conclusion = 'failure'")
    kept.decide(1, "wait", code, words={code: "failure"})
    assert kept.kind() == ("done", "pull_checks_red")
    # ... running while it is one that runs
    kept.desk.execute("UPDATE hub.core_check SET status = 'in_progress', conclusion = NULL")
    assert kept.kind() == ("done", "pull_checks_running")
    kept.desk.execute("UPDATE hub.core_check SET status = 'completed', conclusion = 'success'")
    assert kept.kind() == ("done", "pull_checks_missing")


def test_a_pull_request_only_a_person_can_merge_waits_for_the_merge(kept: Pulls) -> None:
    kept.pull(1)
    kept.decide(1, "blocked", "protected_path")
    assert kept.kind() == WAITS
    kept.freeze()
    kept.decide(1, "blocked", "frozen", "protected_path")
    assert kept.kind() == ("done", "pull_held")


@pytest.mark.parametrize("verdict", ["person", "merge"])
def test_a_decision_on_facts_that_are_too_old_says_nothing_of_the_merge(
    kept: Pulls, hub_merges: None, verdict: str
) -> None:
    """Red on the old state: at 601 s every page said that the hub reads the pull request again, and the task still that
    only the merge is missing, or that the hub merges it."""
    kept.pull(1)
    kept.decide(1, verdict)
    kept.enable(kept.account())
    ready = WAITS if verdict == "person" else ("done", "pull_hub_merge")
    kept.situation.hub.clock.advance(review_source.FACTS_MAX_AGE_S)
    assert kept.kind() == ready
    kept.situation.hub.clock.advance(1)
    assert kept.kind() == ("done", "pull_undecided")
    kept.decide(1, verdict)
    assert kept.kind() == ready


def test_the_task_names_what_holds_the_merge_beside_the_decision(kept: Pulls, hub_merges: None) -> None:
    """Red on the old state: a freeze or a closed gate that is newer than the decision left "the hub merges it". Where
    only the hub's executor is missing, a person merges."""
    kept.pull(1)
    kept.decide(1, "merge")
    kept.enable(kept.account())
    assert kept.kind() == ("done", "pull_hub_merge")
    kept.freeze()
    assert kept.kind() == ("done", "pull_held")
    kept.freeze(False)
    assert kept.kind() == ("done", "pull_hub_merge")
    assert kept.kind(gates=(engine.CRITERIA,)) == ("done", "pull_held")
    assert kept.kind(gates=(decide.UNASSESSED,)) == ("done", "pull_undecided")
    assert kept.kind(executor=False) == WAITS
    assert kept.kind() == ("done", "pull_hub_merge")


def test_a_check_that_runs_again_at_the_same_head_ends_an_older_decision(kept: Pulls) -> None:
    kept.pull(1)
    kept.decide(1, "person")
    assert kept.kind() == WAITS
    kept.change(1, ci="pending")
    assert kept.kind() == ("done", "pull_checks_running")
    kept.change(1, ci="success", review_decision="CHANGES_REQUESTED")
    assert kept.kind() == ("done", "pull_review_defects")


def test_an_unknown_decision_is_none(kept: Pulls) -> None:
    kept.pull(1)
    kept.decide(1, "unknown", "facts")
    assert kept.kind() == ("done", "pull_undecided")


def test_a_pull_request_that_waits_for_a_named_person_is_no_step_of_the_owner(kept: Pulls) -> None:
    kept.pull(1)
    person_waits.wait(kept.desk, number=1)
    kept.decide(1, "blocked", "waits_for")
    assert kept.kind() == ("done", "pull_person")
    served = kept.situation.scene.writer.browser.get(f"/v1/tasks/{kept.task}").json()["attention"]
    assert (served["agent_state"], served["situation"], served["overview"]) == ("pull", "pull", "no_agent")
    assert (served["work_state"], served["next_action"], served["since_kind"]) == ("noagent", None, "pull")


def test_several_pull_requests_name_the_furthest_and_wait_only_when_all_are_finished(kept: Pulls) -> None:
    kept.pull(1)
    kept.decide(1, "person")
    kept.pull(2, review1_result=None, review1_on_head=False, review1_head_sha=None, review1_count=0)
    kept.pull(3, draft=True)
    assert kept.kind() == ("done", "pull_draft")
    # one the hub knows as merged or closed counts no more, although its link has no outcome yet
    kept.change(3, state="closed")
    assert kept.kind() == ("done", "pull_review_missing")
    kept.change(2, state="merged")
    assert kept.kind() == WAITS
    kept.change(1, state="merged")
    assert kept.kind() == ("done", "idle")


def test_a_pull_request_the_hub_does_not_read_is_named_as_unknown(kept: Pulls) -> None:
    kept.link(None)
    assert kept.kind() == ("done", "pull_unread")
    # named, but of no listed repository; one GitHub reported as ended does not count
    kept.link(7, name="example-org/elsewhere")
    assert kept.kind() == ("done", "pull_unread")
    kept.desk.execute("DELETE FROM hub.pr_link WHERE task_id = %s", kept.task)
    kept.link(8, name="example-org/elsewhere", state="merged")
    assert kept.kind() == ("done", "idle")
    # the newest read failed: it may have been reopened since
    kept.link(9, name="example-org/elsewhere", state="closed", read_error="unavailable")
    assert kept.kind() == ("done", "pull_unread")


@pytest.fixture
def keeps_outside() -> Iterator[None]:
    """The hub keeps pull requests outside the core repositories, as `outside.bind` keeps it."""
    before = outside._BOUND[0]
    outside._BOUND[0] = True
    yield
    outside._BOUND[0] = before


def test_the_switches_of_the_pull_requests_outside_the_core_repositories(keeps_outside: None) -> None:
    outside.bind(Switches("dev", frozenset({PULL_RECORDS_ALL_REPOSITORIES})))
    assert not outside.kept()
    outside.bind(Switches("dev", frozenset({PULL_RECORDS, PULL_RECORDS_ALL_REPOSITORIES})))
    assert outside.kept()


def test_a_pull_request_outside_the_core_repositories_reads_its_review_records(
    kept: Pulls, keeps_outside: None
) -> None:
    name, pull, now = "example-org/elsewhere", uuid7(), kept.situation.hub.clock()
    kept.link(7, name=name)
    kept.desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) VALUES (%s, %s, %s, %s, 7, %s, %s, %s, %s, %s)",
        pull,
        kept.desk.org,
        kept.desk.wg,
        name,
        HEAD,
        kept.task,
        now,
        now,
        now,
    )

    def record(head: str, run: int, blockers: int) -> None:
        kept.desk.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, 7, 'review', %s, %s, %s, %s, %s, 1,"
            " ARRAY['model-a'], %s, 0, 0)",
            uuid7(),
            kept.desk.org,
            kept.desk.wg,
            pull,
            head,
            kept.session,
            kept.task,
            now,
            run,
            blockers,
        )

    assert kept.kind() == ("done", "pull_review_missing")
    record(HEAD, 1, 1)
    assert kept.kind() == ("done", "pull_review_defects")
    # a new head: the records of the earlier one say nothing of it
    kept.desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s", OLD_HEAD)
    assert kept.kind() == ("done", "pull_review_missing")
    record(OLD_HEAD, 1, 0)
    record(OLD_HEAD, 2, 0)
    # the hub does not read the repository at GitHub
    assert kept.kind() == ("done", "pull_unread")
    # a head that only takes the base branch in has the reviews carried over to it (ADR-2930)
    taken_in = "4" * 40
    kept.desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s", taken_in)
    assert kept.kind() == ("done", "pull_review_missing")
    kept.desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at,"
        " run, passes, models, blockers, todos, hints, carried_from, carried_head, carried_proof)"
        " SELECT gen_random_uuid(), org_id, wg_id, pull_id, number, 'carried_review', %s, session_id, task_id, at,"
        " run, passes, models, blockers, todos, hints, id, head_sha, 'patch' FROM hub.pull_record WHERE head_sha = %s",
        taken_in,
        OLD_HEAD,
    )
    assert kept.kind() == ("done", "pull_unread")
    kept.desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s", OLD_HEAD)
    kept.desk.execute(
        "UPDATE hub.pull_record_pull SET state = 'open', facts = %s, read_at = %s, merge_head = head_sha,"
        " merge_base = 'develop', merge_facts = '{}', merge_failure = 'held:not_admin'",
        Jsonb({**CLEAR, "head_sha": OLD_HEAD}),
        now,
    )
    assert kept.kind() == WAITS

    def seen(**facts: Any) -> None:
        kept.desk.execute(
            "UPDATE hub.pull_record_pull SET facts = %s WHERE number = 7",
            Jsonb({**CLEAR, "head_sha": OLD_HEAD, **facts}),
        )

    # another base at the same head: the hold spoke of the earlier one
    seen(base_ref="release")
    assert kept.kind() == ("done", "pull_undecided")
    # an earlier pull request its text names is open, was closed and is open again
    seen(after_pulls=[6])
    assert kept.kind() == WAITS
    kept.desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at, state) SELECT %s, org_id, wg_id, repo, 6, head_sha, task_id, head_at, created_at, updated_at,"
        " 'closed' FROM hub.pull_record_pull WHERE number = 7",
        uuid7(),
    )
    assert kept.kind() == WAITS
    kept.desk.execute("UPDATE hub.pull_record_pull SET state = 'open' WHERE number = 6")
    assert kept.kind() == ("done", "pull_held")
    seen()
    kept.desk.execute("UPDATE hub.pull_record_pull SET merge_failure = NULL, merge_asked = head_sha WHERE number = 7")
    kept.desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, %s, 7, 'develop', %s, 'hub',"
        " 'records_outside', 'key-00001', 'queued', %s, %s)",
        uuid7(),
        kept.desk.org,
        kept.desk.wg,
        name,
        OLD_HEAD,
        now,
        now,
    )
    assert kept.kind() == ("done", "pull_hub_merge")
    kept.desk.execute("UPDATE hub.merge_request SET state = 'refused', ended_at = %s", now)
    assert kept.kind() == WAITS
    kept.desk.execute("UPDATE hub.merge_request SET blockers = '{changes_requested,fork}'")
    assert kept.kind() == ("done", "pull_held")
    # the refused request was one into the earlier base
    seen(base_ref="release")
    kept.desk.execute("UPDATE hub.pull_record_pull SET merge_base = 'release' WHERE number = 7")
    assert kept.kind() == ("done", "pull_undecided")
    # its next build passes, and the hub asks for a head once
    kept.desk.execute("UPDATE hub.pull_record_pull SET merge_failure = 'held:asked' WHERE number = 7")
    assert kept.kind() == WAITS
    kept.desk.execute("UPDATE hub.pull_record_pull SET state = 'merged'")
    assert kept.kind() == ("done", "idle")
    # off: the hub keeps none of them
    outside._BOUND[0] = False
    assert kept.kind() == ("done", "pull_unread")


def test_a_repository_the_hub_only_reads_waits_by_its_stored_state(kept: Pulls) -> None:
    kept.pull(1, name="example-org/outside", coordinated=False)
    assert kept.kind() == ("done", "pull_undecided")
    kept.desk.execute("UPDATE hub.core_pull SET merge_ready = true")
    assert kept.kind() == WAITS


def test_the_hub_merges_a_finished_pull_request_itself(kept: Pulls, hub_merges: None) -> None:
    """With `hub_self_merge` nobody waits for a person's merge of a pull request the hub merges - unless the
    workgroup has no merge account, or it or a link of the pull request is set off."""
    tag = kept.pull(1)
    kept.decide(1, "merge")
    # without a merge account the hub cannot merge: a person does
    assert kept.kind() == WAITS
    writer, now = kept.situation.scene.writer.id, kept.situation.hub.clock()
    account = kept.account()
    # the account is not enabled for the workgroup: no valid one
    assert kept.kind() == WAITS
    kept.enable(account)
    assert kept.kind() == ("done", "pull_hub_merge")
    kept.desk.execute("UPDATE hub.auto_merge_release SET enabled = false")
    assert kept.kind() == WAITS
    kept.desk.execute("UPDATE hub.auto_merge_release SET enabled = true")
    assert kept.kind() == ("done", "pull_hub_merge")
    kept.desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at, repo_id, number)"
        " VALUES (%s, 1, %s, 'off', '{}', %s, %s, %s, 1)",
        kept.desk.wg,
        tag,
        writer,
        now,
        kept.repo(),
    )
    assert kept.kind() == WAITS


def test_a_merge_order_of_a_person_lets_the_hub_merge(kept: Pulls) -> None:
    """An order lifts the verdict `person` of a feature head; without a merge account a person merges."""
    tag, now, writer = kept.pull(1), kept.situation.hub.clock(), kept.situation.scene.writer.id
    kept.facts(1)
    kept.decide(1, "person")
    kept.enable(kept.account())
    assert kept.kind() == WAITS
    involvement = uuid7()
    kept.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'created', %s, %s, %s)",
        involvement,
        kept.desk.wg,
        tag,
        kept.task,
        kept.session,
        "A" * 379,
        now,
        now,
    )
    kept.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
        " VALUES (%s, %s, %s, 1, %s, 'created', 'operation', %s, %s)",
        involvement,
        kept.desk.org,
        kept.repo(),
        kept.task,
        uuid7(),
        now,
    )
    kept.desk.execute(
        "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, %s, 'develop', %s, %s)",
        uuid7(),
        kept.desk.org,
        kept.desk.wg,
        writer,
        REPO,
        writer,
        now,
    )
    assert kept.kind() == ("done", "pull_hub_merge")
    # the hub decides again after a push to the base: the task's one link keeps its reason
    kept.change(1, mergeable_current=False)
    assert kept.kind() == ("done", "pull_hub_merge")
    kept.decide(1, "unknown", "facts")
    assert kept.kind() == ("done", "pull_hub_merge")
    kept.decide(1, "person")
    kept.desk.execute("UPDATE hub.auto_merge_release SET enabled = false")
    assert kept.kind() == WAITS
    kept.desk.execute("UPDATE hub.auto_merge_release SET enabled = true")
    kept.desk.execute("UPDATE hub.auto_merge_order SET ended_at = %s, ended_by = %s", now, writer)
    assert kept.kind() == WAITS


def test_the_hubs_own_merge_that_ended_leaves_it_to_a_person(kept: Pulls, hub_merges: None) -> None:
    """What the hub's auto-merge of the link says of exactly the head: refused, stopped or not to be handed over, a
    person merges; what the link asks for beside the decision holds it."""
    tag = kept.pull(1)
    kept.decide(1, "merge")
    kept.enable(kept.account())
    kept.desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, refusals, updated_at, head_sha)"
        " VALUES (%s, 1, %s, 'waiting', 'outdated', 1, %s, %s)",
        kept.desk.wg,
        tag,
        kept.situation.hub.clock(),
        HEAD,
    )
    assert kept.kind() == ("done", "pull_hub_merge")
    for reason in ("refused", *conditions.HAND_OVER):
        kept.desk.execute("UPDATE hub.auto_merge_state SET reason = %s", reason)
        assert kept.kind() == WAITS
    for reason in ("approvals", "named_checks", "quiet_time"):
        kept.desk.execute("UPDATE hub.auto_merge_state SET reason = %s", reason)
        assert kept.kind() == ("done", "pull_held")
    kept.desk.execute("UPDATE hub.auto_merge_state SET state = 'stopped', reason = 'stopped'")
    assert kept.kind() == WAITS
    # an attempt at an earlier head says nothing of this one
    kept.desk.execute("UPDATE hub.auto_merge_state SET head_sha = %s", OLD_HEAD)
    assert kept.kind() == ("done", "pull_hub_merge")


def test_a_task_with_more_links_than_a_statement_reads_names_the_furthest_of_all(
    kept: Pulls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The oldest link lies on the last page: it is read as the newest ones are."""
    monkeypatch.setattr(pulls, "LINKS", 2)
    for number in range(1, 6):
        kept.pull(number)
        kept.decide(number, "person")
    assert kept.kind() == WAITS
    kept.change(1, draft=True)
    assert kept.kind() == ("done", "pull_draft")


def test_a_task_with_more_links_than_a_refresh_reads_is_completed_by_the_job(
    kept: Pulls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The oldest link lies beyond the pages a refresh reads: the minute job reads every link, and a refresh keeps what
    it found."""
    context = kept.situation.hub.app.state.hub
    monkeypatch.setattr(pulls, "LINKS", 1)
    monkeypatch.setattr(pulls, "PAGES", 2)
    for number in range(1, 6):
        kept.pull(number)
        kept.decide(number, "person")
    kept.change(1, draft=True)
    # the hub did not look at all of them and never claims the merge
    assert kept.kind() == ("done", "pull_unread")
    assert jobs.recheck(context) == 1
    assert kept.situation.kind(kept.task) == ("done", "pull_draft")
    assert kept.kind() == ("done", "pull_draft")
    assert jobs.recheck(context) == 0
    kept.change(1, draft=False)
    kept.decide(1, "person")
    kept.settle()
    assert jobs.recheck(context) == 1
    assert kept.kind() == WAITS
    # what a refresh reads itself is named at once
    kept.change(5, ci="failure")
    assert kept.kind() == ("done", "pull_checks_red")
    kept.desk.execute("UPDATE hub.core_pull SET state = 'merged'")
    assert jobs.recheck(context) == 1
    assert kept.kind() == ("done", "idle")
    assert jobs.recheck(context) == 0


def test_links_of_one_moment_are_read_once_each(kept: Pulls, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pages go on after the last link by its time, key epoch and tag, so links of the same time are neither left
    out nor read for ever."""
    monkeypatch.setattr(pulls, "LINKS", 1)
    for number in range(1, 6):
        kept.pull(number)
        kept.decide(number, "person")
    kept.desk.execute("UPDATE hub.pr_link SET created_at = %s", kept.situation.hub.clock())
    kept.change(5, ci="failure")
    assert kept.kind() == ("done", "pull_checks_red")
    kept.change(5, ci="success")
    kept.change(1, ci="failure")
    assert kept.kind() == ("done", "pull_checks_red")


def test_the_recheck_follows_the_pull_requests(kept: Pulls, published: MemoryPublisher) -> None:
    """A review, a check or a decision is no write to the task: the minute job corrects the record, also one an earlier
    release stored as waiting for the merge, and writes nothing while nothing moved."""
    context = kept.situation.hub.app.state.hub
    kept.pull(1, draft=True)
    kept.situation.insert_record(
        kept.task, kept.desk.wg, kept.situation.scene.writer.id, WAITS, kept.situation.hub.clock()
    )
    published.clear()
    assert jobs.recheck(context) == 1
    assert kept.situation.kind(kept.task) == ("done", "pull_draft")
    assert [data["reason"] for _, data in attention_frames(published)] == ["pull_draft"]
    assert jobs.recheck(context) == 0
    kept.change(1, draft=False)
    kept.decide(1, "person")
    kept.settle()
    assert jobs.recheck(context) == 1
    assert kept.situation.kind(kept.task) == WAITS
    kept.change(1, state="merged")
    assert jobs.recheck(context) == 1
    assert kept.situation.kind(kept.task) == ("done", "idle")
    assert jobs.recheck(context) == 0


def test_the_end_of_a_check_changes_the_status_without_a_pass(
    kept: Pulls, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR-1517 section 12, rule E-105: what the hub tells of a changed pull request brings the status of its resting
    task up to it, and the minute job then finds nothing. Red before: it waited for that job."""
    monkeypatch.setattr(noted, "NOTED", coordinator_noted.Noted())
    monkeypatch.setattr(jobs, "_caught_up", [True])
    context = kept.situation.hub.app.state.hub
    kept.pull(1, ci="pending")
    kept.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
        " VALUES (%s, %s, %s, 1, %s, 'created', 'operation', %s, now())",
        uuid7(),
        kept.desk.org,
        kept.repo(),
        kept.task,
        uuid7(),
    )
    assert kept.kind() == ("done", "pull_checks_running")
    for columns, expected in (
        ({"ci": "failure"}, ("done", "pull_checks_red")),
        ({"state": "merged"}, ("done", "idle")),
    ):
        kept.change(1, **columns)
        published.clear()
        told.announce([(UUID(kept.repo()), 1)])
        guard.step_noted(context)
        assert kept.situation.kind(kept.task) == expected
        assert [data["reason"] for _, data in attention_frames(published)] == [expected[1]]
        jobs.recheck(context)
    assert "caught" not in caplog.text
    kept.change(1, state="open")
    jobs.recheck(context)
    assert f"attention.recheck caught what no event brought (a defect of the event path): {kept.task}" in caplog.text


@pytest.mark.timing
def test_the_statement_of_the_job_answers_within_the_bound(kept: Pulls) -> None:
    """ADR-1191: every statement within the maximum in each single run, also with as many tasks as the job names in one
    and as many open links of each as it reads, each a pull request with its decision, facts and newer checks."""
    tasks = []
    for place in range(jobs.PULLED):
        kept.open_task()
        tasks.append(UUID(str(kept.task)))
        for number in range(place * 100 + 1, place * 100 + pulls.LINKS + 2):
            kept.pull(number)
            kept.facts(number, merge_sha=MERGED_HEAD, migrations_unread=True)
            # open rules on the checks: the statement also looks for every check of the merge commit
            kept.decide(number, "wait", "checks", "migrations", words={"checks": "failure", "migrations": "failure"})
        kept.situation.insert_record(kept.task, kept.desk.wg, kept.situation.scene.writer.id, WAITS, NOW)
    now = kept.situation.hub.clock()
    kept.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " SELECT gen_random_uuid(), %s, %s, %s, 'check_run', 'check ' || n, CASE n WHEN 1 THEN 'in_progress' ELSE"
        " 'completed' END, CASE n WHEN 1 THEN NULL ELSE 'success' END, n, %s FROM generate_series(1, 30) n",
        kept.desk.org,
        kept.repo(),
        MERGED_HEAD,
        now + timedelta(seconds=1),
    )
    kept.enable(kept.account())
    kept.settle()
    slowest = 0.0
    with kept.situation.hub.pool.connection() as connection:
        for _ in range(20):
            started = time.perf_counter()
            found = pulls.lacks_sent(connection, tasks, now, every=True)
            pages = found()
            slowest = max(slowest, time.perf_counter() - started)
            assert pages == dict.fromkeys(tasks, "pull_checks_running")
    print(f"ADR-1191 lacks_sent ({jobs.PULLED} tasks, {pulls.LINKS} links each): {slowest * 1000:.2f} ms")
    assert slowest < maximum.DEFAULT_SECONDS


def test_a_failed_task_asks_its_pull_requests_only_for_used_up_wakes(
    kept: Pulls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the column beside it was asked, never null, so each failed task with an open link read them."""
    kept.task = kept.situation.insert_task(kept.desk.wg, kept.situation.scene.writer.id, state="failed")
    [(kept.session,)] = kept.desk.rows("SELECT id FROM hub.session WHERE task_id = %s", kept.task)
    kept.link(None)
    asked: list[UUID] = []
    plain = pulls.lacks_sent

    def lacks(connection: Any, tasks: Any, *args: Any, **named: Any) -> Any:
        asked.extend(tasks)
        return plain(connection, tasks, *args, **named)

    monkeypatch.setattr(pulls, "lacks_sent", lacks)
    task = UUID(str(kept.task))
    with kept.situation.hub.pool.connection() as connection:
        store.read_inputs_all(connection, [task], NOW)
        assert asked == []
        [row] = connection.execute(*store._inputs_query([task], NOW)).fetchall()
    used_up = list(row[1:])
    used_up[24] = "limit"
    assert store._asks_pulls(tuple(used_up))


def test_no_task_sends_no_statement() -> None:
    assert pulls.lacks_sent(None, [], NOW)() == {}  # type: ignore[arg-type]
