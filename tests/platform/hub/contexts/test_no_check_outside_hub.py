"""U-HUB-merge outside the core repositories where GitHub can show no check (docs/platform/pull-request-records.md, "The
hub acts outside the core repositories"; ADR-695, addendum of 2027-01-02; `agent_hub.records.outside_ci`) on a real
PostgreSQL, in both directions:

- Actions is off, or no workflow runs for the pull request: the two clean review records of the head stand in for the
  checks, the hub marks the draft ready by itself and asks for its merge into `develop`;
- a workflow runs and Actions is on: the head waits for its checks and a draft for its session, as before;
- GitHub does not say it: the head waits with the hold `ci_unread`;
- everything else holds as before, and each hold is named on the page of the draft."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import github_access
from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import checks
from agent_hub.mergepolicy import inputs as merge_inputs
from agent_hub.operations import limits
from agent_hub.pulls.github_app import GitHubAppError, GraphQLIssue
from agent_hub.records import outside_ci, outside_follow, outside_merge, outside_read, outside_ready
from tests.platform.hub import person_waits
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.contexts.test_merge_outside_hub import (
    APP_FILE,
    BASE,
    NO_FILE,
    ON,
    asked,
    build,
    created_link,
    forgotten,
    guardless,
    holds_audited,
    merged,
    person_sets,
    reads,
    set_to,
    shown,
)
from tests.platform.hub.contexts.test_ready_outside_hub import (
    ANSWER,
    NUMBER,
    Installation,
    by_admin,
    context,
    kept,
    read,
)
from tests.platform.hub.contexts.test_records_outside import HEAD, REPO
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.mergepolicy.test_engine import stored
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict

__all__ = ["core_org", "forgotten"]  # the fixtures of the modules they come from

GUARD = {"text": json.dumps({"lifecycle": {"auto_ready": True}}), "isTruncated": False}
"""A trusted guard file whose guard sets Ready."""
STANDS = ["off", "none"]
"""Where GitHub can show no check (`Answers`)."""


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Iterator[Ops]:
    limits.configure()
    yield Ops(checkpoints.outbox, fleet)
    limits.configure()


@pytest.fixture(autouse=True)
def core(ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch) -> None:
    core_org(ops.scene.org)
    monkeypatch.setattr(github_access, "scope_for", lambda _config: Installation(ops.desk.org))


@pytest.fixture(autouse=True)
def unseen(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The builder of the core repositories, which finds no check at the head either; the dict changes its facts."""
    found: dict[str, Any] = {**stored(guardless(checks="none"), config=NO_FILE), checks.UNSEEN: True}

    async def made(_read: Any, _repo: str, _number: int, **_named: Any) -> hubfacts.Built:
        return hubfacts.Built(HEAD, BASE, dict(found), cast(Any, None))

    async def with_inputs(_read: Any, _repo: str, built: hubfacts.Built) -> hubfacts.Built:
        return built

    monkeypatch.setattr(hubfacts, "build", made)
    monkeypatch.setattr(merge_inputs, "with_inputs", with_inputs)
    return found


def marked(ops: Ops) -> tuple[Any, ...]:
    """The Ready on the row: its head, its account, its outcome and whether an operation names it."""
    [found] = ops.desk.rows(
        "SELECT ready_head, ready_actor, ready_outcome, ready_operation IS NOT NULL FROM hub.pull_record_pull"
        " WHERE number = %s",
        NUMBER,
    )
    return tuple(found)


NOT_MARKED = (None, None, None, False)
MARKED = (HEAD, None, None, True)


def drafts(ops: Ops, ci: str = "off", **pull: Any) -> None:
    """The next read of a draft without any check."""
    reads(ops, None, ci=ci, isDraft=True, **pull)


def later(ops: Ops) -> outside_merge.Finished:
    return outside_merge.finished_later(context(ops, ON), UUID(str(ops.desk.org)), outside_merge._Finds(timed=False))


@pytest.mark.parametrize("ci", STANDS)
def test_a_finished_head_no_check_can_come_for_is_merged(ops: Ops, ci: str) -> None:
    """Red before: the head was held `no_checks` for good, and a person merged it."""
    kept(ops)
    reads(ops, None, ci=ci)
    assert shown(ops) is None
    assert build(ops, ci=ci) == 1
    assert merged(ops) == {"asked": 1}
    assert [(row[2], row[3], row[4], row[5]) for row in asked(ops)] == [(REPO.lower(), NUMBER, BASE, HEAD)]


