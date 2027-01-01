"""U-HUB-automerge: the hub's own merge of the base keeps a merge owner's exemption (`agent_hub.automerge.takenin`;
ADR-695, addendum of 2026-12-31), and no other commit with the same parents does.

The scene is a finished pull request of the merge owner on a protected path whose head merges `TIP` of the base into
`BEFORE`, the head the owner's task pushed. GitHub is the double of the comparison (`test_review_carry.App`)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import basestate, hubfacts, takenin
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_hubdecide import hub_pass
from tests.platform.hub.automerge.test_merge_owner_authority import (
    FOREIGN,
    engine_reset,
    head_of,
    opened_at_the_write,
    ops,
    owners_pull,
    wrote,
)
from tests.platform.hub.automerge.test_merge_owners import BASE as TIP
from tests.platform.hub.automerge.test_merge_owners import fresh_told
from tests.platform.hub.automerge.test_selfmerge import OTHER as REPO
from tests.platform.hub.automerge.test_selfmerge import fresh_memory, pull_of
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.test_review_carry import OLD_BASE, PATCH, App, file

__all__ = ["engine_reset", "fresh_memory", "fresh_told", "ops"]  # the fixtures this module takes from its neighbours
BEFORE, LATER = "a" * 40, "e" * 40


@pytest.fixture(autouse=True)
def _forgotten() -> Iterator[None]:
    takenin.NOT_OURS.clear()
    yield
    takenin.NOT_OURS.clear()


class Taken:
    """The scene after the hub's call: `state` is what the reader kept of the head, `app` GitHub."""

    def __init__(
        self,
        checkpoints: Checkpoints,
        ops: Ops,
        *,
        who: str = "owner",
        bounds: list[str] | None = None,
        named: bool = True,
        take: str | None = "sent",
        released: bool = True,
    ) -> None:
        """The task of `who` pushed `BEFORE` with the boundaries `bounds` (none `named`: the device could not walk);
        the hub's call for it ended `take`, None for no call; without `released` the check right before the send never
        marked its row."""
        self.checkpoints, self.desk = checkpoints, checkpoints.outbox.desk
        owners_pull(checkpoints, proved=False)
        self.head = head_of(checkpoints)[1]
        wrote(checkpoints, ops, who, BEFORE, (bounds or []) if named else None)
        opened_at_the_write(checkpoints)
        self.ident = str(uuid7())
        if take is not None:
            self.called(take, released=released)
        self.state: dict[str, Any] = {
            "tip": TIP,
            "merge_base": TIP,
            "common": [],
            "total": 0,
            "paths": ["src/a.py"],
            "parents": [BEFORE, TIP],
            "verified": True,
            "by_app": True,
        }
        self.app = App()
        self.app.repo = REPO
        self.app.compared(BEFORE, OLD_BASE, file())
        self.app.compared(self.head, TIP, file(patch=PATCH.replace("-1,2 +1,2", "-7,2 +8,2")))

    def called(self, state: str, *, released: bool) -> None:
        now = self.desk.hub.clock()
        self.desk.execute(
            "INSERT INTO hub.base_take (id, org_id, pull_id, request_id, repo, number, base, head_sha, base_tip,"
            " merge_base, common, own, round, state, reason, taken_at, held_until, sent_at) SELECT %s, p.org_id, p.id,"
            " %s, %s, p.number, 'develop', %s, %s, %s, ARRAY['src/a.py'], NULL, 1, %s, %s, %s, %s, %s"
            " FROM hub.core_pull p WHERE p.number = %s",
            self.ident,
            uuid7(),
            REPO,
            BEFORE,
            TIP,
            OLD_BASE,
            state,
            None if state == "sent" else "base_refused",
            now,
            now + timedelta(minutes=30),
            now if released else None,
            NUMBER,
        )

    def prove(self) -> bool:
        """What the reader asks once the facts of the head are kept."""
        repo, number = pull_of(self.checkpoints)
        built = hubfacts.Built(self.head, "develop", {basestate.KEY: self.state}, hubfacts.Checked(True))
        context = SimpleNamespace(pool=self.desk.hub.pool, clock=self.desk.hub.clock)
        pull = SimpleNamespace(repo_id=repo, number=number, full_name=REPO)
        app: Any = self.app
        return asyncio.run(takenin.prove(context, app, UUID(str(self.desk.org)), pull, built))

    def rows(self) -> list[tuple[Any, ...]]:
        """What the hub keeps as the write of the head."""
        return self.desk.rows(
            "SELECT operation_id::text, before_sha, base_sha, boundaries, created FROM hub.core_head_write"
            " WHERE head_sha = %s",
            self.head,
        )

    def moved(self) -> None:
        """Another head with the same parents."""
        self.head = LATER
        self.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE number = %s", LATER, NUMBER)
        self.app.compared(LATER, TIP, file())


