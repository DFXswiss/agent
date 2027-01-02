"""U-HUB-hold outside the core repositories (docs/platform/pull-request-records.md, "The hub acts outside the core
repositories"; `agent_hub.records.outside_hold`, migration `20261231183000_pull_record_pull_hold`) on a real PostgreSQL:

- the row keeps the hold its page shows and derives it in the write that changes it: only a read that names the row's
  head counts, and one that failed or names another head keeps the hold shown before while its cause stands;
- a new Ready, a new head, a new base, green checks and the end of the pull request end the hold;
- every writer tells the open pages with one live frame `pulls` after its commit, and with none when the hold stayed as
  it was or the write was rolled back;
- a refusal is audited for the pull request the write was sent for, also when a later Ready replaced it meanwhile."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features, github_access
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.contexts import linkstates
from agent_hub.operations import limits
from agent_hub.prflow import live
from agent_hub.records import outside_follow, outside_hold, outside_read, outside_write
from agent_hub.stream import publish
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_core_pull_task import core_org
from tests.platform.hub.contexts.test_merge_outside_hub import created_link, set_to
from tests.platform.hub.contexts.test_ready_outside_hub import (
    ANSWER,
    CLEAN,
    NUMBER,
    REFUSING,
    Installation,
    Lifecycle,
    Reader,
    accepted,
    asked,
    carried,
    context,
    installed,
    named,
    read,
    refusals_audited,
    shown,
    target,
)
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, noted
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_readying_register import EveryOrg

__all__ = ["core_org", "named"]  # the fixtures of the modules they come from
pytestmark = pytest.mark.usefixtures("named")

ON = features.Switches("local", frozenset(features.FEATURES))
REFUSED = ("ready_refused", "hub")
BUILD_HELD = (
    "UPDATE hub.pull_record_pull SET merge_head = %s, merge_base = 'develop', merge_facts = '{}',"
    " merge_failure = 'held:review2', merge_by = 'hub', merge_built_at = %s"
)


@pytest.fixture(autouse=True)
def hub_acts(monkeypatch: pytest.MonkeyPatch) -> Any:
    limits.configure()
    monkeypatch.setattr(live, "WRITER", [EveryOrg(True)])
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> Ops:
    made = Ops(checkpoints.outbox, fleet)
    scope = installed(made.desk.org, REPO)
    monkeypatch.setattr(github_access, "process_scope", lambda: scope)
    return made


@pytest.fixture
def told(ops: Ops, published: publish.MemoryPublisher) -> Any:
    """The frames `pulls` of the organization since the last call."""
    seen = [0]

    def since() -> int:
        found = [one for one in published.items() if one.frame == "pulls" and one.data == {"org_id": str(ops.desk.org)}]
        new, seen[0] = len(found) - seen[0], len(found)
        return new

    return since


def refused(ops: Ops) -> str:
    """`REPO#544` at `HEAD` whose Ready GitHub refused; its session."""
    session = accepted(ops)
    assert carried(ops, Lifecycle(error=REFUSING)) == {"refused:github_403": 1}
    assert shown(ops) == REFUSED
    return session


def hub_reads(ops: Ops, data: dict[str, Any]) -> None:
    """One read of the row by the reader's pass that GitHub answers with `data`."""
    ops.hub.clock.advance(2 * outside_read.QUIET_SECONDS)
    assert asyncio.run(outside_read.read_due(context(ops, ON), Reader(data), Installation(ops.desk.org))) == 1


def answer(**changes: Any) -> dict[str, Any]:
    """GitHub's answer for the pull request with `changes`."""
    repository = ANSWER["repository"]
    return {"repository": {**repository, "pullRequest": {**repository["pullRequest"], **changes}}}


def test_a_refused_ready_is_kept_and_told_once_after_its_commit(ops: Ops, told: Any) -> None:
    accepted(ops)
    told()
    assert carried(ops, Lifecycle(error=REFUSING)) == {"refused:github_403": 1}
    assert (shown(ops), told()) == (REFUSED, 1)
    assert carried(ops, Lifecycle(error=REFUSING)) == {}
    assert told() == 0


