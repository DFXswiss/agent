"""U-HUB-personacts (ADR-3726, ADR-1821 section 16): a person whom GitHub lets merge the release pull request gives it
with the one approval, also with open checks and without a merge grant of the platform, through their own account; a
release merged on GitHub is rolled out by the approval given after the merge. The passkey, the device's proposal and its
mailbox stay as they are, and nobody without the right gets either.

Red on the old state: the three releases of 2026-12-28 - checks_unread, checks_missing, checks_running, draft - were
refused, and an approval after the merge was refused `not_open`, so production was rolled out by hand."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.deploy import targets as deploy_targets
from agent_hub.errors import HubError
from agent_hub.merging import executor, requests
from agent_hub.personacts import offers, settle, store
from agent_hub.personacts import release as personal
from agent_hub.personacts.store import KIND
from agent_hub.release import gate, overview
from agent_hub.release.text import parse
from tests.platform.hub.agents import production_support as own
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.credentials.support import Desk as Sealer
from tests.platform.hub.merging.support import Engine, Writer, freeze_path, grant, manage, repo_id
from tests.platform.hub.model_credentials.test_store import executor as central_executor
from tests.platform.hub.personacts.support import ACCOUNT, connect, mirrored, named, reason, right, worked_out
from tests.platform.hub.release.support import (
    HEAD,
    NUMBER,
    approve,
    check,
    configure_mailbox,
    enroll,
    facts,
    overview_row,
    path,
    pull_facts,
    red_checks,
    release_pull,
    release_text,
    scene_release,
    withdraw,
)
from tests.platform.hub.tasks.support import audit_rows

AGENT = "dfxswiss/agent"
MERGED = "e" * 40
OTHER = "1" * 40


class Release:
    """The scene's writer without a merge grant, their own account with `role` in the repository, the open release pull
    request, a proposed text and a central executor."""

    def __init__(self, checkpoints: Checkpoints, *, role: str | None = "admin", confirmed: bool = True) -> None:
        self.checkpoints = checkpoints
        scene_release(checkpoints)
        self.desk, self.hub = checkpoints.outbox.desk, checkpoints.outbox.hub
        self.writer = checkpoints.scene.writer
        self.sealer = Sealer(checkpoints.scene.world, checkpoints.outbox.fleet, checkpoints.scene)
        self.device = central_executor(self.sealer)
        self.desk.execute(
            "UPDATE hub.device SET features = %s WHERE id = %s", ["central.requests", KIND], self.device.id
        )
        mirrored(checkpoints, NUMBER, name=AGENT, head=HEAD, base="main")
        self.desk.execute("UPDATE hub.core_pull SET node_id = 'PR_release' WHERE repo_id = %s", repo_id(checkpoints))
        self.record = connect(self.sealer, self.writer)
        if role is not None:
            named(checkpoints, self.writer.id, confirmed=confirmed)
            right(checkpoints, role, name=AGENT)
        _mailbox, self.target = configure_mailbox(checkpoints)
        self.key = enroll(checkpoints, self.writer.id)
        self.text = release_text(self.hub.clock())
        self.seq, self.signed = self.target.propose(self.text)
        gate.relying(self.hub.config)

    def own(self, *, fresh: bool = True, **params: str) -> dict[str, Any]:
        """What the page offers the writer after the next pass of the jobs; without `fresh` as they left it. `params`
        asks for the overview in short or for one of its lists (`release.parts`)."""
        if fresh:
            worked_out(self.hub)
        asked = {"repo": "DFXswiss/agent", "number": NUMBER, **params}
        target = f"/v1/workgroups/{self.checkpoints.scene.wg}/release-overview"
        status, body = error(self.writer.browser.get(target, params=asked))
        assert status == 200, body
        return dict(body["own"])

    def sealed(self) -> Any:
        return self.sealer.request(self.writer, self.device, KIND)

    def approve(self, *over: str, rollout: bool = False, sealed: Any = None, **options: Any) -> tuple[int, Any]:
        """The approval with the person's act; `over` the conditions the person passes over."""
        act = {"passed_over": list(over), "request": None if rollout else sealed or self.sealed()}
        act = options.pop("given", act)
        return approve(
            self.checkpoints,
            self.writer,
            self.target,
            options.pop("key", self.key),
            self.text,
            seq=self.seq,
            proposal_sig=self.signed,
            act=act,
            **options,
        )

    def ordered(self, *over: str) -> str:
        envelope = self.sealed()
        status, body = self.approve(*over, sealed=envelope)
        assert (status, body["state"], body["merge_request"]["state"]) == (200, "ordered", "queued"), body
        return str(envelope["header"]["id"])

    def may(self, request: str) -> tuple[int, Any]:
        client = self.checkpoints.client(self.device)
        body = {"account_id": ACCOUNT, "record_sig": self.record["sig"]}
        return error(client.post(f"/v1/device/requests/{request}/person-act", json=body))

    def answer(self, request: str, outcome: str) -> None:
        client = self.checkpoints.client(self.device)
        assert client.get(f"/v1/device/requests/{request}").status_code == 200
        envelope = self.sealer.response(self.device, self.writer, request, KIND, final=True)
        body = {"envelope": envelope, "outcome": outcome}
        assert client.post(f"/v1/device/requests/{request}/responses", json=body).status_code == 200

    def merged_on_github(self, *, head: str = HEAD, sha: str | None = MERGED) -> None:
        """GitHub merged the pull request and the hub's reader and mirror keep it."""
        release_pull(self.checkpoints, state="merged", head=head)
        if sha is not None:
            mirrored(self.checkpoints, NUMBER, name=AGENT, head=head, base="main", merge_sha=sha)

    def settle(self, after: timedelta = timedelta()) -> tuple[Any, ...]:
        self.hub.clock.advance(after.total_seconds())
        settle.collect(_Context(self.hub))
        [row] = self.desk.rows(
            "SELECT state, reason, merge_sha FROM hub.merge_request ORDER BY created_at DESC LIMIT 1"
        )
        return tuple(row)

    def rows(self, table: str) -> int:
        return int(self.desk.rows(f"SELECT count(*) FROM hub.{table}")[0][0])

    def shown(self) -> Any:
        params = {"repo": "DFXswiss/agent", "number": NUMBER}
        return self.writer.browser.get(path(self.checkpoints), params=params).json()["requests"][0]


