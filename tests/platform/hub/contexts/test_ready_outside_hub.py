"""U-HUB-ready outside the core repositories (docs/platform/pull-request-records.md, "The hub acts outside the core
repositories"; contracts/changes/PULL-RECORDS-OUTSIDE-HUB.md), check H3e through the device API on a real PostgreSQL
(`agent_hub.operations.readying.outside_decision`, `agent_hub.records.outside_ready`):

- with the switch `pull_records_outside_hub` on (with `pull_records` and `pull_records_all_repositories`), a Ready of a
  pull request with a row of `hub.pull_record_pull` is decided from that row, its Review 1 and Review 2 records of the
  row's head and the hub's own read of it (`facts`, `read_at`); accepted, the hub marks the row once per operation and
  answers `{accepted: true}` - its own writer marks it ready, the device writes nothing;
- every reason in its order: `not_own`, `guard_sets_ready`, `facts_unavailable` (no draft, a guard file or a hold
  that does not read), `not_open`, `stale_head`, `draft_hold` (the draft events of the
  account the operation acts as hold nothing), `review1_missing`, `review2_defects`, `review2_missing`,
  `merge_blockers`, `checks_not_green`, `conflict`, `mergeability_unknown`, and `hub_writer_unavailable` without a
  writer for the organization; a refusal stays one on a repetition (`replayed`);
- a pull request without a row is refused `no_record`, one of a repository listed for the overview `overview_only`, one
  of another organization than the installation's `other_organization` and one in a repository the installation does not
  reach `repository_not_reached`, and the row is not marked;
- a Ready that lacks only a fresh read, or GitHub's answer on the installation, is accepted and waits at the writer;
- a later Ready never replaces one the writer has not settled (`outside_ready.IN_FLIGHT`): at the same head it is
  accepted with the row as it was, at another head refused `facts_unavailable`; a settled one it replaces;
- the reader's pass writes a row it does not read here (outside the installation, or listed) as `out_of_scope` and
  takes it again at a new head or after the quiet time (`outside_read.DUE`);
- with `pull_records_outside_hub` or `pull_records_all_repositories` off the answer is `not_coordinated` exactly as
  before, also for a pull request with a row and a fresh read, and the row is not marked."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb

from agent_hub import features, github_access
from agent_hub.audit.chain import AUDIT_LOCK, wait_audit_lock
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.operations import limits
from agent_hub.prflow import live
from agent_hub.pulls.graphql import GUARD_FILE
from agent_hub.records import outside_read, outside_ready, outside_write, store
from tests.platform.feature_switches import without
from tests.platform.hub import person_waits
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, noted, overview
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops, tag
from tests.platform.hub.operations.test_readying_register import EveryOrg
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org"]  # the fixture of the module it comes from

TYPE = "github.update_pull_request"
NUMBER = 544
OWN = 4242
"""The account the operation acts as (`ready_target.actor`)."""
CLEAN: dict[str, Any] = {
    "node_id": "PR_kwDOexample",
    "head_sha": HEAD,
    "draft": True,
    "checks": "success",
    "mergeable": "clean",
    "auto_ready": False,
    "ready_hold": {"state": "none", "holder": None, "else": "none", "ready": None},
}
"""The hub's read of a draft that may leave draft (`outside_read.facts_of`)."""
ANY_GUARD = f"HEAD:{GUARD_FILE}"
HUB_OFF = without(features.PULL_RECORDS_OUTSIDE_HUB)
OUTSIDE_OFF = without(features.PULL_RECORDS_ALL_REPOSITORIES)


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture(autouse=True)
def writer(monkeypatch: pytest.MonkeyPatch) -> EveryOrg:
    """The Ready-only writer of the organization (`agent_hub.prflow.ready_writer`), here a writer of every one."""
    found = EveryOrg(True)
    monkeypatch.setattr(live, "WRITER", [found])
    return found


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@pytest.fixture
def named(ops: Ops, core_org: CoreOrg) -> None:
    """The installation acts for the organization, so its sessions name the pull requests of their links
    (`agent_hub.pulls.linked.name`): from them the hub knows whose one is (`agent_hub.automerge.admins.OUTSIDE`)."""
    core_org(ops.scene.org)


def installed(org: Any, *repos: str) -> github_access.Scope:
    """The scope of the installation of `org` the hub process reads with, reaching `repos` (`github_access.Scope`)."""
    found = github_access.Scope(str(org))
    found.set_installed(frozenset(repos))
    return found


