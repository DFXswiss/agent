"""U-HUB-webhooks-core-pulls: a signed GitHub delivery of a listed core repository changes the hub's own pull request
state as soon as the relay hands it on (ADR-1137 section 3, ADR-1937 section 4.5: `POST /v1/github/webhooks` stores it,
the job `webhooks.relay` → `agent_hub.pulls.handoff`; `send` runs the relay's pass after each answer).

The hub verifies the delivery as ADR-798 says and stores it; the relay writes its feed row sealed and hands its
payload to the pull reader: the pull request's fields and its checks are written in the relay's transaction and the
reads it needs go into the dirty queue after that commit. A replay hands nothing over again, and a repository that is
no listed core repository changes nothing. The repository names are invented."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any
from uuid import UUID

import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, Pull, Repo
from agent_hub.pulls import handoff, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.covered import delivery
from agent_hub.pulls.queue import DirtyQueue, Key
from agent_hub.webhooks import deliveries, relay
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import (
    BOUND,
    bind,
    counts,
    create,
    create_app,
    of_installation,
    secret_of,
    send,
    stored,
)

HEAD = "a" * 40
ORG = "01a274bd-0000-7000-8000-0000000000cc"


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> DirtyQueue:
    found = DirtyQueue()
    monkeypatch.setattr(handoff, "QUEUE", found)
    monkeypatch.setattr(handoff, "THROTTLE", handoff.CheckThrottle())
    return found


def core(watch: Watch) -> UUID:
    with watch.hub.pool.connection() as connection, connection.transaction():
        entry = CoreRepo("Invented-Org/Core", None, ("develop", "main"), ())
        sync.write_list(connection, ORG, (entry,), MappingProxyType({}), watch.now())
    return UUID(str(watch.desk.rows("SELECT id FROM hub.core_repo WHERE full_name = 'invented-org/core'")[0][0]))


def repo(name: str = "Core") -> Repo:
    found = Repo("Invented-Org", name, 7, 70, "Organization", False, "main", None, 0)
    found.refs["refs/heads/feature"] = HEAD
    return found


def pull(**change: Any) -> Pull:
    values: dict[str, Any] = {
        "number": 12,
        "id": 1200,
        "title": "01a274bd - Add a thing",
        "body": None,
        "head": "feature",
        "base": "develop",
        "draft": False,
        "state": "open",
        "user": "octocat",
        "created": 1000,
    }
    return Pull(**{**values, **change})


def state(watch: Watch) -> list[tuple[Any, ...]]:
    return watch.desk.rows("SELECT number, title, draft, state, head_sha, ci, class, written_by FROM hub.core_pull")


def waiting(queue: DirtyQueue) -> list[tuple[Key, frozenset[str]]]:
    items = queue.take()
    for item in items:
        queue.done(item.key)
    return [(item.key, item.reasons) for item in items]


def test_a_signed_delivery_changes_the_stored_pull_request_at_once(watch: Watch, queue: DirtyQueue) -> None:
    repo_id = core(watch)
    hook = create(admin(watch), owner="Invented-Org", watch=watch)
    secret = secret_of(hook)
    assert "pull_request_review_comment" in hook["events"]

    first = gh.deliver("pull_request", gh.pull_request(repo(), pull(draft=True), "opened", 1000), secret)
    answer = send(watch, first)
    assert (answer.status_code, answer.json()["status"]) == (200, "stored")
    assert state(watch) == [(12, "01a274bd - Add a thing", True, "open", HEAD, "none", "draft", "delivery")]
    assert waiting(queue) == [(Key.pull(repo_id, 12), frozenset({"pull_request"}))]

    ready = gh.deliver("pull_request", gh.pull_request(repo(), pull(), "ready_for_review", 1100), secret)
    assert send(watch, ready).status_code == 200
    run = CheckRun(1, "test", HEAD, "completed", "failure")
    failed = gh.deliver("check_run", gh.check_run(repo(), run, "completed", 1200, [12]), secret)
    assert send(watch, failed).status_code == 200
    assert state(watch) == [(12, "01a274bd - Add a thing", False, "open", HEAD, "failure", "red", "delivery")]
    # a check reads no field of the pull request: the row keeps the payload's `seq`, its change row the check's
    seq = int(watch.desk.rows("SELECT delivery_seq FROM hub.core_pull")[0][0])
    newest = int(watch.desk.rows("SELECT max(seq) FROM hub.github_delivery")[0][0])
    assert seq < newest
    assert int(watch.desk.rows("SELECT max(delivery_seq) FROM hub.core_pull_change")[0][0]) == newest

    # the delivery itself stays sealed as ADR-798 keeps it
    assert [item[1:4] for item in stored(watch)] == [
        ("pull_request", "opened", "invented-org/core"),
        ("pull_request", "ready_for_review", "invented-org/core"),
        ("check_run", "completed", "invented-org/core"),
    ]

    # GitHub's redelivery is refused before the hand-off: nothing is written or queued again
    written, queued = watch.desk.rows("SELECT count(*) FROM hub.core_pull_change"), queue.stats()
    replay = send(watch, failed, checked=False)
    assert replay.status_code == 409
    assert queue.stats() == queued
    assert watch.desk.rows("SELECT count(*) FROM hub.core_pull_change") == written
    assert int(watch.desk.rows("SELECT delivery_seq FROM hub.core_pull")[0][0]) == seq


def test_an_app_hook_s_delivery_is_stored_and_fed_but_never_handed_to_the_pull_reader(
    watch: Watch, queue: DirtyQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2032 S2, the main session's decision on finding 1 of Review 1 of #2092: until S5 a delivery that came through
    an `app` hook - accepted on an organization's unverified binding - is stored and fed to the platform devices, but
    the relay never hands it to the pull reader, whose rows the members of the listing organization read; the skipped
    hand-off is counted and the relay moves on. The same delivery through the owner's own hook is handed on as
    before."""
    repo_id = core(watch)
    operator = admin(watch)
    owner_hook = create(operator, owner="Invented-Org", watch=watch)
    app_hook = create_app(operator)
    bind(watch, BOUND)
    opened = gh.pull_request(repo(), pull(), "opened", 1000)
    through_app = gh.deliver("pull_request", of_installation(opened, BOUND), secret_of(app_hook))
    answer = send(watch, through_app)
    assert (answer.status_code, answer.json()["status"]) == (200, "stored")
    assert [item[1:4] for item in stored(watch)] == [("pull_request", "opened", "invented-org/core")]
    assert state(watch) == []
    assert waiting(queue) == []
    assert watch.desk.rows("SELECT count(*) FROM hub.core_pull_change") == [(0,)]
    assert counts(watch)[("handoff_skipped", "app_hook")] == 1
    assert watch.desk.rows("SELECT seq FROM hub.github_delivery_relay") == watch.desk.rows(
        "SELECT max(seq) FROM hub.github_delivery_raw"
    )
    through_owner = gh.deliver("pull_request", gh.pull_request(repo(), pull(), "opened", 1000), secret_of(owner_hook))
    assert send(watch, through_owner).status_code == 200
    assert state(watch) == [(12, "01a274bd - Add a thing", False, "open", HEAD, "none", "waiting", "delivery")]
    assert waiting(queue) == [(Key.pull(repo_id, 12), frozenset({"pull_request"}))]
    assert counts(watch)[("handoff_skipped", "app_hook")] == 1
    # the one step S5 lifts: with `APP_HOOK_HANDOFF` on, an `app` hook's delivery is handed on like an owner hook's
    monkeypatch.setattr(relay, "APP_HOOK_HANDOFF", True)
    renamed = gh.pull_request(repo(), pull(title="01a274bd - Renamed"), "edited", 1100)
    handed = gh.deliver("pull_request", of_installation(renamed, BOUND), secret_of(app_hook))
    assert send(watch, handed).status_code == 200
    assert [row[1] for row in state(watch)] == ["01a274bd - Renamed"]
    assert counts(watch)[("handoff_skipped", "app_hook")] == 1