class _Context:
    def __init__(self, hub: Any) -> None:
        self.pool, self.clock = hub.pool, hub.clock


def _nothing_stored(release: Release) -> None:
    assert [release.rows(name) for name in ("release_request", "merge_request", "person_act", "device_request")] == [
        0,
        0,
        0,
        0,
    ]


# --- the open release ------------------------------------------------------------------------------------------------


def _unread(checkpoints: Checkpoints) -> None:
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET checks_read = false")


def _running(checkpoints: Checkpoints) -> None:
    pull_facts(checkpoints, gate="pending", checks="pending")


def _draft(checkpoints: Checkpoints) -> None:
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET draft = true")
    pull_facts(checkpoints, draft=True)


def _frozen(checkpoints: Checkpoints) -> None:
    manage(checkpoints)
    assert checkpoints.scene.admin.browser.put(freeze_path(checkpoints), json={"frozen": True}).status_code == 200


@pytest.mark.parametrize("lock", [_unread, _running, red_checks, _draft, _frozen])
def test_every_lock_of_the_page_is_a_condition_the_person_passes(checkpoints: Checkpoints, lock: Any) -> None:
    release = Release(checkpoints)
    lock(checkpoints)
    own = release.own()
    assert (own["act"], own["refusal"], own["right"]["role"]) == ("merge", None, "admin")
    assert own["node_id"] == "PR_release"
    assert own["conditions"], "the page names what holds the release"
    assert reason(release.approve())[2] == "conditions_changed"
    _nothing_stored(release)
    request = release.ordered(*own["conditions"])
    answer = release.may(request)[1]
    assert (answer["state"], answer["act"]["head_sha"], answer["act"]["method"]) == ("write", HEAD, "merge")


def test_only_a_request_for_the_first_conditions_gets_them_with_their_number(checkpoints: Checkpoints) -> None:
    """contracts/changes/LISTS-CONDITIONS.md. A client sends the conditions it read with the approval, so an answer it
    did not ask to shorten names them all: red while `limit` shortened them, for an open page of the version before then
    passed over checks its person never saw."""
    release = Release(checkpoints)
    red_checks(checkpoints)
    for n in range(12):
        check(checkpoints, f"red {n:02d}", "failure", id=100 + n)
    _draft(checkpoints)
    whole = release.own()
    count = len(whole["conditions"])
    assert count > 12
    assert "conditions_total" not in whole
    # the requests of the version before, on the page of the pull request, of the right and of the approval
    assert release.own(limit="10") == whole
    assert release.own(limit="1") == whole
    assert release.own(part="checks", limit="1") == whole
    short = release.own(limit="10", conditions="10")
    assert len(short["conditions"]) == 10
    assert short == {**whole, "conditions": whole["conditions"][:10], "conditions_total": count}
    # the draft comes first, so a reader of the shortest list still sees that the merge marks it ready
    assert release.own(limit="1", conditions="1")["conditions"] == ["draft"]
    # what names every condition says so with the number
    every = release.own(conditions="80")
    assert every == {**whole, "conditions_total": count}


@pytest.mark.parametrize("conditions", ["0", "81", "x", ""])
def test_a_number_of_conditions_out_of_bounds_is_refused(checkpoints: Checkpoints, conditions: str) -> None:
    release = Release(checkpoints)
    asked = {"repo": "DFXswiss/agent", "number": NUMBER, "conditions": conditions}
    target = f"/v1/workgroups/{checkpoints.scene.wg}/release-overview"
    status, body = error(release.writer.browser.get(target, params=asked, extensions={"contract": False}))
    assert (status, body["error"]) == (400, "request_invalid")


def test_the_number_of_conditions_is_kept_when_an_offer_is_stored(checkpoints: Checkpoints) -> None:
    """KONZEPT E-101, migration 20261229050500_condition_totals: the row holds the number, whatever a writer sends for
    it, and the page shows the row's number."""
    release = Release(checkpoints)
    unread = release.own(fresh=False, conditions="10")
    assert (unread["refusal"], unread["conditions"], unread["conditions_total"]) == ("facts_missing", [], 0)
    free = release.own(conditions="10")
    assert (free["refusal"], free["conditions"], free["conditions_total"]) == (None, [], 0)
    kept = "SELECT conditions_total FROM hub.release_own"
    assert release.desk.rows(kept) == [(0,)]
    _draft(checkpoints)
    count = len(release.own()["conditions"])
    assert count > 0
    assert release.desk.rows(kept) == [(count,)]
    sent = "UPDATE hub.release_own SET conditions_total = 99 RETURNING conditions_total"
    assert release.desk.rows(sent) == [(count,)]


