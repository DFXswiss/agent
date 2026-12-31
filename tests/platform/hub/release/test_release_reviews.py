"""U-HUB-release (docs/platform/pull-request-records.md, "How a release is recorded"): the release review and the
security review a person starts on the page of a release pull request `staging` -> `main` -
`GET /v1/orgs/{org}/release-reviews` and `release_review` of `POST /v1/tasks` (`agent_hub.release.review_page`).

Every state of a review, what the next one reviews, who may start one and who may not, that two clicks, two persons or
a repeated request start one alone, how an aborted, failed or resting review ends and is replaced, and that nobody puts
words into a running one. Which comments give a result: `tests/platform/hub/operations/test_release_records.py`; the
terminal of a running review: `tests/platform/hub/stream/test_terminal_tunnel.py`.

Red on the old state: the hub knows neither the route nor the field."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.db.pool import transaction
from agent_hub.features import Switches
from agent_hub.handling import settings as handling_settings
from agent_hub.release import review_close, review_page, review_runs
from agent_hub.release.jobs import JOBS
from agent_hub.sessions.effects import Effects
from tests.platform.hub.agents.support import agent_client, revoke_after_gate
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.merging.support import (
    REPO,
    grant,
    grants_path,
    hosted_client,
    local_client,
    repo_id,
    session_client,
    set_pull,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.release.support import BASE, HEAD, NUMBER, Device, release_pull, trusted
from tests.platform.hub.scheduler_hold import held
from tests.platform.hub.tasks.support import audit_rows

RELEASE, SECURITY = "release_review", "security_review"
NEXT, LATER = "9" * 40, "8" * 40
"""The heads the release pull request moves to."""
SECOND = NUMBER + 1
"""Another release pull request of the same head."""
MOVED = "7" * 40
"""The tip `main` moves to."""
RECORDS_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS_RELEASE})
FORBIDDEN = {"error": "forbidden", "detail": {"reason": "no_grant"}}
MINUTE = 60.0


def conflict(reason: str) -> tuple[int, Any]:
    return 409, {"error": "conflict", "detail": {"reason": reason}}


@dataclass
class Page:
    """The page of the open release pull request `NUMBER` at `HEAD` onto `BASE`, and the reviews started on it."""

    checkpoints: Checkpoints

    @classmethod
    def opened(cls, checkpoints: Checkpoints, *, granted: bool = True) -> Page:
        """`granted`: the scene's writer has a live release grant of the repository into `main`."""
        page = cls(checkpoints)
        release_pull(checkpoints)
        page.branch("main", BASE)
        page.branch("staging", HEAD)
        if granted:
            page.grant(checkpoints.scene.writer)
        return page

    @property
    def desk(self) -> Any:
        return self.checkpoints.outbox.desk

    @property
    def writer(self) -> Actor:
        return cast(Actor, self.checkpoints.scene.writer)

    @property
    def ops(self) -> Ops:
        return Ops(self.checkpoints.outbox, self.checkpoints.outbox.fleet)

    def grant(self, person: Actor) -> str:
        status, made = grant(self.checkpoints, person.id, base="main", release=True)
        assert status == 200, made
        return str(made["id"])

    def branch(self, name: str, sha: str) -> None:
        """The tip of a branch of the repository as the reader keeps it."""
        self.desk.execute(
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)"
            " VALUES (%s, %s, %s, %s, now(), %s)"
            " ON CONFLICT (repo_id, name) DO UPDATE SET head_sha = EXCLUDED.head_sha",
            *(new_id(), self.desk.org, repo_id(self.checkpoints), name, sha),
        )

    def head(self, sha: str) -> None:
        """A push to `staging`."""
        self.branch("staging", sha)
        set_pull(self.checkpoints, NUMBER, head_sha=sha)

    def fork(self, found: bool, *, head: str = HEAD) -> None:
        """The kept facts of the pull request, built at `head`, say whether it is a fork's."""
        self.desk.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " built_at, source_read_at) VALUES (%s, %s, %s, %s, 'main', %s, true, now(), now())",
            *(
                repo_id(self.checkpoints),
                NUMBER,
                self.desk.org,
                head,
                Jsonb({"fork": found, "heavy_rows_v2": "success", "rules_files": "none"}),
            ),
        )

    # --- the page ---

    def get(self, actor: Any = None, **query: Any) -> tuple[int, Any]:
        client = getattr(actor or self.writer, "browser", actor)
        path = f"/v1/orgs/{self.checkpoints.scene.org}/release-reviews"
        return error(client.get(path, params={"repo": REPO, "number": NUMBER, **query}))

    def read(self, actor: Any = None) -> dict[str, Any]:
        status, body = self.get(actor)
        assert status == 200, body
        assert [item["type"] for item in body["reviews"]] == [RELEASE, SECURITY]
        return dict(body)

    def shown(self, kind: str = RELEASE, actor: Any = None) -> dict[str, Any]:
        return dict(self.read(actor)["reviews"][(RELEASE, SECURITY).index(kind)])

    def states(self) -> tuple[str, str]:
        found = [item["state"] for item in self.read()["reviews"]]
        return found[0], found[1]

    # --- the start ---

    def asked(self, kind: str = RELEASE, **change: Any) -> dict[str, Any]:
        """`release_review` as the page sends it for what it shows now."""
        page = self.read()
        shown = page["reviews"][(RELEASE, SECURITY).index(kind)]
        built = shown["builds_on"]
        return {
            "repo": page["repo"],
            "number": page["number"],
            "type": kind,
            "head_sha": page["head_sha"],
            "base_sha": page["base_sha"] or BASE,
            "from_sha": shown["from_sha"] or BASE,
            "builds_on": None if built is None else built["task_id"],
            **change,
        }

    def body(self, asked: dict[str, Any], actor: Actor | None = None, **extra: Any) -> dict[str, Any]:
        task = new_id()
        events = self.desk.task_events(actor or self.writer, task)
        return {"task_id": task, "wg_id": self.desk.wg, "events": events, "release_review": asked, **extra}

    def post(self, body: dict[str, Any], actor: Any = None, **options: Any) -> tuple[int, Any]:
        client = getattr(actor or self.writer, "browser", actor)
        return error(client.post("/v1/tasks", json=body, **options))

    def start(self, kind: str = RELEASE, actor: Actor | None = None) -> tuple[str, str]:
        """A review a person starts: its task and its main session, placed and at work."""
        self.desk.online(self.desk.scene.device)
        status, made = self.post(self.body(self.asked(kind), actor), actor)
        assert status == 200, made
        task, session = made["task"]["task_id"], made["session"]["session_id"]
        self.desk.walk(session, "prompt_delivering", "working", device=self.device(session))
        self.desk.scene.sessions[session] = (task, self.desk.wg)
        return task, session

    def device(self, session: str) -> Actor:
        [(found,)] = self.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session)
        scene = self.desk.scene
        return cast(Actor, next(item for item in (scene.device, scene.other_device) if item.id == found))

    def refused(self, body: dict[str, Any], actor: Any = None) -> tuple[int, Any]:
        """A start that must be refused; it stores nothing."""
        before = self.runs()
        answer = self.post(body, actor, extensions=NOT_CONTRACT)
        assert answer[0] != 200, answer
        assert self.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", body["task_id"]) == [(0,)]
        assert self.runs() == before
        return answer

    # --- the result ---

    def result(
        self, session: str, kind: str = RELEASE, *, head: str = HEAD, findings: int = 0, number: int = NUMBER
    ) -> None:
        """The main session gives its result: passed without findings, else failed."""
        device = self.device(session)
        body = self.ops.request(session, "github.comment", device=device)
        outcome = "fail" if findings else "pass"
        body["release_record"] = {
            "repo": REPO,
            "number": number,
            "head_sha": head,
            "type": kind,
            "outcome": outcome,
            "findings": findings,
        }
        response = self.ops.register(body, device)
        assert response.status_code == 200, response.text
        assert response.json()["release_record"] == {"accepted": True, "post": False}, response.text

    def session_state(self, session: str, state: str) -> None:
        """What became of the main session (the paths of the runner have their own suites)."""
        self.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)

    def runs(self) -> list[tuple[Any, ...]]:
        """Every review: task, type, head, state and reason, in the order of their start."""
        found = self.desk.rows(
            "SELECT task_id::text, type, head_sha, state, reason FROM hub.release_review_run"
            " ORDER BY created_at, task_id"
        )
        return [tuple(row) for row in found]


