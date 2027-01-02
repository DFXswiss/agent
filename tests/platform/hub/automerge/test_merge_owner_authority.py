"""U-HUB-automerge: the merge owner's exemption holds only while the hub's own record proves every head of the branch
since its creation to be the owner's and only while the owner's authority holds (ADR-695, addendum of 2026-12-29; the
three findings of Review 2 of #3829 and those of Review 1 of #4172).

- **Heads** (`agent_hub.automerge.heads`, `owners.HEAD_OWN`, `hub.core_head_chain`): only pushes of the owner's
  tasks, reported through the platform's own path (the device's registration and its `succeeded` transition with
  `written` and its `boundaries`), prove the content of a head: each boundary commit has to be a proven head of the
  owner's tasks itself; a commit of anybody else below the head stops the proof whatever the branch's heads were in
  between; a push of a task of anybody else to the head or the branch makes the pull request nobody's at once; a lost
  report heals with the late report or the task's next push, which the hub decides again by itself. Outside the core
  repositories the exemption never holds (`test_merge_outside_hub.py`).
- **Without a link** (`unlinked`, `merging.requests.owner_hold`): a link's own conditions that outlived its task hold
  the pull request at the decision and at the executor's last check; a link that is open again takes precedence.
- **Live authority** (`merging.executor._owner_gone`): an assessment that lifted the exemption is written only while
  `owners.holds` still finds the pull request to be the owner's, right before the write and at each look in GitHub's
  merge queue; otherwise the request is assessed again under the rules of everybody else.

Every case also shows that a finished pull request of the owner still merges at once."""

from __future__ import annotations

import base64
import secrets
import threading
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import asked, heads
from agent_hub.merging import executor, policy
from agent_hub.merging.policy import Assessment, Pinned, Written
from tests.platform.hub.automerge.support import NUMBER, creation
from tests.platform.hub.automerge.test_decision import facts
from tests.platform.hub.automerge.test_hubdecide import hub_pass, requests
from tests.platform.hub.automerge.test_merge_owners import (
    BASE,
    PROTECTED,
    again,
    creator,
    fresh_told,
    held_rows,
    named,
    on_line,
    unlink,
)
from tests.platform.hub.automerge.test_selfmerge import OTHER, fresh_memory, pull_of, recorded, switched
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.lock_waits import LIMIT, until_waiting
from tests.platform.hub.merging.support import Engine, Writer
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.seeding import storing

__all__ = ["fresh_memory", "fresh_told", "recorded"]  # the fixtures this module takes from its neighbours


@pytest.fixture(autouse=True)
def engine_reset() -> Iterator[None]:
    yield
    policy.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@dataclass
class Owned(Engine):
    """The fake engine, whose passing verdict lifted a merge owner's exemption (`Assessment.owned`)."""

    def assess(self, request: Pinned) -> Assessment:
        return replace(super().assess(request), owned=True)


def owners_pull(checkpoints: Checkpoints, *, proved: bool = True) -> None:
    """A finished pull request of the named merge owner that changes a protected path; with `proved` a recorded push of
    the owner's task published its present head (`test_merge_owners.proof`)."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints), proved=proved)


def head_of(checkpoints: Checkpoints) -> tuple[str, str]:
    """The branch and head of the scene's pull request, as the hub's reader keeps them."""
    [(branch, sha)] = checkpoints.outbox.desk.rows("SELECT head, head_sha FROM hub.core_pull WHERE number = %s", NUMBER)
    return str(branch), str(sha)


def registered(checkpoints: Checkpoints, ops: Ops, session: str, who: str, kind: str = "github.push") -> str:
    """A write of the session (`kind`), registered through the device API while its task belongs to the scene's
    writer, who has write access to the workgroup; then the task belongs to `who` (`by`)."""
    operation, answer = ops.decide(session, kind)
    assert answer["state"] == "accepted", answer
    by(checkpoints, session, who)
    return operation


def pushed(checkpoints: Checkpoints, ops: Ops, session: str, who: str, kind: str = "github.push", **step: Any) -> str:
    """A write of the session's task of `who`, registered and finished through the device API (`step`: the fields of
    its `succeeded` transition beyond the result, `written` among them)."""
    operation = registered(checkpoints, ops, session, who, kind)
    ops.finish(operation, **step)
    return operation


def wrote(
    checkpoints: Checkpoints,
    ops: Ops,
    who: str,
    head: str,
    bounds: list[str] | None,
    *,
    session: str | None = None,
    base: str = BASE,
    line: bool = True,
    **options: Any,
) -> str:
    """A push of a task of `who` through the platform (a new one unless `session`) that published `head` on the scene's
    branch with the boundary commits `bounds` (None: the device named none), measured against the default branch's
    head `base`, which a delivered push left on the default branch's current line unless not `line`
    (`test_merge_owners.on_line`), named by its `succeeded` transition; the session."""
    branch, _sha = head_of(checkpoints)
    if session is None:
        _task, session = checkpoints.outbox.session()
    written: dict[str, Any] = {"repo": OTHER, "branch": branch, "head_sha": head, "before_sha": None}
    if bounds is not None:
        written["boundaries"] = bounds
        written["base_sha"] = on_line(checkpoints, sha=base) if line else base
    pushed(checkpoints, ops, session, who, written=written, **options)
    return session


def opened_at_the_write(checkpoints: Checkpoints) -> None:
    """The scene's pull request was opened when the hub received its first write: the hub keeps both by its own clock,
    which is the test's clock for a write and the database's for the scene's pull request."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET created_at = (SELECT min(at) FROM hub.core_head_write)"
        " WHERE number = %s AND EXISTS (SELECT 1 FROM hub.core_head_write)",
        NUMBER,
    )