def test_the_hub_s_merge_of_the_base_keeps_the_owner_s_exemption(checkpoints: Checkpoints, ops: Ops) -> None:
    taken = Taken(checkpoints, ops)
    assert hub_pass(checkpoints) == 0  # the head has no proof yet: it would wait for a person
    assert taken.prove()
    assert taken.rows() == [(taken.ident, BEFORE, TIP, [BEFORE], False)]
    tasks = "SELECT count(DISTINCT task_id) FROM hub.core_head_write WHERE head_sha = ANY(%s)"
    assert taken.desk.rows(tasks, [BEFORE, taken.head]) == [(1,)]  # the task of the head before
    assert hub_pass(checkpoints) == 1
    asked = len(taken.app.asked)
    assert taken.prove()
    assert len(taken.app.asked) == asked  # proven once
    assert len(taken.rows()) == 1


def test_a_head_on_an_unproven_one_stays_unproven(checkpoints: Checkpoints, ops: Ops) -> None:
    """The row says only what the hub did; the chain still asks for the proof of the head before."""
    taken = Taken(checkpoints, ops, bounds=[FOREIGN])
    assert taken.prove()
    assert len(taken.rows()) == 1
    assert hub_pass(checkpoints) == 0


STATES: dict[str, dict[str, Any]] = {
    "one parent": {"parents": [BEFORE]},
    "three parents": {"parents": [BEFORE, TIP, FOREIGN]},
    "the parents the other way": {"parents": [TIP, BEFORE]},
    "a second parent outside the base": {"parents": [BEFORE, FOREIGN]},
    "another first parent": {"parents": [FOREIGN, TIP]},
    "no verified signature": {"verified": False},
    "another author": {"by_app": False},
    "a state that did not read": {"unread": True},
}


@pytest.mark.parametrize("name", STATES)
def test_a_commit_that_does_not_look_like_the_hub_s_merge_proves_nothing(
    checkpoints: Checkpoints, ops: Ops, name: str
) -> None:
    taken = Taken(checkpoints, ops)
    taken.state |= STATES[name]
    assert taken.prove()
    assert (taken.rows(), taken.app.asked) == ([], [])
    assert hub_pass(checkpoints) == 0


CALLS: dict[str, dict[str, Any]] = {
    "no call": {"take": None},
    "a call that never left the hub": {"take": "unsent"},
    "an order that was never released for the send": {"released": False},
    "a call GitHub refused": {"take": "refused"},
    "a member's head before": {"who": "member"},
    "a head before without boundaries": {"named": False},
}


@pytest.mark.parametrize("name", CALLS)
def test_without_the_hub_s_call_for_an_owner_s_head_nothing_is_proven(
    checkpoints: Checkpoints, ops: Ops, name: str
) -> None:
    taken = Taken(checkpoints, ops, **CALLS[name])
    assert taken.prove()
    assert (taken.rows(), taken.app.asked) == ([], [])
    assert hub_pass(checkpoints) == 0


def test_one_call_proves_one_head(checkpoints: Checkpoints, ops: Ops) -> None:
    taken = Taken(checkpoints, ops)
    assert taken.prove()
    taken.app.asked.clear()
    taken.moved()
    assert taken.prove()
    assert (taken.rows(), taken.app.asked) == ([], [])


def another_file(taken: Taken) -> None:
    taken.app.compared(taken.head, TIP, file(), file("src/new.py", status="added"))


def by_hand(taken: Taken) -> None:
    """Both sides changed the same line; whoever merged them wrote another one (GitHub's editor of conflicts)."""
    taken.app.compared(taken.head, TIP, file(patch=PATCH.replace("+c", "+by hand")))
    for ref, text in ((OLD_BASE, "a\nb\n"), (BEFORE, "a\nc\n"), (TIP, "a\nd\n"), (taken.head, "a\nby hand\n")):
        taken.app.content("src/a.py", ref, text)


def dropped(taken: Taken) -> None:
    taken.app.compared(taken.head, TIP)


@pytest.mark.parametrize("made", [another_file, by_hand, dropped])
def test_a_foreign_merge_with_the_same_parents_proves_nothing(
    checkpoints: Checkpoints, ops: Ops, made: Callable[[Taken], None]
) -> None:
    """The parents, the signature and even the author are those of the hub's merge; the content is not."""
    taken = Taken(checkpoints, ops)
    made(taken)
    assert taken.prove()
    assert taken.rows() == []
    assert hub_pass(checkpoints) == 0
    asked = len(taken.app.asked)
    assert asked > 0
    assert taken.prove()
    assert len(taken.app.asked) == asked  # a commit never changes: judged once


def test_a_read_that_failed_leaves_the_head_unproven_and_is_tried_again(checkpoints: Checkpoints, ops: Ops) -> None:
    taken = Taken(checkpoints, ops)
    answer = taken.app.answers.pop(f"compare/develop...{BEFORE}")
    assert not taken.prove()
    assert taken.rows() == []
    assert hub_pass(checkpoints) == 0
    taken.app.answers[f"compare/develop...{BEFORE}"] = answer
    assert taken.prove()
    assert hub_pass(checkpoints) == 1


def test_the_memory_of_foreign_merges_is_bounded(
    checkpoints: Checkpoints, ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(takenin, "NOT_OURS_MAX", 1)
    taken = Taken(checkpoints, ops)
    another_file(taken)
    assert taken.prove()
    taken.moved()
    another_file(taken)
    assert taken.prove()
    assert [head for _repo, head in takenin.NOT_OURS] == [LATER]