@pytest.fixture
def page(checkpoints: Checkpoints) -> Page:
    return Page.opened(checkpoints)


# ---------------------------------------------------------------------------------------------------------- the states


def test_a_release_nobody_reviewed_offers_both_starts(page: Page) -> None:
    fresh = {
        "state": "not_started",
        "can_start": True,
        "findings": None,
        "at": None,
        "head_sha": None,
        "task": None,
        "record_id": None,
        "from_sha": BASE,
        "builds_on": None,
    }
    assert page.read() == {
        "repo": "dfxswiss/agent",
        "number": NUMBER,
        "open": True,
        "head_sha": HEAD,
        "base_sha": BASE,
        "start_in": [page.desk.wg],
        "reviews": [{"type": RELEASE, **fresh}, {"type": SECURITY, **fresh}],
    }


def test_a_review_runs_and_passes_with_the_record_of_its_session(page: Page) -> None:
    task, session = page.start()
    running = page.shown()
    assert (running["state"], running["can_start"], running["findings"], running["record_id"]) == (
        "running",
        False,
        None,
        None,
    )
    assert (running["head_sha"], running["task"]) == (HEAD, {"id": task, "wg_id": page.desk.wg})
    page.desk.hub.clock.advance(MINUTE)
    page.result(session)
    [(record, by, head, base)] = page.desk.rows(
        "SELECT id::text, session_id::text, head_sha, release_base FROM hub.pull_record WHERE kind = 'release'"
    )
    assert (by, head, base) == (session, HEAD, "main")
    passed = page.shown()
    assert (passed["state"], passed["can_start"], passed["findings"], passed["record_id"]) == (
        "passed",
        False,
        0,
        record,
    )
    assert passed["at"] > running["at"]  # when it got its result, not when it was started
    assert page.states() == ("passed", "not_started")


def test_a_review_runs_from_the_click_on_also_before_it_has_a_device(page: Page) -> None:
    """The request leaves the placement for the scheduler's worker, so the page may read the review before it: it
    runs already and takes no second start, also while no device is there for it."""
    asked = page.asked()
    for device in (page.desk.scene.device, page.desk.scene.other_device):
        page.desk.offline(device)
    with held():
        status, made = page.post(page.body(asked))
        assert status == 200, made
        assert made["session"]["device_id"] is None
        assert (page.shown()["state"], page.shown()["can_start"]) == ("running", False)
        assert error(page.writer.browser.post("/v1/tasks", json=page.body(asked))) == conflict("exists")
    page.desk.hub.clock.advance(20 * MINUTE)
    assert (page.shown()["state"], page.shown()["task"]["id"]) == ("running", made["task"]["task_id"])


def test_a_failed_review_may_run_again_at_the_same_head_and_the_newest_decides(page: Page) -> None:
    first, session = page.start()
    page.result(session, findings=3)
    failed = page.shown()
    assert (failed["state"], failed["can_start"], failed["findings"]) == ("failed", True, 3)
    page.desk.hub.clock.advance(MINUTE)
    second, again = page.start()
    assert page.shown()["state"] == "running"
    page.result(again)
    assert (page.shown()["state"], page.shown()["task"]["id"]) == ("passed", second)
    assert [row[::3] for row in page.runs()] == [(first, "failed"), (second, "passed")]


def second_pull(page: Page) -> None:
    """A second open release pull request of the same head, `SECOND`."""
    page.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT %s, org_id,"
        " repo_id, %s, title, author, draft, state, base, head, head_sha, created_at, updated_at, class, counted,"
        " merge_ready, release, read_at, written_by FROM hub.core_pull WHERE repo_id = %s AND number = %s",
        *(new_id(), SECOND, repo_id(page.checkpoints), NUMBER),
    )


def of_second(page: Page) -> tuple[str, bool, str | None]:
    """The release review the page of `SECOND` shows: its state, whether it may start, and its task."""
    status, body = page.get(number=SECOND)
    assert status == 200, body
    shown = body["reviews"][0]
    return shown["state"], shown["can_start"], (shown["task"] or {}).get("id")