def by(checkpoints: Checkpoints, session: str, who: str) -> None:
    """The session's task belongs to a member (the scene's reader) or to the merge owner (the scene's writer, an admin
    whose task created the pull request)."""
    person = checkpoints.scene.reader.id if who == "member" else creator(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.task SET owner_id = %s WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)", person, session
    )


def head_rows(checkpoints: Checkpoints, session: str) -> list[tuple[Any, ...]]:
    """The heads the hub keeps of the session's writes."""
    rows = checkpoints.outbox.desk.rows(
        "SELECT branch, head_sha FROM hub.core_head_write"
        " WHERE task_id = (SELECT task_id FROM hub.session WHERE id = %s) ORDER BY at",
        session,
    )
    return [tuple(row) for row in rows]


# ------------------------------------------------------------------ heads written by somebody else (finding 1)


@pytest.mark.parametrize(
    ("who", "written", "proved", "merged"),
    [
        ("owner", "the head", False, 1),  # the owner's ordinary case: its task's push proves the head
        ("member", "the head", True, 0),
        ("member", "the branch", True, 0),  # another commit of the branch: the head may sit on top of it
        ("member", "elsewhere", True, 1),  # `{}`: a repository that is no listed core repository
    ],
)
def test_a_push_through_the_platform_counts_before_any_involvement_row(
    checkpoints: Checkpoints, ops: Ops, *, who: str, written: str, proved: bool, merged: int
) -> None:
    """Red on the state of #3829: only involvement rows counted, which a device sends for another task's push only after
    `RESOLVE_WINDOW`; until then the member's head still counted as the owner's."""
    owners_pull(checkpoints, proved=proved)
    branch, sha = head_of(checkpoints)
    _task, session = checkpoints.outbox.session()
    base = on_line(checkpoints)
    proof: dict[str, Any] = {"before_sha": None, "boundaries": [], "base_sha": base}
    body: dict[str, Any] = {
        "the head": {"repo": OTHER, "branch": branch, "head_sha": sha, **proof},
        "the branch": {"repo": OTHER, "branch": branch, "head_sha": "e" * 40, **proof},
        "elsewhere": {},
    }[written]
    pushed(checkpoints, ops, session, who, written=body)
    opened_at_the_write(checkpoints)
    assert head_rows(checkpoints, session) == ([] if written == "elsewhere" else [(branch, body["head_sha"])])
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.core_pull_task WHERE role = 'pushed'") == []
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


FOREIGN = "f" * 40
"""A commit of anybody else below the owner's head."""
FIRST = "a" * 40
"""A head of the owner's task below the present head."""