@pytest.mark.parametrize("ci", STANDS)
def test_the_hub_marks_such_a_draft_ready_once_and_then_merges_it(ops: Ops, ci: str) -> None:
    """Red before: nobody lifted the draft, since its session waited for checks that never come."""
    kept(ops)
    drafts(ops, ci)
    assert marked(ops) == MARKED
    [(operation,)] = ops.desk.rows("SELECT ready_operation FROM hub.pull_record_pull")
    drafts(ops, ci)
    assert ops.desk.rows("SELECT ready_operation FROM hub.pull_record_pull") == [(operation,)]
    assert (shown(ops), build(ops)) == (None, 0)  # a draft is never built
    reads(ops, None, ci=ci)
    assert build(ops, ci=ci) == 1
    assert merged(ops) == {"asked": 1}


def test_where_a_workflow_runs_the_head_waits_for_its_checks_and_the_draft_for_its_session(ops: Ops) -> None:
    kept(ops)
    drafts(ops, "applies")
    assert (marked(ops), shown(ops)) == (NOT_MARKED, None)
    reads(ops, None, ci="applies")
    assert shown(ops) == ("no_checks", "hub")
    assert (build(ops), merged(ops), asked(ops)) == (0, {}, [])


@pytest.mark.parametrize("draft", [True, False])
def test_a_read_that_does_not_say_it_holds_the_head_with_its_reason(ops: Ops, draft: bool) -> None:
    kept(ops)
    for _ in range(2):
        reads(ops, None, ci="unread", isDraft=draft)
        assert shown(ops) == ("ci_unread", "hub")
    assert holds_audited(ops) == [("ci_unread", "hub")]
    assert (marked(ops), build(ops), merged(ops)) == (NOT_MARKED, 0, {})
    [(fact,)] = ops.desk.rows("SELECT facts ->> 'no_ci' FROM hub.pull_record_pull")
    assert fact == "unread:permission_missing"
    reads(ops, None, ci="off", isDraft=draft)  # the permission is there now
    assert shown(ops) is None
    later(ops)
    assert marked(ops) == (MARKED if draft else NOT_MARKED)
    assert build(ops) == (0 if draft else 1)


def test_a_hold_for_an_unread_answer_becomes_no_checks_once_a_workflow_runs(ops: Ops) -> None:
    kept(ops)
    reads(ops, None, ci="unread")
    reads(ops, None, ci="applies")
    assert shown(ops) == ("no_checks", "hub")
    reads(ops, None, ci="unread", isDraft=True)
    reads(ops, None, ci="applies", isDraft=True)
    assert shown(ops) is None  # the session lifts such a draft


@pytest.mark.parametrize("draft", [True, False])
@pytest.mark.parametrize("found", ["PENDING", "FAILURE"])
def test_a_check_that_appears_ends_the_stand_in(ops: Ops, draft: bool, found: str) -> None:
    kept(ops)
    reads(ops, found, ci="off", isDraft=draft)
    assert (marked(ops), build(ops), merged(ops)) == (NOT_MARKED, 0, {})


@pytest.mark.parametrize("lists_empty", [False, True], ids=["a-check", "a-required-workflow"])
@pytest.mark.parametrize("state", ["pending", "failure"])
def test_what_only_the_build_finds_holds_the_merge(
    ops: Ops, unseen: dict[str, Any], state: str, lists_empty: bool
) -> None:
    """Also with empty lists of checks: a required workflow that waits, is red or did not read is a verdict of its
    own. Red before for these: the build's verdict was replaced by success."""
    kept(ops)
    reads(ops, None, ci="off")
    unseen.update({"checks": state, checks.UNSEEN: lists_empty})
    assert build(ops) == 1
    assert merged(ops) == {}
    assert shown(ops) == ("checks", "hub")
    assert asked(ops) == []


@pytest.mark.parametrize(("ci", "reason"), [("applies", "no_checks"), ("unread", "ci_unread")])
def test_the_build_asks_again_whether_github_can_show_a_check(ops: Ops, ci: str, reason: str) -> None:
    """Red before: the merge stood on the verdict of an earlier read, also after Actions was turned on. The read's own
    verdict is still kept in the process here, so the build does not take it from there."""
    kept(ops)
    reads(ops, None, ci="off")
    assert len(outside_ci.MEMO.kept) == 1
    assert build(ops, ci=ci) == 1
    assert (shown(ops), merged(ops), asked(ops)) == ((reason, "hub"), {}, [])
    assert [value for _at, value in outside_ci.MEMO.kept.values()] == ([outside_ci.APPLIES] if ci == "applies" else [])
    reads(ops, None, ci="off")
    assert build(ops) == 1
    assert merged(ops) == {"asked": 1}