def given_to_second(page: Page, task: str) -> None:
    """The review is one the person started from the page of `SECOND`."""
    page.desk.execute("UPDATE hub.release_review_run SET number = %s WHERE task_id = %s", SECOND, task)


def test_the_result_of_the_commit_counts_on_the_page_of_every_release_of_it(page: Page) -> None:
    """A release gate reads the result from the commit: a failure of the other pull request is shown and may be reviewed
    again from here although this one's own review passed, and the pass started after it counts on both pages."""
    second_pull(page)
    failed, slow = page.start()
    given_to_second(page, failed)
    page.desk.hub.clock.advance(MINUTE)
    passed, session = page.start()
    page.result(session)
    assert (page.shown()["state"], page.shown()["task"]["id"]) == ("passed", passed)
    assert of_second(page) == ("running", False, failed)
    page.desk.hub.clock.advance(MINUTE)
    page.result(slow, findings=1, number=SECOND)
    assert (page.shown()["state"], page.shown()["can_start"], page.shown()["findings"]) == ("failed", True, 1)
    assert (page.shown()["task"]["id"], of_second(page)) == (failed, ("failed", True, failed))
    page.desk.hub.clock.advance(MINUTE)
    again, session = page.start()
    assert (page.shown()["state"], of_second(page)) == ("running", ("failed", True, failed))
    page.result(session)
    assert (page.shown()["state"], page.shown()["task"]["id"]) == ("passed", again)
    assert of_second(page) == ("passed", False, again)
    assert page.refused(page.body(page.asked())) == conflict("exists")


def test_a_release_without_a_review_of_its_own_shows_the_result_of_the_commit(page: Page) -> None:
    second_pull(page)
    task, session = page.start()
    assert of_second(page) == ("not_started", True, None)  # what runs on the other page is no result
    page.result(session)
    assert of_second(page) == ("passed", False, task)


def test_an_unfinished_review_of_this_pull_request_stands_before_the_result_of_the_commit(page: Page) -> None:
    """A person sees that it hangs and starts it again, as without the other pull request."""
    second_pull(page)
    other, session = page.start()
    given_to_second(page, other)
    task, hanging = page.start()
    page.result(session, number=SECOND)
    assert (page.shown()["state"], page.shown()["task"]["id"]) == ("running", task)
    page.session_state(hanging, "failed")
    assert (page.shown()["state"], page.shown()["can_start"], page.shown()["task"]["id"]) == ("unfinished", True, task)
    assert of_second(page) == ("passed", False, other)


def test_a_new_head_outdates_every_result(page: Page) -> None:
    task, session = page.start()
    page.result(session)
    page.head(NEXT)
    old = page.shown()
    assert (old["state"], old["can_start"], old["head_sha"], old["findings"]) == ("outdated", True, HEAD, 0)
    assert old["task"]["id"] == task
    page.head(HEAD)  # the same head again: its result counts
    assert page.states() == ("passed", "not_started")


def test_a_review_whose_head_moved_ends_for_its_own_head(page: Page) -> None:
    """The review goes on and its result is kept, but the new head has none; a review of the new head starts beside
    it."""
    _task, session = page.start()
    page.head(NEXT)
    assert page.states() == ("not_started", "not_started")
    page.desk.hub.clock.advance(MINUTE)
    _next, following = page.start()
    page.result(session)
    assert page.shown()["state"] == "running"
    page.result(following, head=NEXT, findings=1)
    assert page.shown()["state"] == "failed"
    assert [row[2:4] for row in page.runs()] == [(HEAD, "passed"), (NEXT, "failed")]


def test_a_security_review_builds_on_the_newest_finished_one(page: Page) -> None:
    """Whatever its result was: from there on the next one reads. A release review always reads the whole release."""
    first, session = page.start(SECURITY)
    page.result(session, SECURITY, findings=2)
    assert page.shown(SECURITY)["from_sha"] == BASE  # a repetition at the same head reads the same range again
    page.head(NEXT)
    shown = page.shown(SECURITY)
    assert (shown["state"], shown["from_sha"]) == ("outdated", HEAD)
    assert shown["builds_on"] == {"task_id": first, "head_sha": HEAD}
    page.desk.hub.clock.advance(MINUTE)
    second, unfinished = page.start(SECURITY)
    [stored] = page.desk.rows(
        "SELECT base_sha, from_sha, builds_on::text, person_id::text FROM hub.release_review_run WHERE task_id = %s",
        second,
    )
    assert stored == (BASE, HEAD, first, page.writer.id)
    page.session_state(unfinished, "failed")
    page.head(LATER)  # the second one never finished, so the third builds on the first
    assert page.shown(SECURITY)["builds_on"] == {"task_id": first, "head_sha": HEAD}
    release = page.shown(RELEASE)
    assert (release["from_sha"], release["builds_on"]) == (BASE, None)


# ------------------------------------------------------------------------------------------------------- unfinished


def closed(page: Page, task: str, session: str) -> None:
    del session
    assert error(page.writer.browser.post(f"/v1/tasks/{task}/close", json={}))[0] == 200


def session_failed(page: Page, task: str, session: str) -> None:
    del task
    page.session_state(session, "failed")


def session_stopped(page: Page, task: str, session: str) -> None:
    del task
    page.session_state(session, "stopped")


def resting(page: Page, task: str, session: str) -> None:
    del task
    page.desk.walk(session, "idle", device=page.device(session))
    page.desk.hub.clock.advance(15 * MINUTE)


@pytest.mark.parametrize(
    ("happens", "reason"),
    [
        (closed, "task_closed"),
        (session_failed, "session_failed"),
        (session_stopped, "session_stopped"),
        (resting, "session_idle"),
    ],
)
def test_an_unfinished_review_is_never_passed_and_a_person_starts_it_again(
    page: Page, happens: Callable[[Page, str, str], None], reason: str
) -> None:
    task, session = page.start()
    happens(page, task, session)
    shown = page.shown()
    assert (shown["state"], shown["can_start"], shown["findings"], shown["record_id"]) == (
        "unfinished",
        True,
        None,
        None,
    )
    assert shown["task"]["id"] == task
    assert page.runs() == [(task, RELEASE, HEAD, "running", None)]  # nothing starts and nothing ends by itself
    page.desk.hub.clock.advance(1)
    second, again = page.start()
    assert page.runs() == [(task, RELEASE, HEAD, "ended", reason), (second, RELEASE, HEAD, "running", None)]
    assert closing(page) == ([] if reason == review_page.TASK_CLOSED else [task])
    close_job(page)
    assert (closing(page), page.desk.task(task)["state"]) == ([], "closed")
    page.result(again)
    assert page.shown()["state"] == "passed"


