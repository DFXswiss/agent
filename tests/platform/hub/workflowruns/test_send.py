"""U-HUB-workflowruns, the job `workflowruns.send`: each stored request is judged once more, claimed before the call and
sent to GitHub at most once, whatever the call answers and wherever the hub stops; every end is audited with the user
and the agent that asked. GitHub is a double (`support.Provider`)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.workflowruns import catalog, jobs, store
from agent_hub.workflowruns.sender import Order, Outcome, Sender, made_of
from agent_hub.workflowruns.target import Repository, Target
from tests.platform.hub.merging.support import HEAD, hosted_client

from .support import AGENT, APP, LEAD, MAKER, REMOVED_MAKER, SECOND, SUITE, Estate, Provider, sender

ACTIONS = f"/repos/{AGENT}/actions"


def test_a_start_is_dispatched_once_on_its_branch(estate: Estate) -> None:
    client = hosted_client(estate.checkpoints, estate.scene.admin.id)
    made = estate.start(client)[1]["id"]
    provider = Provider(during=lambda: seen.append(estate.stored()[0][0]))
    seen: list[str] = []
    assert estate.sweep(sender(estate, provider)) == {"sent": 1}
    assert seen == ["claimed"]  # the claim was committed before the call
    body = {"ref": "refs/heads/develop", "inputs": {}, "return_run_details": True}
    assert provider.calls == [("POST", f"{ACTIONS}/workflows/{SUITE}/dispatches", body)]
    assert provider.clients == [("coordinator", "actions.dispatch", AGENT)]
    assert estate.sweep(sender(estate, provider)) == {}
    assert len(provider.calls) == 1
    shown = estate.show(estate.scene.reader, made)[1]
    assert (shown["state"], shown["reason"], shown["run"]) == ("sent", None, None)
    assert shown["ended_at"] is not None
    assert estate.results()[-1] == ("ok", "workflow_run_request", "sent", None)
    agents = estate.desk.rows("SELECT agent_id FROM hub.audit WHERE action = %s ORDER BY seq", store.AUDIT)
    assert agents[0] == agents[1] != (None,)


@pytest.mark.parametrize(("every", "path"), [(False, "rerun-failed-jobs"), (True, "rerun")])
def test_a_rerun_names_the_run(estate: Estate, every: bool, path: str) -> None:
    run = estate.run()
    made = estate.rerun(estate.scene.admin, run, all=every)[1]["id"]
    provider = Provider(201)
    assert estate.sweep(sender(estate, provider)) == {"sent": 1}
    assert provider.calls == [("POST", f"{ACTIONS}/runs/{run}/{path}", None)]
    assert provider.clients == [("coordinator", "actions.runs", AGENT)]
    estate.run(ident=run, attempt=2, status="queued")
    assert estate.show(estate.scene.admin, made)[1]["run"] == {
        "id": run,
        "attempt": 2,
        "status": "queued",
        "conclusion": None,
    }


def test_a_light_check_carries_the_head_the_number_and_the_base(estate: Estate) -> None:
    estate.pull(7, name=AGENT)
    assert estate.start(estate.scene.writer, "platform-static.yml", "feature")[0] == 200
    provider = Provider()
    assert estate.sweep(sender(estate, provider)) == {"sent": 1}
    inputs = {"head": HEAD, "pr": "7"}
    assert provider.calls[0][2] == {"ref": "refs/heads/feature", "inputs": inputs, "return_run_details": True}


def test_only_a_run_id_in_its_form_binds_a_start() -> None:
    assert made_of({"workflow_run_id": 5}) == 5
    wrong: list[Any] = [None, [], {}, *({"workflow_run_id": value} for value in ("5", 0, -1, True, 2**63))]
    for data in wrong:
        assert made_of(data) is None


def test_the_request_waits_while_the_hub_cannot_write_and_expires(estate: Estate) -> None:
    estate.start(estate.scene.admin)
    provider = Provider()
    assert estate.sweep(sender(estate, provider, ready=False)) == {"waiting": 1}
    assert estate.stored() == [("queued", None)]
    estate.hub.clock.advance(store.OPEN_FOR.total_seconds())
    assert estate.sweep(sender(estate, provider, ready=False)) == {"refused": 1}
    assert estate.stored() == [("refused", "expired")]
    assert estate.results()[-1] == ("denied", "workflow_run_request", "refused", "expired")
    assert provider.calls == []


def test_a_request_waits_while_github_has_not_answered_for_its_repository(estate: Estate) -> None:
    """Red before: the scope was known for the first installation, so the request was claimed and refused for good as
    `not_installed`. A request of another repository goes on meanwhile."""
    estate.start(estate.scene.admin)
    estate.pull(7)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP)[0] == 200
    provider = Provider()
    assert estate.sweep(sender(estate, provider, undecided=AGENT)) == {"waiting": 1, "sent": 1}
    assert estate.stored() == [("queued", None), ("sent", None)]
    assert [repo for _role, _operation, repo in provider.clients] == [APP]
    assert estate.sweep(sender(estate, provider)) == {"sent": 1}
    assert estate.stored() == [("sent", None), ("sent", None)]


def queue(estate: Estate, count: int, *, ago: timedelta = timedelta(minutes=5), repo: str = AGENT) -> None:
    """`count` further queued requests of `repo`, copies of the one that was asked for, each asked `ago` before it."""
    estate.desk.execute(
        "INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, head_sha, heavy, actor_id,"
        " idempotency_key, state, created_at) SELECT gen_random_uuid(), org_id, %s, action, workflow, branch, head_sha,"
        " heavy, actor_id, 'copy-' || %s || '-' || n, 'queued', created_at - %s FROM hub.workflow_run_request,"
        " generate_series(1, %s) n WHERE idempotency_key NOT LIKE 'copy-%%'",
        repo,
        repo.replace("/", "-"),
        ago,
        count,
    )


def test_waiting_requests_never_hold_one_of_another_repository(estate: Estate) -> None:
    """Red before: a pass read the `LIMIT` oldest requests alone, so as many waiting ones held every newer request."""
    estate.pull(7)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP)[0] == 200
    queue(estate, 3 * jobs.LIMIT)
    provider = Provider()
    # one page of the waiting repository, never all of its requests
    assert estate.sweep(sender(estate, provider, undecided=AGENT)) == {"waiting": jobs.LIMIT, "sent": 1}
    assert [repo for _role, _operation, repo in provider.clients] == [APP]
    assert sorted(estate.stored()) == [("queued", None)] * (3 * jobs.LIMIT) + [("sent", None)]


def test_an_expired_request_ends_although_its_repository_waits(estate: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    """The repository is found waiting on the first page; what expired of it is still read and ended."""
    monkeypatch.setattr(jobs, "LIMIT", 2)
    estate.start(estate.scene.admin)
    queue(estate, 1, ago=store.OPEN_FOR)
    provider = Provider()
    assert estate.sweep(sender(estate, provider, undecided=AGENT)) == {"refused": 1, "waiting": 1}
    assert estate.stored() == [("refused", "expired"), ("queued", None)]
    position = (jobs.FIRST, {(UUID(estate.org), AGENT)}, estate.hub.clock())
    assert jobs._page(estate.hub.pool, *position) == []
    estate.hub.clock.advance(store.OPEN_FOR.total_seconds())
    assert len(jobs._page(estate.hub.pool, *position[:2], estate.hub.clock())) == 1


def test_a_pass_handles_no_more_than_its_limit(estate: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    """A waiting request does not count; `LIMIT` others end the pass, also in the middle of a page."""
    monkeypatch.setattr(jobs, "LIMIT", 2)
    estate.start(estate.scene.admin)
    queue(estate, 1, repo=APP)
    queue(estate, 3, ago=timedelta(minutes=1))
    counted = estate.sweep(sender(estate, Provider(), undecided=APP))
    assert counted.pop("waiting") == 1
    assert sum(counted.values()) == 2
    assert estate.stored().count(("queued", None)) == 3


def test_a_request_without_an_answer_for_its_repository_expires(estate: Estate) -> None:
    estate.start(estate.scene.admin)
    provider = Provider()
    estate.hub.clock.advance(store.OPEN_FOR.total_seconds())
    assert estate.sweep(sender(estate, provider, undecided=AGENT)) == {"refused": 1}
    assert estate.stored() == [("refused", "expired")]
    assert provider.calls == []


def test_a_claim_is_given_back_when_the_scope_no_longer_decides(estate: Estate) -> None:
    """Red before: the scope decided before the claim and no longer at the write, which ended the request for good."""
    estate.start(estate.scene.admin)
    provider = Provider()
    assert estate.sweep(sender(estate, provider, undecided=AGENT, decided=(True, False))) == {"waiting": 1}
    assert estate.desk.rows("SELECT state, reason, claimed_at, ended_at FROM hub.workflow_run_request") == [
        ("queued", None, None, None)
    ]
    assert [row[2] for row in estate.results()] == ["requested"]
    assert (provider.clients, provider.calls) == ([], [])
    estate.hub.clock.advance(jobs.STUCK.total_seconds() + 1)  # no claim is left to settle
    assert estate.sweep(sender(estate, provider)) == {"sent": 1}
    assert len(provider.calls) == 1


def test_a_claim_settled_meanwhile_is_not_given_back(estate: Estate) -> None:
    estate.start(estate.scene.admin)
    writer = sender(estate, Provider(), undecided=AGENT, decided=(True, False))

    def send(*order: Any) -> Outcome:
        estate.desk.execute(
            "UPDATE hub.workflow_run_request SET state = 'unsettled', reason = 'no_outcome', ended_at = now()"
        )
        return writer.send(*order)

    late_one: Any = SimpleNamespace(held=writer.held, send=send)
    assert estate.sweep(late_one) == {"waiting": 1}
    assert estate.stored() == [("unsettled", "no_outcome")]


def test_a_target_that_changed_since_the_request_is_not_sent(estate: Estate) -> None:
    admin, desk, provider = estate.scene.admin, estate.desk, Provider()
    run = estate.run(branch="staging")
    estate.start(admin)
    estate.rerun(admin, run)
    estate.start(admin, branch="main")
    estate.run(file=SECOND, status="queued")  # a person started one on develop meanwhile
    estate.run(ident=run, attempt=2, branch="staging")  # and re-ran the run, which failed again
    assert estate.sweep(sender(estate, provider)) == {"refused": 2, "sent": 1}
    assert estate.stored() == [("refused", "run_active"), ("refused", "run_changed"), ("sent", None)]
    estate.pull(7)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP)[0] == 200
    desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE full_name = %s", APP)
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored()[-1] == ("refused", "rights_lost")
    assert len(provider.calls) == 1


def test_a_start_whose_review_1_is_gone_is_not_sent(estate: Estate) -> None:
    """A new head of the pull request, or a defect found meanwhile, holds the start right before the call."""
    provider = Provider()
    estate.pull(7)
    for head, result in (("e" * 40, "no_defect"), (HEAD, "defects")):
        estate.facts(7, HEAD, "no_defect")
        assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP)[0] == 200
        estate.facts(7, head, result)
        assert estate.sweep(sender(estate, provider)) == {"refused": 1}
        assert estate.stored()[-1] == ("refused", "review1_missing")
    assert provider.calls == []


def test_a_request_never_acts_on_another_pull_request_of_its_branch(estate: Estate) -> None:
    """Pull request 7 was closed and 8, reviewed as well, opened from the same branch: the request named 7."""
    provider = Provider()
    estate.pull(7)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP)[0] == 200
    estate.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number = 7")
    estate.pull(8)
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", "no_open_pull")]
    assert provider.calls == []


MOVED = [
    ("UPDATE hub.gh_pull SET head_sha = repeat('e', 40)", "not_the_head"),
    ("UPDATE hub.gh_pull SET state = 'closed'", "no_open_pull"),
    ("UPDATE hub.gh_position SET rebuild_requested_at = now() WHERE name = 'projector'", "head_unknown"),
]
"""What the mirror learns of the pull request after its start was stored."""


def late(estate: Estate, change: Callable[[], object]) -> Provider:
    """A provider whose token takes so long that `change` happens after the claim and before the call."""

    class Late(Provider):
        def role(self, role: str) -> Any:
            assert ("claimed", None) in estate.stored()
            change()
            return super().role(role)

    return Late()


@pytest.mark.parametrize(("change", "reason"), MOVED)
def test_a_start_whose_pull_request_moved_in_the_mirror_is_not_sent(estate: Estate, change: str, reason: str) -> None:
    provider = Provider()
    estate.pull(7)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP)[0] == 200
    estate.desk.execute(change)
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", reason)]
    assert provider.calls == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        *MOVED,
        ("UPDATE hub.core_pull SET head_sha = repeat('e', 40)", "not_the_head"),
        ("UPDATE hub.core_pull SET state = 'closed'", "no_open_pull"),
        ("UPDATE hub.core_pull SET number = 8", "rights_lost"),  # the user writes no task of number 8
        ("UPDATE hub.core_pull SET review1_result = 'defects'", "review1_missing"),
        ("UPDATE hub.core_pull SET base = 'staging'", "base_mismatch"),
        ("UPDATE hub.wg_access SET access = 'read' WHERE access = 'write'", "rights_lost"),
        ("UPDATE hub.core_repo SET github_id = 5000 WHERE full_name = 'dfxswiss/app'", "head_unknown"),
        ("UPDATE hub.core_repo SET unlisted_at = now()", "rights_lost"),
    ],
)
def test_the_target_is_read_once_more_after_the_claim(estate: Estate, change: str, reason: str) -> None:
    """The scoped client is made last before the call: what the hub learns until then still holds the write."""
    provider = late(estate, lambda: estate.desk.execute(change))
    estate.pull(7)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP)[0] == 200
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", reason)]
    assert (len(provider.clients), provider.calls) == (1, [])


def test_a_new_reviewed_head_after_the_claim_is_not_started_as_the_claimed_one(estate: Estate) -> None:
    def moved() -> None:
        estate.desk.execute("UPDATE hub.core_pull SET head_sha = %s", "e" * 40)
        estate.desk.execute("UPDATE hub.gh_pull SET head_sha = %s", "e" * 40)
        estate.review(7, head="e" * 40)

    provider = late(estate, moved)
    estate.pull(7)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP)[0] == 200
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", "not_the_head")]
    assert provider.calls == []


def test_another_pull_request_of_the_branch_after_the_claim_is_not_acted_on(estate: Estate) -> None:
    def replaced() -> None:
        estate.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number = 7")
        estate.pull(8)

    provider = late(estate, replaced)
    estate.pull(7)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP)[0] == 200
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", "no_open_pull")]
    assert provider.calls == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("UPDATE hub.org_member SET role = 'member' WHERE role = 'admin'", "rights_lost"),
        ("UPDATE hub.core_repo SET coordinated = false", "rights_lost"),
        ("UPDATE hub.core_repo SET github_id = github_id + 5000", "rights_lost"),
        ("UPDATE hub.core_branch SET unlisted_at = now()", "branch_unknown"),
        ("UPDATE hub.gh_position SET rebuild_requested_at = now() WHERE name = 'projector'", "runs_unknown"),
    ],
)
def test_a_start_on_develop_is_judged_once_more_after_the_claim(estate: Estate, change: str, reason: str) -> None:
    """Red before: only the facts of a pull request were read again, so an admin whose right was withdrawn while the
    token was fetched still started the suite, also in another repository of the same name."""
    provider = late(estate, lambda: estate.desk.execute(change))
    estate.start(estate.scene.admin)
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", reason)]
    assert (len(provider.clients), provider.calls) == (1, [])
    assert estate.results()[-1] == ("denied", "workflow_run_request", "refused", reason)


def test_a_heavy_run_seen_after_the_claim_holds_the_start(estate: Estate) -> None:
    """Red before: a suite a person started on the branch while the token was fetched did not stop the call. The claimed
    request itself holds nothing against its own call, as every sent start here shows."""
    provider = late(estate, lambda: estate.run(file=SECOND, status="queued"))
    estate.start(estate.scene.admin)
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", "run_active")]
    assert provider.calls == []


@pytest.mark.parametrize(("status", "reason"), [("completed", "run_changed"), ("in_progress", "run_active")])
def test_a_newer_attempt_seen_after_the_claim_holds_the_rerun(estate: Estate, status: str, reason: str) -> None:
    """Red before: the run was repeated once more although its newest attempt was not the one asked for."""
    run = estate.run()
    provider = late(estate, lambda: estate.run(ident=run, attempt=2, status=status))
    estate.rerun(estate.scene.admin, run)
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", reason)]
    assert provider.calls == []


@pytest.mark.parametrize("claimed", [False, True])
@pytest.mark.parametrize("projected", [False, True])
def test_a_push_that_arrives_before_the_call_holds_it(estate: Estate, claimed: bool, projected: bool) -> None:
    """Red before: until the pull request itself was delivered or read, the push did not count at the claim or after
    it. Once the reader confirmed the reviewed head after the grace, it starts."""
    writer, workflow = estate.scene.writer, MAKER

    class Late(Provider):
        def role(self, role: str) -> Any:
            if claimed and not self.clients:
                assert estate.stored() == [("claimed", None)]
                estate.push("e" * 40, projected=projected)
            return super().role(role)

    provider = Late()
    estate.pull(7)
    assert estate.start(writer, workflow, "feature", repo=APP)[0] == 200
    if not claimed:
        estate.push("e" * 40, projected=projected)
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", "head_unknown")]
    assert (len(provider.clients), provider.calls) == (int(claimed), [])
    estate.settle(7)
    assert estate.start(writer, workflow, "feature", repo=APP)[0] == 200
    assert estate.sweep(sender(estate, Provider())) == {"sent": 1}


def test_a_branch_that_moved_since_the_request_is_started_at_its_new_head(estate: Estate) -> None:
    made = estate.start(estate.scene.admin)[1]["id"]
    estate.desk.execute("UPDATE hub.core_branch SET head_sha = %s", "e" * 40)
    assert estate.sweep(sender(estate, Provider())) == {"sent": 1}
    assert estate.show(estate.scene.admin, made)[1]["head_sha"] == "e" * 40


@pytest.mark.parametrize(
    ("answer", "state", "reason"),
    [
        (422, "refused", "http_422"),
        (502, "unsettled", "http_502"),
        (DfxAppError("timeout"), "unsettled", "timeout"),
        (DfxAppError("rate_limited", 403), "refused", "http_403"),
        (DfxAppError("rate_limited"), "refused", "rate_limited"),
        (RuntimeError("cut"), "unsettled", "failed"),
    ],
)
def test_every_answer_ends_the_request_for_good(
    estate: Estate, answer: int | Exception, state: str, reason: str
) -> None:
    estate.start(estate.scene.admin)
    provider = Provider(answer)
    assert estate.sweep(sender(estate, provider)) == {state: 1}
    assert estate.stored() == [(state, reason)]
    result = "denied" if state == "refused" else "failed"
    assert estate.results()[-1] == (result, "workflow_run_request", state, reason)
    assert estate.sweep(sender(estate, provider)) == {}
    assert len(provider.calls) == 1


def test_a_write_without_a_token_or_a_scope_sends_nothing(estate: Estate) -> None:
    admin, provider = estate.scene.admin, Provider(refuse=DfxAppError("not_ready"))
    estate.start(admin)
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    estate.start(admin)
    assert estate.sweep(sender(estate, Provider(), permitted=False)) == {"refused": 1}
    estate.start(admin)
    assert estate.sweep(sender(estate, None)) == {"refused": 1}
    reasons = [reason for _state, reason in estate.stored()]
    assert reasons[:2] == ["not_ready", "not_installed"]
    assert reasons[2]
    assert provider.calls == []


def test_a_waiting_request_for_a_removed_workflow_is_never_sent_and_stays_readable(
    estate: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start that waits when its workflow leaves the list, as those of the heavy suites did (ADR-4554): the job
    refuses it without a call to GitHub, and the request is still shown with its workflow."""
    admin, provider = estate.scene.admin, Provider()
    made = estate.start(admin)[1]["id"]
    monkeypatch.setattr(catalog, "WORKFLOWS", {AGENT: ()})
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert provider.calls == []
    assert estate.stored() == [("refused", "not_permitted")]
    status, shown = estate.show(admin, made)
    assert (status, shown["workflow"], shown["state"]) == (200, SUITE, "refused"), shown