@pytest.mark.parametrize(
    "how",
    [
        "forced back",  # a member's commit on the branch, the owner's commit on it, the branch forced back
        "deleted and recreated",  # the same with the branch deleted and created again
        "from another person's branch",  # the branch was created from a member's branch
        "a foreign second parent",  # the owner's task merged a commit nobody of the owner made
        "never reported",  # a commit no recorded push published, e.g. a push directly on GitHub
    ],
)
def test_a_commit_of_anybody_else_below_the_head_stops_the_proof(checkpoints: Checkpoints, ops: Ops, how: str) -> None:
    """Review 1 of #4172 at 526a4942: `before` was the head of the branch at the push, not what the work was built on,
    so a member's commit below the owner's head rode on a clean way back once the branch was forced back to the
    owner's head. The proof is about content now: the owner's push names the commit where its own commits end
    (`boundaries`), and that commit has to be a proven head of the owner's tasks itself; a member's push, or no row
    at all, stops the proof whatever the branch's heads were in between (`protected_path`)."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    if how != "never reported":
        wrote(checkpoints, ops, "member", FOREIGN, [])  # the member's commit, published through the platform
    wrote(checkpoints, ops, "owner", sha, [FOREIGN])  # the owner's task built on it
    opened_at_the_write(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


@pytest.mark.parametrize("how", ["an older runner", "no boundaries"])
def test_a_push_that_names_no_boundaries_proves_nothing(checkpoints: Checkpoints, ops: Ops, how: str) -> None:
    """A runner from before this change names no `written` at all, a device that could not walk the commits names no
    `boundaries`: the head has no proof."""
    owners_pull(checkpoints, proved=False)
    branch, sha = head_of(checkpoints)
    _task, session = checkpoints.outbox.session()
    if how == "an older runner":
        pushed(checkpoints, ops, session, "owner")
    else:
        wrote(checkpoints, ops, "owner", sha, None, session=session)
    opened_at_the_write(checkpoints)
    assert head_rows(checkpoints, session) == ([] if how == "an older runner" else [(branch, sha)])
    assert hub_pass(checkpoints) == 0


@pytest.mark.parametrize(
    ("how", "merged"),
    [
        ("the head rests on itself", 0),
        ("a cycle", 0),
        ("two heads on one proven head", 1),  # lawful: the proof reaches the same head on two ways
    ],
)
def test_a_head_the_proof_already_rests_on_breaks_it(checkpoints: Checkpoints, ops: Ops, how: str, merged: int) -> None:
    """Review 1 of #4172 at 8cfe05ae: a row that named its own head as a boundary, or a boundary its own proof already
    rested on, added nothing to the walk, so a head proved itself and no commit below it was checked; e.g. a member's
    commit pushed directly on GitHub below the owner's head, pushed by a session whose list of the task's commits
    lacked the head. Such a row breaks the proof now; two heads resting on the same proven head stay lawful."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    other, below = "c" * 40, "b" * 40
    if how == "the head rests on itself":
        wrote(checkpoints, ops, "owner", sha, [sha])
    elif how == "a cycle":
        wrote(checkpoints, ops, "owner", FIRST, [sha])
        wrote(checkpoints, ops, "owner", sha, [FIRST])
    else:
        wrote(checkpoints, ops, "owner", below, [])
        wrote(checkpoints, ops, "owner", FIRST, [below])
        wrote(checkpoints, ops, "owner", other, [below])
        wrote(checkpoints, ops, "owner", sha, [FIRST, other])
    opened_at_the_write(checkpoints)
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


@pytest.mark.parametrize("how", ["one push", "a merge of the base", "created, then pushed", "two tasks"])
def test_the_owners_own_writes_of_a_branch_merge_at_once(checkpoints: Checkpoints, ops: Ops, how: str) -> None:
    """The owner's ordinary pull request: every commit besides the default branch is the task's own (no boundaries),
    also after a merge of the default branch by the task (its commits are not walked) or after the task created the
    branch; a second task of the owner builds on the first one's proven head. It merges at once."""
    owners_pull(checkpoints, proved=False)
    branch, sha = head_of(checkpoints)
    if how == "created, then pushed":
        _task, session = checkpoints.outbox.session()
        created = {"repo": OTHER, "branch": branch, "head_sha": FIRST, "before_sha": None}
        pushed(checkpoints, ops, session, "owner", "github.create_branch", written=created)
        wrote(checkpoints, ops, "owner", sha, [], session=session)
    elif how == "two tasks":
        wrote(checkpoints, ops, "owner", FIRST, [])
        wrote(checkpoints, ops, "owner", sha, [FIRST])
    else:
        wrote(checkpoints, ops, "owner", sha, [])
    opened_at_the_write(checkpoints)
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


@pytest.mark.parametrize("how", ["the late report", "the task's next push"])
def test_a_lost_report_heals_and_is_decided_at_once(checkpoints: Checkpoints, ops: Ops, how: str) -> None:
    """The owner's task's earlier push never reported (an offline device, a stalled outbox, a lost answer), so the next
    push names its head as a boundary and waits; the late report proves it, or the task's next push passes over the
    task's own commits and names no boundary. The hub keeps the row and decides again at once (`heads.decide_again`)."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    session = wrote(checkpoints, ops, "owner", sha, ["d" * 40])
    opened_at_the_write(checkpoints)
    assert hub_pass(checkpoints) == 0
    if how == "the late report":
        wrote(checkpoints, ops, "owner", "d" * 40, [])
    else:
        wrote(checkpoints, ops, "owner", sha, [], session=session)
    assert hub_pass(checkpoints) == 1  # decided again at once, on the same build of its facts
    assert requests(checkpoints) == 1


# ------------------------------------------------------------------ a rewritten default branch (finding 3 of Review 2)

NEXT = "9" * 40
"""A later head of the default branch."""


def scene_repo(checkpoints: Checkpoints) -> tuple[Any, str]:
    """The scene's repository and the default branch the hub keeps for it (`main` while it keeps none)."""
    [(repo, branch)] = checkpoints.outbox.desk.rows(
        "SELECT r.id, r.default_branch FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id"
        " WHERE p.number = %s",
        NUMBER,
    )
    return repo, "main" if branch is None else str(branch)