def closing(page: Page) -> list[str]:
    """The replaced reviews whose task is still to be closed."""
    found = page.desk.rows("SELECT task_id::text FROM hub.release_review_run WHERE closing")
    return [str(task) for (task,) in found]


def close_job(page: Page) -> object:
    """One pass of the job `release.review_close`: how many tasks it closed."""
    [job] = [item for item in JOBS if item.name == "release.review_close"]
    return job.run(page.desk.hub.app.state.hub)


def test_a_replaced_review_is_over_with_the_answer_and_the_job_closes_its_task(page: Page) -> None:
    """The start only ends the review: from its commit on the old session gives no result and takes no words. Its mark
    outlives a restart of the hub, and the next pass of the job `release.review_close` closes the task once."""
    task, session = page.start()
    resting(page, task, session)
    second, _again = page.start()
    assert (closing(page), page.desk.task(task)["state"]) == ([task], "idle")
    assert page.runs() == [(task, RELEASE, HEAD, "ended", "session_idle"), (second, RELEASE, HEAD, "running", None)]
    device = page.device(session)
    late = page.ops.request(session, "github.comment", device=device)
    facts = {"repo": REPO, "number": NUMBER, "head_sha": HEAD, "type": RELEASE}
    late["release_record"] = {**facts, "outcome": "pass", "findings": 0}
    answer = page.ops.register(late, device).json()
    assert (answer["state"], answer["release_record"]) == ("rejected", {"refused": "release_recorded"})
    assert page.desk.rows("SELECT count(*) FROM hub.pull_record") == [(0,)]
    running = conflict(review_runs.IS_RUNNING)
    assert error(page.desk.prompt(page.writer, task)) == running
    assert error(page.writer.browser.put(f"/v1/tasks/{task}/modes/coordinator", json={})) == running

    assert close_job(page) == 1
    assert (closing(page), page.desk.task(task)["state"]) == ([], "closed")
    closes = [row[3] for row in audit_rows(page.desk, "task.close")]
    assert closes == [{"by": "hub"}]
    assert close_job(page) == 0
    assert len(audit_rows(page.desk, "task.close")) == 1
    assert page.runs()[1] == (second, RELEASE, HEAD, "running", None)


def test_a_second_start_while_a_replaced_review_is_closing(page: Page) -> None:
    """The mark of the replaced review holds nobody back: while the new one runs a second start is refused as always,
    and once that one is unfinished as well, a person replaces it although the first task is still to be closed. The
    job then closes both, and the running one goes on."""
    first, session = page.start()
    page.session_state(session, "failed")
    page.desk.hub.clock.advance(1)
    second, again = page.start()
    assert closing(page) == [first]
    assert page.refused(page.body(page.asked())) == conflict("exists")
    page.session_state(again, "failed")
    page.desk.hub.clock.advance(1)
    third, last = page.start()
    assert sorted(closing(page)) == sorted([first, second])
    assert [row[3] for row in page.runs()] == ["ended", "ended", "running"]
    assert close_job(page) == 2
    assert closing(page) == []
    assert [page.desk.task(task)["state"] for task in (first, second)] == ["closed", "closed"]
    page.result(last)
    assert (page.shown()["state"], page.shown()["task"]["id"]) == ("passed", third)


def test_a_task_a_person_closed_meanwhile_only_loses_its_mark(page: Page) -> None:
    """The job closes no task twice: neither one a person closed before it ran nor one another pass has done."""
    task, session = page.start()
    page.session_state(session, "failed")
    page.desk.hub.clock.advance(1)
    page.start()
    closed(page, task, session)
    before = len(audit_rows(page.desk, "task.close"))
    assert (closing(page), close_job(page), closing(page)) == ([task], 1, [])
    context, effects = page.desk.hub.app.state.hub, Effects()
    with transaction(context.pool) as connection:
        assert not review_close.close(connection, UUID(task), context.clock(), effects)
    assert len(audit_rows(page.desk, "task.close")) == before


