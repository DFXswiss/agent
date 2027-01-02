"""U-HUB-merging (#4601): the executor writes a merge only on exactly the kept facts it was assessed on, while they
still decide and stand on the head the hub keeps of the base (`executor._facts_moved`, `hubfacts.at_tip`).

GitHub's write pins the head of a pull request, not its base, so a push to the base between the assessment and the
write would otherwise merge a head that passed under an older definition of the checks. The decision engine and the
writer are the fakes of `support`; the facts, the pull request and the branch are rows of a real PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import light
from agent_hub.merging import executor, policy, requests
from agent_hub.release import gate, trust
from agent_hub.release import review as release_review
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import HEAD, Engine, Writer, repo_id, set_pull
from tests.platform.hub.merging.test_executor import queued, run, running, state
from tests.platform.hub.release.support import NUMBER as RELEASE
from tests.platform.hub.release.support import facts as release_facts
from tests.platform.hub.release.support import github_facts
from tests.platform.hub.release.test_release_review import Release
from tests.platform.hub.tasks.support import audit_rows

NUMBER = 61
TIP, MOVED = "1" * 40, "2" * 40
"""The head of `develop` the facts were judged at, and the one after a push."""
WAITING = ("queued", policy.FACTS_PENDING, 0, None)
MERGED = ("merged", None, 0, "c" * 40)


@pytest.fixture(autouse=True)
def platform(monkeypatch: pytest.MonkeyPatch) -> None:
    """The platform runs the light checks of the scene's repository, so its facts name the tip they were judged at."""
    monkeypatch.setattr(light, "platform_runs", lambda _repo: True)


@dataclass
class Judging(Engine):
    """The fake decision engine that names the generation of the kept facts it judged, as `mergepolicy.engine` does;
    `during` acts after it read them."""

    scene: Any = None

    def assess(self, request: policy.Pinned) -> policy.Assessment:
        rows = self.scene.outbox.desk.rows(
            "SELECT built_at, source_read_at FROM hub.core_pull_facts WHERE number = %s", request.number
        )
        found = super().assess(request)
        return replace(found, generation=(rows[0][0], rows[0][1]) if rows else None)


@dataclass
class Sending(Writer):
    """A writer that fetches its token first (`during`) and calls the request's check right before it sends, as
    `github_writer.AppWriter._call` does; `sent` the merges it sent."""

    sent: list[str] = field(default_factory=list)

    def merge(self, request: policy.Pinned, method: str) -> policy.Written:
        self.calls.append((request.id, request.head_sha, method))
        if self.during is not None:
            self.during()
        assert request.check is not None
        request.check()
        self.sent.append(request.id)
        return policy.Written("merged", merge_sha="c" * 40)


def tip(checkpoints: Checkpoints, sha: str) -> None:
    """The head the hub keeps of `develop`."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)"
        " VALUES (gen_random_uuid(), %s, %s, 'develop', now(), %s)"
        " ON CONFLICT (repo_id, name) DO UPDATE SET head_sha = EXCLUDED.head_sha",
        str(desk.org),
        repo_id(checkpoints),
        sha,
    )


def judged(checkpoints: Checkpoints, sha: str | None = TIP) -> None:
    """A build of the pull request's head begun and kept now, whose aggregate was judged at `sha`."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    facts = {checks.ROWS: "success", hubfacts.EVIDENCE_CHECK: hubfacts.EVIDENCE_VERSION, hubfacts.BASE_TIP: sha}
    facts["rules_files"] = "none"
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, %s) ON CONFLICT (repo_id, number) DO UPDATE"
        " SET facts = EXCLUDED.facts, built_at = EXCLUDED.built_at, source_read_at = EXCLUDED.source_read_at",
        repo_id(checkpoints),
        NUMBER,
        str(desk.org),
        HEAD,
        Jsonb(facts),
        now,
        now,
    )


def scened(checkpoints: Checkpoints, engine: Judging | None = None) -> tuple[Judging, str]:
    """A queued request whose head has fresh facts, judged at the head the hub keeps of `develop`."""
    made = engine or Judging()
    made.scene = checkpoints
    ident = queued(checkpoints, NUMBER, made, checkpoints.outbox.hub.clock() - timedelta(minutes=1))
    tip(checkpoints, TIP)
    judged(checkpoints)
    return made, ident


def outdated(checkpoints: Checkpoints) -> None:
    """A push to the base arrived: the hand-off moved `changed_at` beyond the build (`handoff.OUTDATED`)."""
    set_pull(checkpoints, NUMBER, changed_at=checkpoints.outbox.hub.clock() + timedelta(seconds=1))