def delivered(
    checkpoints: Checkpoints,
    *,
    before: str | None,
    after: str | None,
    forced: bool = False,
    branch: str | None = None,
    github_id: int | None = None,
) -> None:
    """A push to the scene's repository's default branch (`branch` unless named) as the hand-off keeps it
    (`heads.doubted`, from `pulls.handoff._push`: plain is `forced` false with a head before and after); `github_id`
    the repository's ID the payload names, the kept one unless named."""
    desk = checkpoints.outbox.desk
    repo, kept = scene_repo(checkpoints)
    [(stored,)] = desk.rows("SELECT github_id FROM hub.core_repo WHERE id = %s", repo)
    plain = forced is False and before is not None and after is not None
    named = stored if github_id is None else github_id
    to = kept if branch is None else branch
    with storing(desk.hub.pool) as connection:
        heads.doubted(connection, repo, branch=to, plain=plain, github_id=named, now=desk.hub.clock())


def read_found(
    checkpoints: Checkpoints,
    tip: str,
    contained: tuple[str, ...] = (),
    *,
    branch: str | None = None,
    github_id: int | None = None,
) -> bool:
    """The hub's background read of the scene's repository, which begins more than `heads.WINDOW_S` seconds after the
    hub's clock stood (the clock advances; GitHub's stale minute and the clocks' allowed difference): GitHub answered
    the default branch (`branch`, the kept one unless named) at
    `tip`, `contained` and the tip contained in it, for the repository `github_id` (the kept one unless named), as
    `pulls.reader._write_first` keeps it (`heads.answered`, then the repository's row, then `decide_again`); whether
    the answer named a base."""
    desk = checkpoints.outbox.desk
    repo, kept = scene_repo(checkpoints)
    [(stored, kept_tip)] = desk.rows("SELECT github_id, ancestry_tip FROM hub.core_repo WHERE id = %s", repo)
    named = kept if branch is None else branch
    identity = stored if github_id is None else github_id
    began = desk.hub.clock.advance(heads.WINDOW_S + 1)
    inside = tuple(dict.fromkeys((tip, *contained)))
    # the read asks the kept tip and the bases (`heads.wanted`), each named as wanted; GitHub's answer per commit
    bases = tuple(base for base in inside if base != kept_tip)
    ask = heads.Ask(kept_tip, bases, found=tuple((base, NUMBER) for base in inside))
    with storing(desk.hub.pool) as connection:
        found = heads.answered(
            connection,
            repo,
            ask=ask,
            github_id=identity,
            branch=named,
            tip=tip,
            answers={commit: commit in inside for commit in ask.asked},
            began=began,
            now=began,
        )
        connection.execute(
            "UPDATE hub.core_repo SET default_branch = %s, github_id = %s WHERE id = %s", (named, identity, repo)
        )
    if found:
        heads.decide_again(repo)
    return found


def gap(checkpoints: Checkpoints, *, event: str | None = "push", repository: int | None = None) -> None:
    """The delivery ledger found, at the hub's clock, a delivery of `event` of the repository `repository` (the scene's
    repository's GitHub ID unless named) that the hub never stored (`hub.gh_delivery_gap`, still open)."""
    desk = checkpoints.outbox.desk
    repo, _branch = scene_repo(checkpoints)
    [(stored,)] = desk.rows("SELECT github_id FROM hub.core_repo WHERE id = %s", repo)
    desk.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
        " repository_id) VALUES ('app:agent', %s, %s, 502, 'failed', %s, %s, %s)",
        secrets.token_hex(8),
        event,
        desk.hub.clock() - timedelta(days=1),  # GitHub's time decides nothing
        desk.hub.clock(),
        stored if repository is None else repository,
    )