def test_one_task_that_does_not_close_keeps_its_mark_and_stops_no_other(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = []
    for kind in (RELEASE, SECURITY):
        task, session = page.start(kind)
        page.session_state(session, "failed")
        page.desk.hub.clock.advance(1)
        page.start(kind)
        tasks.append(task)
    assert sorted(closing(page)) == sorted(tasks)
    close = review_close.close

    def failing(connection: Any, review: UUID, *rest: Any) -> bool:
        done = close(connection, review, *rest)
        if str(review) == tasks[0]:
            raise RuntimeError("no")
        return done

    context = page.desk.hub.app.state.hub
    monkeypatch.setattr(review_close, "close", failing)
    assert review_close.drain(context) == 1
    assert (closing(page), page.desk.task(tasks[1])["state"]) == ([tasks[0]], "closed")
    assert page.desk.task(tasks[0])["state"] != "closed"
    monkeypatch.setattr(review_close, "close", close)
    assert review_close.drain(context) == 1
    assert (closing(page), page.desk.task(tasks[0])["state"]) == ([], "closed")


def test_a_refused_start_leaves_the_unfinished_review_as_it_is(page: Page) -> None:
    task, session = page.start()
    page.session_state(session, "failed")
    before = page.desk.task(task)["state"]
    for change, reason in (({"head_sha": NEXT}, "stale_head"), ({"base_sha": MOVED}, "stale_base")):
        assert page.refused(page.body(page.asked(**change))) == conflict(reason)
    assert (page.runs(), closing(page)) == ([(task, RELEASE, HEAD, "running", None)], [])
    assert (page.desk.task(task)["state"], audit_rows(page.desk, "task.close")) == (before, [])


def test_two_starts_at_once_replace_an_unfinished_review_once(page: Page) -> None:
    admin = page.desk.scene.admin
    page.grant(admin)
    task, session = page.start()
    page.session_state(session, "failed")
    asked = page.asked()
    bodies = [(page.body(asked), page.writer), (page.body(asked, admin), admin)]
    pool = page.desk.hub.pool
    with ThreadPoolExecutor(max_workers=2) as workers:
        with pool.connection() as holder, holder.transaction():
            holder.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
            sent = [workers.submit(page.post, body, actor) for body, actor in bodies]
            until_waiting(pool, 2, what="both starts")
        answers = [item.result(timeout=30) for item in sent]
    assert sorted(status for status, _body in answers) == [200, 409]
    assert [body for status, body in answers if status == 409] == [conflict("exists")[1]]
    assert sorted(row[3] for row in page.runs()) == ["ended", "running"]
    assert (closing(page), close_job(page), closing(page)) == ([task], 1, [])
    assert page.desk.task(task)["state"] == "closed"
    assert len(audit_rows(page.desk, "task.close")) == 1


def test_an_ended_review_no_new_one_replaced_stays_unfinished(page: Page) -> None:
    task, _session = page.start()
    page.desk.execute("UPDATE hub.release_review_run SET state = 'ended', reason = 'task_closed'")
    assert (page.shown()["state"], page.shown()["task"]["id"]) == ("unfinished", task)


def test_a_review_that_waits_for_its_own_work_goes_on(page: Page) -> None:
    """Resting for a quarter of an hour ends it only when nothing of it is at work: no subagent and no operation; a
    question to a person holds nothing open, because nobody can answer it."""
    task, session = page.start()
    page.desk.walk(session, "idle", device=page.device(session))
    page.desk.hub.clock.advance(14 * MINUTE)
    assert page.shown()["state"] == "running"
    child, operation = new_id(), new_id()
    page.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, id, 1, 'working', created_at FROM hub.session WHERE id = %s",
        *(child, session),
    )
    page.desk.hub.clock.advance(MINUTE)
    assert page.shown()["state"] == "running"
    page.session_state(child, "idle")
    assert page.shown()["state"] == "unfinished"
    page.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'test.run', 'executing', created_at"
        " FROM hub.session WHERE id = %s",
        *(operation, session),
    )
    assert page.shown()["state"] == "running"
    page.desk.execute("UPDATE hub.operation SET type = 'human.question' WHERE id = %s", operation)
    assert page.shown()["state"] == "unfinished"
    now = page.desk.hub.clock()
    page.desk.execute("UPDATE hub.operation SET state = 'succeeded', finished_at = %s WHERE id = %s", now, operation)
    assert page.shown()["state"] == "running"  # the end of an operation wakes the session
    page.desk.hub.clock.advance(15 * MINUTE)
    assert (page.shown()["state"], page.shown()["task"]["id"]) == ("unfinished", task)


# -------------------------------------------------------------------------------------------------------- one start


def test_a_second_click_and_a_second_person_start_nothing(page: Page) -> None:
    admin = page.desk.scene.admin
    page.grant(admin)
    asked = page.asked()
    _task, session = page.start()
    assert page.refused(page.body(asked)) == conflict("exists")
    assert page.refused(page.body(asked, admin), admin) == conflict("exists")
    page.result(session)
    assert page.refused(page.body(asked)) == conflict("exists")  # passed: there is nothing to review again
    assert page.states() == ("passed", "not_started")


def test_two_starts_at_once_make_one_review(page: Page) -> None:
    """Two persons click at the same moment: both requests stand before the first one ended."""
    admin = page.desk.scene.admin
    page.grant(admin)
    asked = page.asked()
    bodies = [(page.body(asked), page.writer), (page.body(asked, admin), admin)]
    pool = page.desk.hub.pool
    with ThreadPoolExecutor(max_workers=2) as workers:
        with pool.connection() as holder, holder.transaction():
            holder.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
            sent = [workers.submit(page.post, body, actor) for body, actor in bodies]
            until_waiting(pool, 2, what="both starts")
        answers = [item.result(timeout=30) for item in sent]
    assert sorted(status for status, _body in answers) == [200, 409]
    assert [body for status, body in answers if status == 409] == [conflict("exists")[1]]
    assert len(page.runs()) == 1
    tasks = [body["task_id"] for body, _actor in bodies]
    assert page.desk.rows("SELECT count(*) FROM hub.task WHERE id = ANY(%s::uuid[])", tasks) == [(1,)]


def test_a_repeated_request_is_the_same_review(page: Page) -> None:
    """A reload in the middle of the click, also after the pull request moved."""
    body = page.body(page.asked())
    status, made = page.post(body)
    assert status == 200, made
    page.head(NEXT)
    status, again = page.post(body)
    assert (status, again["replayed"], again["session"]["session_id"]) == (200, True, made["session"]["session_id"])
    changed = {**body, "release_review": {**body["release_review"], "type": SECURITY}}
    status, other = page.post(changed)
    assert (status, other["error"]) == (409, "id_conflict")
    status, plain = page.post({name: value for name, value in body.items() if name != "release_review"})
    assert (status, plain["error"]) == (409, "id_conflict")
    assert len(page.runs()) == 1


def test_a_review_is_an_ordinary_task_without_a_mode_or_a_link(page: Page) -> None:
    task, session = page.start()
    assert page.desk.session(session)["device_id"] is not None  # placed like every task
    assert page.desk.rows("SELECT count(*) FROM hub.task_mode WHERE task_id = %s", task) == [(0,)]
    assert page.desk.rows("SELECT count(*) FROM hub.core_pull_task WHERE task_id = %s", task) == [(0,)]


@pytest.mark.parametrize("kind", [RELEASE, SECURITY])
def test_a_review_is_no_special_task(page: Page, kind: str) -> None:
    whole = page.body(page.asked(kind))
    meta = whole["events"][:1]
    cases: tuple[tuple[dict[str, Any], str], ...] = (
        ({"events": meta}, "/release_review"),  # captured
        ({"events": meta, "start": True}, "/release_review"),
        ({"placement": {"device_id": page.desk.scene.device.id}}, "/placement"),
        ({"handling": "orchestrator"}, "/handling"),
        ({"modes": ["coordinator"]}, "/modes"),
        ({"release_review": None}, "/release_review"),
    )
    for extra, pointer in cases:
        status, body = page.refused({**whole, **extra})
        assert (status, body["error"]) == (400, "request_invalid"), extra
        assert body["detail"]["pointers"] == [pointer], extra