def test_every_event_of_the_reader_is_subscribed_and_queues_its_read(watch: Watch, queue: DirtyQueue) -> None:
    repo_id = core(watch)
    secret = secret_of(create(admin(watch), owner="Invented-Org", watch=watch))
    assert {"pull_request_review_comment", "pull_request_review", "issue_comment", "issues"} <= deliveries.EVENTS
    for event, payload in [
        ("pull_request_review_comment", gh.pull_request_review_comment(repo(), pull(), "created", 1000)),
        ("pull_request_review", gh.pull_request_review(repo(), pull(), "submitted", 1000)),
        ("issue_comment", gh.issue_comment(repo(), 12, "created", 1000)),
        ("issues", gh.issues(repo(), 3, "opened", 1000)),
    ]:
        assert send(watch, gh.deliver(event, payload, secret)).json()["status"] == "stored"
    assert sorted(waiting(queue)) == sorted(
        [
            (Key.pull(repo_id, 12), frozenset({"review", "comment"})),
            (Key.repo(repo_id), frozenset({"issues"})),
        ]
    )
    assert stored(watch)[0][1:6] == ("pull_request_review_comment", "created", "invented-org/core", HEAD, 12)


def test_a_delivery_whose_hand_off_fails_is_stored_and_counted(
    watch: Watch, queue: DirtyQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1168: a lone surrogate in a title, or any error of the hand-off, never answers 500 nor loses the
    delivery."""
    repo_id = core(watch)
    secret = secret_of(create(admin(watch), owner="Invented-Org", watch=watch))
    payload = gh.pull_request(repo(), pull(), "opened", 1000)
    payload["pull_request"]["title"] = "\ud800"
    answer = send(watch, gh.deliver("pull_request", payload, secret))
    assert (answer.status_code, answer.json()["status"]) == (200, "stored")
    assert state(watch) == []
    assert waiting(queue) == [(Key.pull(repo_id, 12), frozenset({"pull_request"}))]

    def broken(hand: handoff.Hand) -> list[handoff.Read]:
        raise ValueError("a defect of the hand-off")

    monkeypatch.setitem(handoff.HANDLERS, "issues", broken)
    answer = send(watch, gh.deliver("issues", gh.issues(repo(), 3, "opened", 1000), secret))
    assert (answer.status_code, answer.json()["status"]) == (200, "stored")
    assert [item[1] for item in stored(watch)] == ["pull_request", "issues"]
    counted = watch.desk.rows("SELECT outcome, reason, count FROM hub.github_delivery_count ORDER BY outcome, reason")
    assert [tuple(item) for item in counted] == [
        ("handoff_failed", "issues", 1),
        ("received", "issues", 1),
        ("received", "pull_request", 1),
    ]


def test_a_repository_that_is_no_core_repository_changes_nothing(watch: Watch, queue: DirtyQueue) -> None:
    core(watch)
    secret = secret_of(create(admin(watch), owner="Invented-Org", watch=watch))
    other = gh.deliver("pull_request", gh.pull_request(repo("Elsewhere"), pull(), "opened", 1000), secret)
    assert send(watch, other).json()["status"] == "stored"
    assert state(watch) == []
    assert queue.stats()["waiting"] == 0


def test_the_relay_hands_a_delivery_of_an_owner_s_hook_to_the_covered_repositories(
    watch: Watch, queue: DirtyQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4518: after the core repositories took theirs, the relay hands every delivery it feeds to the covered ones,
    with the payload and the feed's `seq`; one that came through an `app` hook is handed to neither."""
    handed: list[tuple[str, int]] = []
    monkeypatch.setattr(
        delivery,
        "from_delivery_safely",
        lambda connection, event, payload, seq, now: handed.append((payload["repository"]["full_name"], seq)),
    )
    operator = admin(watch)
    hook = create(operator, owner="Invented-Org", watch=watch)
    opened = gh.pull_request(repo("Tool"), pull(), "opened", 1000)
    assert send(watch, gh.deliver("pull_request", opened, secret_of(hook))).status_code == 200
    seq = int(watch.desk.rows("SELECT max(seq) FROM hub.github_delivery")[0][0])
    assert handed == [("Invented-Org/Tool", seq)]
    assert state(watch) == []
    assert waiting(queue) == []
    bind(watch, BOUND)
    through_app = of_installation(gh.pull_request(repo("Tool"), pull(), "edited", 1100), BOUND)
    assert send(watch, gh.deliver("pull_request", through_app, secret_of(create_app(operator)))).status_code == 200
    assert len(handed) == 1