@pytest.mark.parametrize(
    ("how", "merged"),
    [
        ("pushed on", 1),  # an ordinary push to the default branch only adds ancestors: the proof stays
        ("a second copy", 1),  # a second hook's copy of the newest push changes nothing
        ("a plain push after a lost one", 1),  # GitHub's `forced` false: the branch moved forward all the same
        ("forced", 0),  # the branch was forced: commits the walk passed over may have left it
        ("a lost delivery the ledger found", 0),  # a push the hub never stored may have been forced
        ("deleted", 0),
        ("created", 0),  # the branch came again: nothing ties it to the branch the read answered
        ("a new default branch", 0),  # the read answered for another default branch
        ("another repository under the name", 0),  # finding 3 of Review 2 of #4440: another GitHub ID
    ],
)
def test_a_rewritten_default_branch_ends_the_proofs_measured_against_it(
    checkpoints: Checkpoints, ops: Ops, how: str, merged: int
) -> None:
    """Finding 3 of Review 2 of #4172 at 1735f402 (HIGH): the owner's push measured its boundaries against the default
    branch; a forced update or a new default branch can take commits out of it that the walk passed over, and the
    proof went on counting. Now a proof counts only while the head it was measured against is one GitHub's answer of
    the hub's newest read names contained in the default branch, and nothing since may mean a step back (ADR-695,
    addendum of 2026-12-30): the exemption breaks, and the hub's next read alone gives it back."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    wrote(checkpoints, ops, "owner", sha, [])
    opened_at_the_write(checkpoints)
    if how == "pushed on":
        delivered(checkpoints, before=BASE, after=NEXT)
    elif how == "a second copy":
        delivered(checkpoints, before="8" * 40, after=BASE)
    elif how == "a plain push after a lost one":
        delivered(checkpoints, before="8" * 40, after=NEXT)
    elif how == "forced":
        delivered(checkpoints, before=BASE, after=NEXT, forced=True)
    elif how == "a lost delivery the ledger found":
        gap(checkpoints)
    elif how == "deleted":
        delivered(checkpoints, before=BASE, after=None)
    elif how == "created":
        delivered(checkpoints, before=None, after=NEXT)
    elif how == "a new default branch":  # the read that names it breaks the chain: the next one alone counts
        assert not read_found(checkpoints, NEXT, (BASE,), branch="trunk")
    else:
        delivered(checkpoints, before=BASE, after=NEXT, github_id=4343)
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged
    if not merged:  # in doubt: the hub's reads alone give the proof back
        repository = 4343 if how == "another repository under the name" else None
        if repository is not None:  # the read that names the new GitHub ID breaks the chain: the next one counts
            assert not read_found(checkpoints, NEXT, (BASE,), github_id=repository)
            assert hub_pass(checkpoints) == 0
        assert read_found(checkpoints, NEXT, (BASE,), github_id=repository)
        assert hub_pass(checkpoints) == 1


def test_a_walk_against_the_old_default_branch_reported_after_the_rewrite_proves_nothing(
    checkpoints: Checkpoints, ops: Ops
) -> None:
    """The race of finding 3: the owner's push walked against the default branch before it was forced, but its report
    reached the hub only after the rewrite was delivered (an offline device, a stalled outbox). The row is newer than
    the rewrite, so a time alone would count it; GitHub's next answer does not name the head it was measured against
    contained in the default branch any more, so it does not count, then or later."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    on_line(checkpoints)
    delivered(checkpoints, before=BASE, after=NEXT, forced=True)  # the rewrite reaches the hub first
    wrote(checkpoints, ops, "owner", sha, [], base=BASE, line=False)  # the late report of the walk before it
    opened_at_the_write(checkpoints)
    assert hub_pass(checkpoints) == 0
    read_found(checkpoints, NEXT)  # GitHub: BASE is no longer contained in the default branch
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0
    [(base,)] = checkpoints.outbox.desk.rows("SELECT base_sha FROM hub.core_head_write")
    assert base == BASE


def test_the_hub_asks_the_way_by_its_own_records_after_a_restart(checkpoints: Checkpoints, ops: Ops) -> None:
    """A restart of the hub forgets the sweep's memory; the rows stay, so the new process decides the same."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    wrote(checkpoints, ops, "owner", sha, [])
    opened_at_the_write(checkpoints)
    again()
    assert hub_pass(checkpoints) == 1


def test_a_write_that_names_no_head_holds_no_other_head(checkpoints: Checkpoints, ops: Ops) -> None:
    """Red on 17649965: a write whose transition named no head left an open row, which held the exemption of every
    pull request of the organization opened in its window for ever when its involvement row was skipped
    (`no_pull_request`, `params`). Now such a write keeps no row: it can only leave its own head unproven, and a head
    the owner's task proved is merged at once."""
    owners_pull(checkpoints)
    _task, session = checkpoints.outbox.session()
    pushed(checkpoints, ops, session, "member")  # a runner from before: no `written`, its involvement row skipped
    opened_at_the_write(checkpoints)
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.core_head_write") == [(1,)]  # the owner's proof
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