def built_anew(checkpoints: Checkpoints, number: int = NUMBER) -> None:
    """Another build is kept: what it judged is not what the request was assessed on."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts SET built_at = built_at + interval '1 second' WHERE number = %s", number
    )


def moved_tip(checkpoints: Checkpoints) -> None:
    """The reader found the base at another head than the facts were judged at."""
    tip(checkpoints, MOVED)


RACES = pytest.mark.parametrize("race", [outdated, built_anew, moved_tip])


def again(checkpoints: Checkpoints, engine: Engine, writer: Writer) -> None:
    checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)


@RACES
def test_a_push_between_the_assessment_and_the_write_merges_nothing(
    checkpoints: Checkpoints, race: Callable[[Checkpoints], None]
) -> None:
    """The race of #4601: `assess` read green facts, then the push came. Before, the second check asked everything but
    the facts, and the head merged under the definition before the push. Now it waits without an attempt and merges
    once, on the build that judged it at the new tip."""
    engine, ident = scened(checkpoints)
    engine.during = lambda: race(checkpoints)
    writer = Writer()
    run(checkpoints, engine, writer)
    assert writer.calls == []
    assert state(checkpoints, ident) == WAITING
    engine.during = None
    checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    tip(checkpoints, MOVED)
    judged(checkpoints, MOVED)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == MERGED
    assert writer.calls == [(ident, HEAD, "squash")]
    events = [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT)]
    assert events == ["queued", "claimed", "requeued", "claimed", "merged"]


@RACES
def test_a_push_while_the_writer_fetches_its_token_sends_nothing(
    checkpoints: Checkpoints, race: Callable[[Checkpoints], None]
) -> None:
    """The writer asks once more right before every send (`executor._proof`): the token may take seconds."""
    engine, ident = scened(checkpoints)
    writer = Sending(during=lambda: race(checkpoints))
    run(checkpoints, engine, writer)
    assert (len(writer.calls), writer.sent) == (1, [])
    assert state(checkpoints, ident) == WAITING


def test_a_push_that_restores_a_workflow_holds_a_merge_outside_the_platform_s_repositories(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The facts left out a run of a workflow the base had deleted, so they name the tip (ADR-695, addendum of
    2026-12-31). Red before: where the platform runs no light checks no tip was compared, so a push that brought the
    workflow back while the merge state was not current left them decidable until they aged."""
    monkeypatch.setattr(light, "platform_runs", lambda _repo: False)
    engine, ident = scened(checkpoints)
    tip(checkpoints, MOVED)
    writer = Sending()
    run(checkpoints, engine, writer)
    assert writer.calls == []
    assert state(checkpoints, ident)[0] == "queued"
    judged(checkpoints, MOVED)
    again(checkpoints, engine, writer)
    assert writer.sent == [ident]
    assert state(checkpoints, ident) == MERGED


def test_unchanged_facts_are_sent_once(checkpoints: Checkpoints) -> None:
    engine, ident = scened(checkpoints)
    writer = Sending()
    run(checkpoints, engine, writer)
    assert writer.sent == [ident]
    assert state(checkpoints, ident) == MERGED


def test_a_head_that_moves_while_the_writer_fetches_its_token_ends_the_request(checkpoints: Checkpoints) -> None:
    engine, ident = scened(checkpoints)
    writer = Sending(during=lambda: set_pull(checkpoints, NUMBER, head_sha="f" * 40))
    run(checkpoints, engine, writer)
    assert writer.sent == []
    assert state(checkpoints, ident) == WAITING
    again(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "stale_head")


def test_a_claim_taken_over_before_the_send_is_left_alone(checkpoints: Checkpoints) -> None:
    engine, ident = scened(checkpoints)

    def lost() -> None:
        outdated(checkpoints)
        running(checkpoints, ident, timedelta(hours=1))

    writer = Sending(during=lost)
    run(checkpoints, engine, writer)
    assert writer.sent == []
    assert state(checkpoints, ident) == ("running", None, 0, None)


def test_a_lost_claim_alone_stops_the_send(checkpoints: Checkpoints) -> None:
    """Follow-up of #5562: everything the write rests on still holds, only another claim runs the request now. The
    check right before the send stops it, and neither the new claim nor the time of its last write changes."""
    engine, ident = scened(checkpoints)
    desk = checkpoints.outbox.desk
    columns = "state, claim_id, lease_until, written_at, updated_at"
    taken: list[Any] = []

    def lost() -> None:
        running(checkpoints, ident, timedelta(hours=1))
        desk.execute("UPDATE hub.merge_request SET written_at = NULL WHERE id = %s", ident)
        taken.extend(desk.rows(f"SELECT {columns} FROM hub.merge_request WHERE id = %s", ident))

    writer = Sending(during=lost)
    run(checkpoints, engine, writer)
    assert (len(writer.calls), writer.sent) == (1, [])
    assert desk.rows(f"SELECT {columns} FROM hub.merge_request WHERE id = %s", ident) == taken