def test_a_review_is_handled_by_one_session_whatever_the_organization_preselects(page: Page) -> None:
    """The organization handles its tasks with an orchestrator session: a review that names no handling, or one
    session, starts all the same as one session; only a named `orchestrator` is refused."""
    admin = page.desk.scene.admin
    setting = {**handling_settings.DEFAULTS, "default_handling": handling_settings.ORCHESTRATOR}
    status, answer = error(admin.browser.put(f"/v1/orgs/{page.desk.org}/task-handling", json=setting))
    assert status == 200, answer
    status, body = page.refused({**page.body(page.asked()), "handling": "orchestrator"})
    assert (status, body["detail"]["pointers"]) == (400, ["/handling"])
    cases: tuple[tuple[str, dict[str, Any]], ...] = ((RELEASE, {}), (SECURITY, {"handling": "session"}))
    for kind, extra in cases:
        status, made = page.post({**page.body(page.asked(kind)), **extra})
        assert status == 200, made
        task = made["task"]["task_id"]
        assert page.desk.rows("SELECT handling FROM hub.task WHERE id = %s", task) == [("session",)]


def test_a_review_takes_no_todos(page: Page) -> None:
    """Its session would read their texts: words from outside, like a prompt."""
    body = page.body(page.asked())
    todo = page.desk.scene.wg_event(page.writer, "task.todo", task=body["task_id"], ref=new_id())
    status, answer = page.refused({**body, "todos": [todo]})
    assert (status, answer["error"], answer["detail"]["pointers"]) == (400, "request_invalid", ["/todos"])
    assert page.desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'task.todo'") == [(0,)]


# -------------------------------------------------------------------------------------------- what the person started


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"head_sha": NEXT}, "stale_head"),
        ({"head_sha": NEXT, "base_sha": MOVED}, "stale_head"),
        ({"base_sha": MOVED}, "stale_base"),
        ({"from_sha": NEXT}, "stale_base"),
        ({"builds_on": new_id()}, "stale_base"),
    ],
    ids=["head", "head-and-base", "base", "from", "builds-on"],
)
def test_a_start_names_exactly_what_the_page_shows(page: Page, change: dict[str, Any], reason: str) -> None:
    assert page.refused(page.body(page.asked(SECURITY, **change))) == conflict(reason)


def test_an_earlier_review_that_finished_meanwhile_moves_the_range(page: Page) -> None:
    """The review of an older head gets its result after the page was read: the next one builds on it."""
    _task, session = page.start(SECURITY)
    page.head(NEXT)
    asked = page.asked(SECURITY)
    assert asked["builds_on"] is None
    page.result(session, SECURITY)
    assert page.refused(page.body(asked)) == conflict("stale_base")


def test_a_click_on_a_page_that_is_behind_starts_nothing(page: Page) -> None:
    asked = page.asked()
    page.branch("main", MOVED)
    assert page.refused(page.body(asked)) == conflict("stale_base")
    assert page.read()["base_sha"] == MOVED
    asked = page.asked()
    page.head(NEXT)
    assert page.refused(page.body(asked)) == conflict("stale_head")
    page.start()  # what the page shows now


def test_a_closed_pull_request_takes_no_review(page: Page) -> None:
    asked = page.asked()
    set_pull(page.checkpoints, NUMBER, state="closed")
    found = page.read()
    assert (found["open"], [item["can_start"] for item in found["reviews"]]) == (False, [False, False])
    assert page.refused(page.body(asked)) == conflict("not_open")
    assert page.refused(page.body({**asked, "number": NUMBER + 1})) == conflict("not_open")


def test_the_tip_of_main_is_the_one_the_hub_keeps(page: Page) -> None:
    """Without a row of the branch the base GitHub's current merge answer was computed for; without that no start."""
    asked = page.asked()
    page.desk.execute("UPDATE hub.core_branch SET unlisted_at = now() WHERE name = 'main'")
    unknown = page.read()
    assert (unknown["base_sha"], [item["can_start"] for item in unknown["reviews"]]) == (None, [False, False])
    assert [item["from_sha"] for item in unknown["reviews"]] == [None, None]
    assert page.refused(page.body(asked)) == conflict("stale_base")
    set_pull(page.checkpoints, NUMBER, mergeable_base_sha=MOVED, mergeable_current=True)
    assert page.read()["base_sha"] == MOVED
    set_pull(page.checkpoints, NUMBER, mergeable_current=False)
    assert page.read()["base_sha"] is None


def test_only_a_release_into_main_of_a_core_repository_has_reviews(page: Page) -> None:
    assert page.get(number=NUMBER + 1)[0] == 404
    assert page.get(repo="DFXswiss/elsewhere")[0] == 404
    for change in ({"base": "staging"}, {"head": "feature/x"}, {"release": False}):
        release_pull(page.checkpoints)
        set_pull(page.checkpoints, NUMBER, release=True)
        assert page.get()[0] == 200
        set_pull(page.checkpoints, NUMBER, **change)
        assert page.get()[0] == 404, change
    release_pull(page.checkpoints)
    set_pull(page.checkpoints, NUMBER, release=True)
    page.desk.execute("UPDATE hub.core_repo SET coordinated = false")
    assert page.get()[0] == 404


def test_a_fork_whose_branch_is_named_staging_is_no_release(page: Page) -> None:
    """Whatever the facts were built for: the head repository of a pull request never changes. Also while its head is
    the very commit of the repository's own `staging`."""
    asked = page.asked()
    page.fork(True, head=NEXT)
    assert page.get()[0] == 404
    assert page.refused(page.body(asked)) == conflict("not_open")


def test_a_head_the_hub_does_not_know_as_the_repositorys_own_takes_no_review(page: Page) -> None:
    """Without facts the head must be the tip of the repository's own `staging`; facts of any head that call it the
    repository's own are enough without it."""
    asked = page.asked()
    page.branch("staging", NEXT)
    assert [(item["state"], item["can_start"]) for item in page.read()["reviews"]] == [("not_started", False)] * 2
    assert page.refused(page.body(asked)) == conflict("not_open")
    page.fork(False, head=LATER)
    assert page.shown()["can_start"] is True
    page.start()


@pytest.mark.parametrize("switches", [RECORDS_OFF], ids=["release-records-off"])
def test_without_release_records_no_review_starts(page: Page) -> None:
    """Its session could give no result, only a comment of its text."""
    assert [item["can_start"] for item in page.read()["reviews"]] == [False, False]
    assert page.refused(page.body(page.asked())) == conflict("records_off")