def test_a_branch_of_many_bytes_is_kept_and_the_write_completes(checkpoints: Checkpoints, ops: Ops) -> None:
    """Review 2 of #4172 at 1735f402, finding 2: the model took a branch of 255 characters, the table only 255 bytes,
    so a name of letters outside ASCII broke the insert after GitHub had taken the write, and the item's rejection
    rolled back the operation's end. Both count characters now: the row is kept and the operation ends `succeeded`."""
    owners_pull(checkpoints)
    _task, session = checkpoints.outbox.session()
    name = "ü" * 255
    written: dict[str, Any] = {
        "repo": OTHER,
        "branch": name,
        "head_sha": "e" * 40,
        "before_sha": None,
        "boundaries": [],
    }
    operation = pushed(checkpoints, ops, session, "member", written=written)
    assert ops.state(operation) == "succeeded"
    assert head_rows(checkpoints, session) == [(name, "e" * 40)]


@pytest.mark.parametrize(("repaired", "merged"), [(False, 0), (True, 1)])
def test_a_members_fork_write_keeps_the_owners_pull_request(
    checkpoints: Checkpoints, ops: Ops, *, repaired: bool, merged: int
) -> None:
    """Review 2 of #4403 at 4eea3ae2, finding 2, the hub's side: a member's task read the owner's pull request and
    pushed a branch of the same name to the member's fork (`{}`: no listed core repository). The device registered the
    push on the owner's pull request by the branch name alone, and the ownership check refused it despite its valid
    proof; the repaired device registers it on the member's own pull request of the fork
    (`test_involvement.test_a_fork_write_never_takes_the_pull_request_of_its_branch_name_upstream`), and the owner's
    pull request merges at once."""
    owners_pull(checkpoints)
    repo, _number = pull_of(checkpoints)
    _task, session = checkpoints.outbox.session()
    pushed(checkpoints, ops, session, "member", written={})
    member = str(checkpoints.outbox.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0])
    creation(checkpoints, str(repo), member, role="read")
    creation(checkpoints, str(repo), member, number=NUMBER + 1 if repaired else NUMBER, role="pushed")
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


# ------------------------------------------------------------------ without a link (finding 2)


def conditioned(checkpoints: Checkpoints, conditions: dict[str, Any]) -> None:
    """A link of the pull request, set `inherit` with `conditions`, of the task that created it."""
    desk = checkpoints.outbox.desk
    [(task,)] = desk.rows("SELECT task_id::text FROM hub.core_pull_task WHERE number = %s AND role = 'created'", NUMBER)
    repo, number = pull_of(checkpoints)
    tag = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, gen_random_uuid(), now())",
        desk.wg,
        tag,
        task,
    )
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at, repo_id, number)"
        " VALUES (%s, 1, %s, 'inherit', %s, %s, now(), %s, %s)",
        desk.wg,
        tag,
        Jsonb(conditions),
        checkpoints.scene.writer.id,
        str(repo),
        number,
    )


@pytest.mark.parametrize(
    ("conditions", "merged"),
    [({"github_approvals": 1}, 0), ({"checks": ["tests"]}, 0), ({"quiet_minutes": 30}, 0), ({}, 1)],
)
def test_a_links_conditions_survive_its_task_on_the_path_without_a_link(
    checkpoints: Checkpoints, conditions: dict[str, Any], merged: int
) -> None:
    """Red on the state of #3829: the path without a link read no link's conditions and merged at once."""
    owners_pull(checkpoints)
    unlink(checkpoints)
    conditioned(checkpoints, conditions)
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged
    if not merged:
        assert held_rows(checkpoints)[-1] == ("link_conditions", "person", "pull")


def handed(checkpoints: Checkpoints) -> None:
    """The owner's pull request without a link handed to the executor, pinned to the fake engine's version."""
    policy.configure(assessor=Engine())
    owners_pull(checkpoints)
    unlink(checkpoints)
    assert hub_pass(checkpoints) == 1


def request_row(checkpoints: Checkpoints) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows("SELECT state, reason, owner_exempt FROM hub.merge_request")
    return tuple(row)


