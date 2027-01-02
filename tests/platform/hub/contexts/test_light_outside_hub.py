"""U-HUB-light outside the core repositories (docs/platform/pull-request-records.md, "The hub acts outside the core
repositories"; `agent_hub.records.outside_light`), through the device API and the job on a real PostgreSQL:

- with the switch `pull_records_outside_hub` on (with `pull_records` and `pull_records_all_repositories`), a Review 1
  record without a merge blocker at the row's head marks the hub's start of the light checks, once per head; a Review 1
  record with a merge blocker and a Review 2 record mark nothing;
- the job dispatches each light workflow the trusted `.github/pr-guard.json` names on the head branch with the inputs
  `head` and `pr`, through the provider's role `coordinator` and its operation `actions.dispatch`, once;
- it waits without an outcome for a fresh read of the head and for the provider of the row's organization, and records
  `stale`, `expired`, `no_branch`, `no_light_workflows` and GitHub's refusal without a further dispatch;
- the read keeps the head branch of the repository itself (none for a fork's) and the trusted light workflows;
- the reader's client of the read outside shares the reader's rate guard (`agent_hub.pulls.reader.Reader._outside`);
- with `pull_records_outside_hub` or `pull_records_all_repositories` off nothing is marked and the job reads nothing."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub import features, github_access
from agent_hub.dfx_app import shared
from agent_hub.jobs import wakes
from agent_hub.operations import limits
from agent_hub.pulls import reader
from agent_hub.records import (
    outside,
    outside_hold,
    outside_light,
    outside_merge,
    outside_read,
    outside_ready,
    outside_write,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_core_pull_task import core_org
from tests.platform.hub.contexts.test_merge_outside_hub import ON
from tests.platform.hub.contexts.test_ready_outside_hub import (
    ANSWER,
    CLEAN,
    HUB_OFF,
    NUMBER,
    OUTSIDE_OFF,
    WAITING,
    Installation,
    context,
    kept,
    named,
    others,
    read,
    refusals_audited,
    shown,
)
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict

__all__ = ["core_org", "named"]  # the fixtures of the modules they come from

BRANCH = "feature/outside"
LIGHT = [".github/workflows/lint.yml", ".github/workflows/unit.yml"]
STARTABLE: dict[str, Any] = {**CLEAN, "head_ref": BRANCH, "light_workflows": LIGHT}
"""The hub's read of a head whose light checks the hub can start (`outside_read.facts_of`)."""


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


class Client:
    """The provider's scoped client of `actions.dispatch`: keeps each request and answers `status`."""

    def __init__(self, status: int = 204) -> None:
        self.status = status
        self.sent: list[tuple[str, str, Any]] = []

    def request(self, method: str, path: str, *, json: Any = None) -> SimpleNamespace:
        self.sent.append((method, path, json))
        return SimpleNamespace(status=self.status, data=None)


class Provider:
    """The shared provider of the tenant `org`, with its role's client."""

    def __init__(self, org: Any, client: Client) -> None:
        self.tenant, self.client_of = str(org), client
        self.asked: list[tuple[str, str, str]] = []

    def ready(self) -> bool:
        return True

    def role(self, role: str) -> Any:
        def client(operation: str, repo: str, *, tenant: str) -> Client:
            self.asked.append((role, operation, repo))
            return self.client_of

        return SimpleNamespace(client=client)


def started(
    ops: Ops, provider: Provider | None, *, seconds: float = 0.0, known: bool = True, decides: bool = True
) -> dict[str, int]:
    """One pass of the job `records.outside_light` with `provider` as the process's provider; `known` whether GitHub
    has named the installation's repositories yet, `decides` whether also those of the row's account."""
    found: Any = provider
    scope: Any = Installation(ops.desk.org)  # stands for `github_access.Scope`
    scope.known = known
    if not decides:
        scope.decides, scope.reached = lambda _repo: False, False
    writer = outside_light.Dispatches(lambda: scope, lambda: found)
    return outside_light.run_pass(ops.hub.pool, lambda: ops.hub.clock() + timedelta(seconds=seconds), writer)