def test_who_goes_on_after_a_refused_ready_follows_the_setting_of_its_link(
    ops: Ops, told: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4788: a refused draft is never judged again, so the page named the hub for good although a person
    had set the link `off`."""
    refused(ops)
    monkeypatch.setattr(linkstates, "store_later", lambda *_args, **_kwargs: None)  # the lists send the same frame
    wg, epoch, link_tag = created_link(ops)
    told()
    for setting, merger in (("off", "person"), ("inherit", "hub")):
        path = f"/v1/workgroups/{wg}/pr-links/{epoch}/{link_tag}/auto-merge"
        assert ops.scene.writer.browser.put(path, json={"setting": setting}).status_code == 200
        assert (shown(ops), told()) == (("ready_refused", merger), 1)


def test_a_setting_committed_right_before_a_refusal_is_on_the_row_and_in_its_audit(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4956: who can merge was read before the audit lock, so a setting another request committed while the
    refusal waited for it was lost on the row and in the audit."""
    accepted(ops)

    def waits(connection: Any) -> None:
        set_to(ops, created_link(ops), "off")
        wait_audit_lock(connection)

    monkeypatch.setattr(outside_write, "wait_audit_lock", waits)
    assert carried(ops, Lifecycle(error=REFUSING)) == {"refused:github_403": 1}
    assert shown(ops) == ("ready_refused", "person")
    assert refusals_audited(ops) == [("ready_refused:github_403", "person")]


def test_a_hold_that_was_hidden_follows_its_link_as_soon_as_it_shows_again(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4956: a closed pull request shows no hold, so the setting of its link changed nothing on the row;
    opened again it named the hub until the next pass."""
    woken: list[str] = []
    refused(ops)
    hub_reads(ops, answer(state="CLOSED"))
    wg, epoch, link_tag = created_link(ops)
    path = f"/v1/workgroups/{wg}/pr-links/{epoch}/{link_tag}/auto-merge"
    assert ops.scene.writer.browser.put(path, json={"setting": "off"}).status_code == 200

    def wake(name: str) -> None:
        woken.append(name)
        if name == outside_hold.FOLLOW_JOB:
            outside_follow.settle(ops.hub.pool, UUID(str(ops.desk.org)))

    monkeypatch.setattr(outside_hold, "wake_job", wake)
    hub_reads(ops, ANSWER)
    assert shown(ops) == ("ready_refused", "person")
    assert woken.count(outside_hold.FOLLOW_JOB) == 1  # the job does not wake itself
    woken.clear()
    hub_reads(ops, ANSWER)
    assert woken == [outside_hold.WRITE_JOB]  # a read that changes no hold wakes only the hub's own Ready


@pytest.mark.parametrize("data", [{"repository": None}, {}], ids=["no repository", "no answer"])
def test_a_read_that_failed_keeps_the_hold_and_makes_none(ops: Ops, told: Any, data: dict[str, Any]) -> None:
    """Red before: the page showed no hold while GitHub did not answer, though the refusal still stood."""
    refused(ops)
    told()
    hub_reads(ops, data)
    assert ops.desk.rows("SELECT facts FROM hub.pull_record_pull") == [(None,)]
    assert (shown(ops), told()) == (REFUSED, 0)
    # the hub's build is held while nothing is known of the head: no hold appears from that alone
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_outcome = 'done'")
    ops.desk.execute(BUILD_HELD, HEAD, ops.hub.clock())
    assert shown(ops) is None


@pytest.mark.parametrize("state", ["CLOSED", "MERGED"])
def test_the_end_of_the_pull_request_ends_the_hold_and_is_told(ops: Ops, told: Any, state: str) -> None:
    refused(ops)
    told()
    hub_reads(ops, answer(state=state))
    assert (shown(ops), told()) == (None, 1)


def test_a_pull_request_closed_and_opened_again_shows_its_hold_again(ops: Ops) -> None:
    refused(ops)
    hub_reads(ops, answer(state="CLOSED"))
    assert shown(ops) is None
    hub_reads(ops, ANSWER)
    assert shown(ops) == REFUSED


def test_a_person_marked_it_ready_and_the_page_is_told(ops: Ops, told: Any) -> None:
    refused(ops)
    told()
    hub_reads(ops, answer(isDraft=False))
    assert (shown(ops), told()) == (None, 1)


def test_a_new_head_ends_the_hold_and_is_told(ops: Ops, told: Any) -> None:
    session = refused(ops)
    told()
    ops.hub.clock.advance(1)
    assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    assert shown(ops) is None
    assert told() >= 1


def test_a_new_ready_ends_the_hold_of_the_refused_one_and_is_told(ops: Ops, told: Any) -> None:
    session = refused(ops)
    read(ops)
    told()
    assert asked(ops, session, target())["state"] == "accepted"
    assert shown(ops) is None
    assert told() >= 1


def test_the_hold_of_a_build_ends_with_another_base(ops: Ops) -> None:
    accepted(ops)
    read(ops, {**CLEAN, "base_ref": "develop"})
    ops.desk.execute(BUILD_HELD, HEAD, ops.hub.clock())
    assert shown(ops) == ("review2", "hub")
    read(ops, None)  # a failed read says nothing of the base
    assert shown(ops) == ("review2", "hub")
    read(ops, {**CLEAN, "base_ref": "staging"})
    assert shown(ops) is None


def test_facts_of_another_head_show_no_hold(ops: Ops) -> None:
    accepted(ops)
    read(ops, {**CLEAN, "head_sha": NEWER, "base_ref": "develop"})
    ops.desk.execute(BUILD_HELD, HEAD, ops.hub.clock())
    assert shown(ops) is None


def test_a_writer_cannot_set_the_shown_hold_itself(ops: Ops) -> None:
    accepted(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET hold = 'held:invented', hold_at = now(), hold_by = 'hub'")
    assert shown(ops) is None


def test_a_change_that_is_rolled_back_is_told_to_nobody(ops: Ops, told: Any) -> None:
    refused(ops)
    told()

    def closed_and_broken() -> None:
        with outside_hold.announced(ops.hub.pool) as connection:
            connection.execute("UPDATE hub.pull_record_pull SET state = 'closed'")
            assert outside_hold.moved(connection)
            raise RuntimeError("invented")

    with pytest.raises(RuntimeError):
        closed_and_broken()
    assert (shown(ops), told()) == (REFUSED, 0)


class Meanwhile(Lifecycle):
    """The writer GitHub refuses while a later Ready takes the row."""

    def __init__(self, ops: Ops) -> None:
        super().__init__()
        self.ops = ops

    def write(self, write: live.Write) -> str | None:
        self.ops.desk.execute(
            "UPDATE hub.pull_record_pull SET ready_operation = gen_random_uuid(), ready_outcome = NULL"
            " WHERE number = %s",
            NUMBER,
        )
        raise REFUSING


def test_a_refusal_of_a_replaced_ready_is_audited_and_changes_nothing_of_the_row(ops: Ops) -> None:
    """Red before: a refusal GitHub gave was in no audit once the row waited for another write."""
    accepted(ops)
    assert carried(ops, Meanwhile(ops)) == {"refused:github_403": 1}
    assert refusals_audited(ops) == [("ready_refused:github_403", "hub")]
    assert shown(ops) is None
    assert ops.desk.rows("SELECT ready_outcome, refused_by FROM hub.pull_record_pull") == [(None, None)]