def run(checkpoints: Checkpoints, engine: Engine, writer: Writer) -> None:
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("conditions", "link_conditions"),
        ("link open again", "link_opened"),
        ("no merge account", "no_merge_account"),
    ],
)
def test_the_executor_asks_the_coordinators_probes_for_an_owners_request(
    checkpoints: Checkpoints, change: str, reason: str
) -> None:
    handed(checkpoints)
    desk = checkpoints.outbox.desk
    if change == "conditions":
        conditioned(checkpoints, {"github_approvals": 1})
    elif change == "link open again":
        unlink(checkpoints, closed=False)
    else:
        desk.execute("DELETE FROM hub.github_enablement WHERE wg_id = %s", desk.wg)
    writer = Writer()
    run(checkpoints, Owned(), writer)
    assert request_row(checkpoints) == ("refused", reason, False)
    assert writer.calls == []


def test_conditions_set_during_the_assessment_hold_before_the_write(checkpoints: Checkpoints) -> None:
    handed(checkpoints)
    writer = Writer()
    run(checkpoints, Owned(during=lambda: conditioned(checkpoints, {"quiet_minutes": 5})), writer)
    assert request_row(checkpoints) == ("refused", "link_conditions", False)
    assert writer.calls == []


# ------------------------------------------------------------------ the live authority (finding 3)


def revoke(checkpoints: Checkpoints, how: str) -> None:
    """The merge owner's authority over the pull request ends: the admin ends the row, the person is no admin any more,
    or a member's push to its head is published (the row `heads.published` writes)."""
    desk = checkpoints.outbox.desk
    if how == "ended":
        desk.execute("UPDATE hub.org_merge_owner SET ended_at = set_at WHERE person_id = %s", creator(checkpoints))
    elif how == "demoted":
        desk.execute("UPDATE hub.org_member SET role = 'member' WHERE principal_id = %s", creator(checkpoints))
    else:
        branch, sha = head_of(checkpoints)
        task, _session = checkpoints.outbox.session()
        desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", checkpoints.scene.reader.id, task)
        repo, _number = pull_of(checkpoints)
        desk.execute(
            "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, at)"
            " VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, now())",
            desk.org,
            task,
            str(repo),
            branch,
            sha,
        )


def test_an_owners_request_is_written_at_once(checkpoints: Checkpoints) -> None:
    """The control: nothing changed, so the exemption it rests on still holds right before the write."""
    handed(checkpoints)
    writer = Writer()
    run(checkpoints, Owned(), writer)
    assert request_row(checkpoints) == ("merged", None, True)
    assert len(writer.calls) == 1


@pytest.mark.parametrize("how", ["ended", "demoted", "a members push"])
def test_a_revocation_during_the_assessment_is_never_written(checkpoints: Checkpoints, how: str) -> None:
    """Red on the state of #3829: the final clearance did not ask the owner's authority again, so an assessment that
    lifted the exemption was written after the admin had ended it."""
    handed(checkpoints)
    writer = Writer()
    run(checkpoints, Owned(during=lambda: revoke(checkpoints, how)), writer)
    assert writer.calls == []
    assert request_row(checkpoints) == ("queued", "owner_changed", False)
    run(checkpoints, Engine(refuse=("protected_path",)), writer)  # assessed again under everybody's rules
    assert request_row(checkpoints) == ("refused", executor.FAILED, False)  # its blocker: `protected_path`
    assert writer.calls == []


@dataclass
class Sending(Writer):
    """A writer that renews its token or answers a 401 first (`during`) and then, as `github_writer.AppWriter._call`
    does, calls the request's check of the exemption right before it sends (`Pinned.check`); `sent` the merges it
    sent."""

    sent: list[str] = field(default_factory=list)

    def merge(self, request: Pinned, method: str) -> Written:
        self.calls.append((request.id, request.head_sha, method))
        if self.during is not None:
            self.during()
        if request.check is not None:
            request.check()
        self.sent.append(request.id)
        return Written("merged", merge_sha="c" * 40)


@pytest.mark.parametrize("how", ["nothing", "ended", "a members push", "the greatest age"])
def test_s4_a_sign_during_the_token_renewal_stops_the_send(checkpoints: Checkpoints, how: str) -> None:
    """Follow-up of #4526, point S4 (HIGH): the executor asked the owner's authority before the writer began, but the
    writer could fetch a token or answer a 401 and send the merge after the exemption ended meanwhile (an ended merge
    owner, a member's push to the head, the newest kept read of the default branch past `heads.MAX_AGE_S`). Now the
    writer calls the executor's check (`executor._proof`, in a transaction of its own, no lock across the network call)
    right before every send: `ProofLost` sends nothing and the request goes back under everybody's rules. Red on
    develop: the request carried no check and the merge was sent."""
    handed(checkpoints)

    def renewed() -> None:
        if how == "the greatest age":
            checkpoints.outbox.hub.clock.advance(heads.MAX_AGE_S + 1)
        elif how != "nothing":
            revoke(checkpoints, how)

    writer = Sending(during=renewed)
    run(checkpoints, Owned(), writer)
    assert len(writer.calls) == 1
    if how == "nothing":
        assert writer.sent == [writer.calls[0][0]]
        assert request_row(checkpoints) == ("merged", None, True)
    else:
        assert writer.sent == [], f"the merge was sent after {how} during the token's renewal"
        assert request_row(checkpoints) == ("queued", "owner_changed", False)