def lights(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows("SELECT light_head, light_outcome FROM hub.pull_record_pull")
    return found


def marked(ops: Ops) -> None:
    """`REPO#544` at `HEAD` with a clean Review 1 record, which marked the start, and a fresh startable read."""
    kept(ops, review2=False)
    read(ops, STARTABLE)
    assert lights(ops) == [(HEAD, None)]


def test_a_clean_review1_record_marks_the_start_and_the_job_dispatches_each_light_workflow_once(ops: Ops) -> None:
    marked(ops)
    client = Client()
    provider = Provider(ops.desk.org, client)
    woken, due = wakes(outside_hold.FOLLOW_JOB), wakes(outside.READ_JOB)
    assert started(ops, None) == {"wait": 1}
    assert (wakes(outside_hold.FOLLOW_JOB), wakes(outside.READ_JOB)) == (woken, due)
    assert started(ops, provider) == {"done": 1}
    assert wakes(outside_hold.FOLLOW_JOB) > woken  # a hold for a head without checks ends with the start
    assert wakes(outside.READ_JOB) == due + 2  # the claim and the outcome each made the row due for the hub's read
    inputs = {"ref": BRANCH, "inputs": {"head": HEAD, "pr": str(NUMBER)}}
    workflows = f"/repos/{REPO.lower()}/actions/workflows"
    assert client.sent == [
        ("POST", f"{workflows}/lint.yml/dispatches", inputs),
        ("POST", f"{workflows}/unit.yml/dispatches", inputs),
    ]
    assert provider.asked == [("coordinator", "actions.dispatch", REPO.lower())]
    assert lights(ops) == [(HEAD, "done")]
    assert started(ops, provider) == {}
    assert len(client.sent) == 2


def test_a_review1_record_with_a_merge_blocker_and_a_review2_record_mark_nothing(ops: Ops) -> None:
    _task, session = kept(ops, review1=False)
    assert lights(ops) == [(None, None)]
    recorded = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=1)).json()  # a merge blocker
    assert told(recorded) == ACCEPTED
    assert lights(ops) == [(None, None)]


def test_the_job_waits_for_a_fresh_read_and_the_provider_of_the_organization(ops: Ops) -> None:
    marked(ops)
    read(ops, STARTABLE, age=outside_ready.FRESH.total_seconds())
    assert started(ops, Provider(ops.desk.org, Client())) == {"wait": 1}
    read(ops, {**STARTABLE, "head_sha": NEWER})
    assert started(ops, Provider(ops.desk.org, Client())) == {"wait": 1}
    read(ops, STARTABLE)
    assert started(ops, None) == {"wait": 1}
    assert started(ops, Provider("another-org", Client())) == {"wait": 1}
    assert lights(ops) == [(HEAD, None)]


def test_the_job_waits_for_the_first_read_and_a_known_scope(ops: Ops) -> None:
    kept(ops, review2=False)  # marked, not read yet (no state)
    client = Client()
    assert started(ops, Provider(ops.desk.org, client)) == {"wait": 1}
    assert lights(ops) == [(HEAD, None)]
    read(ops, STARTABLE)
    assert started(ops, Provider(ops.desk.org, client), known=False) == {"wait": 1}  # right after a start of the hub
    # known, but GitHub did not answer for the row's account yet (ADR-2842): before, it was `refused:not_found`
    assert started(ops, Provider(ops.desk.org, client), decides=False) == {"wait": 1}
    assert client.sent == []
    assert started(ops, Provider(ops.desk.org, client)) == {"done": 1}


def test_a_start_whose_repository_became_undecided_after_the_claim_waits_again(ops: Ops) -> None:
    """ADR-2842: nothing was sent, so the claimed row has no outcome and a later pass starts it."""
    marked(ops)
    client = Client()
    found: Any = Provider(ops.desk.org, client)
    scope: Any = Installation(ops.desk.org)

    class Meanwhile(outside_light.Dispatches):
        def write(self, write: Any, names: tuple[str, ...]) -> None:
            scope.known = False
            super().write(write, names)

    writer = Meanwhile(lambda: scope, lambda: found)
    assert outside_light.run_pass(ops.hub.pool, ops.hub.clock, writer) == {"wait": 1}
    assert (client.sent, lights(ops)) == ([], [(HEAD, None)])
    assert started(ops, found) == {"done": 1}