def test_a_rate_limit_leaves_no_build_to_merge_on(ops: Ops) -> None:
    """Red before: a build went on with the old verdict while GitHub's limit kept the read from renewing it."""
    kept(ops)
    reads(ops, None, ci="off")
    with pytest.raises(GitHubAppError):
        build(ops, ci="throttled")
    assert (merged(ops), asked(ops)) == ({}, [])
    assert build(ops) == 1
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    with pytest.raises(GitHubAppError):
        build(ops, ci="throttled")
    assert (merged(ops), asked(ops)) == ({}, [])


def test_an_answer_github_gives_only_in_part_is_no_read(ops: Ops) -> None:
    """Red before: the null of a rollup GitHub could not read counted as a head without any check."""
    kept(ops)
    drafts(ops, issues=(GraphQLIssue("FORBIDDEN", ("repository", "pullRequest", "commits")),))
    assert ops.desk.rows("SELECT facts FROM hub.pull_record_pull") == [(None,)]
    reads(ops, None, ci="off", issues=(GraphQLIssue("FORBIDDEN", ()),))
    assert (marked(ops), build(ops), merged(ops)) == (NOT_MARKED, 0, {})


def test_a_field_the_answer_leaves_out_is_no_null() -> None:
    pull = ANSWER["repository"]["pullRequest"]
    for commit, found in (({"oid": HEAD}, "unknown"), ({"oid": HEAD, "statusCheckRollup": None}, "none")):
        named = {**pull, "commits": {"nodes": [{"commit": commit}]}}
        _state, facts = outside_read.facts_of({"repository": {"guard": None, "pullRequest": named}}, REPO, NUMBER)
        assert facts is not None
        assert (facts["checks"], facts["guard_file"]) == (found, False)
    broken = {"text": '{"lifecycle": []}', "isTruncated": False}
    for repository in ({"pullRequest": pull}, {"guard": broken, "pullRequest": pull}):
        _state, facts = outside_read.facts_of({"repository": repository}, REPO, NUMBER)
        assert facts is not None
        assert (facts["guard_file"], facts["auto_ready"]) == (None, None)


def test_a_build_of_a_hub_before_the_fact_never_stands_in(ops: Ops, unseen: dict[str, Any]) -> None:
    kept(ops)
    reads(ops, None, ci="off")
    del unseen[checks.UNSEEN]
    assert build(ops) == 1
    assert (shown(ops), merged(ops)) == (("no_checks", "hub"), {})


@pytest.mark.parametrize(("review1", "review2"), [(True, False), (False, True)])
def test_both_reviews_of_the_head_stay_required(ops: Ops, review1: bool, review2: bool) -> None:
    kept(ops, review1=review1, review2=review2)
    drafts(ops)
    reads(ops, None, ci="off")
    assert (marked(ops), build(ops), merged(ops)) == (NOT_MARKED, 0, {})


@pytest.mark.parametrize("run", [1, 2])
def test_a_merge_blocker_of_either_review_holds_it(ops: Ops, run: int) -> None:
    _task, session = kept(ops, review1=run != 1, review2=run != 2)
    assert told(ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=run)).json()) == ACCEPTED
    drafts(ops)
    assert marked(ops) == NOT_MARKED
    reads(ops, None, ci="off")
    assert (build(ops), merged(ops)) == (0, {})


def test_the_review_that_finishes_a_draft_lifts_it_with_that_event(ops: Ops) -> None:
    _task, session = kept(ops, review2=False)
    drafts(ops)
    assert later(ops) == outside_merge.Finished(frozenset(), frozenset())
    assert marked(ops) == NOT_MARKED
    recorded = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=2, findings=[])).json()
    assert told(recorded) == ACCEPTED
    later(ops)
    assert marked(ops) == MARKED


@pytest.mark.parametrize(
    ("change", "reason", "who"),
    [
        ({"baseRefName": "main"}, "release_base", "person"),
        ({"baseRefName": "master"}, "release_base", "person"),
        ({"baseRefName": "staging"}, "release_base", "person"),
        ({"baseRefName": "feature/other"}, "base_not_allowed", "person"),
        ({"isCrossRepository": True}, "fork", "person"),
        ({"changedFiles": 0}, "no_change_yet", "hub"),
        ({"timelineItems": {"totalCount": 99, "nodes": []}}, "facts_unavailable", "hub"),
    ],
)
def test_what_else_holds_such_a_draft_is_named_and_it_stays_one(
    ops: Ops, change: dict[str, Any], reason: str, who: str
) -> None:
    kept(ops)
    for _ in range(2):
        drafts(ops, **change)
        assert (shown(ops), marked(ops)) == ((reason, who), NOT_MARKED)
    assert holds_audited(ops) == [(reason, who)]


