"""U-HUB-release (ADR-1821 section 7, amendment of 2026-12-24): the approval that orders a release merge releases, in
the same transaction, exactly one sealed device request `github.release_review`; a refused approval and one that orders
nothing release none, and no other route takes the kind. Only a central executor is offered the request, stores it and
answers it: a runner device of the platform and a device of an organization are refused. The merge executor waits for
GitHub's approval for a bounded time and ends a definite failure of the review with its reason.

Red on the old state: the body took no `review`, and a release whose only failing criterion was `approvals_missing` was
refused `assessment_failed` at once."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_core.signing import b64url_encode
from agent_hub.central import store as central_store
from agent_hub.device.features import RELEASE_REVIEW as FEATURE
from agent_hub.merging import executor, policy
from agent_hub.release import approvals, gate, review, text
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.credentials.support import Desk as Sealer
from tests.platform.hub.merging.support import VERSION, Engine, Writer, grant
from tests.platform.hub.model_credentials.test_store import executor as central_executor
from tests.platform.hub.model_credentials.test_store import runner
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.release.support import (
    HEAD,
    NUMBER,
    approve,
    configure_mailbox,
    enroll,
    facts,
    fingerprint_of,
    github_facts,
    path,
    pull_facts,
    red_checks,
    release_text,
    scene_release,
)
from tests.platform.hub.tasks.support import audit_rows

KIND = "github.release_review"


@pytest.fixture(params=[1, 2], autouse=True)
def required(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> int:
    """The code is right with one and with two required approvals (`gate.REQUIRED`)."""
    monkeypatch.setattr(gate, "REQUIRED", request.param)
    return int(request.param)


class Release:
    """The scene's writer with a release grant, a proposed release text and a central executor that gives GitHub
    approvals (`device`; with `central` False there is none, and `device` is the organization's)."""

    def __init__(self, checkpoints: Checkpoints, *, central: bool = True) -> None:
        self.checkpoints = checkpoints
        scene_release(checkpoints)
        self.writer = checkpoints.scene.writer
        self.sealer = Sealer(checkpoints.scene.world, checkpoints.outbox.fleet, checkpoints.scene)
        self.device = central_executor(self.sealer) if central else checkpoints.scene.device
        assert grant(checkpoints, self.writer.id, base="main", release=True)[0] == 200
        _mailbox, self.target = configure_mailbox(checkpoints)
        self.desk, self.hub = checkpoints.outbox.desk, checkpoints.outbox.hub
        self.keys: list[Any] = []
        self.named: Any = None
        self.text = release_text(self.hub.clock())
        self.seq, self.signed = self.target.propose(self.text)
        self.announce([FEATURE])

    def announce(self, features: list[str], device: Actor | None = None) -> None:
        announced = ["central.requests", *features]
        self.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", announced, (device or self.device).id)

    def sealed(self, kind: str = KIND, *, to: Actor | None = None, **header: Any) -> Any:
        return self.sealer.request(self.writer, to or self.device, kind, **header)

    def offered(self) -> tuple[list[str], str | None]:
        """The devices the hub offers the approving person for the review, and the preferred one."""
        query = {"purpose": "release_review", "wg": str(self.checkpoints.scene.wg)}
        found = self.writer.browser.get("/v1/me/devices", params=query).json()
        assert all(item["in_wg"] for item in found["devices"])
        return [item["device_id"] for item in found["devices"]], found["preferred"]

    def approve(self, sealed: Any = None, **options: Any) -> tuple[int, Any]:
        key = options.pop("key", None) or enroll(self.checkpoints, self.writer.id)
        self.keys.append(key)
        return approve(
            self.checkpoints,
            self.writer,
            self.target,
            key,
            self.text,
            seq=self.seq,
            proposal_sig=self.signed,
            review=sealed,
            **options,
        )

    def ordered(self, required: int, *, sealed: bool = True) -> Any:
        """Every approval but the last without a review, the last one with it: the request is ordered."""
        for _ in range(required - 1):
            assert self.approve()[0] == 200
        envelope = self.sealed() if sealed else None
        status, body = self.approve(envelope)
        assert (status, body["state"]) == (200, "ordered"), body
        self.desk.execute("UPDATE hub.merge_request SET policy_version = %s", VERSION)
        gate.relying(self.hub.config)
        return envelope

    def requests(self) -> list[tuple[Any, ...]]:
        return self.desk.rows(
            "SELECT id::text, kind, state, user_id::text, device_id::text FROM hub.device_request"
            " ORDER BY created_at, id"
        )

    def answer(self, envelope: Any, outcome: str | None, *, final: bool = True) -> tuple[int, Any]:
        request_id = envelope["header"]["id"]
        client = self.checkpoints.client(self.device)
        assert client.get(f"/v1/device/requests/{request_id}").status_code == 200
        body: dict[str, Any] = {
            "envelope": self.sealer.response(self.device, self.writer, request_id, KIND, final=final)
        }
        if outcome is not None:
            body["outcome"] = outcome
        return error(client.post(f"/v1/device/requests/{request_id}/responses", json=body))

    def ask(self, envelope: Any, device: Actor | None = None) -> tuple[int, Any]:
        """The central executor's question whether it may write (`POST .../release-review`), without the `release` every
        answer names: the ID of the approved text, so the executor writes for no other one."""
        ident = envelope["header"]["id"]
        client = self.checkpoints.client(device or self.device)
        status, body = error(client.post(f"/v1/device/requests/{ident}/release-review", json={}))
        if status == 200:
            wanted = None if body["reason"] == "replaced" else text.request_id(self.text)
            assert body.pop("release") == wanted
            self.named = body.pop("agent")  # the agent whose approval the request stands for, None for the person's
        return status, body

    def shown(self) -> Any:
        params = {"repo": "DFXswiss/agent", "number": 1830}
        found = self.writer.browser.get(path(self.checkpoints), params=params).json()["requests"]
        return found[0]["github_approval"]

    def run(self, engine: Engine, writer: Writer, *, after: float = 0) -> tuple[Any, ...]:
        self.hub.clock.advance(after)
        executor.run_pass(self.hub.pool, self.hub.clock, assessor=engine, writer=writer)
        [row] = self.desk.rows("SELECT state, reason, attempts FROM hub.merge_request")
        return tuple(row)


def changed_before(release: Release, owner: psycopg.Connection[Any]) -> None:
    """The reader's row last changed five minutes ago on the hub's clock: the scene reads its pull request at the wall
    clock, and the trigger never moves the time of a change back."""
    old = release.hub.clock() - timedelta(minutes=5)
    owner.execute("ALTER TABLE hub.core_pull DISABLE TRIGGER core_pull_changed")
    release.desk.execute("UPDATE hub.core_pull SET changed_at = %s, read_at = %s WHERE number = 1830", old, old)
    owner.execute("ALTER TABLE hub.core_pull ENABLE TRIGGER core_pull_changed")


STEP = executor.FACTS_RECHECK_SECONDS + 1
MISSING = (policy.APPROVALS_MISSING,)


def test_the_ordering_approval_releases_exactly_one_review(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    if required > 1:  # an approval that orders nothing releases nothing, although it carries a review
        status, first = release.approve(release.sealed())
        assert (status, first["state"], first["github_approval"]) == (200, "open", None)
        assert release.requests() == []
    key = enroll(checkpoints, release.writer.id)
    signature, envelope = key.approve(release.text), release.sealed()
    status, body = release.approve(envelope, key=key, signature=signature)
    assert (status, body["state"]) == (200, "ordered")
    assert body["github_approval"] == {"state": "waiting", "reason": None, "at": None}
    wanted = [(envelope["header"]["id"], KIND, "pending", release.writer.id, release.device.id)]
    assert release.requests() == wanted
    # the same approval again after a lost reply, with the same or a newly sealed review: nothing more is released
    for again in (envelope, release.sealed()):
        assert release.approve(again, key=key, signature=signature) == (200, body)
    assert release.requests() == wanted
    assert release.desk.rows("SELECT count(*) FROM hub.release_review") == [(1,)]
    assert envelope["header"]["id"] in [
        item["request_id"] for item in checkpoints.client(release.device).get("/v1/device/state").json()["requests"]
    ]


def test_a_refused_approval_releases_nothing(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    for _ in range(required - 1):
        assert release.approve()[0] == 200
    foreign = enroll(checkpoints, release.writer.id)
    other = release_text(release.hub.clock())
    assert release.approve(release.sealed(), key=foreign, signature=foreign.approve(other))[0] == 401
    unlisted = enroll(checkpoints, release.writer.id, allowlisted=False)
    assert release.approve(release.sealed(), key=unlisted)[0] == 403
    facts(checkpoints, main="1" * 40)
    status, body = release.approve(release.sealed())
    assert (status, body["detail"]) == (409, {"reason": "stale_base"})
    assert release.requests() == []
    assert release.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_a_review_the_hub_refuses_refuses_the_whole_approval(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    for _ in range(required - 1):
        assert release.approve()[0] == 200
    stored = release.desk.rows("SELECT count(*) FROM hub.release_approval")
    tampered = release.sealed()
    tampered["header"]["kind"] = "github.connect"
    assert release.approve(tampered)[0] in (400, 401)
    assert release.approve(release.sealed("github.connect")) == (400, {"error": "header_invalid"})
    release.announce([])  # an older central executor
    status, body = release.approve(release.sealed())
    assert (status, body["error"], body["detail"]) == (409, "peer_outdated", {"devices": [release.device.id]})
    assert release.requests() == []
    assert release.desk.rows("SELECT count(*) FROM hub.release_approval") == stored
    assert release.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def _others(release: Release) -> list[Actor]:
    """A runner device of the platform and a device of the organization, both online, announcing everything."""
    others = [runner(release.sealer), release.checkpoints.scene.device]
    for device in others:
        release.announce([FEATURE], device)
    return others


def test_only_a_central_executor_is_offered_for_the_review(checkpoints: Checkpoints) -> None:
    """Red on the old state: a device of an organization, and without an executor a runner device, was preferred."""
    release = Release(checkpoints)
    _others(release)
    assert release.offered() == ([release.device.id], release.device.id)
    release.desk.execute(
        "UPDATE hub.device_presence SET last_heartbeat_at = %s WHERE device_id = %s",
        release.hub.clock() - timedelta(hours=1),
        release.device.id,
    )
    assert release.offered() == ([release.device.id], None)  # offline: nobody takes its place
    release.announce([])
    assert release.offered() == ([], None)


def test_no_runner_device_takes_the_review(checkpoints: Checkpoints, required: int) -> None:
    """Neither a runner device of the platform nor a device of an organization: the whole approval is refused and
    nothing is stored. Red on the old state: both took it."""
    release = Release(checkpoints)
    for _ in range(required - 1):
        assert release.approve()[0] == 200
    stored = release.desk.rows("SELECT count(*) FROM hub.release_approval")
    for device in _others(release):
        status, body = release.approve(release.sealed(to=device))
        assert (status, body["error"]) == (403, "device_not_assigned"), body
    assert release.requests() == []
    assert release.desk.rows("SELECT count(*) FROM hub.release_approval") == stored
    assert release.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_without_a_central_executor_the_approval_goes_on_without_the_review(
    checkpoints: Checkpoints, required: int
) -> None:
    release = Release(checkpoints, central=False)
    others = _others(release)
    assert release.offered() == ([], None)
    for _ in range(required - 1):
        assert release.approve()[0] == 200
    for device in others:
        status, body = release.approve(release.sealed(to=device))
        assert (status, body["error"], body["detail"]) == (409, "conflict", {"reason": "central_unavailable"})
    assert release.requests() == []
    status, body = release.approve()
    assert (status, body["state"], body["github_approval"]) == (200, "ordered", None)


def test_a_device_that_is_no_executor_any_more_neither_reads_nor_answers_the_review(
    checkpoints: Checkpoints, required: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    request_id = envelope["header"]["id"]
    client = checkpoints.client(release.device)
    answer = release.sealer.response(release.device, release.writer, request_id, KIND, final=True)
    with monkeypatch.context() as patched:
        patched.setattr(central_store, "is_executor", lambda *_arguments: False)
        assert error(client.get(f"/v1/device/requests/{request_id}"))[0] == 404
        body = {"envelope": answer, "outcome": "given"}
        assert error(client.post(f"/v1/device/requests/{request_id}/responses", json=body))[0] == 404
    assert release.shown()["state"] == "waiting"
    assert release.answer(envelope, "given") == (200, {})


def test_no_other_route_takes_the_kind(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    sent = release.writer.browser.post("/v1/device-requests", json={"envelope": release.sealed()})
    assert (sent.status_code, sent.json()) == (400, {"error": "header_invalid"})
    assert release.requests() == []


def test_a_request_sent_before_is_never_taken_for_an_approval(checkpoints: Checkpoints, required: int) -> None:
    """A replayed envelope: its request belongs to another approval."""
    release = Release(checkpoints)
    envelope = release.ordered(required)
    release.desk.execute("UPDATE hub.merge_request SET state = 'cancelled', ended_at = now()")
    release.text = release_text(release.hub.clock())
    release.seq, release.signed = release.target.propose(release.text)
    for _ in range(required - 1):
        assert release.approve()[0] == 200
    assert release.approve(envelope) == (409, {"error": "id_conflict"})
    assert len(release.requests()) == 1


def test_a_follow_up_of_an_earlier_review_is_refused(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    release.desk.execute("UPDATE hub.merge_request SET state = 'cancelled', ended_at = now()")
    release.text = release_text(release.hub.clock())
    release.seq, release.signed = release.target.propose(release.text)
    for _ in range(required - 1):
        assert release.approve()[0] == 200
    status, body = release.approve(release.sealed(follows=envelope["header"]["id"]))
    assert (status, body["error"], body["detail"]) == (400, "params_invalid", {"pointers": ["/review/header/follows"]})
    assert len(release.requests()) == 1


def test_the_outcome_goes_only_with_the_final_answer_of_the_kind(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    status, body = release.answer(envelope, "given", final=False)
    assert (status, body["detail"]) == (400, {"pointers": ["/outcome"]})
    connect = release.sealed("github.connect")
    assert release.writer.browser.post("/v1/device-requests", json={"envelope": connect}).status_code == 200
    client, ident = checkpoints.client(release.device), connect["header"]["id"]
    assert client.get(f"/v1/device/requests/{ident}").status_code == 200
    answer = release.sealer.response(release.device, release.writer, ident, "github.connect", final=True)
    refused = client.post(f"/v1/device/requests/{ident}/responses", json={"envelope": answer, "outcome": "given"})
    assert (refused.status_code, refused.json()["detail"]) == (400, {"pointers": ["/outcome"]})
    assert release.shown()["state"] == "waiting"
    assert release.answer(envelope, "given") == (200, {})
    shown = release.shown()
    assert (shown["state"], shown["reason"]) == ("given", None)
    assert shown["at"] is not None


def test_an_answer_with_an_outcome_outdates_the_shown_facts_after_its_commit(
    checkpoints: Checkpoints, required: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: the approval makes the kept facts of its release old. Red before: the pages heard nothing of it
    until the next pass of the job that keeps what they show."""
    release = Release(checkpoints)
    envelope = release.ordered(required)
    seen: list[Any] = []  # what another connection finds when the views' job is woken
    outcome = "SELECT outcome FROM hub.release_review"
    monkeypatch.setattr("agent_hub.pulls.told.outdated", lambda: seen.append(release.desk.rows(outcome)))
    assert release.answer(envelope, "given") == (200, {})
    assert seen == [[("given",)]]


@pytest.mark.parametrize(("outcome", "wrote"), [("given", True), ("given", False), ("review_refused", True)])
def test_the_audit_names_the_person_their_passkey_and_who_writes(
    checkpoints: Checkpoints, required: int, outcome: str, wrote: bool
) -> None:
    """`ordered` names the writer; `reviewed` says only that the approval stands, since an approval the App gave before
    may stand for this one, with or without a write the hub let happen."""
    release = Release(checkpoints)
    envelope = release.ordered(required)
    if wrote:
        assert release.ask(envelope) == says("write")
    assert release.answer(envelope, outcome) == (200, {})
    rows = [(str(actor), detail) for _kind, actor, _target, detail in audit_rows(release.desk, approvals.AUDIT)]
    events = ["approved"] * required + ["ordered"] + ["reviewed"] * (outcome == "given")
    assert [detail["event"] for _actor, detail in rows] == events
    assert {actor for actor, _detail in rows} == {release.writer.id}
    [ordered] = [detail for _actor, detail in rows if detail["event"] == "ordered"]
    assert (ordered["fingerprint"], ordered["written_by"]) == (fingerprint_of(release.keys[-1]), "app")
    if outcome == "given":
        wanted = {"event": "reviewed", "pull": NUMBER, "state": "ordered", "reason": None, "count": required}
        assert rows[-1][1] == wanted


def test_the_executor_waits_for_the_review_and_merges_once_it_counts(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], required: int
) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    engine, writer = Engine(refuse=MISSING), Writer()
    assert release.run(engine, writer) == ("queued", policy.REVIEW_PENDING, 0)
    for _ in range(3):  # no answer yet: looked at, never assessed again
        assert release.run(engine, writer, after=STEP) == ("queued", policy.REVIEW_PENDING, 0)
    assert len(engine.assessed) == 1
    changed_before(release, owner)
    assert release.answer(envelope, "given") == (200, {})
    changed = release.desk.rows("SELECT changed_at FROM hub.core_pull WHERE number = 1830")
    assert changed == [(release.hub.clock(),)]  # the reader builds the facts anew
    assert release.run(engine, writer, after=STEP) == ("queued", policy.REVIEW_PENDING, 0)  # not counted yet
    engine.refuse = ()
    github_facts(checkpoints)
    assert release.run(engine, writer, after=STEP) == ("merged", None, 0)
    assert [head for _id, head, _method in writer.calls] == [HEAD]


def test_a_passing_assessment_still_waits_for_the_ordered_review(checkpoints: Checkpoints, required: int) -> None:
    """A workgroup that asks for no GitHub approval passes the assessment, but GitHub would refuse the write."""
    release = Release(checkpoints)
    envelope = release.ordered(required)
    writer = Writer()
    assert release.run(Engine(), writer) == ("queued", policy.REVIEW_PENDING, 0)
    assert writer.calls == []
    assert release.answer(envelope, "given") == (200, {})
    assert release.run(Engine(), writer, after=STEP)[0] == "merged"
    assert len(writer.calls) == 1


def test_without_an_ordered_review_it_waits_until_an_approval_counts(checkpoints: Checkpoints, required: int) -> None:
    """An older browser, or no executor: the facts show no approval, so GitHub would refuse the write as well."""
    release = Release(checkpoints)
    release.ordered(required, sealed=False)
    writer = Writer()
    assert release.run(Engine(), writer) == ("queued", policy.REVIEW_PENDING, 0)
    release.hub.clock.advance(STEP)
    github_facts(checkpoints, approvals=0)
    assert release.run(Engine(), writer, after=STEP) == ("queued", policy.REVIEW_PENDING, 0)
    assert writer.calls == []
    release.hub.clock.advance(STEP)
    github_facts(checkpoints)
    assert release.run(Engine(), writer, after=STEP) == ("merged", None, 0)


def test_when_the_wait_ran_out_githubs_own_rule_decides(checkpoints: Checkpoints, required: int) -> None:
    """Nothing fails in the hub's assessment and no approval came: the one write is GitHub's to refuse."""
    release = Release(checkpoints)
    release.ordered(required, sealed=False)
    writer = Writer(answer="refused")
    assert release.run(Engine(), writer)[0] == "queued"
    release.hub.clock.advance(executor.REVIEW_WAIT_SECONDS)
    facts(checkpoints)
    assert release.run(Engine(), writer) == ("refused", policy.APPROVALS_MISSING, 0)
    [(blockers,)] = release.desk.rows("SELECT blockers FROM hub.merge_request")
    assert blockers == [policy.APPROVALS_MISSING, "github_refused"]


def test_an_approval_at_the_very_end_is_still_counted(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    engine, writer = Engine(refuse=MISSING), Writer()
    assert release.run(engine, writer) == ("queued", policy.REVIEW_PENDING, 0)
    release.hub.clock.advance(executor.REVIEW_WAIT_SECONDS - 2)
    release.desk.execute("UPDATE hub.device_request SET expires_at = %s", release.hub.clock() + timedelta(minutes=1))
    assert release.answer(envelope, "given") == (200, {})
    facts(checkpoints)
    assert release.run(engine, writer, after=STEP) == ("queued", policy.REVIEW_PENDING, 0)
    github_facts(checkpoints)
    assert release.run(Engine(), writer, after=STEP) == ("merged", None, 0)


def test_a_given_approval_the_facts_never_count_ends_after_the_grace(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    assert release.answer(release.ordered(required), "given") == (200, {})
    engine, writer = Engine(refuse=MISSING), Writer()
    assert release.run(engine, writer) == ("queued", policy.REVIEW_PENDING, 0)
    late = executor.REVIEW_WAIT_SECONDS + executor.REVIEW_GRACE_SECONDS
    for step, wanted in ((late - 60, "queued"), (61, "refused")):
        release.hub.clock.advance(step)
        facts(checkpoints)
        assert release.run(engine, writer)[0] == wanted
    assert release.desk.rows("SELECT reason FROM hub.merge_request") == [(policy.APPROVALS_MISSING,)]
    assert writer.calls == []


def test_an_old_outcome_does_not_make_the_request_due_in_every_pass(checkpoints: Checkpoints, required: int) -> None:
    """The review failed, somebody else approved, and the workgroup asks for one approval more: only new facts are
    assessed again, never the same ones pass after pass."""
    release = Release(checkpoints)
    assert release.answer(release.ordered(required), "review_no_access") == (200, {})
    github_facts(checkpoints)
    engine, writer = Engine(refuse=MISSING), Writer()
    assert release.run(engine, writer, after=60) == ("queued", policy.REVIEW_PENDING, 0)
    for _ in range(3):
        assert release.run(engine, writer, after=STEP) == ("queued", policy.REVIEW_PENDING, 0)
    assert len(engine.assessed) == 1
    github_facts(checkpoints, approvals=2)
    assert release.run(Engine(), writer, after=STEP) == ("merged", None, 0)


def _again(release: Release, outcome: str | None, required: int) -> Any:
    """A release whose review ended with `outcome` (None: nobody answered) and whose merge request was refused."""
    envelope = release.ordered(required)
    if outcome is None:
        release.hub.clock.advance(executor.REVIEW_WAIT_SECONDS)
        facts(release.checkpoints)
        pull_facts(release.checkpoints, approvals=0)
    else:
        assert release.answer(envelope, outcome) == (200, {})
    state, reason, _attempts = release.run(Engine(refuse=MISSING), Writer())
    assert (state, reason) == ("refused", outcome or review.UNANSWERED)
    release.hub.clock.advance(1)
    return envelope


@pytest.mark.parametrize("outcome", [*sorted(review.FAILURES), None])
def test_after_a_failure_the_same_release_is_approved_again(
    checkpoints: Checkpoints, required: int, outcome: str | None
) -> None:
    """The person fixed the cause: the same text, a key that approved already, a new gesture - one new merge order with
    its own review, and the stored approvals stay as they are. The old state answered `key_used` or `request_ordered`
    until the text expired, up to a day, and nothing else was proposed."""
    release = Release(checkpoints)
    first = _again(release, outcome, required)
    stored = release.desk.rows("SELECT id, signature FROM hub.release_approval ORDER BY id")
    [(credential,)] = release.desk.rows("SELECT credential_id FROM hub.release_approval ORDER BY id LIMIT 1")
    key = next(item for item in release.keys if item.credential_id == b64url_encode(credential))
    envelope, signature = release.sealed(), key.approve(release.text)
    status, body = release.approve(envelope, key=key, signature=signature)
    assert (status, body["state"], body["count"]) == (200, "ordered", required), body
    assert body["github_approval"] == {"state": "waiting", "reason": None, "at": None}
    assert body["merge_request"]["state"] == "queued"
    assert release.desk.rows("SELECT id, signature FROM hub.release_approval ORDER BY id") == stored
    assert [row[0] for row in release.requests()] == [first["header"]["id"], envelope["header"]["id"]]
    # the same call again after a lost reply, also with a newly sealed review: the stored state, no `key_used`
    for again in (envelope, release.sealed()):
        assert release.approve(again, key=key, signature=signature) == (200, body)
    assert release.desk.rows("SELECT signature FROM hub.release_approval_again") == [(signature,)]
    # the order runs: a further approval is refused as for every ordered request
    assert release.approve(release.sealed(), key=key)[1]["detail"] == {"reason": "key_used"}
    assert release.approve(release.sealed())[1]["detail"] == {"reason": "request_ordered"}
    release.desk.execute("UPDATE hub.merge_request SET policy_version = %s", VERSION)
    assert release.answer(envelope, "given") == (200, {})
    github_facts(checkpoints)
    writer = Writer()
    executor.run_pass(release.hub.pool, release.hub.clock, assessor=Engine(), writer=writer)
    ended = release.desk.rows("SELECT state FROM hub.merge_request ORDER BY created_at")
    assert ended == [("refused",), ("merged",)]
    assert [head for _id, head, _method in writer.calls] == [HEAD]


def test_an_approval_given_again_without_a_review_shows_none(checkpoints: Checkpoints, required: int) -> None:
    """No executor this time: the page asks for the approval at GitHub instead of showing the failure from before."""
    release = Release(checkpoints)
    _again(release, "review_not_connected", required)
    status, body = release.approve()
    assert (status, body["state"], body["github_approval"]) == (200, "ordered", None)


@pytest.mark.parametrize("reason", sorted(review.UNASSESSED))
def test_a_head_that_did_not_pass_is_approved_again(checkpoints: Checkpoints, required: int, reason: str) -> None:
    """What the assessment refused can turn on the same head. Red without the change: `request_ordered`."""
    release = Release(checkpoints)
    release.ordered(required)
    release.desk.execute("UPDATE hub.merge_request SET state = 'refused', reason = %s, ended_at = now()", reason)
    release.hub.clock.advance(1)
    status, body = release.approve(release.sealed(), key=release.keys[0])
    assert (status, body["state"], body["count"]) == (200, "ordered", required), body
    assert body["merge_request"]["state"] == "queued"
    assert body["github_approval"]["state"] == "waiting"
    assert len(release.requests()) == 2


@pytest.mark.parametrize("reason", ["branch_protected", "github_refused"])
def test_another_refusal_leaves_the_request_ordered(checkpoints: Checkpoints, required: int, reason: str) -> None:
    release = Release(checkpoints)
    release.ordered(required)
    release.desk.execute("UPDATE hub.merge_request SET state = 'refused', reason = %s, ended_at = now()", reason)
    status, body = release.approve(release.sealed())
    assert (status, body["detail"]) == (409, {"reason": "request_ordered"})


def test_a_moved_release_is_not_approved_again(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    _again(release, "review_not_connected", required)
    facts(checkpoints, main="1" * 40)
    status, body = release.approve(release.sealed())
    assert (status, body["detail"]) == (409, {"reason": "stale_base"})
    assert len(release.requests()) == 1


def test_an_approval_given_by_hand_ends_the_wait(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    release.ordered(required)
    writer = Writer()
    assert release.run(Engine(refuse=MISSING), writer) == ("queued", policy.REVIEW_PENDING, 0)
    release.hub.clock.advance(STEP)
    github_facts(checkpoints)
    assert release.run(Engine(), writer, after=STEP)[0] == "merged"


@pytest.mark.parametrize("outcome", sorted(review.FAILURES))
def test_a_definite_failure_ends_the_release_with_its_reason(
    checkpoints: Checkpoints, required: int, outcome: str
) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    engine, writer = Engine(refuse=MISSING), Writer()
    assert release.run(engine, writer) == ("queued", policy.REVIEW_PENDING, 0)
    assert release.answer(envelope, outcome) == (200, {})
    assert release.run(engine, writer, after=STEP) == ("refused", outcome, 0)
    assert writer.calls == []
    shown = release.shown()
    assert (shown["state"], shown["reason"]) == ("refused", outcome)


def test_githubs_refusal_after_a_failed_review_names_the_review(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    assert release.answer(envelope, "review_no_access") == (200, {})
    writer = Writer(answer="refused")
    assert release.run(Engine(), writer)[:2] == ("refused", "review_no_access")
    assert len(writer.calls) == 1


def test_githubs_refusal_after_a_given_review_keeps_its_own_reason(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    assert release.answer(release.ordered(required), "given") == (200, {})
    assert release.run(Engine(), Writer(answer="refused"))[:2] == ("refused", "github_refused")


@pytest.mark.parametrize(("sealed", "reason"), [(True, review.UNANSWERED), (False, "approvals_missing")])
def test_the_wait_is_bounded(checkpoints: Checkpoints, required: int, sealed: bool, reason: str) -> None:
    """Without an answer (also without any review of an older browser) the wait ends after `REVIEW_WAIT_SECONDS`."""
    release = Release(checkpoints)
    release.ordered(required, sealed=sealed)
    engine, writer = Engine(refuse=MISSING), Writer()
    assert release.run(engine, writer) == ("queued", policy.REVIEW_PENDING, 0)
    late = executor.REVIEW_WAIT_SECONDS - 60
    assert release.run(engine, writer, after=late) == ("queued", policy.REVIEW_PENDING, 0)
    if sealed:  # the device request expired, the wait for an approval by hand goes on
        assert release.shown() == {"state": "refused", "reason": review.UNANSWERED, "at": None}
    facts(checkpoints)
    assert release.run(engine, writer, after=61)[:2] == ("refused", reason)
    assert writer.calls == []


def test_another_failing_criterion_is_refused_at_once(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    release.ordered(required)
    red_checks(checkpoints)
    state, reason, _attempts = release.run(Engine(refuse=("approvals_missing", "checks_not_green")), Writer())
    assert (state, reason) == ("refused", "approvals_missing")


def says(state: str, reason: str | None = None, approved: Any = (), no_access: Any = ()) -> tuple[int, Any]:
    return 200, {"state": state, "reason": reason, "approved": list(approved), "no_access": list(no_access)}


SETTLED = review.SETTLE.total_seconds() + 1


def test_the_hub_lets_one_write_happen_and_judges_from_its_own_facts(checkpoints: Checkpoints, required: int) -> None:
    """Rule E-93, points 3 and 8: one write, then none until facts read after it show that no review came of it. Red on
    the old state: the route did not exist, the executor read GitHub itself."""
    release = Release(checkpoints)
    envelope = release.ordered(required)
    assert release.ask(envelope) == says("write")
    assert release.ask(envelope) == says(
        "wait", "unconfirmed"
    )  # a lost answer to the question lets no second one through
    release.hub.clock.advance(SETTLED)
    assert release.ask(envelope) == says("wait", "unconfirmed")  # the facts are older than the write
    facts(checkpoints, approved=[102], no_access=[103])
    assert release.ask(envelope) == says("write", None, [102], [103])
    release.hub.clock.advance(5)
    facts(checkpoints, approved=[101, 102])  # read before the write settled, and they name the review already
    assert release.ask(envelope) == says("wait", "unconfirmed", [101, 102])
    assert release.answer(envelope, "given") == (200, {})
    assert release.ask(envelope) == (403, {"error": "forbidden"})


def test_the_hub_bounds_the_writes_of_a_request(checkpoints: Checkpoints, required: int) -> None:
    """Also an approval that comes late is still named; the release approved again counts anew."""
    release = Release(checkpoints)
    envelope = release.ordered(required)
    for _ in range(review.MAX_WRITES):
        assert release.ask(envelope) == says("write")
        assert release.ask(envelope) == says("wait", "unconfirmed")
        release.hub.clock.advance(SETTLED)
        facts(checkpoints)
    assert release.ask(envelope) == says("ended", "exhausted")
    facts(checkpoints, approved=[101])
    assert release.ask(envelope) == says("ended", "exhausted", [101])
    assert release.desk.rows("SELECT writes FROM hub.release_review") == [(review.MAX_WRITES,)]
    assert release.answer(envelope, "review_unreachable") == (200, {})
    assert release.run(Engine(refuse=MISSING), Writer())[:2] == ("refused", "review_unreachable")
    release.hub.clock.advance(1)
    facts(checkpoints)
    again = release.sealed()
    assert release.approve(again)[1]["state"] == "ordered"
    assert release.ask(again) == says("write")
    assert release.desk.rows("SELECT writes FROM hub.release_review") == [(1,)]


def _unseen(release: Release, why: str) -> None:
    """The hub does not know the facts of the release: too old, or no merge GitHub computed."""
    if why == "old":
        release.hub.clock.advance(181)
    else:
        facts(release.checkpoints, parents=None)


UNSEEN = pytest.mark.parametrize("why", ["old", "no merge"])


@UNSEEN
def test_missing_facts_of_the_release_are_waited_for(checkpoints: Checkpoints, required: int, why: str) -> None:
    """Red on the old state: the request ended `release_stale`, which nobody can approve again."""
    release = Release(checkpoints)
    envelope = release.ordered(required)
    _unseen(release, why)
    engine, writer = Engine(), Writer()
    assert release.run(engine, writer) == ("queued", policy.FACTS_PENDING, 0)
    assert release.answer(envelope, "given") == (200, {})
    github_facts(checkpoints)
    for _ in range(2):  # looked at, never assessed again, never written
        assert release.run(engine, writer, after=STEP) == ("queued", policy.FACTS_PENDING, 0)
    assert (len(engine.assessed), writer.calls) == (1, [])
    facts(checkpoints)
    assert release.run(engine, writer, after=STEP) == ("merged", None, 0)
    assert len(writer.calls) == 1


@UNSEEN
def test_facts_of_the_release_that_never_come_end_it_renewable(
    checkpoints: Checkpoints, required: int, why: str
) -> None:
    release = Release(checkpoints)
    release.ordered(required)
    _unseen(release, why)
    engine, writer = Engine(refuse=MISSING), Writer()
    assert release.run(engine, writer) == ("queued", policy.FACTS_PENDING, 0)
    release.hub.clock.advance(executor.REVIEW_WAIT_SECONDS)
    _unseen(release, why)
    assert release.run(engine, writer) == ("refused", review.FACTS_MISSING, 0)
    assert writer.calls == []
    facts(checkpoints)
    pull_facts(checkpoints, approvals=0)
    assert release.approve(release.sealed())[1]["state"] == "ordered"


@UNSEEN
@pytest.mark.parametrize(
    "moved", [{"main": "1" * 40}, {"head": "1" * 40}, {"tree": "1" * 40}, {"parents": ("1" * 40, HEAD)}]
)
def test_a_release_that_moved_while_its_facts_were_missing_is_stale(
    checkpoints: Checkpoints, required: int, why: str, moved: dict[str, Any]
) -> None:
    release = Release(checkpoints)
    release.ordered(required)
    _unseen(release, why)
    writer = Writer()
    assert release.run(Engine(), writer) == ("queued", policy.FACTS_PENDING, 0)
    github_facts(checkpoints)
    facts(checkpoints, **moved)
    assert release.run(Engine(), writer, after=STEP) == ("refused", "release_stale", 0)
    assert writer.calls == []


def _enqueued(release: Release, required: int) -> tuple[Engine, Writer]:
    """The release waits in GitHub's merge queue, and its next look is due."""
    assert release.answer(release.ordered(required), "given") == (200, {})
    engine, writer = Engine(), Writer(answer="enqueued")
    assert release.run(engine, writer) == ("queued", executor.ENQUEUED, 0)
    release.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    return engine, writer


@UNSEEN
def test_a_release_in_the_merge_queue_waits_for_its_missing_facts(
    checkpoints: Checkpoints, required: int, why: str
) -> None:
    """Red on the old state: it was taken out of the queue and ended `review_facts_missing` at once."""
    release = Release(checkpoints)
    engine, writer = _enqueued(release, required)
    _unseen(release, why)
    assert release.run(engine, writer) == ("queued", policy.FACTS_PENDING, 0)
    assert len(writer.dequeued) == 1
    assert release.desk.rows("SELECT enqueued_at FROM hub.merge_request") == [(None,)]
    github_facts(checkpoints)
    assert release.run(engine, writer, after=STEP) == ("queued", policy.FACTS_PENDING, 0)
    assert (len(engine.assessed), len(writer.calls)) == (1, 1)  # looked at, neither assessed nor written again
    facts(checkpoints)
    writer.answer = "merged"
    assert release.run(engine, writer, after=STEP) == ("merged", None, 0)
    assert len(writer.calls) == 2


def test_a_stale_release_whose_entry_is_gone_from_the_merge_queue_waits_for_the_hubs_facts(
    checkpoints: Checkpoints,
) -> None:
    """Review of #5035, to-do 248: the merge queue merged the release, which moves `main` and so makes the
    release stale, while GitHub's read of the pull request lags behind. The writer no longer finds the entry, so the
    request waits for the hub's facts. Red before: it ended `refused` with `release_stale` although it was merged."""
    release = Release(checkpoints)
    engine, writer = _enqueued(release, gate.REQUIRED)
    writer.gone = True
    facts(checkpoints, main="1" * 40)
    assert release.run(engine, writer) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    assert (len(writer.dequeued), len(writer.calls)) == (1, 1)


@UNSEEN
def test_a_release_in_the_merge_queue_ends_when_its_facts_never_come(
    checkpoints: Checkpoints, required: int, why: str
) -> None:
    release = Release(checkpoints)
    engine, writer = _enqueued(release, required)
    release.hub.clock.advance(executor.REVIEW_WAIT_SECONDS + executor.REVIEW_GRACE_SECONDS)
    _unseen(release, why)
    assert release.run(engine, writer) == ("refused", review.FACTS_MISSING, 0)
    assert (len(writer.dequeued), len(writer.calls)) == (1, 1)


@UNSEEN
def test_missing_facts_hold_no_request_another_reason_refuses(
    checkpoints: Checkpoints, required: int, why: str
) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    _unseen(release, why)
    assert release.answer(envelope, "review_no_access") == (200, {})
    assert release.run(Engine(refuse=MISSING), Writer()) == ("refused", "review_no_access", 0)
    assert release.approve(release.sealed())[0] == 409  # not without the facts
    release.hub.clock.advance(1)
    facts(checkpoints)
    assert release.approve(release.sealed())[1]["state"] == "ordered"
    red_checks(checkpoints)
    _unseen(release, why)
    release.desk.execute("UPDATE hub.merge_request SET policy_version = %s", VERSION)
    executor.run_pass(
        release.hub.pool, release.hub.clock, assessor=Engine(refuse=("checks_not_green",)), writer=Writer()
    )
    found = release.desk.rows("SELECT state, reason FROM hub.merge_request ORDER BY created_at DESC LIMIT 1")
    assert found == [("refused", "checks_not_green")]


def test_facts_read_too_early_do_not_show_that_a_write_failed(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    assert release.ask(envelope) == says("write")
    release.hub.clock.advance(review.SETTLE.total_seconds())
    facts(checkpoints)
    assert release.ask(envelope) == says("wait", "unconfirmed")
    release.hub.clock.advance(1)
    facts(checkpoints)
    assert release.ask(envelope) == says("write")


def test_missing_and_old_facts_let_nothing_be_written(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    release.hub.clock.advance(181)
    assert release.ask(envelope) == says("wait", "facts_missing")
    facts(checkpoints)
    release.desk.execute("UPDATE hub.release_fact SET approved_by = NULL")  # written by the previous hub code
    assert release.ask(envelope) == says("wait", "facts_missing")
    assert release.desk.rows("SELECT written_at FROM hub.release_review") == [(None,)]


@pytest.mark.parametrize(
    ("moved", "reason"),
    [
        ({"main": "1" * 40}, "stale_base"),
        ({"head": "1" * 40}, "stale_head"),
        ("UPDATE hub.core_pull SET head_sha = repeat('1', 40) WHERE number = 1830", "stale_head"),
        ("UPDATE hub.core_pull SET state = 'closed' WHERE number = 1830", "not_open"),
        ("UPDATE hub.core_pull SET base = 'develop' WHERE number = 1830", "not_open"),
    ],
)
def test_a_release_that_moved_gets_no_review(checkpoints: Checkpoints, required: int, moved: Any, reason: str) -> None:
    """Another head's approvals are not named either."""
    release = Release(checkpoints)
    envelope = release.ordered(required)
    if isinstance(moved, str):
        release.desk.execute(moved)
    else:
        facts(checkpoints, approved=[101], **moved)
    named = [101] if moved == {"main": "1" * 40} else []
    assert release.ask(envelope) == says("ended", reason, named)
    assert release.desk.rows("SELECT written_at FROM hub.release_review") == [(None,)]


def test_an_expired_release_gets_no_review(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    release.hub.clock.advance(text.parse(release.text).not_after.timestamp() - release.hub.clock().timestamp())
    release.desk.execute("UPDATE hub.device_request SET expires_at = %s", release.hub.clock() + timedelta(minutes=1))
    facts(checkpoints)
    assert release.ask(envelope) == says("ended", "expired")


def test_an_approval_given_again_waits_for_the_last_write(checkpoints: Checkpoints, required: int) -> None:
    """The first executor wrote and never told: the renewed request writes only once the facts show no review, and the
    replaced one writes nothing any more."""
    release = Release(checkpoints)
    first = release.ordered(required)
    assert release.ask(first) == says("write")
    release.desk.execute(
        "UPDATE hub.merge_request SET state = 'refused', reason = 'review_unreachable', ended_at = now()"
    )
    second = release.sealed()
    assert release.approve(second)[0] == 200
    assert release.ask(second) == says("wait", "unconfirmed")
    assert release.ask(first) in ((403, {"error": "forbidden"}), says("ended", "replaced"))
    release.hub.clock.advance(SETTLED)
    facts(checkpoints)
    assert release.ask(second) == says("write")


def test_a_write_for_another_release_text_of_the_same_commit_counts(checkpoints: Checkpoints, required: int) -> None:
    release = Release(checkpoints)
    assert release.ask(release.ordered(required)) == says("write")
    release.desk.execute("UPDATE hub.merge_request SET state = 'cancelled', ended_at = now()")
    release.text = release_text(release.hub.clock())
    release.seq, release.signed = release.target.propose(release.text)
    assert release.ask(release.ordered(required)) == says("wait", "unconfirmed")


def test_only_the_addressed_central_executor_asks(
    checkpoints: Checkpoints, required: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = Release(checkpoints)
    envelope = release.ordered(required)
    for device in _others(release):
        assert release.ask(envelope, device)[0] == 404
    with monkeypatch.context() as patched:
        patched.setattr(central_store, "is_executor", lambda *_arguments: False)
        assert release.ask(envelope)[0] == 404
    connect = release.sealed("github.connect")
    assert release.writer.browser.post("/v1/device-requests", json={"envelope": connect}).status_code == 200
    assert release.ask(connect) == (403, {"error": "forbidden"})
    assert release.desk.rows("SELECT written_at FROM hub.release_review") == [(None,)]


@pytest.mark.parametrize("given", [True, False])
def test_an_approval_at_the_very_end_has_its_grace_while_the_facts_are_rebuilt(
    checkpoints: Checkpoints, required: int, given: bool
) -> None:
    """Red on the old state: `facts_pending` ended the request `assessment_failed` at 30 minutes, although the approval
    given just before makes the reader build the facts anew, and that end could not be approved again."""
    release = Release(checkpoints)
    envelope = release.ordered(required)
    waits, unbuilt, writer = Engine(refuse=MISSING), Engine(refuse=(policy.FACTS_PENDING,)), Writer()
    assert release.run(waits, writer) == ("queued", policy.REVIEW_PENDING, 0)
    release.hub.clock.advance(executor.REVIEW_WAIT_SECONDS - 2)
    if given:
        release.desk.execute(
            "UPDATE hub.device_request SET expires_at = %s", release.hub.clock() + timedelta(minutes=1)
        )
        assert release.answer(envelope, "given") == (200, {})
    facts(checkpoints)
    release.hub.clock.advance(3)
    if given:
        github_facts(checkpoints, {})
        assert release.run(unbuilt, writer, after=STEP) == ("queued", policy.FACTS_PENDING, 0)
        release.hub.clock.advance(executor.REVIEW_GRACE_SECONDS)
        facts(checkpoints)
    assert release.run(unbuilt, writer, after=STEP) == ("refused", review.FACTS_MISSING, 0)
    pull_facts(checkpoints, approvals=0)
    assert release.approve(release.sealed())[1]["state"] == "ordered"  # the page offers it, `review.RENEWABLE`
    assert writer.calls == []


def test_a_repeated_approval_writes_nothing(checkpoints: Checkpoints, required: int) -> None:
    """The transaction of the repeat gets no transaction ID of PostgreSQL, so it wrote and locked no row. Red on the old
    state: it locked the release request, which is a write with a commit of its own."""
    release = Release(checkpoints)
    release.ordered(required)
    key = release.keys[-1]
    [(signature,)] = release.desk.rows(
        "SELECT signature FROM hub.release_approval WHERE credential_id = %s", key.credential
    )
    body = approvals.Approval(
        target=release.target.target,
        seq=release.seq,
        text=release.text,
        proposal_sig=release.signed,
        credential_id=key.credential_id,
        signature=signature,
        review=None,
    )
    hub = release.hub
    with hub.pool.connection() as connection, connection.transaction():
        answered = approvals.approve(
            connection,
            UUID(release.writer.id),
            UUID(str(checkpoints.scene.wg)),
            body,
            now=hub.clock(),
            rp=gate.relying_of(hub.config),
            root_key=hub.config.platform_root_key,
        )
        written = connection.execute("SELECT pg_catalog.pg_current_xact_id_if_assigned()::text").fetchone()
    assert answered.answer is not None
    assert (answered.answer["pull"], answered.answer["state"]) == (NUMBER, "ordered")
    assert written == (None,)