def test_each_outcome_wakes_the_holds_before_the_next_start_is_sent(ops: Ops) -> None:
    """Review 2 of #5393 (KONZEPT E-105): the holds were woken at the end of the pass, so a slow call of a later start
    kept the page of an earlier one waiting. A start that was sent keeps the time of that in `light_at`."""
    marked(ops)
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull SELECT (jsonb_populate_record(p, jsonb_build_object("
        "'id', gen_random_uuid(), 'number', p.number + 1))).* FROM hub.pull_record_pull p"
    )
    ops.hub.clock.advance(1)
    found: Any = Provider(ops.desk.org, Client())
    scope: Any = Installation(ops.desk.org)
    woken = [wakes(outside_hold.FOLLOW_JOB)]
    stored: list[Any] = []

    class Slow(outside_light.Dispatches):
        def write(self, write: Any, names: tuple[str, ...]) -> None:
            woken.append(wakes(outside_hold.FOLLOW_JOB))
            stored.append(sorted(str(outcome) for _head, outcome in lights(ops)))
            super().write(write, names)

    writer = Slow(lambda: scope, lambda: found)
    assert outside_light.run_pass(ops.hub.pool, ops.hub.clock, writer) == {"done": 2}
    assert stored == [["None", "claimed"], ["claimed", "done"]]
    before, first, second = woken
    assert first > before  # the claim of the first start
    assert second >= first + 2  # its outcome and the claim of the second one
    assert wakes(outside_hold.FOLLOW_JOB) > second
    assert ops.desk.rows("SELECT DISTINCT light_at FROM hub.pull_record_pull") == [(ops.hub.clock(),)]


def written(ops: Ops, began: Any) -> Any:
    """A read of GitHub that `began` then and finds a head that lacks only a check, written now as the reader does; what
    the hub then says of the head (`outside_merge.UNCHECKED`)."""
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    facts = {**STARTABLE, "checks": "none", "draft": False, "base_ref": "develop"}
    values = outside_read.write_params((row, None, None, None, None), "open", facts, ops.hub.clock(), began=began)
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert connection.execute(outside_read.WRITE, values).rowcount == 1
        found = connection.execute(outside_merge.UNCHECKED, (row,)).fetchone()
    assert found is not None
    return found[0]


@pytest.mark.parametrize("ends", ["while it is sent", "after it was sent"])
def test_a_read_that_overlaps_a_start_says_nothing_of_its_checks(ops: Ops, ends: str) -> None:
    """Review 1 of #5513: the start had the time its pass began, so such a read was newer and `no_checks` was shown
    right after the start. Here the clock moves while GitHub is called."""
    kept(ops)
    read(ops, STARTABLE)
    found: Any = Provider(ops.desk.org, Client())
    scope: Any = Installation(ops.desk.org)
    began: list[Any] = []

    class Moving(outside_light.Dispatches):
        def write(self, write: Any, names: tuple[str, ...]) -> None:
            ops.hub.clock.advance(1)
            began.append(ops.hub.clock())
            ops.hub.clock.advance(1)
            if ends == "while it is sent":
                assert written(ops, began[0]) is None
            super().write(write, names)
            ops.hub.clock.advance(1)

    assert outside_light.run_pass(ops.hub.pool, ops.hub.clock, Moving(lambda: scope, lambda: found)) == {"done": 1}
    assert ops.desk.rows("SELECT light_at FROM hub.pull_record_pull") == [(ops.hub.clock(),)]
    ops.hub.clock.advance(1)
    if ends == "after it was sent":
        assert written(ops, began[0]) is None
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with ops.hub.pool.connection() as connection:
        assert connection.execute(outside_merge.UNCHECKED, (row,)).fetchone() == (None,)
    ops.hub.clock.advance(1)
    assert written(ops, ops.hub.clock()) == "hold"  # this read began after the start, so its `none` counts


def test_a_read_written_right_before_the_outcome_of_a_start_says_nothing_of_its_checks(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5598: the start takes its time, then such a read is written with a later one, then the outcome. The
    start keeps the later time, else the read would count as one after it."""
    kept(ops)
    read(ops, STARTABLE)
    began = ops.hub.clock()
    settle = outside_write.settle

    def late(*values: Any, **named: Any) -> Any:
        ops.hub.clock.advance(1)
        assert written(ops, began) is None
        return settle(*values, **named)

    monkeypatch.setattr(outside_write, "settle", late)
    assert started(ops, Provider(ops.desk.org, Client())) == {"done": 1}
    assert ops.desk.rows("SELECT light_at = read_at, light_at FROM hub.pull_record_pull") == [(True, ops.hub.clock())]
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    with ops.hub.pool.connection() as connection:
        assert connection.execute(outside_merge.UNCHECKED, (row,)).fetchone() == (None,)


def test_the_job_takes_the_time_of_each_start_and_goes_on_past_an_outcome_it_could_not_write(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5598, the whole job under its switch: each start has the time after its own call, and a failed
    write of one outcome stops no later start. It fails after the outcome was written, which is rolled back
    (Review 2 of #5711). That claim is never sent again."""
    marked(ops)
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull SELECT (jsonb_populate_record(p, jsonb_build_object("
        "'id', gen_random_uuid(), 'number', p.number + 1))).* FROM hub.pull_record_pull p"
    )

    class Moving(Client):
        def request(self, method: str, path: str, *, json: Any = None) -> SimpleNamespace:
            ops.hub.clock.advance(1)
            return super().request(method, path, json=json)

    client = Moving()
    provider = Provider(ops.desk.org, client)
    monkeypatch.setattr(github_access, "scope_for", lambda _config: Installation(ops.desk.org))
    monkeypatch.setattr(shared, "current", lambda: provider)
    settle = outside_write.settle
    settled: list[Any] = []
    before_rollback: list[Any] = []

    def first_fails(connection: Any, statement: Any, row: Any, *values: Any, **named: Any) -> None:
        settled.append(named["now"])
        settle(connection, statement, row, *values, **named)
        if len(settled) == 1:
            written = "SELECT light_outcome FROM hub.pull_record_pull WHERE id = %s"
            before_rollback.append(connection.execute(written, (row[0],)).fetchone())
            raise RuntimeError("the transaction of this outcome fails")

    monkeypatch.setattr(outside_write, "settle", first_fails)
    began = ops.hub.clock()
    assert outside_light.sweep(context(ops, ON)) == {"error": 1, "done": 1}
    assert before_rollback == [("done",)]
    each = timedelta(seconds=len(LIGHT))
    assert settled == [began + each, began + 2 * each]
    kept_times = "SELECT light_outcome, light_at FROM hub.pull_record_pull ORDER BY light_outcome"
    [(claimed, _asked), done] = ops.desk.rows(kept_times)
    assert (claimed, done) == ("claimed", ("done", began + 2 * each))
    assert outside_light.sweep(context(ops, ON)) == {}
    assert len(client.sent) == 2 * len(LIGHT)


def test_starts_of_an_undecided_account_hold_back_none_behind_them(ops: Ops) -> None:
    """ADR-2842; before, a pass read only the oldest page, which such rows filled."""
    marked(ops)
    others(ops, "light_at")
    client = Client()
    found: Any = Provider(ops.desk.org, client)
    scope: Any = Installation(ops.desk.org)
    scope.decides = lambda repo: repo.lower() == REPO.lower()
    writer = outside_light.Dispatches(lambda: scope, lambda: found)
    assert outside_light.run_pass(ops.hub.pool, ops.hub.clock, writer) == {"wait": WAITING, "done": 1}
    assert len(client.sent) == len(LIGHT)
    assert sorted(lights(ops), key=str) == [(HEAD, "done"), *[(HEAD, None)] * WAITING]


def test_a_claim_a_stopped_hub_left_is_settled_after_a_while(ops: Ops) -> None:
    marked(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET light_outcome = 'claimed'")
    client = Client()
    assert started(ops, Provider(ops.desk.org, client)) == {}  # a claim of just now may still be sending
    stuck, due = outside_write.STUCK.total_seconds() + 1, wakes(outside.READ_JOB)
    assert started(ops, Provider(ops.desk.org, client), seconds=stuck) == {outside_light.UNSETTLED: 1}
    assert wakes(outside.READ_JOB) == due + 1
    assert client.sent == []
    assert lights(ops) == [(HEAD, outside_light.UNSETTLED)]


@pytest.mark.parametrize(
    ("facts", "state", "outcome"),
    [
        ({**STARTABLE, "head_ref": None}, "open", "no_branch"),
        ({**STARTABLE, "light_workflows": []}, "open", "no_light_workflows"),
        ({**STARTABLE, "light_workflows": ["lint.yml"]}, "open", "no_light_workflows"),
        ({**STARTABLE, "no_change_yet": True}, "open", "no_change_yet"),
        (STARTABLE, "closed", "stale"),
    ],
)
def test_a_start_the_hub_cannot_send_is_recorded_without_a_dispatch(
    ops: Ops, facts: dict[str, Any], state: str, outcome: str
) -> None:
    marked(ops)
    read(ops, facts, state=state)
    client = Client()
    assert started(ops, Provider(ops.desk.org, client)) == {outcome: 1}
    assert client.sent == []
    assert lights(ops) == [(HEAD, outcome)]


def test_an_old_start_expires_and_a_refusal_of_github_is_its_outcome(ops: Ops) -> None:
    marked(ops)
    client = Client()
    assert started(ops, Provider(ops.desk.org, client), seconds=2 * 3600) == {"expired": 1}
    assert client.sent == []
    ops.desk.execute("UPDATE hub.pull_record_pull SET light_outcome = NULL, light_at = %s", ops.hub.clock())
    read(ops, STARTABLE)
    assert started(ops, Provider(ops.desk.org, Client(422))) == {"refused:github_422": 1}
    assert lights(ops) == [(HEAD, "refused:github_422")]


@pytest.mark.usefixtures("named")
def test_a_refused_start_is_named_once_on_the_page_until_the_checks_are_green(ops: Ops) -> None:
    """The App may not start workflows there: the page says so, the audit names it once, and no later pass sends the
    start again."""
    marked(ops)
    read(ops, {**STARTABLE, "checks": "none"})
    assert shown(ops) is None
    client = Client(403)
    assert started(ops, Provider(ops.desk.org, client)) == {"refused:github_403": 1}
    sent = len(client.sent)
    assert started(ops, Provider(ops.desk.org, client)) == {}
    assert len(client.sent) == sent
    assert shown(ops) == ("light_refused", "hub")  # an admin's: once a person started them, the hub goes on
    assert refusals_audited(ops) == [("light_refused:github_403", "hub")]
    read(ops, STARTABLE)  # the checks are green: a person started them
    assert shown(ops) is None


def test_the_read_keeps_the_head_branch_of_the_repository_and_the_trusted_light_workflows() -> None:
    pull = {**ANSWER["repository"]["pullRequest"], "headRefName": BRANCH, "isCrossRepository": False}
    guard = {"text": '{"lifecycle": {"light_workflows": [".github/workflows/lint.yml"]}}', "isTruncated": False}
    _state, facts = outside_read.facts_of({"repository": {"guard": guard, "pullRequest": pull}}, REPO, NUMBER)
    assert facts is not None
    assert (facts["head_ref"], facts["light_workflows"], facts["auto_ready"]) == (BRANCH, LIGHT[:1], False)
    fork = {**pull, "isCrossRepository": True}
    _state, facts = outside_read.facts_of({"repository": {"guard": None, "pullRequest": fork}}, REPO, NUMBER)
    assert facts is not None
    assert (facts["head_ref"], facts["light_workflows"]) == (None, [])
    many = {"text": '{"lifecycle": {"light_workflows": ' + str(["x"] * 11).replace("'", '"') + "}}"}
    guarded = {"guard": {**many, "isTruncated": False}, "pullRequest": pull}
    _state, facts = outside_read.facts_of({"repository": guarded}, REPO, NUMBER)
    assert facts is not None
    assert facts["light_workflows"] == []


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
def test_the_read_outside_shares_the_readers_rate_guard(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    made = SimpleNamespace(guard=object())
    monkeypatch.setattr(github_access, "client_for", lambda _config, *, outside: made if outside else None)
    shared = object()
    switches = features.Switches("local", frozenset(features.FEATURES)) if on else OUTSIDE_OFF
    found = reader.Reader(app=cast(Any, SimpleNamespace(guard=shared)))
    try:
        client = found._outside(SimpleNamespace(config=SimpleNamespace(features=switches)))
    finally:
        found.loop.close()
    assert (cast(Any, client) is made, made.guard is shared) == (on, on)


def test_the_read_outside_takes_the_readers_guard_once_the_readers_client_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = object()
    made = SimpleNamespace(guard=own)
    monkeypatch.setattr(github_access, "client_for", lambda _config, *, outside: made if outside else None)
    found = reader.Reader(app=None)
    context = SimpleNamespace(config=SimpleNamespace(features=features.Switches("local", frozenset(features.FEATURES))))
    try:
        assert cast(Any, found._outside(context)) is made
        assert made.guard is own  # no reader's guard to share yet
        shared = object()
        found.app = cast(Any, SimpleNamespace(guard=shared))
        assert cast(Any, found._outside(context)) is made
    finally:
        found.loop.close()
    assert made.guard is shared


@pytest.mark.parametrize("switches", [HUB_OFF], ids=["hub-off"])
def test_with_the_switch_off_a_clean_review1_record_marks_nothing(ops: Ops) -> None:
    # with `pull_records_all_repositories` off no row and no record exist outside the core repositories at all
    kept(ops, review2=False)
    assert lights(ops) == [(None, None)]


@pytest.mark.parametrize("off", [HUB_OFF, OUTSIDE_OFF], ids=["hub-off", "outside-off"])
def test_with_a_switch_off_the_job_reads_nothing(ops: Ops, off: Any) -> None:
    marked(ops)
    assert outside_light.sweep(context(ops, off)) == {}
    assert lights(ops) == [(HEAD, None)]
