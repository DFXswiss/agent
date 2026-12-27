"""U-HUB-attention (rule 6, `agent_hub.attention.pulls`): an idle task with open pull requests of its own shows "waiting
for the merge" only while a person's merge is all that is missing; every other lack is named. First the rule of one pull
request as a table, then the statement over real rows of `hub.pr_link`, `hub.pr_link_pull`, `hub.core_repo`,
`hub.core_pull` and `hub.core_pull_decision` through `store.refresh`, and the minute job that follows them."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.attention import jobs, pulls
from agent_hub.attention.derive import MERGE, PULL_LACKS, PULL_LATE
from agent_hub.attention.pulls import Pull, furthest, lack
from agent_hub.automerge import selfmerge
from agent_hub.coordinator import machine
from agent_hub.crypto.ids import uuid7
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.attention.support import Situation, attention_frames

HEAD, OLD_HEAD, BASE = "1" * 40, "2" * 40, "a" * 40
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
        # a draft first, then a conflict, then a failed check, whatever else holds
        ({"draft": True, "conflict": True, "ci": "failure", **CLEAN}, "pull_draft"),
        ({"conflict": True, "ci": "failure", **CLEAN}, "pull_conflict"),
        ({**CLEAN, "ci": "failure", "verdict": "person"}, "pull_checks_red"),
        # nothing is missing: who merges
        ({**GREEN, "verdict": "person"}, "merge"),
        ({**GREEN, "verdict": "person", "hub_merges": True}, "merge"),
        ({**GREEN, "verdict": "merge"}, "merge"),
        ({**GREEN, "verdict": "merge", "hub_merges": True}, "pull_hub_merge"),
        # the decision named an open condition beside its verdict: not ready
        ({**GREEN, "verdict": "person", "codes": frozenset({"frozen"})}, "pull_held"),
        # a repository the hub only reads has no decision: the stored `merge_ready`
        ({**GREEN, "coordinated": False, "merge_ready": True}, "merge"),
        ({**GREEN, "coordinated": False}, "pull_undecided"),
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
        # the rest of the conditions
        ({**GREEN, **_codes("waits_for", "frozen")}, "pull_person"),
        ({**GREEN, **_codes("protected_path", "facts")}, "pull_held"),
        ({**GREEN, **_codes("facts")}, "pull_undecided"),
        (GREEN, "pull_undecided"),
    ],
)
def test_what_a_pull_request_lacks(fields: dict[str, Any], expected: str) -> None:
    assert lack(Pull(**fields)) == expected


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


class Pulls:
    """Pull requests of an idle task as the hub keeps them."""

    def __init__(self, situation: Situation) -> None:
        self.situation, self.desk = situation, situation.desk
        self.repos: dict[str, str] = {}
        self.links = 0
        self.task = situation.insert_task(self.desk.wg, situation.scene.writer.id, state="idle")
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

    def link(self, number: int | None, *, name: str = REPO, state: str | None = None) -> str:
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
            now + timedelta(seconds=self.links),
        )
        if number is not None:
            read = None if state is None else now
            self.desk.execute(
                "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at, state,"
                " github_at, read_at) VALUES (%s, 1, %s, %s, %s, %s, 'device', %s, %s, %s, %s)",
                self.desk.wg,
                tag,
                self.desk.org,
                name,
                number,
                now,
                state,
                read,
                read,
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

    def decide(self, number: int, verdict: str, *codes: str, head: str = HEAD, assessed: str | None = None) -> None:
        """The hub's decision of the pull request on the row as it is now."""
        self.desk.execute(
            "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers,"
            " rule_version, assessed_at, source_changed_at) SELECT p.repo_id, p.number, %s, %s, %s, %s, %s, 'mp-x', %s,"
            " p.changed_at FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s ON CONFLICT (repo_id, number)"
            " DO UPDATE SET head_sha = excluded.head_sha, assessed_sha = excluded.assessed_sha,"
            " verdict = excluded.verdict, blockers = excluded.blockers, assessed_at = excluded.assessed_at,"
            " source_changed_at = excluded.source_changed_at",
            self.desk.org,
            head,
            assessed or head,
            verdict,
            list(codes),
            self.situation.hub.clock(),
            self.repo(),
            number,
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

    def kind(self) -> tuple[str, str] | None:
        """The record after a refresh of the task."""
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
    account = uuid7()
    kept.desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary, owner_kind) VALUES (%s, %s, 'github', 1, 1, '{}', %s, %s, %s, %s, false, 'org')",
        account,
        kept.desk.org,
        bytes(40),
        bytes(64),
        now,
        now,
    )
    kept.desk.execute(
        "INSERT INTO hub.auto_merge_release (wg_id, org_id, enabled, identity_id, set_by, set_at)"
        " VALUES (%s, %s, true, %s, %s, %s)",
        kept.desk.wg,
        kept.desk.org,
        account,
        writer,
        now,
    )
    # the account is not enabled for the workgroup: no valid one
    assert kept.kind() == WAITS
    kept.desk.execute(
        "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at) VALUES (%s, %s, %s, %s)",
        account,
        kept.desk.wg,
        writer,
        now,
    )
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
    # more links than all pages hold: the hub did not look at all of them and never claims the merge
    kept.change(1, draft=False)
    kept.decide(1, "person")
    monkeypatch.setattr(pulls, "PAGES", 2)
    assert kept.kind() == ("done", "pull_unread")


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
    assert jobs.recheck(context) == 1
    assert kept.situation.kind(kept.task) == WAITS
    kept.change(1, state="merged")
    assert jobs.recheck(context) == 1
    assert kept.situation.kind(kept.task) == ("done", "idle")
    assert jobs.recheck(context) == 0


def test_no_task_sends_no_statement() -> None:
    assert pulls.lacks_sent(None, [], NOW)() == {}  # type: ignore[arg-type]