@pytest.fixture(autouse=True)
def installation(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The process's installation (`github_access.process_scope`): of the test's organization, reaching `REPO`."""
    scope = installed(ops.desk.org, REPO)
    monkeypatch.setattr(github_access, "process_scope", lambda: scope)


def target(*, head: str = HEAD) -> dict[str, Any]:
    """The target of a Ready of `REPO#544` at `head`."""
    return {
        "wanted": True,
        "repo": REPO,
        "number": NUMBER,
        "head_sha": head,
        "pull": {"epoch": 1, "tag": tag("outside-544")},
        "actor": {"id": OWN, "login": "agent-account"},
    }


def by_admin(ops: Ops, task: str, *, admin: bool = True) -> None:
    """The person who started `task` is an admin of the organization, or a member (`agent_hub.automerge.admins`)."""
    ops.desk.execute(
        "UPDATE hub.org_member SET role = %s WHERE org_id = %s AND kind = 'user'"
        " AND principal_id = (SELECT owner_id FROM hub.task WHERE id = %s)",
        "admin" if admin else "member",
        ops.desk.org,
        task,
    )


def kept(ops: Ops, *, review1: bool = True, review2: bool = True, admin: bool = True) -> tuple[str, str]:
    """A task of an admin (or a member) whose session created `REPO#544` at `HEAD` (its row) and recorded a clean
    Review 1 and Review 2 there."""
    task, session = ops.session()
    by_admin(ops, task, admin=admin)
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    for run, wanted in ((1, review1), (2, review2)):
        if wanted:
            recorded = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=run, findings=[])).json()
            assert told(recorded) == ACCEPTED
    return task, session


def read(ops: Ops, facts: dict[str, Any] | None = CLEAN, *, state: str = "open", age: float = 0.0) -> None:
    """The hub's own read of the row (`outside_read.WRITE`), `age` seconds before the hub's time."""
    ops.desk.execute(
        "UPDATE hub.pull_record_pull SET state = %s, facts = %s, read_at = %s",
        state,
        None if facts is None else Jsonb(facts),
        ops.hub.clock() - timedelta(seconds=age),
    )


def asked(ops: Ops, session: str, ready_target: dict[str, Any]) -> dict[str, Any]:
    answer: dict[str, Any] = ops.register(ops.request(session, TYPE, ready_target=ready_target)).json()
    return answer


def refusal(reason: str) -> dict[str, Any]:
    return {"state": "rejected", "error_code": "rights_denied", "ready_target": {"refused": reason}}


def marks(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT ready_head, ready_actor, ready_outcome, ready_operation IS NOT NULL FROM hub.pull_record_pull"
    )
    return found


def intents(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows("SELECT kind FROM hub.core_pull_intent")
    return found


def test_a_ready_the_records_and_the_read_allow_is_marked_for_the_hubs_writer(ops: Ops) -> None:
    _task, session = kept(ops)
    read(ops)
    request = ops.request(session, TYPE, ready_target=target())
    answer = ops.register(request).json()
    assert answer == {"state": "accepted", "ready_target": {"accepted": True}}
    assert marks(ops) == [(HEAD, OWN, None, True)]
    assert intents(ops) == []  # no intent of the core repositories' writer
    # a repetition answers from the audit and marks nothing again
    assert ops.register(request).json() == {**answer, "replayed": True}
    assert marks(ops) == [(HEAD, OWN, None, True)]


def test_the_draft_events_of_the_account_the_operation_acts_as_hold_nothing(ops: Ops) -> None:
    _task, session = kept(ops)
    read(ops, {**CLEAN, "ready_hold": {"state": "held", "holder": OWN, "else": "none", "ready": None}})
    assert asked(ops, session, target())["state"] == "accepted"


@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        ({**CLEAN, "auto_ready": True}, "guard_sets_ready"),
        ({**CLEAN, "auto_ready": None}, "facts_unavailable"),
        ({**CLEAN, "draft": False}, "facts_unavailable"),
        ({**CLEAN, "ready_hold": {"state": "held", "holder": None, "else": "held", "ready": None}}, "draft_hold"),
        ({**CLEAN, "ready_hold": None}, "facts_unavailable"),
        ({**CLEAN, "checks": "pending"}, "checks_not_green"),
        ({**CLEAN, "checks": "failure"}, "checks_not_green"),
        ({**CLEAN, "checks": "none"}, "no_checks"),
        ({**CLEAN, "checks": "unknown"}, "checks_not_green"),
        ({**CLEAN, "mergeable": "unknown"}, "mergeability_unknown"),
        ({**CLEAN, "mergeable": "conflict"}, "conflict"),
        ({**CLEAN, "no_change_yet": True}, "no_change_yet"),
    ],
)
def test_the_hubs_read_refuses_with_its_reason(ops: Ops, facts: dict[str, Any] | None, reason: str) -> None:
    _task, session = kept(ops)
    read(ops, facts)
    request = ops.request(session, TYPE, ready_target=target())
    assert ops.register(request).json() == refusal(reason)
    assert marks(ops) == [(None, None, None, False)]
    assert ops.register(request).json() == {**refusal(reason), "replayed": True}


def test_the_wait_for_a_person_refuses_the_ready_until_a_person_ended_it(ops: Ops) -> None:
    _task, session = kept(ops)
    read(ops, CLEAN)
    person_waits.wait(ops.desk, table="pull_record_pull", number=NUMBER)
    assert ops.register(ops.request(session, TYPE, ready_target=target())).json() == refusal("waits_for")
    person_waits.end(ops.desk, table="pull_record_pull", number=NUMBER)
    assert asked(ops, session, target())["state"] == "accepted"


def test_an_open_earlier_pull_request_refuses_until_it_is_closed(ops: Ops) -> None:
    """ADR-695, addendum of 2026-12-25: the line `Merge order` names #543, which the hub keeps a row of; #542
    has none and holds nothing."""
    _task, session = kept(ops)
    read(ops, {**CLEAN, "after_pulls": [542, 543]})
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, task_id, head_sha, head_at, updated_at,"
        " created_at, state) SELECT %s, org_id, wg_id, repo, 543, task_id, head_sha, head_at, updated_at, created_at,"
        " 'open' FROM hub.pull_record_pull WHERE number = %s",
        str(uuid4()),
        NUMBER,
    )
    assert asked(ops, session, target()) == refusal("earlier_open")
    ops.desk.execute("UPDATE hub.pull_record_pull SET state = 'closed' WHERE number = 543")
    assert asked(ops, session, target())["state"] == "accepted"


def test_the_read_keeps_what_holds_the_pull_request_only_while_something_does() -> None:
    pull = ANSWER["repository"]["pullRequest"]
    named = {
        **pull,
        "body": "EN: x\n\n## Depends on\n\n- Merge order: after #543\n",
    }
    _state, facts = outside_read.facts_of({"repository": {"guard": None, "pullRequest": named}}, REPO, NUMBER)
    assert facts is not None
    assert facts["after_pulls"] == [543]
    assert "waits_for" not in facts  # the hub keeps the wait itself (`agent_hub.personwaits`)
    _state, facts = outside_read.facts_of({"repository": {"guard": None, "pullRequest": pull}}, REPO, NUMBER)
    assert facts is not None
    assert not {"waits_for", "after_pulls", "no_change_yet"} & set(facts)


@pytest.mark.parametrize(("mergeable", "empty"), [("MERGEABLE", True), ("CONFLICTING", True), ("UNKNOWN", False)])
def test_the_read_names_a_head_without_a_changed_file_once_github_judged_it(mergeable: str, empty: bool) -> None:
    pull = {**ANSWER["repository"]["pullRequest"], "mergeable": mergeable}
    for count in (0, 1):
        named = {"repository": {"guard": None, "pullRequest": {**pull, "changedFiles": count}}}
        _state, facts = outside_read.facts_of(named, REPO, NUMBER)
        assert facts is not None
        assert (facts.get("no_change_yet") is True) is (empty and count == 0)


STALE = outside_ready.FRESH.total_seconds()
"""The age of a read that no longer counts."""


def due(ops: Ops) -> bool:
    """Whether the reader's next pass reads the row (`outside_read.DUE`)."""
    now = ops.hub.clock()
    params = {
        "org": ops.desk.org,
        "now": now,
        "busy": now - timedelta(seconds=outside_read.READ_SECONDS),
        "recent": now - timedelta(seconds=outside_read.RECENT_SECONDS),
        "limit": 5,
    }
    with ops.hub.pool.connection() as connection:
        return bool(connection.execute(outside_read.DUE, params).fetchall())


@pytest.mark.parametrize(
    ("facts", "age"),
    [(CLEAN, STALE), (None, STALE), ({**CLEAN, "head_sha": NEWER}, 90.0)],
    ids=["an old read", "a failed read", "a read of the head before"],
)
def test_a_ready_that_lacks_only_a_fresh_read_waits_for_it_and_is_carried_out(
    ops: Ops, facts: dict[str, Any] | None, age: float
) -> None:
    """Red before: a quiet row is read every half hour and its facts count three minutes, so the session read
    `facts_unavailable`, only the next read was made due, and the request was lost."""
    _task, session = kept(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET read_due_at = %s", ops.hub.clock() + timedelta(hours=1))
    read(ops, facts, age=age)
    assert asked(ops, session, target()) == {"state": "accepted", "ready_target": {"accepted": True}}
    assert due(ops)  # the mark makes the row due, no reader waits for its quiet time
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"deferred": 1}
    read(ops)
    assert carried(ops, lifecycle) == {"done": 1}
    assert marks(ops) == [(HEAD, OWN, "done", True)]


def test_the_read_a_ready_waited_for_decides_it_anew(ops: Ops) -> None:
    _task, session = kept(ops)
    read(ops, age=STALE)
    assert asked(ops, session, target())["state"] == "accepted"
    read(ops, {**CLEAN, "ready_hold": {"state": "held", "holder": None, "else": "held", "ready": None}})
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"stale": 1}
    assert lifecycle.written == []