@pytest.mark.parametrize("base", ["main", "master", "staging"])
def test_a_release_base_is_never_merged_without_checks(ops: Ops, base: str) -> None:
    kept(ops)
    reads(ops, None, ci="off", baseRefName=base)
    assert build(ops) == 1
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_base = %s", base)
    assert merged(ops) == {}
    assert asked(ops) == []
    assert shown(ops) == ("release_base", "person")


@pytest.mark.parametrize(("ci", "lifted"), [("off", True), ("none", False)])
def test_a_guard_that_cannot_run_is_not_waited_for(ops: Ops, ci: str, lifted: bool) -> None:
    """The guard is a workflow: where Actions is off it never sets Ready and never reports."""
    kept(ops)
    drafts(ops, ci, guard=GUARD)
    assert marked(ops) == (MARKED if lifted else NOT_MARKED)
    assert shown(ops) == (None if lifted else ("guard_sets_ready", "hub"))


@pytest.mark.parametrize(("ci", "expected"), [("off", {"asked": 1}), ("none", {})])
def test_the_records_stand_in_for_a_guard_that_cannot_run(
    ops: Ops, unseen: dict[str, Any], ci: str, expected: dict[str, int]
) -> None:
    unseen.update(stored(guardless(checks="none"), config=APP_FILE))
    kept(ops)
    reads(ops, None, ci=ci, guard=GUARD)
    assert build(ops, ci=ci) == 1
    assert merged(ops) == expected
    assert shown(ops) == (None if expected else ("guard", "hub"))


def test_an_off_holds_the_draft_until_a_person_takes_it_back(ops: Ops) -> None:
    kept(ops)
    set_to(ops, created_link(ops), "off")
    drafts(ops)
    assert (shown(ops), marked(ops)) == (("opt_out", "person"), NOT_MARKED)
    person_sets(ops, created_link(ops), "inherit")
    assert shown(ops) is None
    later(ops)
    assert marked(ops) == MARKED


def test_a_pull_request_of_no_admin_stays_a_draft_until_its_person_is_one(ops: Ops) -> None:
    task, _session = kept(ops, admin=False)
    drafts(ops)
    assert (shown(ops), marked(ops)) == (("not_admin", "person"), NOT_MARKED)
    by_admin(ops, task)
    outside_merge.follow(context(ops, ON))  # ends the hold and wakes the job, whose next pass marks the draft
    assert shown(ops) is None
    outside_merge.follow(context(ops, ON))
    assert (shown(ops), marked(ops)) == (None, MARKED)