# ----------------------------------------------------------------------------------------------------- who may start


def test_only_a_live_release_grant_starts_a_review(checkpoints: Checkpoints) -> None:
    page = Page.opened(checkpoints, granted=False)
    writer = page.writer

    def refused() -> None:
        assert page.read()["start_in"] == []
        assert page.shown()["can_start"] is True  # says nothing of the grant
        assert page.refused(page.body(page.asked())) == (403, FORBIDDEN)

    refused()
    assert grant(checkpoints, writer.id)[0] == 200  # into `develop`
    refused()
    page.grant(page.desk.scene.admin)  # another person's
    refused()
    made = page.grant(writer)
    assert page.read()["start_in"] == [page.desk.wg]
    revoke = f"{grants_path(checkpoints)}/{made}/revoke"
    assert error(page.desk.scene.admin.browser.post(revoke, json={}))[0] == 200
    refused()
    made = page.grant(writer)
    now = page.desk.hub.clock()
    page.desk.execute("UPDATE hub.merge_grant SET until = %s WHERE id = %s", now, made)
    refused()
    page.grant(writer)
    page.start()


def granted_in(page: Page, place: int, *, access: str = "write", archived: bool = False) -> str:
    """Another workgroup in which the writer has a live release grant; by its ID it comes before the scene's one."""
    desk, person, wg = page.desk, page.writer.id, f"00000000-0000-7000-8000-{place:012d}"
    desk.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq, archived_seq) VALUES (%s, %s, false, 1, %s)",
        *(wg, desk.org, 1 if archived else None),
    )
    desk.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, %s, 1)",
        *(wg, person, access),
    )
    desk.execute(
        "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, 'dfxswiss/agent', 'main', true, %s, now())",
        *(new_id(), desk.org, wg, person, desk.scene.admin.id),
    )
    return wg


def test_a_grant_where_the_person_may_not_write_hides_no_workgroup(page: Page) -> None:
    """More workgroups than the answer names, all before the scene's one: the person has a grant in each, but only
    reads them, or they are archived."""
    for place in range(review_page.START_IN_MAX + 2):
        archived = place % 2 == 1
        granted_in(page, place, access="write" if archived else "read", archived=archived)
    assert page.read()["start_in"] == [page.desk.wg]


def test_grants_that_release_nothing_hide_no_workgroup_with_a_deploy_target(page: Page) -> None:
    """More workgroups with a grant than the answer names, all writable and before the scene's one: only the scene's
    has a live deploy target and comes first. Red on the state before: the first ten by ID left it out. A retired
    target gives no place."""
    others = [granted_in(page, place) for place in range(review_page.START_IN_MAX + 2)]
    most = review_page.START_IN_MAX
    assert page.read()["start_in"] == others[:most]
    Device(page.desk, UUID(others[-1])).retire()
    target = Device(page.desk, UUID(page.desk.wg))
    assert page.read()["start_in"] == [page.desk.wg, *others[: most - 1]]
    target.retire()
    assert page.read()["start_in"] == others[:most]


def test_other_deploy_targets_do_not_hide_the_workgroup_of_the_bound_one(page: Page) -> None:
    """Every other workgroup with a grant has a live deploy target too, more than the answer names and all before the
    scene's one by ID: the scene's holds the bound production target and comes first. Red on the state before: ten
    ordinary targets left it out. A retired bound target gives no place."""
    most = review_page.START_IN_MAX
    others = [granted_in(page, place) for place in range(most + 1)]
    for wg in others:
        Device(page.desk, UUID(wg))
    target = Device(page.desk, UUID(page.desk.wg))
    assert page.read()["start_in"] == others[:most]
    trusted(target)
    assert page.read()["start_in"] == [page.desk.wg, *others[: most - 1]]
    target.retire()
    assert page.read()["start_in"] == others[:most]


FULL_ACCESS = pytest.mark.parametrize("client", [local_client, hosted_client])
"""The two agents with full access: one the person connected, and the hosted orchestrator."""


@FULL_ACCESS
@pytest.mark.parametrize("kind", [RELEASE, SECURITY])
def test_an_agent_with_full_access_starts_a_review_like_its_person(
    page: Page, client: Callable[[Checkpoints, str], Any], kind: str
) -> None:
    """The review is the person's: the same row as after their click, and the audit names the person and the agent. Red
    on the state before: every agent was refused."""
    agent = client(page.checkpoints, page.writer.id)
    status, made = page.post(page.body(page.asked(kind)), agent)
    assert status == 200, made
    task = made["task"]["task_id"]
    assert page.runs() == [(task, kind, HEAD, "running", None)]
    assert page.desk.rows("SELECT person_id::text FROM hub.release_review_run") == [(page.writer.id,)]
    assert (page.shown(kind)["state"], page.shown(kind)["task"]["id"]) == ("running", task)
    [(actor_kind, person, acting)] = page.desk.rows(
        "SELECT actor_kind, actor_id::text, agent_id FROM hub.audit WHERE action = %s", review_runs.AUDIT
    )
    assert (actor_kind, person) == ("user", page.writer.id)
    assert page.desk.rows("SELECT user_id::text FROM hub.agent WHERE id = %s", acting) == [(page.writer.id,)]
    # the person finds the agent's review as their own
    assert page.refused(page.body(page.asked(kind))) == conflict("exists")


def test_no_agent_of_a_session_starts_a_review(page: Page) -> None:
    """Although its person has the grant: no session orders its own review."""
    agent = session_client(page.checkpoints, page.writer.id)
    status, body = page.refused(page.body(page.asked()), agent)
    assert (status, body["error"]) == (403, "mode_needs_instruction")


@FULL_ACCESS
def test_an_agent_starts_no_review_its_person_may_not_start(
    checkpoints: Checkpoints, client: Callable[[Checkpoints, str], Any]
) -> None:
    """Without the person's grant, and also while another person has one."""
    page = Page.opened(checkpoints, granted=False)
    agent = client(checkpoints, page.writer.id)
    assert page.refused(page.body(page.asked()), agent) == (403, FORBIDDEN)
    page.grant(page.desk.scene.admin)
    assert page.refused(page.body(page.asked()), agent) == (403, FORBIDDEN)