def test_what_the_hub_knows_without_a_read_refuses_at_once(ops: Ops) -> None:
    _task, session = kept(ops, review2=False)
    read(ops, age=STALE)
    assert asked(ops, session, target()) == refusal("review2_missing")
    assert asked(ops, session, target(head=NEWER)) == refusal("facts_unavailable")
    recorded = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=2, findings=[])).json()
    assert told(recorded) == ACCEPTED
    ops.desk.execute("UPDATE hub.pull_record_pull SET open_blockers = 1")
    assert asked(ops, session, target()) == refusal("merge_blockers")
    person_waits.wait(ops.desk, table="pull_record_pull", number=NUMBER)
    assert asked(ops, session, target()) == refusal("waits_for")
    read(ops, state="closed", age=STALE)
    assert asked(ops, session, target()) == refusal("not_open")
    read(ops, state="closed")
    assert asked(ops, session, target()) == refusal("not_open")
    assert marks(ops) == [(None, None, None, False)]


@pytest.mark.parametrize(
    ("review1", "review2", "blocked", "reason"),
    [
        (False, False, None, "review1_missing"),
        (False, False, 1, "review1_missing"),  # a Review 1 record with a merge blocker
        (True, False, None, "review2_missing"),
        (True, False, 2, "review2_defects"),  # a Review 2 record with a merge blocker
    ],
)
def test_the_records_refuse_with_their_reason(
    ops: Ops, review1: bool, review2: bool, blocked: int | None, reason: str
) -> None:
    _task, session = kept(ops, review1=review1, review2=review2)
    if blocked is not None:  # the default findings of a verdict name a merge blocker
        recorded = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=blocked)).json()
        assert told(recorded) == ACCEPTED
    read(ops)
    assert asked(ops, session, target()) == refusal(reason)