def test_facts_of_another_tip_than_the_hub_keeps_wait_until_both_agree(checkpoints: Checkpoints) -> None:
    """A lost or a late delivery: the reader's read of the branch knows the new tip and the facts still name the one
    before. The request is assessed once, then only looked at, and merges as soon as a build names the kept tip."""
    engine, ident = scened(checkpoints)
    tip(checkpoints, MOVED)
    writer = Writer()
    run(checkpoints, engine, writer)
    for _ in range(3):
        again(checkpoints, engine, writer)
    assert state(checkpoints, ident) == WAITING
    assert engine.assessed == [ident]
    judged(checkpoints, MOVED)
    again(checkpoints, engine, writer)
    assert state(checkpoints, ident) == MERGED


def test_a_base_the_hub_does_not_list_compares_no_tip(checkpoints: Checkpoints) -> None:
    """The hub keeps no head of it: its facts end with a delivered push, a merge of the hub and their age."""
    engine, ident = scened(checkpoints)
    tip(checkpoints, MOVED)
    checkpoints.outbox.desk.execute("UPDATE hub.core_branch SET unlisted_at = now() WHERE name = 'develop'")
    run(checkpoints, engine, Writer())
    assert state(checkpoints, ident) == MERGED


def test_facts_that_keep_moving_hold_no_request_for_ever(checkpoints: Checkpoints) -> None:
    """Beyond `FACTS_WAIT_SECONDS` from its creation the request ends as one whose facts never came."""
    engine, ident = scened(checkpoints)
    desk = checkpoints.outbox.desk
    long_ago = checkpoints.outbox.hub.clock() - timedelta(seconds=executor.FACTS_WAIT_SECONDS + 1)
    desk.execute("UPDATE hub.merge_request SET created_at = %s WHERE id = %s", long_ago, ident)
    engine.during = lambda: outdated(checkpoints)
    writer = Writer()
    run(checkpoints, engine, writer)
    assert writer.calls == []
    assert state(checkpoints, ident)[:3] == ("refused", "assessment_failed", 0)
    [(blockers,)] = desk.rows("SELECT blockers FROM hub.merge_request WHERE id = %s", ident)
    assert list(blockers) == [policy.FACTS_PENDING]


@pytest.fixture
def release(checkpoints: Checkpoints, platform: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[Release]:
    """An ordered release whose GitHub approval was given. The platform runs no light checks here, so the facts of the
    release suites name no tip; the trust and the relying party are forgotten again, as the release suites do."""
    monkeypatch.setattr(light, "platform_runs", lambda _repo: False)
    found = Release(checkpoints)
    assert found.answer(found.ordered(gate.REQUIRED), "given") == (200, {})
    yield found
    gate.forget()
    trust.install(None)


def released(release: Release, writer: Sending, race: Callable[[], None] | None, *, at: str, after: float) -> Any:
    """What a pass `after` seconds makes of the release on fresh facts; `race` runs `at` the assessment, after it read
    them, or while the writer fetches its token."""
    release.hub.clock.advance(after)
    release_facts(release.checkpoints)
    github_facts(release.checkpoints)
    engine = Judging(scene=release.checkpoints, during=race if at == "assessment" else None)
    writer.during = race if at == "token" else None
    found = release.run(engine, writer, after=executor.FACTS_RECHECK_SECONDS + 1)
    assert len(engine.assessed) == 1
    return found


@pytest.mark.parametrize("at", ["assessment", "token"])
def test_a_release_whose_facts_keep_moving_ends_as_one_without_them(release: Release, at: str) -> None:
    """Within the limit of its GitHub approval it waits like every other request; beyond it the reason is that of the
    release's own wait (`executor._release_held`), not a feature's `assessment_failed`."""
    writer = Sending()
    limit = executor.REVIEW_WAIT_SECONDS + executor.REVIEW_GRACE_SECONDS

    def race() -> None:
        built_anew(release.checkpoints, RELEASE)

    assert released(release, writer, race, at=at, after=0) == ("queued", policy.FACTS_PENDING, 0)
    assert released(release, writer, race, at=at, after=limit) == ("refused", release_review.FACTS_MISSING, 0)
    assert writer.sent == []


def test_a_release_whose_facts_stay_is_sent_once(release: Release) -> None:
    writer = Sending()
    assert released(release, writer, None, at="assessment", after=0) == ("merged", None, 0)
    assert len(writer.sent) == 1


def test_an_assessment_that_names_no_generation_asks_nothing_more() -> None:
    """An assessor of another form (the shipped one, a pull request the hub does not keep) is taken as before."""
    assert not executor._facts_moved(None, (), None, None)  # type: ignore[arg-type]