@FULL_ACCESS
def test_another_persons_agent_takes_nothing_from_the_grant(
    page: Page, client: Callable[[Checkpoints, str], Any]
) -> None:
    admin = page.desk.scene.admin
    agent = client(page.checkpoints, admin.id)
    assert page.refused(page.body(page.asked(), admin), agent) == (403, FORBIDDEN)


def test_a_revoked_agent_of_the_person_starts_no_review(page: Page) -> None:
    agent = agent_client(page.desk.hub, UUID(page.writer.id), state="revoked")
    status, body = page.refused(page.body(page.asked()), agent)
    assert (status, body["error"]) == (401, "key_revoked")


@FULL_ACCESS
def test_an_agent_revoked_after_its_admission_starts_no_review(
    page: Page, client: Callable[[Checkpoints, str], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start asks the database in its own transaction whether the agent still has full access. Red on the state
    before: a review ran for an agent whose person had just revoked it."""
    agent, body = client(page.checkpoints, page.writer.id), page.body(page.asked())
    revoked = revoke_after_gate(monkeypatch)
    status, answer = page.refused(body, agent)
    assert (status, answer["error"], len(revoked)) == (401, "key_revoked", 1)


def test_a_member_without_the_workgroup_sees_the_state_but_no_task(page: Page) -> None:
    scene = page.desk.scene
    member = scene.world.user()
    scene.world.join(scene.draft, member)
    _task, session = page.start()
    page.result(session, findings=2)
    seen = page.read(member)
    release = seen["reviews"][0]
    assert (seen["number"], seen["start_in"]) == (NUMBER, [])
    assert (release["state"], release["findings"], release["head_sha"]) == ("failed", 2, HEAD)
    assert (release["task"], release["record_id"]) == (None, None)
    full = page.shown(actor=scene.reader)
    assert (full["task"] is not None, full["record_id"] is not None) == (True, True)
    assert page.read(scene.reader)["start_in"] == []
    assert page.get(scene.stranger)[0] == 404


def test_the_review_the_next_one_builds_on_names_its_task_to_whom_it_concerns(page: Page) -> None:
    """Who reads its workgroup and who may start the next one, which names it; every other member reads its head."""
    scene = page.desk.scene
    member = scene.world.user()
    scene.world.join(scene.draft, member)
    task, session = page.start(SECURITY)
    page.result(session, SECURITY)
    page.head(NEXT)
    known, hidden = {"task_id": task, "head_sha": HEAD}, {"task_id": None, "head_sha": HEAD}
    assert page.shown(SECURITY, member)["builds_on"] == hidden
    assert page.shown(SECURITY, scene.reader)["builds_on"] == known
    # a review of a workgroup nobody of these reads: only the person who may start the next one gets the ID
    page.desk.execute("UPDATE hub.release_review_run SET wg_id = %s", new_id())
    assert page.shown(SECURITY, scene.reader)["builds_on"] == hidden
    shown = page.shown(SECURITY)
    assert (shown["builds_on"], shown["task"]) == (known, None)
    page.start(SECURITY)


# ------------------------------------------------------------------------------------------------ no words from outside


def test_nobody_puts_words_into_a_running_review(page: Page) -> None:
    """Neither the person who started it nor another one, by no way a prompt takes; nor does a working mode start,
    whose driver would write prompts. After the result the task is one like every other."""
    scene, running = page.desk.scene, conflict(review_runs.IS_RUNNING)
    task, session = page.start()
    before = page.desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'prompt'")
    assert error(page.desk.prompt(page.writer, task)) == running
    assert error(page.desk.prompt(scene.admin, task)) == running
    assert error(scene.post(page.writer, scene.prompt(page.writer, task))) == running
    assert error(page.writer.browser.put(f"/v1/tasks/{task}/modes/coordinator", json={})) == running
    assert page.desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'prompt'") == before
    assert page.desk.rows("SELECT count(*) FROM hub.task_mode WHERE task_id = %s", task) == [(0,)]
    page.result(session)
    assert error(page.desk.prompt(page.writer, task))[0] == 200


@pytest.mark.parametrize("kind", ["whiteboard.entry", "whiteboard.edit", "task.todo"])
def test_nobody_leaves_words_beside_a_running_review(page: Page, kind: str) -> None:
    """On its whiteboard or in its to-do list, which its sessions read. The workgroup's own board stays open, and after
    the result so does the task's."""
    scene, running = page.desk.scene, conflict(review_runs.IS_RUNNING)
    task, session = page.start()
    for author in (page.writer, scene.admin):
        words = scene.wg_event(author, kind, task=task, ref=new_id())
        assert error(scene.post(author, words)) == running
    assert page.desk.rows("SELECT count(*) FROM hub.event WHERE kind = %s", kind) == [(0,)]
    assert error(scene.post(page.writer, scene.wg_event(page.writer, "whiteboard.entry", ref=new_id())))[0] == 200
    page.result(session)
    assert error(scene.post(page.writer, scene.wg_event(page.writer, kind, task=task, ref=new_id())))[0] == 200


def test_a_running_review_keeps_its_own_todos(page: Page) -> None:
    """A session's to-do is an operation of its own, no words from outside."""
    task, session = page.start()
    device = page.device(session)
    body = {**page.ops.request(session, "task.todo_add", device=device), "task_todo": {}}
    response = page.ops.register(body, device)
    assert (response.status_code, response.json()["state"]) == (200, "accepted"), response.text
    assert page.desk.rows("SELECT open_todos FROM hub.task WHERE id = %s", task) == [(1,)]


# ---------------------------------------------------------------------------------------------------- the audit trail


def test_the_audit_trail_names_every_start_end_and_result(page: Page) -> None:
    first, session = page.start(SECURITY)
    page.session_state(session, "failed")
    page.desk.hub.clock.advance(1)
    second, again = page.start(SECURITY)
    page.result(again, SECURITY, findings=4)
    person = ("user", UUID(page.writer.id))
    facts = {"pull": NUMBER, "type": SECURITY}
    assert audit_rows(page.desk, review_runs.AUDIT) == [
        (*person, first, {"event": "started", **facts, "reason": None, "findings": None}),
        (*person, first, {"event": "ended", **facts, "reason": "session_failed", "findings": None}),
        (*person, second, {"event": "started", **facts, "reason": None, "findings": None}),
        ("hub", None, second, {"event": "failed", **facts, "reason": None, "findings": 4}),
    ]