def test_an_open_merge_blocker_of_the_row_refuses(ops: Ops) -> None:
    _task, session = kept(ops)
    read(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET open_blockers = 1")
    assert asked(ops, session, target()) == refusal("merge_blockers")


def test_another_head_or_another_task_is_refused(ops: Ops) -> None:
    _task, session = kept(ops)
    read(ops)
    assert asked(ops, session, target(head=NEWER)) == refusal("stale_head")
    _other, stranger = ops.session()
    assert asked(ops, stranger, target()) == refusal("not_own")


def test_without_a_writer_for_the_organization_it_is_refused(ops: Ops, writer: EveryOrg) -> None:
    _task, session = kept(ops)
    read(ops)
    writer.on = False
    assert asked(ops, session, target()) == refusal("hub_writer_unavailable")
    assert marks(ops) == [(None, None, None, False)]


def test_without_a_row_or_in_a_repository_listed_for_the_overview_the_refusal_says_which(ops: Ops) -> None:
    """Red before: both were `not_coordinated`, as were the two of the next test."""
    _task, session = ops.session()
    assert asked(ops, session, target()) == refusal("no_record")
    overview(ops)
    assert asked(ops, session, target()) == refusal("overview_only")


@pytest.mark.parametrize("reason", ["other_organization", "repository_not_reached"])
def test_a_pull_request_the_installation_does_not_reach_is_refused_with_that_reason(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    _task, session = kept(ops)
    read(ops)
    other = reason == "other_organization"
    found = installed(uuid4(), REPO) if other else installed(ops.desk.org, "example-org/another")
    monkeypatch.setattr(github_access, "process_scope", lambda: found)
    assert asked(ops, session, target()) == refusal(reason)
    assert marks(ops) == [(None, None, None, False)]
    assert intents(ops) == []


@pytest.mark.parametrize("built", [False, True], ids=["no scope yet", "no answer of GitHub yet"])
def test_a_ready_right_after_a_start_of_the_hub_waits_for_githubs_answer(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, built: bool
) -> None:
    """Red before: an unknown scope counted as a repository the installation does not reach."""
    _task, session = kept(ops)
    read(ops)
    unknown = github_access.Scope(str(ops.desk.org)) if built else None
    monkeypatch.setattr(github_access, "process_scope", lambda: unknown)
    assert asked(ops, session, target())["state"] == "accepted"
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"deferred": 1}
    monkeypatch.setattr(github_access, "process_scope", lambda: installed(ops.desk.org, REPO))
    assert carried(ops, lifecycle) == {"done": 1}


class Lifecycle:
    """A fake of the Ready-only writer (`prflow.ready_writer.ReadyWriter`): records each write and answers `answered`
    as the head GitHub marked ready (None: the write's own)."""

    def __init__(self, answered: str | None = None, error: BaseException | None = None) -> None:
        self.written: list[live.Write] = []
        self.answered, self.error = answered, error

    def available(self) -> bool:
        return True

    def write(self, write: live.Write) -> str | None:
        if self.error is not None:
            raise self.error
        self.written.append(write)
        if write.kind != "ready":
            return None
        return self.answered or write.head_sha


def carried(ops: Ops, lifecycle: Lifecycle, *, seconds: float = 0.0) -> dict[str, int]:
    """One pass of the job `records.outside_write` with `lifecycle` as the organization's writer."""
    writers = live.OrgWriters({UUID(str(ops.desk.org)): lifecycle})
    return outside_write.run_pass(ops.hub.pool, ops.hub.clock() + timedelta(seconds=seconds), writers)


def accepted(ops: Ops) -> str:
    """A Ready of `REPO#544` at `HEAD` the hub accepted and marked; the session."""
    _task, session = kept(ops)
    read(ops)
    assert asked(ops, session, target())["state"] == "accepted"
    return session


def test_the_hubs_writer_marks_an_accepted_ready_once_at_its_head(ops: Ops) -> None:
    accepted(ops)
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"done": 1}
    [written] = lifecycle.written
    assert (written.repo, written.number, written.head_sha, written.kind) == (REPO.lower(), NUMBER, HEAD, "ready")
    assert (written.org, written.detail) == (UUID(str(ops.desk.org)), {"node_id": CLEAN["node_id"]})
    assert marks(ops) == [(HEAD, OWN, "done", True)]
    assert carried(ops, lifecycle) == {}
    assert len(lifecycle.written) == 1