def test_every_release_gets_its_offer_however_many_are_live(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: each pass took the same first releases, and the ones behind the limit never got an offer."""
    release = Release(checkpoints)
    monkeypatch.setattr(offers, "RELEASES", 1)
    for number, age in ((NUMBER + 1, timedelta()), (NUMBER + 2, timedelta(days=9)), (NUMBER + 3, timedelta(days=9))):
        release.desk.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
            " SELECT %s, org_id, repo_id, %s, title, author, draft, 'closed', base, head, head_sha, created_at, %s,"
            " class, counted, merge_ready, release, read_at, written_by FROM hub.core_pull WHERE number = %s",
            uuid4(),
            number,
            release.hub.clock() - age,
            NUMBER,
        )
    stored = "SELECT number FROM hub.release_own ORDER BY number"
    worked_out(release.hub)
    assert release.desk.rows(stored) == [(NUMBER,), (NUMBER + 1,), (NUMBER + 3,)]
    worked_out(release.hub)
    assert release.desk.rows(stored) == [(NUMBER,), (NUMBER + 1,), (NUMBER + 2,), (NUMBER + 3,)]


def test_the_offers_ask_the_rule_of_every_reader_of_a_deploy_target() -> None:
    """A target that ended with the agent that registered it is no target of a release (ADR-5312 section 3), for the
    job of the offers as for the act itself."""
    rule = deploy_targets.live("t")
    assert offers.TARGET_LIVE == rule
    assert rule in offers.LIVE
    assert rule in offers.UNANSWERED


def test_a_workgroup_whose_target_ended_with_its_agent_gets_no_offer(checkpoints: Checkpoints) -> None:
    """Red before: the job read every target that was not retired, so the workgroup kept an offer for a release it has
    no live target for."""
    release = Release(checkpoints)
    agent = stored_agent(release.hub, UUID(release.writer.id))
    release.desk.execute(
        "UPDATE hub.deploy_target SET made_by_agent = %s, made_by_gen = (SELECT gen FROM hub.agent WHERE id = %s)",
        agent.agent_id,
        agent.agent_id,
    )
    stored = "SELECT number FROM hub.release_own ORDER BY number"
    worked_out(release.hub)
    assert release.desk.rows(stored) == [(NUMBER,)]
    release.desk.execute("DELETE FROM hub.release_own")
    own.revoke(release.hub, release.writer.id, agent.agent_id)
    worked_out(release.hub)
    assert release.desk.rows(stored) == []


def test_the_release_is_merged_by_the_person_and_the_merge_executor_never_writes(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    red_checks(checkpoints)
    assert grant(checkpoints, release.writer.id, base="main", release=True)[0] == 200
    request = release.ordered(*release.own()["conditions"])
    writer = Writer()
    executor.run_pass(release.hub.pool, release.hub.clock, assessor=Engine(), writer=writer)
    assert writer.calls == []
    # the hub code before this act refuses a request without a grant, also of a person who holds one
    assert release.desk.rows("SELECT grant_id FROM hub.merge_request") == [(None,)]
    assert release.may(request)[1]["state"] == "write"
    release.answer(request, "done")
    assert release.settle()[0] == "queued"  # the executor's word merges nothing: the hub's facts do
    release.merged_on_github()
    assert release.settle() == ("merged", None, MERGED)
    shown = release.shown()
    assert (shown["state"], shown["merge_request"]["state"], shown["merge_request"]["merge_sha"]) == (
        "ordered",
        "merged",
        MERGED,
    )
    audited = release.desk.rows(
        "SELECT detail->>'event', detail->>'act', detail->>'outcome' FROM hub.audit WHERE action = 'pr.person_act'"
        " ORDER BY seq"
    )
    assert set(audited) == {("ordered", "merge", None), ("ended", "merge", "done")}


@pytest.mark.parametrize(("role", "refusal"), [("read", "right_missing"), (None, "account_unknown")])
def test_without_githubs_right_the_lock_stays(checkpoints: Checkpoints, role: str | None, refusal: str) -> None:
    release = Release(checkpoints, role=role)
    own = release.own()
    assert own["refusal"] == refusal
    assert reason(release.approve(*own["conditions"])) == (403, "forbidden", refusal)
    _nothing_stored(release)


def test_a_check_github_requires_is_a_condition_github_judges(checkpoints: Checkpoints) -> None:
    """A ruleset's bypass list names others than administrators, and the hub does not see it."""
    release = Release(checkpoints, role="triage")
    red_checks(checkpoints)
    overview_row(checkpoints, required=("platform / unit", "unit"))
    assert release.own()["refusal"] == "right_missing"
    assert reason(release.approve(*release.own()["conditions"]))[2] == "right_missing"
    right(checkpoints, "write", name=AGENT)
    own = release.own()
    assert (own["refusal"], "failed: platform / unit" in own["conditions"]) == (None, True), own
    assert release.may(release.ordered(*own["conditions"]))[1]["state"] == "write"


@pytest.mark.parametrize(
    ("change", "wanted"),
    [
        (lambda c: facts(c, parents=None), "github_unclear"),
        (lambda c: facts(c, head=OTHER), "facts_missing"),
        (lambda c: release_pull(c, state="closed"), "not_merged"),
    ],
)
def test_what_makes_the_text_wrong_stays_refused(checkpoints: Checkpoints, change: Any, wanted: str) -> None:
    release = Release(checkpoints)
    change(checkpoints)
    assert release.own()["refusal"] == wanted
    assert release.approve(*release.own()["conditions"])[0] == 409
    _nothing_stored(release)


def test_a_pull_request_the_hub_does_not_keep_is_not_open(checkpoints: Checkpoints) -> None:
    """The act's own judgement, behind the check of the text's facts."""
    release = Release(checkpoints)
    text = replace(parse(release.text), pull=NUMBER + 1)
    scope = store.Scope(UUID(release.writer.id), UUID(str(release.desk.org)), release.hub.clock())
    given = personal.Given((), {})
    with release.hub.pool.connection() as connection, pytest.raises(HubError) as refused:
        overview.admit_own(connection, scope, UUID(str(checkpoints.scene.wg)), text, given, merged=None)
    assert (refused.value.code, refused.value.detail) == ("conflict", {"reason": "not_open"})


def test_the_merge_of_a_draft_waits_for_its_node(checkpoints: Checkpoints) -> None:
    """The page says so before the approval refuses it."""
    release = Release(checkpoints)
    _draft(checkpoints)
    assert release.own()["refusal"] is None
    release.desk.execute("UPDATE hub.core_pull SET node_id = NULL")
    assert release.own()["refusal"] == "facts_missing"
    assert reason(release.approve(*release.own()["conditions"])) == (409, "conflict", "facts_missing")
    _nothing_stored(release)


def test_a_draft_is_named_while_the_checks_are_unread(checkpoints: Checkpoints) -> None:
    """The merge marks it ready, so the person confirms it, also when it became a draft after the order."""
    release = Release(checkpoints)
    _unread(checkpoints)
    request = release.ordered(*release.own()["conditions"])
    _draft(checkpoints)
    _unread(checkpoints)
    assert release.may(request)[1]["reason"] == "conditions_changed"
    own = release.own()["conditions"]
    assert {"draft", "checks_unread"} <= set(own)
    assert reason(release.approve("checks_unread"))[2] == "conditions_changed"


def test_the_approval_is_bound_to_the_account_the_page_named(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    given = {"passed_over": release.own()["conditions"], "request": release.sealed(), "account_id": 303}
    assert reason(release.approve(given=given)) == (409, "conflict", "account_changed")
    _nothing_stored(release)


def test_a_request_sent_before_is_never_taken_for_an_approval(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    envelope = release.sealed()
    over = release.own()["conditions"]
    assert release.approve(*over, sealed=envelope)[0] == 200
    release.desk.execute("UPDATE hub.merge_request SET state = 'cancelled', ended_at = now()")
    release.text = release_text(release.hub.clock())
    release.seq, release.signed = release.target.propose(release.text)
    assert release.approve(*over, sealed=envelope) == (409, {"error": "id_conflict"})
    assert release.rows("person_act") == 1


def test_the_passkey_stays_necessary(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    unlisted = enroll(checkpoints, release.writer.id, allowlisted=False)
    assert reason(release.approve(*release.own()["conditions"], key=unlisted))[2] == "key_not_allowlisted"
    foreign = release.key.approve(release_text(release.hub.clock()))
    assert release.approve(*release.own()["conditions"], signature=foreign)[0] == 401
    _nothing_stored(release)


def test_the_act_goes_with_neither_an_exception_nor_a_review(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    options: dict[str, Any] = {"extensions": {"contract": False}}
    assert release.approve(exception=["unit"], **options)[0] == 400
    assert release.approve(review=release.sealed(), **options)[0] == 400


def test_checks_that_move_never_ask_the_person_again(checkpoints: Checkpoints) -> None:
    """The page showed running checks; they fail before the passkey is given, and the merge goes on."""
    release = Release(checkpoints)
    _running(checkpoints)
    shown = release.own()["conditions"]
    red_checks(checkpoints)
    assert set(release.own()["conditions"]) - set(shown), "the checks stand differently now"
    request = release.ordered(*shown)
    assert release.may(request)[1]["state"] == "write"


def test_an_unread_assessment_and_the_checks_do_not_cover_each_others_rest(checkpoints: Checkpoints) -> None:
    """`checks_unread` stands for the reviews and the migrations too, so running checks do not cover it; and it covers
    the checks, but no other condition that comes to light."""
    release = Release(checkpoints)
    _running(checkpoints)
    running = release.own()["conditions"]
    _unread(checkpoints)
    assert reason(release.approve(*running))[2] == "conditions_changed"
    unread = release.own()["conditions"]
    assert unread == ["checks_unread"]
    release.desk.execute("UPDATE hub.core_pull_facts SET checks_read = true")
    _draft(checkpoints)
    assert reason(release.approve(*unread))[2] == "conditions_changed"
    _nothing_stored(release)


def test_a_cancel_waits_for_the_write_it_would_race(checkpoints: Checkpoints) -> None:
    """`held` keeps the merge request until the write is recorded, so no cancel ends it in between."""
    release = Release(checkpoints)
    release.ordered(*release.own()["conditions"])
    [(act, merge)] = release.desk.rows("SELECT person_act, id FROM hub.merge_request")
    scope = store.Scope(UUID(release.writer.id), UUID(str(release.desk.org)), release.hub.clock())
    lock = "SELECT 1 FROM hub.merge_request WHERE id = %s FOR UPDATE NOWAIT"
    with release.hub.pool.connection() as writing, release.hub.pool.connection() as cancelling:
        assert personal.held(writing, act, scope) is None
        with pytest.raises(psycopg.errors.LockNotAvailable):
            cancelling.execute(lock, (merge,))
        cancelling.rollback()


def test_a_check_that_fails_after_the_order_does_not_stop_the_write(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    request = release.ordered(*release.own()["conditions"])
    red_checks(checkpoints)
    assert release.may(request)[1]["state"] == "write"


def test_a_condition_that_came_up_ends_the_merge_before_the_write(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    request = release.ordered(*release.own()["conditions"])
    _frozen(checkpoints)
    assert release.may(request)[1]["reason"] == "conditions_changed"
    release.answer(request, "act_stale")
    assert release.settle() == ("refused", "act_stale", None)
    # the same text is approved again, with the conditions of now
    assert release.approve(*release.own()["conditions"], signature=release.key.approve(release.text))[0] == 200


@pytest.mark.parametrize(
    ("change", "wanted"),
    [
        (lambda r: facts(r.checkpoints, main=OTHER), "stale_base"),
        (lambda r: r.desk.execute("UPDATE hub.merge_request SET cancel_requested = true"), "cancelled"),
        (lambda r: r.desk.execute("UPDATE hub.merge_request SET state = 'cancelled', ended_at = now()"), "replaced"),
    ],
)
def test_a_release_that_moved_or_was_cancelled_is_not_written(
    checkpoints: Checkpoints, change: Any, wanted: str
) -> None:
    release = Release(checkpoints)
    request = release.ordered(*release.own()["conditions"])
    change(release)
    assert release.may(request)[1]["reason"] == wanted


def _retired(release: Release) -> None:
    release.desk.execute("UPDATE hub.deploy_target SET retired_at = now(), retired_by = created_by")


def _reads_only(release: Release) -> None:
    release.desk.execute("UPDATE hub.wg_access SET access = 'read' WHERE user_id = %s", release.writer.id)


@pytest.mark.parametrize(
    ("change", "wanted"),
    [
        (lambda r: withdraw(r.key), "release_unapproved"),
        (_retired, "release_untrusted"),
        (_reads_only, "rights_lost"),
    ],
)
def test_the_write_asks_for_the_approval_the_target_and_the_workgroup_again(
    checkpoints: Checkpoints, change: Any, wanted: str
) -> None:
    """What the merge executor checks before its own write holds here too: only the grant is not asked for."""
    release = Release(checkpoints)
    request = release.ordered(*release.own()["conditions"])
    change(release)
    assert release.may(request)[1]["reason"] == wanted
    assert release.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_an_expired_text_is_not_written(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    request = release.ordered(*release.own()["conditions"])
    release.desk.execute("UPDATE hub.device_request SET expires_at = %s", release.hub.clock() + timedelta(days=2))
    release.hub.clock.advance(timedelta(hours=13).total_seconds())
    facts(checkpoints)
    right(checkpoints, "admin", name=AGENT)
    assert release.may(request)[1]["reason"] == "expired"


@pytest.mark.parametrize(
    ("outcome", "after", "wanted"),
    [
        ("act_refused", timedelta(), ("refused", "act_refused", None)),
        ("act_unclear", timedelta(), ("queued", None, None)),
        ("act_unclear", settle.UNCLEAR, ("refused", "act_unclear", None)),
        ("done", settle.UNCLEAR, ("queued", None, None)),
        ("done", settle.CONFIRM, ("refused", "act_unconfirmed", None)),
        (None, settle.UNCLEAR, ("queued", None, None)),
        (None, store.ANSWER_WITHIN + settle.UNCLEAR, ("refused", "act_unanswered", None)),
    ],
)
def test_what_comes_of_the_merge(
    checkpoints: Checkpoints, outcome: str | None, after: timedelta, wanted: tuple[Any, ...]
) -> None:
    release = Release(checkpoints)
    request = release.ordered(*release.own()["conditions"])
    release.may(request)
    if outcome is not None:
        release.answer(request, outcome)
    assert release.settle(after) == wanted


def test_a_merge_the_facts_show_wins_over_a_lost_answer(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    request = release.ordered(*release.own()["conditions"])
    release.may(request)
    release.answer(request, "act_unclear")
    release.merged_on_github()
    assert release.settle() == ("merged", None, MERGED)


def _waiting(release: Release, *, stopped: bool) -> str:
    """A live request of the hub's executor for the release pull request that waits for the hub's facts after a
    refusal that may hide a merge (`merge_unconfirmed`), stopped by a cancel when `stopped` (`executor.WAITING`)."""
    ident = str(uuid4())
    release.desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
        " grant_id, idempotency_key, state, reason, cancel_requested, unconfirmed_at, created_at, updated_at)"
        " VALUES (%s, %s, %s, %s, %s, 'main', %s, 'user', %s, 'release', %s, %s, 'queued', 'merge_unconfirmed', %s,"
        " now(), now(), now())",
        ident,
        release.desk.org,
        release.desk.wg,
        AGENT,
        NUMBER,
        HEAD,
        release.writer.id,
        str(uuid4()),
        f"waiting-{ident}",
        stopped,
    )
    return ident


def _requests(release: Release) -> dict[str, tuple[Any, ...]]:
    found = release.desk.rows(
        "SELECT id::text, state, reason, person_act IS NOT NULL, merge_sha FROM hub.merge_request"
    )
    return {str(row[0]): tuple(row[1:]) for row in found}


def _in_place_of_stopped(release: Release) -> tuple[str, str, str]:
    """The person's own merge ordered in place of a request a cancel stopped while it waits for the hub's facts, and
    GitHub's refusal of the person's write: the stopped request, the person's request and the device request."""
    stopped = _waiting(release, stopped=True)
    request = release.ordered(*release.own()["conditions"])
    [mine] = set(_requests(release)) - {stopped}
    release.may(request)
    release.answer(request, "act_refused")
    return stopped, mine, request


def _marked(release: Release, ident: str) -> Any:
    """When the person's request began to wait for the facts of the merge it replaced (`unconfirmed_at`)."""
    return release.desk.rows("SELECT unconfirmed_at FROM hub.merge_request WHERE id = %s", ident)[0][0]


def test_the_persons_own_merge_ends_a_wait_a_cancel_stopped(checkpoints: Checkpoints) -> None:
    """Review 1 of #4445 at ef785eed (never stricter than GitHub): a merge request of the hub's executor waits for the
    hub's facts after a refusal that may hide a merge and the person stopped it; GitHub lets the person merge with
    their own account, so their approval ends the stopped request `cancelled` with the reason `superseded`, audited
    with the person, and orders their own merge in the same transaction instead of `409 duplicate`, marked as one that
    may hide the stopped request's merge. Red at ef785eed: `409 duplicate` for up to 10 minutes."""
    release = Release(checkpoints)
    stopped = _waiting(release, stopped=True)
    release.ordered(*release.own()["conditions"])
    found = _requests(release)
    assert found.pop(stopped) == ("cancelled", requests.SUPERSEDED, False, None)
    [(mine, shown)] = found.items()
    assert shown == ("queued", None, True, None)
    assert _marked(release, mine) is not None
    ended = [row for row in audit_rows(release.desk, requests.AUDIT) if str(row[2]) == stopped]
    assert [(str(row[1]), row[3]["event"], row[3]["state"], row[3]["reason"]) for row in ended] == [
        (str(release.writer.id), "cancelled", "cancelled", requests.SUPERSEDED)
    ]


def test_a_merge_of_the_stopped_request_whose_facts_come_after_githubs_refusal_ends_merged(
    checkpoints: Checkpoints,
) -> None:
    """Review 1 of #4445 at 3807646f: the stopped request's merge went through, so GitHub refuses the person's write
    (`act_refused`) before the hub's facts show that merge. The person's request waits for them up to `settle.UNCLEAR`
    after GitHub's answer and ends `merged` with that commit, so the merge is recorded on a request. Red at 3807646f:
    the refusal ended the request `refused` at once and the merge was recorded on no request."""
    release = Release(checkpoints)
    stopped, mine, _request = _in_place_of_stopped(release)
    release.settle()
    assert _requests(release)[mine] == ("queued", None, True, None)
    release.merged_on_github()  # the facts of the stopped request's merge arrive now
    release.settle(settle.UNCLEAR - timedelta(seconds=1))
    found = _requests(release)
    assert (found[mine], found[stopped][:2]) == (("merged", None, True, MERGED), ("cancelled", requests.SUPERSEDED))


def test_githubs_refusal_ends_the_request_that_replaced_a_stopped_one_after_the_wait(checkpoints: Checkpoints) -> None:
    """Without the facts of a merge the person's request ends `refused` with GitHub's reason once `settle.UNCLEAR`
    passed since GitHub's answer, never before."""
    release = Release(checkpoints)
    _stopped, mine, _request = _in_place_of_stopped(release)
    release.settle(settle.UNCLEAR - timedelta(seconds=1))
    assert _requests(release)[mine] == ("queued", None, True, None)
    release.settle(timedelta(seconds=1))
    assert _requests(release)[mine] == ("refused", "act_refused", True, None)
    assert release.desk.rows("SELECT blockers FROM hub.merge_request WHERE id = %s", mine) == [(["act_refused"],)]


def test_a_refusal_of_a_request_that_replaced_none_ends_it_at_once(checkpoints: Checkpoints) -> None:
    """Only a request in place of a stopped one waits: every other refusal of GitHub ends the request at once, as
    before (`test_what_comes_of_the_merge`)."""
    release = Release(checkpoints)
    request = release.ordered(*release.own()["conditions"])
    [mine] = _requests(release)
    assert _marked(release, mine) is None
    release.may(request)
    release.answer(request, "act_refused")
    release.settle()
    assert _requests(release)[mine] == ("refused", "act_refused", True, None)


def test_the_persons_next_own_merge_is_not_held_back_by_the_wait(checkpoints: Checkpoints) -> None:
    """The platform is never stricter than GitHub: while the person's request GitHub refused only waits for the facts
    of the merge it replaced, the person approves the same release again at once. That approval ends the waiting
    request `refused` with GitHub's reason, audited with the person, and orders the new merge in the same transaction,
    which carries the wait on: a merge of the stopped request whose facts come later still ends a request `merged`."""
    release = Release(checkpoints)
    _stopped, first, _request = _in_place_of_stopped(release)
    release.settle()
    assert _requests(release)[first] == ("queued", None, True, None)
    began = _marked(release, first)
    envelope, signature = release.sealed(), release.key.approve(release.text)
    status, body = release.approve(*release.own()["conditions"], sealed=envelope, signature=signature)
    assert (status, body["state"], body["merge_request"]["state"]) == (200, "ordered", "queued"), body
    found = _requests(release)
    assert found[first] == ("refused", "act_refused", True, None)
    again = str(body["merge_request"]["id"])
    assert (found[again], _marked(release, again)) == (("queued", None, True, None), began)
    ended = [row for row in audit_rows(release.desk, requests.AUDIT) if str(row[2]) == first]
    assert [(str(row[1]), row[3]["event"], row[3]["reason"]) for row in ended][-1] == (
        str(release.writer.id),
        "refused",
        "act_refused",
    )
    request = str(envelope["header"]["id"])
    release.may(request)
    release.answer(request, "act_refused")
    release.merged_on_github()
    release.settle()
    assert _requests(release)[again] == ("merged", None, True, MERGED)


def test_a_live_request_that_is_not_stopped_still_holds_the_pull_request(checkpoints: Checkpoints) -> None:
    """Only a request a cancel stopped while it waits for the hub's facts makes room for the person's own merge: one
    that waits without a cancel keeps the pull request (`409 duplicate`), and nothing of the approval is stored."""
    release = Release(checkpoints)
    waiting = _waiting(release, stopped=False)
    assert reason(release.approve(*release.own()["conditions"])) == (409, "conflict", "duplicate")
    assert _requests(release) == {waiting: ("queued", "merge_unconfirmed", False, None)}


def _stopped_in_place(release: Release, ident: str) -> None:
    """The request `ident` the approval ordered becomes the executor's request of that order which a cancel stopped
    while it waits for the hub's facts after a refusal that may hide a merge (`executor.WAITING`): linked to the
    release request, of no act of a person's own account but of a grant, as `_waiting` (`merge_request_check1`)."""
    release.desk.execute(
        "UPDATE hub.merge_request SET person_act = NULL, grant_id = %s, reason = 'merge_unconfirmed',"
        " cancel_requested = true, unconfirmed_at = now() WHERE id = %s",
        uuid7(),
        ident,
    )


def test_the_same_text_approved_again_replaces_its_own_stopped_request(checkpoints: Checkpoints) -> None:
    """Review 2 of #4445 at 3f45d4e5, finding 4 (never stricter than GitHub): the request the approval of a release text
    ordered waits for the hub's facts and the person stopped it. Approving the same text again in person, with the
    key that approved it and a new gesture of that key, ends the stopped request `cancelled` with `superseded` and
    orders the person's own merge in its place, marked as one that may hide the stopped request's merge. Nothing is
    loosened: the stored gesture given again orders nothing and is answered from the store, a gesture whose signature
    does not verify is refused, and a request that waits without a cancel still holds the pull request. Red at 3f45d4e5:
    `409 key_used` (and `request_ordered` for another key) before the replacement was reached."""
    release = Release(checkpoints)
    first = release.key.approve(release.text)
    status, body = release.approve(*release.own()["conditions"], signature=first)
    assert (status, body["state"]) == (200, "ordered"), body
    stopped = str(body["merge_request"]["id"])
    _stopped_in_place(release, stopped)
    # the stored gesture given again: answered from the store, nothing ordered
    status, again = release.approve(*release.own()["conditions"], signature=first)
    assert (status, str(again["merge_request"]["id"])) == (200, stopped)
    assert _requests(release)[stopped][:2] == ("queued", "merge_unconfirmed")
    # a signature over another text with the same key verifies for none
    forged = release.key.approve(release_text(release.hub.clock() + timedelta(minutes=1)))
    assert release.approve(*release.own()["conditions"], signature=forged)[0] != 200
    assert _requests(release)[stopped][:2] == ("queued", "merge_unconfirmed")
    status, body = release.approve(*release.own()["conditions"], signature=release.key.approve(release.text))
    assert (status, body["state"], body["merge_request"]["state"]) == (200, "ordered", "queued"), body
    mine = str(body["merge_request"]["id"])
    found = _requests(release)
    assert (found[stopped], found[mine]) == (
        ("cancelled", requests.SUPERSEDED, False, None),
        ("queued", None, True, None),
    )
    assert _marked(release, mine) is not None
    [(linked,)] = release.desk.rows("SELECT merge_request_id FROM hub.release_request")
    assert str(linked) == mine


def test_a_cancel_before_the_write_keeps_the_uncertainty_of_the_replaced_request(checkpoints: Checkpoints) -> None:
    """Review 2 of #4445 at 3f45d4e5, finding 3: the person's own merge took the place of a request a cancel stopped
    while it waits for the hub's facts, and the person cancels it before the act is written. The cancel only marks it
    (answered `queued` with the mark), the act is never written (`held`: `cancelled`), and the request ends `merged` by
    the facts of the stopped request's merge where they come within `settle.UNCLEAR`, else `cancelled` after it, never
    before. The person's next own merge replaces the marked request at once. Red at 3f45d4e5: the cancel ended the
    request `cancelled` at once, so a merge proven later was recorded on no request."""
    release = Release(checkpoints)
    _waiting(release, stopped=True)
    request = release.ordered(*release.own()["conditions"])
    [mine] = [ident for ident, row in _requests(release).items() if row[2]]
    cancel = f"/v1/workgroups/{checkpoints.scene.wg}/merge-requests/{mine}/cancel"
    status, body = error(release.writer.browser.post(cancel, json={}))
    assert (status, body["state"], body["cancel_requested"]) == (200, "queued", True), body
    assert release.may(request)[1]["reason"] == "cancelled"
    release.settle(settle.UNCLEAR - timedelta(seconds=1))
    assert _requests(release)[mine] == ("queued", None, True, None)
    release.merged_on_github()  # the facts of the stopped request's merge arrive now
    release.settle()
    assert _requests(release)[mine] == ("merged", None, True, MERGED)
    assert release.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_a_cancelled_replacement_ends_cancelled_after_the_wait_or_for_the_next_merge(checkpoints: Checkpoints) -> None:
    """The other two ends of the marked request of finding 3: without the facts `cancelled` once `settle.UNCLEAR`
    passed since its mark; and the person's next own merge ends it `cancelled` with `superseded` at once and carries
    its mark on, so the platform is never stricter than GitHub (the table of ADR-1660 section 4)."""
    release = Release(checkpoints)
    _waiting(release, stopped=True)
    release.ordered(*release.own()["conditions"])
    [mine] = [ident for ident, row in _requests(release).items() if row[2]]
    cancel = f"/v1/workgroups/{checkpoints.scene.wg}/merge-requests/{mine}/cancel"
    assert error(release.writer.browser.post(cancel, json={}))[0] == 200
    began = _marked(release, mine)
    envelope, signature = release.sealed(), release.key.approve(release.text)
    status, body = release.approve(*release.own()["conditions"], sealed=envelope, signature=signature)
    assert (status, body["state"], body["merge_request"]["state"]) == (200, "ordered", "queued"), body
    again = str(body["merge_request"]["id"])
    found = _requests(release)
    assert (found[mine][:2], found[again][:2], _marked(release, again)) == (
        ("cancelled", requests.SUPERSEDED),
        ("queued", None),
        began,
    )
    cancel = f"/v1/workgroups/{checkpoints.scene.wg}/merge-requests/{again}/cancel"
    assert error(release.writer.browser.post(cancel, json={}))[0] == 200
    waited = release.hub.clock() - began  # the mark carried on: the wait counts from the first one
    release.settle(settle.UNCLEAR - waited - timedelta(seconds=1))
    assert _requests(release)[again] == ("queued", None, True, None)
    release.settle(timedelta(seconds=1))
    assert _requests(release)[again] == ("cancelled", "cancelled", True, None)


def test_a_request_that_is_gone_counts_and_audits_nothing() -> None:
    now = datetime(2026, 12, 28, tzinfo=UTC)
    found = SimpleNamespace(fetchall=lambda: [(uuid4(), "act_refused", now, None, None, False)], fetchone=lambda: None)
    connection: Any = SimpleNamespace(execute=lambda _statement, _values: found)
    assert settle.settle(connection, now) == 0


# --- a release merged on GitHub --------------------------------------------------------------------------------------


@pytest.mark.parametrize("lock", [None, _unread, _running, _frozen])
def test_a_release_merged_on_github_is_rolled_out_by_the_approval(checkpoints: Checkpoints, lock: Any) -> None:
    release = Release(checkpoints)
    if lock is not None:
        lock(checkpoints)
    release.merged_on_github()
    own = release.own()
    assert (own["act"], own["refusal"], own["conditions"]) == ("rollout", None, ["merged_on_github"])
    status, body = release.approve("merged_on_github", rollout=True)
    assert (status, body["state"], body["merge_request"]["state"]) == (200, "ordered", "merged"), body
    assert body["merge_request"]["merge_sha"] == MERGED
    assert release.rows("device_request") == 0  # nothing is written on GitHub
    assert release.desk.rows("SELECT act, passed_over, outcome FROM hub.person_act") == [
        ("rollout", ["merged_on_github"], "done")
    ]
    events = "SELECT detail->>'event', detail->>'outcome' FROM hub.audit WHERE action = 'pr.person_act' ORDER BY seq"
    assert release.desk.rows(events) == [("ordered", None), ("ended", "done")]
    assert release.own()["refusal"] == "request_ordered"


def test_a_grant_of_main_needs_no_account_for_the_rollout(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints, role=None)
    release.merged_on_github()
    assert release.own()["refusal"] == "account_unknown"
    assert reason(release.approve("merged_on_github", rollout=True)) == (403, "forbidden", "account_unknown")
    assert grant(checkpoints, release.writer.id, base="main", release=True)[0] == 200
    assert release.own()["refusal"] is None
    assert release.approve("merged_on_github", rollout=True)[1]["merge_request"]["state"] == "merged"


def test_a_named_account_alone_rolls_nothing_out(checkpoints: Checkpoints) -> None:
    """Nothing on GitHub judges a rollout, so the account must be the one GitHub named for the present record."""
    release = Release(checkpoints, confirmed=False)
    release.merged_on_github()
    assert release.own()["refusal"] == "account_unconfirmed"
    assert reason(release.approve("merged_on_github", rollout=True)) == (403, "forbidden", "account_unconfirmed")
    _nothing_stored(release)


@pytest.mark.parametrize("again", [False, True], ids=["disconnected", "replaced"])
def test_a_removed_connection_rolls_nothing_out(checkpoints: Checkpoints, again: bool) -> None:
    """Red before: the proof stayed with the account's number after its connection was gone."""
    release = Release(checkpoints)
    release.merged_on_github()
    assert release.own()["refusal"] is None
    assert release.writer.browser.delete("/v1/me/credentials/github").status_code == 200
    if again:
        connect(release.sealer, release.writer)
    assert release.own()["refusal"] == "account_unconfirmed"
    assert reason(release.approve("merged_on_github", rollout=True)) == (403, "forbidden", "account_unconfirmed")
    _nothing_stored(release)


def _merged_after(release: Release, **change: Any) -> None:
    """The release merged on GitHub after facts that `change` differs from the text."""
    facts(release.checkpoints, **change)
    release.merged_on_github()


@pytest.mark.parametrize(
    ("change", "wanted"),
    [
        (lambda r: None, "not_merged"),
        (lambda r: r.merged_on_github(head=OTHER), "stale_head"),
        (lambda r: r.merged_on_github(sha=None), "facts_missing"),
        (lambda r: _merged_after(r, parents=(OTHER, HEAD)), "stale_tree"),
        (lambda r: _merged_after(r, tree=OTHER), "stale_tree"),
    ],
)
def test_only_exactly_the_release_of_the_text_is_rolled_out(checkpoints: Checkpoints, change: Any, wanted: str) -> None:
    release = Release(checkpoints)
    change(release)
    assert reason(release.approve("merged_on_github", rollout=True)) == (409, "conflict", wanted)
    assert release.rows("merge_request") == 0


def test_an_expired_text_rolls_nothing_out(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    release.text = release_text(release.hub.clock(), hours=1)
    release.seq, release.signed = release.target.propose(release.text)
    release.merged_on_github()
    release.hub.clock.advance(timedelta(hours=2).total_seconds())
    right(checkpoints, "admin", name=AGENT)
    assert reason(release.approve("merged_on_github", rollout=True))[2] == "expired"


def test_the_rollout_names_that_the_platform_did_not_merge(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    release.merged_on_github()
    status, body = release.approve(rollout=True)
    assert (status, body["detail"]) == (
        409,
        {"reason": "conditions_changed", "open_conditions": ["merged_on_github"]},
    )


def test_a_merge_on_github_while_the_platforms_merge_was_refused_is_rolled_out(checkpoints: Checkpoints) -> None:
    """The approval of the platform's own merge ended refused; the person then merged on GitHub."""
    release = Release(checkpoints)
    request = release.ordered(*release.own()["conditions"])
    release.may(request)
    release.answer(request, "act_refused")
    assert release.settle()[0] == "refused"
    release.merged_on_github()
    signature = release.key.approve(release.text)
    status, body = release.approve("merged_on_github", rollout=True, signature=signature)
    assert (status, body["merge_request"]["state"], body["own_act"]) == (200, "merged", True), body


def test_a_merge_on_github_after_a_cancelled_order_is_rolled_out(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    release.ordered(*release.own()["conditions"])
    release.desk.execute("UPDATE hub.merge_request SET state = 'cancelled', ended_at = now()")
    release.merged_on_github()
    signature = release.key.approve(release.text)
    status, body = release.approve("merged_on_github", rollout=True, signature=signature)
    assert (status, body["merge_request"]["state"]) == (200, "merged"), body


def test_an_open_release_is_not_rolled_out_by_a_plain_approval_after_the_merge(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    assert grant(checkpoints, release.writer.id, base="main", release=True)[0] == 200
    release.merged_on_github()
    answer = approve(
        checkpoints,
        release.writer,
        release.target,
        release.key,
        release.text,
        seq=release.seq,
        proposal_sig=release.signed,
    )
    assert reason(answer) == (409, "conflict", "not_open")


def test_the_page_of_a_release_without_a_task_names_the_act(checkpoints: Checkpoints) -> None:
    """The scene links no task to the release pull request: the section does not depend on one."""
    release = Release(checkpoints)
    assert release.rows("core_pull_task") == 0
    assert release.own()["act"] == "merge"


def test_the_page_names_the_workgroup_the_release_is_approved_in(checkpoints: Checkpoints) -> None:
    """Without a merge grant and a linked task: the workgroup of the bound target, for who may write in it."""
    release = Release(checkpoints)
    scene = checkpoints.scene

    def place(person: Any) -> Any:
        worked_out(release.hub)
        params = {"repo": "DFXswiss/agent", "number": NUMBER}
        status, body = error(person.browser.get(f"/v1/orgs/{scene.org}/person-acts", params=params))
        assert status == 200, body
        assert {item["act"]: item["refusal"] for item in body["acts"]}["merge"] == "release_approval_required"
        return body["release_wg"]

    assert place(release.writer) == str(scene.wg)
    assert place(scene.reader) is None
    # any other branch into `main` keeps the refusal and has nowhere to be approved
    release.desk.execute("UPDATE hub.core_pull SET head = 'hotfix' WHERE number = %s", NUMBER)
    assert place(release.writer) is None
    release.desk.execute("UPDATE hub.core_pull SET head = 'staging' WHERE number = %s", NUMBER)
    assert place(release.writer) == str(scene.wg)
    # so does the release branch into another branch of that name in capitals
    release.desk.execute("UPDATE hub.core_pull SET base = 'MAIN' WHERE number = %s", NUMBER)
    assert place(release.writer) is None
    release.desk.execute("UPDATE hub.core_pull SET base = 'main' WHERE number = %s", NUMBER)
    assert place(release.writer) == str(scene.wg)
    # so does a fork's branch of that name
    fork = "UPDATE hub.core_pull_facts SET facts = jsonb_set(facts, '{fork}', %s::jsonb) WHERE number = %s"
    release.desk.execute(fork, "true", NUMBER)
    assert place(release.writer) is None
    release.desk.execute(fork, "false", NUMBER)
    assert place(release.writer) == str(scene.wg)
    release.desk.execute("UPDATE hub.deploy_target SET retired_at = now(), retired_by = created_by")
    assert place(release.writer) is None