def test_the_check_right_before_the_send_asks_after_it_waited_for_the_request(checkpoints: Checkpoints) -> None:
    """Follow-up of #5402: another transaction holds the request's row while the check right before the send runs
    (`executor._proof`), and what the write rests on ends before that transaction does. The check waits for the row
    first and asks then, so nothing is sent, and the request keeps no time of a send. Red before: it had asked, waited
    for the row to keep the time of the send, and the merge was sent."""
    handed(checkpoints)
    pool, held = checkpoints.outbox.hub.pool, threading.Event()

    def beside() -> None:
        with pool.connection() as holder, holder.transaction():
            holder.execute("SELECT id FROM hub.merge_request FOR UPDATE")
            held.set()
            until_waiting(pool, what="the check right before the send")
            revoke(checkpoints, "ended")

    with ThreadPoolExecutor(1) as other:
        ended: list[Future[None]] = []

        def renewed() -> None:
            ended.append(other.submit(beside))
            assert held.wait(LIMIT)

        writer = Sending(during=renewed)
        run(checkpoints, Owned(), writer)
        [found] = ended
        found.result()
    assert (len(writer.calls), writer.sent) == (1, [])
    assert request_row(checkpoints) == ("queued", "owner_changed", False)
    # the time its first claim set, never the one of a send (`executor._UNTOUCHED`)
    assert checkpoints.outbox.desk.rows("SELECT written_at = created_at FROM hub.merge_request") == [(True,)]


@pytest.mark.parametrize("found", ["before the write", "right before the send", "in the merge queue"])
def test_an_old_read_the_executor_finds_first_is_asked_for_at_once(checkpoints: Checkpoints, found: str) -> None:
    """Review 1 of #4556 (ADR-1153; KONZEPT E-105): where the executor itself finds that the newest kept read of the
    default branch got too old, the stored answers "by which level Review 2 follows the merge" of that repository are
    asked for with its commit. Red before: it dropped which repositories it had marked, so they waited for the safety
    net."""
    handed(checkpoints)
    repo = UUID(str(pull_of(checkpoints)[0]))

    def aged(seconds: float = heads.MAX_AGE_S + 1) -> None:
        asked.ASKED.clear()
        checkpoints.outbox.hub.clock.advance(seconds)

    if found == "before the write":
        # the read gets too old within the claim: an assessment longer than it (`LEASE_SECONDS`) would lose the request
        last = executor.LEASE_SECONDS / 2
        aged(heads.MAX_AGE_S + 1 - last)
        run(checkpoints, Owned(during=lambda: aged(last)), Writer())
    elif found == "right before the send":
        run(checkpoints, Owned(), Sending(during=aged))
    else:
        writer = Writer(answer="enqueued")
        run(checkpoints, Owned(), writer)
        aged()
        run(checkpoints, Owned(), writer)
        assert len(writer.dequeued) == 1
    assert request_row(checkpoints) == ("queued", "owner_changed", False)
    keys = []
    while (item := asked.ASKED.take()) is not None:
        keys.append(item[0])
    assert (asked.REPO, repo) in keys


@pytest.mark.parametrize("revoked", [True, False])
def test_a_queued_request_on_a_revoked_exemption_leaves_the_merge_queue(
    checkpoints: Checkpoints, revoked: bool
) -> None:
    """A request GitHub holds in the merge queue rests on the exemption it was enqueued with (`owner_exempt`): each look
    asks it again and takes the request out when it no longer holds; while it holds, the request stays."""
    handed(checkpoints)
    writer = Writer(answer="enqueued")
    run(checkpoints, Owned(), writer)
    assert request_row(checkpoints) == ("queued", executor.ENQUEUED, True)
    if revoked:
        revoke(checkpoints, "ended")
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, Owned(), writer)
    if revoked:
        assert len(writer.dequeued) == 1
        assert request_row(checkpoints) == ("queued", "owner_changed", False)
    else:
        assert writer.dequeued == []
        assert request_row(checkpoints) == ("queued", executor.ENQUEUED, True)
    assert len(writer.calls) == 1