def test_a_newer_head_github_marked_is_put_back_to_draft(ops: Ops) -> None:
    accepted(ops)
    lifecycle = Lifecycle(answered=NEWER)
    assert carried(ops, lifecycle) == {"reverted": 1}
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == [("ready", HEAD), ("draft_hold", NEWER)]
    assert marks(ops) == [(HEAD, OWN, "reverted", True)]


def test_a_refusal_of_the_writer_is_its_outcome(ops: Ops) -> None:
    accepted(ops)
    assert carried(ops, Lifecycle(error=live.WriteRefused("not_found"))) == {"refused:not_found": 1}
    assert marks(ops) == [(HEAD, OWN, "refused:not_found", True)]


def shown(ops: Ops) -> tuple[Any, Any] | None:
    """The hold the first page of the records names (`store.Outside.api`): its reason and who goes on."""
    org = UUID(str(ops.desk.org))
    with ops.hub.pool.connection() as connection:
        row = store.outside_of(connection, org, REPO.lower(), NUMBER)
        assert row is not None
        hold = row.api(holds=True)["hold"]
    return None if hold is None else (hold["reason"], hold["merged_by"])


def refusals_audited(ops: Ops) -> list[tuple[Any, ...]]:
    """The reason and who goes on of each `pr.merge_held` on the row, by the hub."""
    row = str(ops.desk.rows("SELECT id FROM hub.pull_record_pull WHERE number = %s", NUMBER)[0][0])
    rows = audit_rows(ops.desk, outside_write.AUDIT)
    assert {(kind, target, detail["number"]) for kind, _actor, target, detail in rows} <= {("hub", row, NUMBER)}
    return [(detail["reason"], detail["merged_by"]) for *_who, detail in rows]


REFUSING = live.WriteRefused("github_403")
"""GitHub's refusal of a write in a repository the App may only read."""