def test_a_draft_another_transaction_holds_right_after_its_hold_ended_is_no_lost_event(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the pass dropped what its second look left, so nobody looked again before the timer, and the timed
    pass would have named an event as lost that was announced."""
    task, _session = kept(ops, admin=False)
    drafts(ops)
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    settle = outside_follow.settle
    asked_for: list[float] = []
    monkeypatch.setattr(outside_merge, "WATCH", outside_merge._Watch())
    monkeypatch.setattr(outside_merge, "next_pass", lambda _name, seconds: asked_for.append(seconds))
    with ops.hub.pool.connection() as holder, holder.transaction():

        def settled(pool: Any, org: UUID, change: outside_follow.Change) -> outside_follow.Settled:
            by_admin(ops, task)  # the person is an admin after the first look of the pass
            done = settle(pool, org, change)
            holder.execute("SELECT id FROM hub.pull_record_pull FOR NO KEY UPDATE")
            return done

        monkeypatch.setattr(outside_follow, "settle", settled)
        assert outside_merge.follow(context(ops, ON)) == 1
        assert (shown(ops), marked(ops)) == (None, NOT_MARKED)
        assert asked_for == [outside_merge.RETRIES[0]]
        assert frozenset({row}) == outside_merge.WATCH.excused
    monkeypatch.setattr(outside_follow, "settle", settle)
    outside_merge.follow(context(ops, ON))
    assert (marked(ops), asked_for) == (MARKED, [outside_merge.RETRIES[0]])


def test_a_wait_for_a_person_holds_the_draft(ops: Ops) -> None:
    kept(ops)
    person_waits.wait(ops.desk, table="pull_record_pull", number=NUMBER)
    drafts(ops)
    assert (shown(ops), marked(ops)) == (("waits_for", "hub"), NOT_MARKED)
    person_waits.end(ops.desk, table="pull_record_pull", number=NUMBER)
    later(ops)
    later(ops)
    assert (shown(ops), marked(ops)) == (None, MARKED)


@pytest.mark.parametrize("named", ["#543", "other#543"], ids=["same-repository", "other-repository"])
def test_an_earlier_pull_request_the_hub_keeps_no_row_of_comes_first(ops: Ops, named: str) -> None:
    """Red before: only a row of the hub held, so a pull request could be merged before the one its text names."""
    kept(ops)
    text = f"EN: x\n\n## Depends on / conflicts with\n\n- Merge order: after {named}\n"
    drafts(ops, body=text, earlier="OPEN")
    assert (shown(ops), marked(ops)) == (("earlier_open", "hub"), NOT_MARKED)
    reads(ops, None, ci="off", body=text, earlier="OPEN")
    build(ops)
    assert (shown(ops), merged(ops)) == (("earlier_open", "hub"), {})
    reads(ops, None, ci="off", body=text, earlier="MERGED")
    assert build(ops) == 1
    assert merged(ops) == {"asked": 1}


@pytest.mark.parametrize("outcome", ["done", "unwritten", "refused:forbidden"])
def test_a_ready_that_ended_while_github_shows_a_draft_is_named(ops: Ops, outcome: str) -> None:
    kept(ops)
    drafts(ops)
    ops.hub.clock.advance(1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_outcome = %s, updated_at = %s", outcome, ops.hub.clock())
    later(ops)  # the read before the outcome says nothing of the Ready it wrote
    refused = ("ready_refused", "person") if outcome.startswith("refused") else None
    assert shown(ops) == refused
    drafts(ops)
    found = shown(ops)
    assert found is not None
    assert found[0] == ("ready_refused" if refused else "ready_ended")
    assert marked(ops) == (HEAD, None, outcome, True)  # once per head


@pytest.mark.parametrize("outcome", ["stale", "expired"])
def test_a_ready_that_was_never_written_is_marked_again(ops: Ops, outcome: str) -> None:
    kept(ops)
    drafts(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_outcome = %s", outcome)
    later(ops)
    assert marked(ops) == MARKED


def test_a_read_too_old_to_act_on_is_asked_for_again(ops: Ops) -> None:
    _task, session = kept(ops, review2=False)
    drafts(ops)
    ops.hub.clock.advance(outside_ready.FRESH.total_seconds() + 1)
    due = "SELECT read_due_at FROM hub.pull_record_pull"
    ops.desk.execute("UPDATE hub.pull_record_pull SET read_due_at = read_at + interval '1 day'")
    assert told(ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=2, findings=[])).json()) == ACCEPTED
    later(ops)
    assert (marked(ops), ops.desk.rows(due)) == (NOT_MARKED, [(ops.hub.clock(),)])


def test_outside_the_installations_reach_nothing_is_lifted(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    kept(ops, review2=True)
    for scope in (Installation(ops.desk.org, reached=False), None):
        monkeypatch.setattr(github_access, "scope_for", lambda _config, scope=scope: scope)
        drafts(ops)
        assert marked(ops) == NOT_MARKED
    assert shown(ops) == ("out_of_scope", "hub")


def test_a_row_another_transaction_holds_is_left_to_the_next_pass(ops: Ops) -> None:
    kept(ops, review2=True)
    read(ops, None)
    drafts(ops, "unread")
    row = "SELECT id FROM hub.pull_record_pull FOR UPDATE"
    ops.desk.execute('UPDATE hub.pull_record_pull SET facts = facts || \'{"no_ci": "actions_off"}\'::jsonb')
    [(held,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute(row)
        assert later(ops).locked == {held}
    assert later(ops).locked == frozenset()
    later(ops)
    assert marked(ops) == MARKED


def test_a_failure_of_one_draft_is_logged_and_named(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    kept(ops, review2=True)

    def broken(*_args: Any, **_named: Any) -> None:
        raise RuntimeError("test")

    monkeypatch.setattr(outside_ready, "mark", broken)
    drafts(ops)
    assert marked(ops) == NOT_MARKED
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    assert later(ops).failed == {row}


def test_the_verdict_is_kept_for_minutes_and_an_unread_one_never(ops: Ops) -> None:
    kept(ops)
    drafts(ops, "unread")
    assert outside_ci.MEMO.kept == {}
    drafts(ops)
    assert [value for _at, value in outside_ci.MEMO.kept.values()] == [outside_ci.ACTIONS_OFF]
    assert outside_read.QUIET_SECONDS > outside_ci.MEMO_SECONDS  # so each read of `reads` asks anew