def test_the_requests_for_the_removed_baseline_workflow_stay_readable(
    estate: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two starts from before `REMOVED_MAKER` left the list, one sent and one waiting: the hub still shows both, the
    first with its run, and refuses the second without a call to GitHub."""
    admin, now = estate.scene.admin, catalog.WORKFLOWS
    before = catalog.Workflow(REMOVED_MAKER, catalog.ARTEFACT, (catalog.PULL,), (catalog.PULL,))
    monkeypatch.setattr(catalog, "WORKFLOWS", {**now, APP: (before, *now[APP])})
    estate.pull(7)
    estate.pull(8, branch="other")
    sent = estate.start(admin, REMOVED_MAKER, "feature", repo=APP)[1]["id"]
    assert estate.sweep(sender(estate, Provider(200, data={"workflow_run_id": 91}))) == {"sent": 1}
    estate.run(ident=91, name=APP, file=REMOVED_MAKER, branch="feature", head=HEAD, conclusion="success")
    waiting = estate.start(admin, REMOVED_MAKER, "other", repo=APP)[1]["id"]
    monkeypatch.setattr(catalog, "WORKFLOWS", now)
    provider = Provider()
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert provider.calls == []
    assert estate.stored() == [("sent", None), ("refused", "not_permitted")]
    ended = {"id": 91, "attempt": 1, "status": "completed", "conclusion": "success"}
    for made, state, run in ((sent, "sent", ended), (waiting, "refused", None)):
        status, shown = estate.show(admin, made)
        assert (status, shown["workflow"], shown["state"], shown["run"]) == (200, REMOVED_MAKER, state, run), shown


def test_the_hard_deny_holds_right_before_the_call() -> None:
    """A list entry that slipped in with a denied name is refused by the writer itself."""
    entry = catalog.Workflow("deploy-prod.yml", catalog.ARTEFACT, catalog.LEADS, catalog.LEADS)
    order = Order(UUID(int=1), entry, Target(Repository(UUID(int=2), AGENT, 1), "main", LEAD))
    assert Sender(None, lambda: None).send(order) == Outcome("refused", "not_permitted")


def test_a_claim_a_stopped_hub_left_is_settled_and_never_sent(estate: Estate) -> None:
    estate.start(estate.scene.admin)
    estate.desk.execute("UPDATE hub.workflow_run_request SET state = 'claimed', claimed_at = %s", estate.hub.clock())
    provider = Provider()
    assert estate.sweep(sender(estate, provider)) == {}
    estate.hub.clock.advance(jobs.STUCK.total_seconds() + 1)
    assert estate.sweep(sender(estate, provider)) == {"unsettled": 1}
    assert estate.stored() == [("unsettled", "no_outcome")]
    assert estate.results()[-1] == ("failed", "workflow_run_request", "unsettled", "no_outcome")
    assert provider.calls == []


def test_an_end_recorded_by_another_pass_is_kept(estate: Estate) -> None:
    """The claim settled while its call still ran keeps that end; the late outcome writes nothing."""
    estate.start(estate.scene.admin)

    def settled() -> None:
        estate.desk.execute(
            "UPDATE hub.workflow_run_request SET state = 'unsettled', reason = 'no_outcome', ended_at = now()"
        )

    assert estate.sweep(sender(estate, Provider(during=settled))) == {"sent": 1}
    assert estate.stored() == [("unsettled", "no_outcome")]
    assert [row[2] for row in estate.results()] == ["requested"]


def test_two_passes_at_once_send_a_request_once(estate: Estate) -> None:
    estate.start(estate.scene.admin)
    provider, barrier, counted = Provider(), threading.Barrier(2), []

    def run() -> None:
        barrier.wait()
        counted.append(estate.sweep(sender(estate, provider)))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(provider.calls) == 1
    assert sum(found.get("sent", 0) for found in counted) == 1


def test_a_request_another_pass_holds_is_left_alone(estate: Estate) -> None:
    estate.start(estate.scene.admin)
    provider = Provider()
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT id FROM hub.workflow_run_request FOR UPDATE")
        assert estate.sweep(sender(estate, provider)) == {"locked": 1}
    assert provider.calls == []


def test_one_failing_request_does_not_stop_the_others(estate: Estate) -> None:
    estate.start(estate.scene.admin)
    estate.start(estate.scene.admin, branch="staging")
    writer = sender(estate, Provider())
    held, asked = writer.held, []

    def failing(org: UUID, repo: str) -> str | None:
        asked.append(org)
        if len(asked) == 1:
            raise RuntimeError("scope")
        return held(org, repo)

    broken: Any = SimpleNamespace(held=failing, send=writer.send)
    assert estate.sweep(broken) == {"error": 1, "sent": 1}
    assert [state for state, _reason in estate.stored()] == ["queued", "sent"]


def test_the_registered_job_makes_one_pass(estate: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    estate.start(estate.scene.admin)
    provider = Provider()
    monkeypatch.setattr(jobs, "SENDER", [sender(estate, provider)])
    [job] = jobs.JOBS
    assert (job.name, job.interval_seconds) == ("workflowruns.send", jobs.INTERVAL_SECONDS)
    assert jobs.sweep(estate.hub.app.state.hub) == {"sent": 1}
    assert len(provider.calls) == 1


def test_a_pass_takes_the_oldest_requests_first(estate: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "LIMIT", 1)
    estate.start(estate.scene.admin, branch="main")
    estate.hub.clock.advance(timedelta(seconds=5).total_seconds())
    estate.start(estate.scene.admin)
    provider = Provider()
    assert estate.sweep(sender(estate, provider)) == {"sent": 1}
    assert provider.calls[0][2]["ref"] == "refs/heads/main"