@pytest.mark.usefixtures("named")
@pytest.mark.parametrize(("admin", "merges"), [(True, "hub"), (False, "person")])
def test_a_repository_the_app_may_not_write_to_is_named_once_and_not_tried_again(
    ops: Ops, admin: bool, merges: str
) -> None:
    """GitHub refuses the Ready: page and audit name it once, with the one who merges once a person marked it ready (the
    hub only an admin's), and no later pass sends the write again; out of draft, or at a newer head, the page names it
    no more."""
    accepted(ops)
    by_admin(ops, str(ops.desk.rows("SELECT task_id FROM hub.pull_record_pull")[0][0]), admin=admin)
    assert shown(ops) is None
    refusing = Lifecycle(error=REFUSING)
    assert carried(ops, refusing) == {"refused:github_403": 1}
    assert carried(ops, refusing) == {}
    assert shown(ops) == ("ready_refused", merges)
    assert refusals_audited(ops) == [("ready_refused:github_403", merges)]
    read(ops, {**CLEAN, "draft": False})
    assert shown(ops) is None
    read(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET head_sha = %s", NEWER)
    assert shown(ops) is None


class NoWayBack(Lifecycle):
    """The writer whose way back to draft GitHub refuses."""

    def write(self, write: live.Write) -> str | None:
        if write.kind == "draft_hold":
            raise REFUSING
        return super().write(write)


@pytest.mark.usefixtures("named")
def test_a_refused_way_back_to_draft_is_audited_as_that_and_shown_as_no_refused_ready(ops: Ops) -> None:
    """GitHub marked a newer head ready and refuses the way back: nobody refused the Ready of the decided head."""
    accepted(ops)
    assert carried(ops, NoWayBack(answered=NEWER)) == {"refused:revert_github_403": 1}
    assert shown(ops) is None
    assert refusals_audited(ops) == [("revert_refused:github_403", "hub")]


@pytest.mark.usefixtures("named")
def test_a_refusal_waits_for_the_audit_lock_before_it_locks_the_row(ops: Ops) -> None:
    """A registration holds the audit lock when it writes the row. Before, the refusal locked the row first and then
    waited for the audit lock, so both waited for each other and the refusal could be lost."""
    accepted(ops)
    results: list[dict[str, int]] = []
    job = threading.Thread(target=lambda: results.append(carried(ops, Lifecycle(error=REFUSING))))
    waiting = "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND objid = %s AND NOT granted"
    with transaction(ops.hub.pool) as registration:
        wait_audit_lock(registration)
        job.start()
        deadline = time.monotonic() + 10
        while not ops.desk.rows(waiting, AUDIT_LOCK):
            assert time.monotonic() < deadline, "the job never waited for the audit lock"
            time.sleep(0.002)
        # refused at once where the waiting job holds the row
        assert registration.execute("SELECT id FROM hub.pull_record_pull FOR UPDATE NOWAIT").fetchall()
    job.join(timeout=10)
    assert results == [{"refused:github_403": 1}]
    assert refusals_audited(ops) == [("ready_refused:github_403", "hub")]


UNDECIDED = live.WriteRefused(live.SCOPE_UNKNOWN, unsent=True)
"""The writer's refusal while GitHub's answer does not decide on the repository (ADR-2842): nothing was sent."""


def test_a_ready_whose_repository_became_undecided_after_the_claim_waits_again(ops: Ops) -> None:
    """Before, the row ended `refused:scope_unknown` and nobody marked the pull request ready."""
    accepted(ops)
    assert carried(ops, Lifecycle(error=UNDECIDED)) == {"deferred": 1}
    assert marks(ops) == [(HEAD, OWN, None, True)]
    assert carried(ops, Lifecycle()) == {"done": 1}


WAITING = 21
"""One more waiting row than a page of the jobs (`outside_write.LIMIT`, `outside_light.LIMIT`)."""


def others(ops: Ops, column: str) -> None:
    """`WAITING` rows like the one of `REPO#544`, a second older in `column`, of another account."""
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull SELECT (jsonb_populate_record(p, to_jsonb(p) || jsonb_build_object("
        "'id', overlay(gen_random_uuid()::text placing '7' from 15 for 1), 'repo', 'second-org/app', 'number', n,"
        f" '{column}', p.{column} - interval '1 second'))).* FROM hub.pull_record_pull p, generate_series(1, %s) n",
        WAITING,
    )


@pytest.mark.parametrize("outcome", [None, outside_write.COMPARE])
def test_rows_of_an_undecided_account_hold_back_no_ready_behind_them(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, outcome: str | None
) -> None:
    """ADR-2842; before, a pass read only the oldest page, which such rows filled."""
    accepted(ops)
    others(ops, "ready_at")
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_outcome = %s", outcome)
    scope = installed(ops.desk.org)
    scope._publish(scope._number(), 0.0, (frozenset({REPO.lower()}), True))
    monkeypatch.setattr(github_access, "process_scope", lambda: scope)
    settled = "done" if outcome is None else outside_write.UNWRITTEN
    assert carried(ops, Lifecycle()) == {"deferred": WAITING, settled: 1}
    waiting = "SELECT count(*) FROM hub.pull_record_pull WHERE ready_outcome IS NOT DISTINCT FROM %s"
    assert ops.desk.rows(waiting, outcome) == [(WAITING,)]


def test_a_way_back_to_draft_that_was_not_sent_is_compared_with_the_next_read(ops: Ops) -> None:
    class Halfway(Lifecycle):
        def write(self, write: live.Write) -> str | None:
            if write.kind != "ready":
                raise UNDECIDED
            return super().write(write)

    accepted(ops)
    assert carried(ops, Halfway(answered=NEWER)) == {outside_write.UNCONFIRMED: 1}
    assert marks(ops) == [(HEAD, OWN, outside_write.UNCONFIRMED, True)]


def test_the_writer_waits_for_a_fresh_read_and_a_writer_and_drops_what_changed(ops: Ops) -> None:
    accepted(ops)
    read(ops, age=outside_ready.FRESH.total_seconds())
    assert carried(ops, Lifecycle()) == {"deferred": 1}
    read(ops)
    assert outside_write.run_pass(ops.hub.pool, ops.hub.clock(), live.OrgWriters()) == {"deferred": 1}
    read(ops, {**CLEAN, "checks": "failure"})
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"stale": 1}
    assert lifecycle.written == []
    assert marks(ops) == [(HEAD, OWN, "stale", True)]


@pytest.mark.parametrize("outcome", outside_ready.IN_FLIGHT)
def test_a_later_ready_never_replaces_one_the_writer_has_not_settled(ops: Ops, outcome: str) -> None:
    session = accepted(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_outcome = %s", outcome)
    [(first,)] = ops.desk.rows("SELECT ready_operation FROM hub.pull_record_pull")
    # at the same head the Ready in flight carries this one out: accepted, and the row keeps it
    assert asked(ops, session, target()) == {"state": "accepted", "ready_target": {"accepted": True}}
    assert ops.desk.rows("SELECT ready_operation, ready_outcome FROM hub.pull_record_pull") == [(first, outcome)]
    # one of an earlier head waits for the writer: refused until it is settled, and the row keeps it
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_head = %s", NEWER)
    assert asked(ops, session, target()) == refusal("facts_unavailable")
    assert ops.desk.rows("SELECT ready_operation, ready_outcome FROM hub.pull_record_pull") == [(first, outcome)]


def test_a_later_ready_replaces_a_settled_one(ops: Ops) -> None:
    session = accepted(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_outcome = 'unwritten'")
    assert asked(ops, session, target())["state"] == "accepted"
    assert marks(ops) == [(HEAD, OWN, None, True)]


def test_an_old_ready_expires(ops: Ops) -> None:
    accepted(ops)
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle, seconds=2 * 3600) == {"expired": 1}
    assert lifecycle.written == []


def context(ops: Ops, switches: features.Switches) -> SimpleNamespace:
    return SimpleNamespace(pool=ops.hub.pool, clock=ops.hub.clock, config=SimpleNamespace(features=switches))


class Installation:
    """The installation's scope (`github_access.Scope`): by default it reaches `REPO` and lists nothing."""

    def __init__(self, org: Any, *, reached: bool = True, listed: bool = False) -> None:
        self.org_id, self.known = org, True
        self.reached, self.listed = reached, listed

    def seen(self) -> Installation:
        return self

    def decides(self, _repo: str) -> bool:
        return self.known

    def reaches(self, repo: str) -> bool:
        return self.reached and repo.lower() == REPO.lower()

    def lists(self, _org: Any, _repo: str | None) -> bool:
        return self.listed


class Elsewhere(Installation):
    """An installation that reaches no repository."""

    def reaches(self, repo: str) -> bool:
        return False


def test_the_writer_drops_a_ready_outside_the_installations_reach(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    accepted(ops)
    elsewhere = Elsewhere(ops.desk.org)
    monkeypatch.setattr(github_access, "process_scope", lambda: elsewhere)
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"stale": 1}
    assert lifecycle.written == []


class Reader:
    """The reader's client (`GitHubApp.graphql`): answers `data` and keeps the variables of each query."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.asked: list[dict[str, Any]] = []

    async def graphql(self, query: str, variables: dict[str, Any]) -> SimpleNamespace:
        assert query == outside_read.QUERY
        self.asked.append(variables)
        return SimpleNamespace(data=self.data)


ANSWER: dict[str, Any] = {
    "repository": {
        "guard": None,
        "pullRequest": {
            "id": CLEAN["node_id"],
            "state": "OPEN",
            "isDraft": True,
            "headRefOid": HEAD,
            "mergeable": "MERGEABLE",
            "commits": {"nodes": [{"commit": {"oid": HEAD, "statusCheckRollup": {"state": "SUCCESS"}}}]},
            "timelineItems": {"totalCount": 0, "nodes": []},
        },
    }
}
"""GitHub's answer of `outside_read.QUERY` for an open draft at `HEAD`: green checks, no guard, no draft events."""


def test_the_readers_pass_reads_the_row_and_a_ready_follows(ops: Ops) -> None:
    _task, session = kept(ops)
    reader, scope = Reader(ANSWER), Installation(ops.desk.org)
    on = features.Switches("local", frozenset(features.FEATURES))
    assert asyncio.run(outside_read.read_due(context(ops, on), reader, scope)) == 1
    assert reader.asked == [{"owner": "example-org", "name": "outside", "number": NUMBER, "guardPath": ANY_GUARD}]
    [(state, facts)] = ops.desk.rows("SELECT state, facts FROM hub.pull_record_pull")
    assert (state, facts["head_sha"], facts["checks"], facts["mergeable"]) == ("open", HEAD, "success", "clean")
    assert asked(ops, session, target())["state"] == "accepted"
    # read just now: not due again within `READ_SECONDS`
    assert asyncio.run(outside_read.read_due(context(ops, on), reader, scope)) == 0


MERGE_COMMIT = "e" * 40


@pytest.mark.parametrize(
    ("state", "commit", "kept_commit"),
    [
        ("MERGED", {"oid": MERGE_COMMIT}, MERGE_COMMIT),
        ("MERGED", None, None),
        ("MERGED", {}, None),
        ("MERGED", {"oid": "e" * 39}, None),
        ("MERGED", {"oid": 7}, None),
        ("OPEN", {"oid": MERGE_COMMIT}, None),
        ("CLOSED", {"oid": MERGE_COMMIT}, None),
    ],
)
def test_the_read_names_the_merge_commit_of_a_merged_pull_request_alone(
    state: str, commit: object, kept_commit: str | None
) -> None:
    assert "mergeCommit { oid }" in outside_read.QUERY  # the read asks GitHub for what `facts_of` reads here
    pull = {**ANSWER["repository"]["pullRequest"], "state": state, "mergeCommit": commit}
    _state, facts = outside_read.facts_of({"repository": {"guard": None, "pullRequest": pull}}, REPO, NUMBER)
    assert facts is not None
    assert facts.get("merge_commit") == kept_commit
    assert ("merge_commit" in facts) is (kept_commit is not None)


def test_a_read_that_shows_the_merge_tells_the_merge_executor_after_its_commit(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5209 (KONZEPT E-105): a merge request may wait for this merge, so the read is announced, and what
    follows finds the merge commit in the row; a read that shows none announces nothing."""
    kept(ops)
    told_rows: list[tuple[Any, ...]] = []
    found = "SELECT state, facts ->> 'head_sha', facts ->> 'merge_commit' FROM hub.pull_record_pull"
    monkeypatch.setattr("agent_hub.pulls.told.announce", lambda _keys: told_rows.extend(ops.desk.rows(found)))
    on, scope = features.Switches("local", frozenset(features.FEATURES)), Installation(ops.desk.org)
    assert asyncio.run(outside_read.read_due(context(ops, on), Reader(ANSWER), scope)) == 1
    assert told_rows == []
    pull = {**ANSWER["repository"]["pullRequest"], "state": "MERGED", "mergeCommit": {"oid": MERGE_COMMIT}}
    ops.hub.clock.advance(2 * outside_read.READ_SECONDS)
    reader = Reader({"repository": {"guard": None, "pullRequest": pull}})
    assert asyncio.run(outside_read.read_due(context(ops, on), reader, scope)) == 1
    assert told_rows == [("merged", HEAD, MERGE_COMMIT)]


WAITS_FOR_THE_COMMIT = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
    " policy_version, idempotency_key, state, reason, attempts, created_at, updated_at)"
    " SELECT %s, org_id, wg_id, repo, number, 'develop', head_sha, 'hub', 'records_outside', 'v1', 'waits-for-it',"
    " 'queued', 'merge_unconfirmed', 1, %s, %s FROM hub.pull_record_pull"
)
"""A live merge request of the hub for the kept pull request, which waits for the hub's facts of its merge."""


def test_a_merge_without_its_commit_is_read_again_while_a_merge_request_waits_for_it(ops: Ops) -> None:
    """Follow-up of #5291: GitHub shows the merge before it names the merge commit. While a live merge request waits
    for that commit, the row is read again every `READ_SECONDS` until a read names it, and never after that; without
    such a request, and once the row has not changed for `RECENT_SECONDS`, it is not read again. Red before: a merged
    row was never read again, so the request ended without the commit."""
    kept(ops)
    on, scope = features.Switches("local", frozenset(features.FEATURES)), Installation(ops.desk.org)

    def reads(commit: object) -> int:
        ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
        pull = {**ANSWER["repository"]["pullRequest"], "state": "MERGED", "mergeCommit": commit}
        reader = Reader({"repository": {"guard": None, "pullRequest": pull}})
        return asyncio.run(outside_read.read_due(context(ops, on), reader, scope, outside_read.Budget()))

    found = "SELECT state, facts ->> 'merge_commit' FROM hub.pull_record_pull"
    assert reads(None) == 1
    assert ops.desk.rows(found) == [("merged", None)]
    assert reads(None) == 0  # nobody waits for it
    now = ops.hub.clock()
    ops.desk.execute(WAITS_FOR_THE_COMMIT, uuid7(), now, now)
    assert reads(None) == 1
    ops.hub.clock.advance(outside_read.RECENT_SECONDS)
    assert reads(None) == 0  # not for ever
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s, read_at = %s", ops.hub.clock(), ops.hub.clock())
    assert reads({"oid": MERGE_COMMIT}) == 1
    assert ops.desk.rows(found) == [("merged", MERGE_COMMIT)]
    assert reads({"oid": MERGE_COMMIT}) == 0


@pytest.mark.parametrize(("reached", "listed"), [(False, False), (True, True)], ids=["not-reached", "listed"])
def test_a_row_the_hub_does_not_read_here_is_due_again_at_a_new_head_or_after_the_quiet_time(
    ops: Ops, reached: bool, listed: bool
) -> None:
    kept(ops)
    reader, scope = Reader(ANSWER), Installation(ops.desk.org, reached=reached, listed=listed)
    on = features.Switches("local", frozenset(features.FEATURES))
    assert asyncio.run(outside_read.read_due(context(ops, on), reader, scope)) == 1
    assert reader.asked == []
    assert ops.desk.rows("SELECT state, facts FROM hub.pull_record_pull") == [(outside_read.OUT_OF_SCOPE, None)]
    # not due every minute, though its state changed: such a row is never busy
    ops.hub.clock.advance(10 * outside_read.READ_SECONDS)
    assert asyncio.run(outside_read.read_due(context(ops, on), reader, scope)) == 0
    # after the quiet time it is looked at again (the review findings of #2549), with no request to GitHub
    ops.hub.clock.advance(outside_read.QUIET_SECONDS)
    assert asyncio.run(outside_read.read_due(context(ops, on), reader, scope)) == 1
    assert reader.asked == []
    # a registration after that read moves the row to a new head: due again, and read once the installation reaches it
    ops.hub.clock.advance(1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET head_at = %s", ops.hub.clock())
    ops.hub.clock.advance(2 * outside_read.READ_SECONDS)
    assert asyncio.run(outside_read.read_due(context(ops, on), reader, Installation(ops.desk.org))) == 1
    assert len(reader.asked) == 1
    [(state, facts)] = ops.desk.rows("SELECT state, facts FROM hub.pull_record_pull")
    assert (state, facts["head_sha"]) == ("open", HEAD)


@pytest.mark.parametrize("off", [HUB_OFF, OUTSIDE_OFF], ids=["hub-off", "outside-off"])
def test_with_a_switch_off_the_jobs_read_and_write_nothing(ops: Ops, off: features.Switches) -> None:
    kept(ops)
    reader = Reader(ANSWER)
    assert asyncio.run(outside_read.read_due(context(ops, off), reader, Installation(ops.desk.org))) == 0
    assert reader.asked == []
    assert outside_write.sweep(context(ops, off)) == {}
    assert ops.desk.rows("SELECT state, facts, read_at FROM hub.pull_record_pull") == [(None, None, None)]


@pytest.mark.parametrize("switches", [HUB_OFF, OUTSIDE_OFF], ids=["hub-off", "outside-off"])
def test_with_a_switch_off_it_stays_not_coordinated(ops: Ops) -> None:
    task, session = ops.session()
    wg = ops.scene.sessions[session][1]
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s, now(), now(), now())",
        ops.desk.org,
        wg,
        REPO.lower(),
        NUMBER,
        HEAD,
        task,
    )
    read(ops, {**CLEAN, "checks": "pending"})
    later = ops.hub.clock() + timedelta(minutes=20)
    ops.desk.execute("UPDATE hub.pull_record_pull SET read_due_at = %s", later)
    assert asked(ops, session, target()) == refusal("not_coordinated")
    assert marks(ops) == [(None, None, None, False)]
    assert intents(ops) == []
    # the refusal makes no row due either (`outside_ready.DUE_NOW` runs only while the hub acts outside)
    assert ops.desk.rows("SELECT read_due_at FROM hub.pull_record_pull") == [(later,)]
