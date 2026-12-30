"""U-RUN-ci (ADR-1145, Review 1 of DFXswiss/agent#1145): the CI controller starts the gate of the light checks of
GitHub Actions (`ci-after-review-1.yml`) when the label `ci` came after the Review 1 comment - also when a person set it
on GitHub, which no workflow trigger sees (ADR-902 decision D1 rules out a `labeled` trigger, not this start) - once
per pull request and head, kept in the ledger across a restart, and never when the comment event started the gate
already."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_runner.ci import controller as ci_controller
from agent_runner.ci import github as ci_github
from agent_runner.ci.controller import Controller
from agent_runner.ci.github import AppGitHub, GitHubUnavailable, Pull

from .kit import REPO, SHA, config
from .test_controller import NEW, _controller, _tick
from .test_github import PEM


def labelled(sha: str = SHA, *, number: int = 7, draft: bool = True, labels: tuple[str, ...] = ("CI",)) -> Pull:
    return Pull(number, sha, "develop", draft=draft, labels=labels)


def test_ci_set_on_github_after_the_comment_starts_the_gate_once(tmp_path: Path) -> None:
    """The #1142 case: the Review 1 comment of the head exists, then a person sets `ci` on the draft - the controller
    dispatches the gate once for that head, not again on the next polls."""
    control, link, github, _clock, logs = _controller(tmp_path)
    github.open = [labelled()]
    link.first[SHA] = True
    _tick(control)  # the head is accepted; its Review 1 comment is found in the tick
    _tick(control)
    _tick(control)
    assert github.gates == [(7, "develop")]
    assert f"ci.gate number=7 sha={SHA[:12]} outcome=dispatched" in logs
    assert list(control.gated) == [(control.config.repositories[0].key, 7, SHA)]


def test_a_new_head_gets_its_own_start(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _controller(tmp_path)
    github.open = [labelled()]
    link.first[SHA] = link.first[NEW] = True
    _tick(control)
    _tick(control)
    github.open = [labelled(NEW)]
    _tick(control)
    _tick(control)
    assert github.gates == [(7, "develop"), (7, "develop")]


def test_a_head_whose_comment_started_the_gate_gets_no_second_start(tmp_path: Path) -> None:
    """The label came first: the comment event started the gate, which dispatched the light checks of the head."""
    control, link, github, _clock, logs = _controller(tmp_path)
    github.open = [labelled()]
    github.dispatch_runs.add(SHA)
    link.first[SHA] = True
    _tick(control)
    _tick(control)
    _tick(control)
    assert github.gates == []
    assert logs.count(f"ci.gate number=7 sha={SHA[:12]} outcome=ran") == 1


def test_no_start_without_a_review_1_or_on_a_draft_without_the_label(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _controller(tmp_path)
    github.open = [labelled()]
    link.first[SHA] = False
    _tick(control)
    _tick(control)
    assert github.gates == []
    github.open = [labelled(labels=("bug",))]
    github.reviewed.add(SHA)
    link.first[SHA] = True
    _tick(control)
    _tick(control)
    assert github.gates == []


def test_a_pull_request_the_controller_does_not_follow_is_read_at_github(tmp_path: Path) -> None:
    """A pull request no session of the platform opened is not followed (its checks are refused), but its gate is the
    repository's: GitHub's comments, judged by the guard's own check (`first_review`), are read at most once per poll
    interval while no Review 1 is found."""
    control, _link, github, clock, _logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    pull = labelled(NEW, number=9)

    def gate() -> None:
        asyncio.run(control._gate(repository, pull))

    gate()
    gate()
    assert github.reviews == [(9, NEW)]  # within the poll interval GitHub is not read again
    assert github.gates == []
    github.reviewed.add(NEW)
    clock[0] += control.config.poll_seconds
    gate()
    gate()
    assert github.gates == [(9, "develop")]
    assert github.reviews == [(9, NEW), (9, NEW)]


def test_a_failed_start_is_asked_again_after_the_poll_interval(tmp_path: Path) -> None:
    control, _link, github, clock, logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    pull = labelled(NEW, number=9)
    github.reviewed.add(NEW)
    github.fail["dispatch_gate"] = ["forbidden"]
    asyncio.run(control._gate(repository, pull))
    assert "ci.github_failed call=gate error=forbidden" in logs
    assert control.metrics.github["gate"] == 1
    assert github.gates == []
    clock[0] += control.config.poll_seconds
    asyncio.run(control._gate(repository, pull))
    assert github.gates == [(9, "develop")]


def test_a_repository_without_the_gate_is_started_once_too(tmp_path: Path) -> None:
    control, _link, github, _clock, logs = _controller(tmp_path)
    github.reviewed.add(NEW)
    github.gate_outcome = "absent"
    repository = control.config.repositories[0]
    asyncio.run(control._gate(repository, labelled(NEW, number=9)))
    asyncio.run(control._gate(repository, labelled(NEW, number=9)))
    assert github.gates == [(9, "develop")]
    assert f"ci.gate number=9 sha={NEW[:12]} outcome=absent" in logs


def test_the_started_heads_survive_a_restart(tmp_path: Path) -> None:
    control, link, github, clock, logs = _controller(tmp_path)
    github.open = [labelled()]
    link.first[SHA] = True
    for _round in range(3):
        _tick(control)
    assert github.gates == [(7, "develop")]
    ledger = json.loads(control.ledger.read_text(encoding="utf-8"))
    assert ledger["gated"][0][1:] == [7, SHA]
    restarted = Controller(control.config, link, github, logs.append, clock=lambda: clock[0], wall=lambda: 1_000_000.0)
    _tick(restarted)
    _tick(restarted)
    assert github.gates == [(7, "develop")]


def test_the_read_clock_keeps_only_the_current_heads_of_open_pull_requests(tmp_path: Path) -> None:
    """Review 2 of #1145 at 8f7d3f54: `gate_read_at` forgets a head once its pull request is closed or has a newer head,
    so it never grows past the open heads."""
    control, _link, _github, _clock, _logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    key = repository.key
    control.gate_read_at.update({(key, 7, SHA): 0.0, (key, 7, NEW): 0.0, (key, 8, NEW): 0.0, ("other", 7, SHA): 0.0})
    # pull request 7 has the newer head NEW now, pull request 8 is closed; another repository's heads stay
    control._prune_gate_reads(repository, [labelled(NEW)])
    assert set(control.gate_read_at) == {(key, 7, NEW), ("other", 7, SHA)}


def test_a_poll_prunes_the_read_clock(tmp_path: Path) -> None:
    control, _link, github, _clock, _logs = _controller(tmp_path)
    key = control.config.repositories[0].key
    control.gate_read_at[(key, 8, NEW)] = 0.0  # a pull request that is closed now
    github.open = []
    _tick(control)
    assert control.gate_read_at == {}


def test_a_ledger_entry_that_does_not_fit_is_left_out(tmp_path: Path) -> None:
    control, _link, _github, _clock, _logs = _controller(tmp_path)
    key = control.config.repositories[0].key
    entries = [[key, 7, SHA], [key, "7", SHA], [key, 7, "abc"], "x", [key, True, SHA], [key, 7]]
    assert control._heads_of(entries) == [(key, 7, SHA)]
    assert control._heads_of("not a list") == []


def test_the_oldest_started_head_is_dropped_past_the_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`gated` keeps at most `ORDERS_SEEN_MAX` heads, oldest out first, and the ledger keeps only the rest."""
    monkeypatch.setattr(ci_controller, "ORDERS_SEEN_MAX", 2)
    control, _link, github, _clock, _logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    key = repository.key
    github.reviewed.add(NEW)
    for number in (9, 10, 11):
        asyncio.run(control._gate(repository, labelled(NEW, number=number)))
    assert github.gates == [(9, "develop"), (10, "develop"), (11, "develop")]
    assert list(control.gated) == [(key, 10, NEW), (key, 11, NEW)]
    control._save_ledger()
    ledger = json.loads(control.ledger.read_text(encoding="utf-8"))
    assert ledger["gated"] == [[key, 10, NEW], [key, 11, NEW]]


@pytest.mark.parametrize("draft", [True, False])
def test_no_start_while_the_comment_s_own_gate_may_still_dispatch(tmp_path: Path, draft: bool) -> None:
    """Review 1 of #1145 at 3178c4b4: a non-draft, or a draft labelled before the comment (also the platform's own
    Review 1, whose label comes right before it), whose comment gate is still queued gets no second gate; once that run
    ended without a dispatch the controller starts it, on a later poll."""
    control, _link, github, clock, _logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    pull = labelled(NEW, number=9, draft=draft, labels=("CI",) if draft else ())
    github.reviewed.add(NEW)
    github.due = False  # `gate_due`: the label came first and the comment's gate run is still queued
    asyncio.run(control._gate(repository, pull))
    assert github.gates == []
    assert github.due_asked == [(9, NEW, draft)]
    assert control.gated == {}
    asyncio.run(control._gate(repository, pull))
    assert github.due_asked == [(9, NEW, draft)]  # within the poll interval GitHub is not read again
    github.due = True  # the run ended without a dispatch (the light workflows have no run)
    clock[0] += control.config.poll_seconds
    asyncio.run(control._gate(repository, pull))
    assert github.gates == [(9, "develop")]


def test_light_runs_on_the_head_need_no_due_check(tmp_path: Path) -> None:
    control, _link, github, _clock, _logs = _controller(tmp_path)
    github.reviewed.add(NEW)
    github.dispatch_runs.add(NEW)
    asyncio.run(control._gate(control.config.repositories[0], labelled(NEW, number=9)))
    assert github.due_asked == []
    assert github.gates == []


def test_a_pull_request_that_is_no_draft_and_whose_comment_did_not_start_the_gate_gets_it(tmp_path: Path) -> None:
    """A Review 1 comment whose spaced JSON the gate's job condition skipped (the CI controller's parser reads it)."""
    control, link, github, _clock, _logs = _controller(tmp_path)
    github.open = [labelled(draft=False, labels=())]
    link.first[SHA] = True
    _tick(control)
    _tick(control)
    assert github.gates == [(7, "develop")]


# --- the reads at GitHub (`AppGitHub.gate_started`, `AppGitHub.gate_due`) ------------------------------------------

AUTHOR = 77
REVIEWED_AT = "2026-12-14T12:00:00Z"
NOW = datetime(2026, 12, 14, 12, 5, tzinfo=UTC).timestamp()
"""The controller's clock in the reads below: five minutes after the Review 1 comment, inside the window in which the
gate's run of the comment is looked for (`ci_github.GATE_RUN_CREATED_S`)."""
FIRST_LANES = [{"id": "conformity-a"}, {"id": "logic-a"}]
SECOND_LANES = [{"id": "conformity-b"}, {"id": "logic-b"}]
"""The lanes of the first and the second review run (`agent_cli.a38_review.RUNS`)."""


def review_comment(
    head: str = SHA, at: str = REVIEWED_AT, user: int = AUTHOR, *, comment_id: int = 1, second: bool = False
) -> dict[str, Any]:
    lanes = SECOND_LANES if second else FIRST_LANES
    block = json.dumps({"schema": "a38-review/v1", "head": head, "passes": 2, "defects": 0, "lanes": lanes})
    title = "Second review with x" if second else "First review with x"
    body = f"EN:\n{title}\n\n<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"
    return {"id": comment_id, "body": body, "user": {"id": user, "login": "a", "type": "User"}, "created_at": at}


class Actions:
    """GitHub's answers for the gate's reads; `None` for a route answers `404`."""

    def __init__(self) -> None:
        self.comments: list[Any] = [review_comment()]
        self.events: list[Any] = []
        self.gate_runs: list[Any] | None = []
        """The gate's runs of the comment event (`event=issue_comment`)."""
        self.dispatch_runs: list[Any] = []
        """The gate's dispatched runs (`event=workflow_dispatch`), in the same repository as `gate_runs`."""
        self.light: dict[str, int | None] = {"platform-pr-check.yml": 0, "platform-static.yml": 0}
        self.asked: list[str] = []
        self.failing: dict[str, int] = {}
        """Path suffix -> the error status GitHub answers there."""
        self.dispatched: list[Any] = []
        """The bodies of the gate's dispatches (`POST .../dispatches`, answered `204`)."""

    def answers(self, page: int = 1, per_page: int = 100, event: str = "issue_comment") -> dict[str, Any]:
        """Path -> JSON answer (`None`: `404`); the gate's runs of `event` one page of them, newest first as GitHub
        lists them."""
        every = self.dispatch_runs if event == "workflow_dispatch" else self.gate_runs
        if self.gate_runs is None:
            every = None  # a repository without the gate answers `404` for every event
        listed = None if every is None else every[(page - 1) * per_page : page * per_page]
        runs = None if listed is None else {"total_count": len(every or []), "workflow_runs": listed}
        found: dict[str, Any] = {
            f"/repos/{REPO}/issues/9/comments": self.comments,
            f"/repos/{REPO}/pulls/9": {"user": {"id": AUTHOR}},
            f"/repos/{REPO}/issues/9/events": self.events,
            f"/repos/{REPO}/actions/workflows/ci-after-review-1.yml/runs": runs,
        }
        for workflow, count in self.light.items():
            light = None if count is None else {"total_count": count, "workflow_runs": []}
            found[f"/repos/{REPO}/actions/workflows/{workflow}/runs"] = light
        return found

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.asked.append(f"{path}?{request.url.query.decode()}")
        if path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2099-01-15T09:00:00Z"})
        for suffix, status in self.failing.items():
            if path.endswith(suffix):
                return httpx.Response(status, json={"message": "refused"})
        if request.method == "POST" and path.endswith("/dispatches"):
            self.dispatched.append(json.loads(request.content))
            return httpx.Response(204)
        query = request.url.params
        found = self.answers(
            int(query.get("page", "1")), int(query.get("per_page", "100")), query.get("event", "issue_comment")
        ).get(path)
        return httpx.Response(404, json={"message": "Not Found"}) if found is None else httpx.Response(200, json=found)


def app_of(actions: Actions, now: float = NOW) -> AppGitHub:
    async def sleep(_seconds: float) -> None:
        return None

    return AppGitHub(config(), lambda: PEM, transport=httpx.MockTransport(actions), wall=lambda: now, sleep=sleep)


def due(actions: Actions, *, draft: bool = True, now: float = NOW) -> bool:
    return asyncio.run(app_of(actions, now).gate_due(config().repositories[0], 9, SHA, draft))


def labeled(at: str, name: str = "ci") -> dict[str, Any]:
    return {"event": "labeled", "label": {"name": name}, "created_at": at}


def test_a_label_added_after_the_comment_makes_the_gate_due() -> None:
    actions = Actions()
    actions.events = [labeled("2026-12-14T11:00:00Z"), labeled("2026-12-14T12:05:00Z", "CI")]
    assert due(actions) is True
    gate = [asked for asked in actions.asked if "ci-after-review-1.yml" in asked]
    assert len(gate) == 1  # only the dispatched runs since the label are read, never the comment's run
    assert "event=workflow_dispatch" in gate[0]
    assert "created=%3E%3D2026-12-14T12%3A05%3A00Z" in gate[0]


OWN = "gate pr 9 comment 1"
"""The name the gate gives its run of the Review 1 comment of pull request 9 (`run-name`, `ci_github.run_name`)."""


def run(name: str, status: str = "completed") -> dict[str, Any]:
    return {"display_title": name, "status": status}


OTHERS = [run(f"gate pr {number} comment {number * 10}") for number in range(20, 23)]
"""Completed runs of comments of other pull requests: every comment of the repository starts a gate run."""

DISPATCH = "gate pr 9 dispatch"
"""The name the gate gives its dispatched run for pull request 9 (`run-name`, `ci_github.dispatch_name`)."""


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting"])
def test_the_platform_s_own_dispatch_in_flight_after_the_label_is_no_due_start(status: str) -> None:
    """Review 1 of #1145 at fce60ec3: `github.update_pull_request` added `ci` after the Review 1 comment and dispatched
    the gate (`pull_update.start_gate`); while that run is queued or running it has not dispatched the light checks
    yet, so the controller starts no second gate - also when other pull requests' dispatches have ended."""
    actions = Actions()
    actions.events = [labeled("2026-12-14T12:05:00Z")]
    actions.dispatch_runs = [run("gate pr 90 dispatch"), run(DISPATCH, status), run("gate pr 8 dispatch", status)]
    assert due(actions) is False


def test_the_platform_s_own_dispatch_ended_without_light_runs_makes_the_gate_due() -> None:
    """Once the dispatched run has ended and not every light workflow has a run on the head (the caller asked
    `gate_started` first), the gate is due; a later dispatch still in flight holds it again."""
    actions = Actions()
    actions.events = [labeled("2026-12-14T12:05:00Z")]
    actions.dispatch_runs = [run(DISPATCH), run("gate pr 90 dispatch", "in_progress")]
    assert due(actions) is True
    actions.dispatch_runs = [run(DISPATCH, "queued"), run(DISPATCH)]  # the label was set again and started a new one
    assert due(actions) is False


def test_dispatched_runs_are_paged_until_a_page_is_not_full(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_github, "RUNS_PAGE", 3)
    actions = Actions()
    actions.events = [labeled("2026-12-14T12:05:00Z")]
    actions.dispatch_runs = [run(DISPATCH), *(run(f"gate pr {number} dispatch") for number in range(30, 34))]
    actions.dispatch_runs.append(run(DISPATCH, "in_progress"))  # on the second page, behind an ended one
    assert due(actions) is False
    pages = [asked for asked in actions.asked if "ci-after-review-1.yml" in asked]
    assert len(pages) == 3  # two full pages, then an empty one
    assert all("event=workflow_dispatch" in page for page in pages)


def test_a_repository_without_the_gate_is_due_after_the_label() -> None:
    actions = Actions()
    actions.events = [labeled("2026-12-14T12:05:00Z")]
    actions.gate_runs = None
    assert due(actions) is True


@pytest.mark.parametrize("draft", [True, False])
def test_a_comment_gate_still_queued_or_running_is_no_due_start(draft: bool) -> None:
    """The label came before the comment (or the pull request is no draft): its gate dispatches the light checks
    itself, so nothing is due while the gate's own run of that comment has not ended - or is not listed yet, also while
    completed runs of other pull requests' comments are (Review 1 of #1145 at 2422c07f)."""
    actions = Actions()
    actions.events = [labeled("2026-12-14T11:59:00Z")]
    for status in ("queued", "in_progress"):
        actions.gate_runs = [*OTHERS, run(OWN, status)]
        assert due(actions, draft=draft) is False
    actions.gate_runs = []
    assert due(actions, draft=draft) is False
    actions.gate_runs = list(OTHERS)  # the own run not listed yet, other pull requests' runs ended
    assert due(actions, draft=draft) is False
    actions.gate_runs = [*OTHERS, run(OWN)]
    assert due(actions, draft=draft) is True  # it ended without a dispatch: the light workflows have no run
    window = "created=2026-12-14T12%3A00%3A00Z..2026-12-14T12%3A10%3A00Z"  # the comment's run: created within 600 s
    assert any("event=issue_comment" in asked and window in asked for asked in actions.asked)
    assert any(asked.startswith(f"/repos/{REPO}/issues/9/events") for asked in actions.asked) is draft


def test_the_own_run_is_found_on_a_later_page_and_paging_ends_at_a_short_page() -> None:
    actions = Actions()
    actions.gate_runs = [run(f"gate pr 30 comment {index}") for index in range(150)] + [run(OWN)]
    assert due(actions, draft=False) is True
    assert sum("page=2" in asked for asked in actions.asked) == 1
    actions = Actions()
    actions.gate_runs = [run(f"gate pr 30 comment {index}") for index in range(150)]  # the own run not listed
    actions.asked.clear()
    assert due(actions, draft=False) is False
    pages = [asked for asked in actions.asked if "ci-after-review-1.yml" in asked]
    assert len(pages) == 2  # the second page is not full: there is no third


def test_a_run_of_another_comment_of_the_same_pull_request_is_not_the_own_run() -> None:
    actions = Actions()
    actions.gate_runs = [run("gate pr 9 comment 2"), run("gate pr 9 dispatch"), run("gate pr 90 comment 1")]
    assert due(actions, draft=False) is False


def test_no_review_1_of_the_author_for_the_head_is_never_due() -> None:
    actions = Actions()
    actions.gate_runs = [run(OWN)]
    for comments in ([], [review_comment(NEW)], [review_comment(user=5)], [{"id": 2, "body": "hi", "user": None}]):
        actions.comments = comments
        assert due(actions) is False


def test_a_repository_without_the_gate_is_due_and_bad_answers_fail() -> None:
    actions = Actions()
    actions.gate_runs = None
    assert due(actions) is True
    actions = Actions()
    actions.gate_runs = [run(OWN)]
    actions.comments = [review_comment(at="not a time")]
    assert due(actions) is False


def test_the_gate_names_its_run_after_the_pull_request_and_the_comment() -> None:
    """The run name the controller matches is the one the gate's workflow gives (`run-name`)."""
    text = (Path(__file__).resolve().parents[4] / ".github/workflows/ci-after-review-1.yml").read_text("utf-8")
    assert "format('gate pr {0} comment {1}', github.event.issue.number, github.event.comment.id)" in text
    assert "format('gate pr {0} dispatch', inputs.pr)" in text
    assert ci_github.run_name(9, 1) == OWN
    assert ci_github.dispatch_name(9) == DISPATCH


def started(actions: Actions) -> bool:
    return asyncio.run(app_of(actions).gate_started(config().repositories[0], SHA))


def test_only_runs_of_the_light_workflows_count_as_started() -> None:
    """Review 1 of #1145 at 3178c4b4: a heavy suite a person started on the head is no start of the gate."""
    actions = Actions()
    assert started(actions) is False
    assert not any(asked.startswith(f"/repos/{REPO}/actions/runs") for asked in actions.asked)  # no run of any workflow
    actions.light["platform-static.yml"] = 1
    assert started(actions) is False  # platform-pr-check has no run yet: the gate still has to dispatch it
    actions.light["platform-pr-check.yml"] = 1
    assert started(actions) is True
    actions = Actions()
    actions.light = {"platform-pr-check.yml": None, "platform-static.yml": None}  # a repository without them
    assert started(actions) is False


def test_a_head_with_only_one_light_workflow_run_is_started_again() -> None:
    """ADR-1921: a Review 1 comment from before static became required dispatched only platform-pr-check; the head
    counts as not started, so the controller starts the gate again for the missing static run."""
    actions = Actions()
    actions.light["platform-pr-check.yml"] = 1
    assert started(actions) is False
    actions = Actions()
    actions.light = {"platform-pr-check.yml": 1, "platform-static.yml": None}  # a repository without static
    assert started(actions) is True


def test_an_answer_without_a_count_is_unavailable() -> None:
    class Broken(Actions):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/platform-pr-check.yml/runs"):
                return httpx.Response(200, json={"workflow_runs": []})
            return super().__call__(request)

    with pytest.raises(GitHubUnavailable):
        started(Broken())


def test_another_error_of_a_light_workflow_is_unavailable() -> None:
    """Only a missing workflow (`404`) is skipped; any other answer of GitHub fails the read."""
    actions = Actions()
    actions.failing["/platform-pr-check.yml/runs"] = 403
    with pytest.raises(GitHubUnavailable):
        started(actions)


# --- the start at GitHub (`AppGitHub.dispatch_gate`) ----------------------------------------------------------------


def dispatch(actions: Actions) -> str:
    return asyncio.run(app_of(actions).dispatch_gate(config().repositories[0], 9, "develop"))


def test_the_gate_is_dispatched_on_the_ref_for_the_pull_request() -> None:
    actions = Actions()
    assert dispatch(actions) == "dispatched"
    assert actions.dispatched == [{"ref": "develop", "inputs": {"pr": "9"}}]
    path = f"/repos/{REPO}/actions/workflows/ci-after-review-1.yml/dispatches"
    assert any(asked.startswith(path) for asked in actions.asked)


def test_a_repository_without_the_gate_answers_absent() -> None:
    actions = Actions()
    actions.failing["/ci-after-review-1.yml/dispatches"] = 404
    assert dispatch(actions) == "absent"
    assert actions.dispatched == []


def test_another_error_of_the_dispatch_is_unavailable() -> None:
    actions = Actions()
    actions.failing["/ci-after-review-1.yml/dispatches"] = 403
    with pytest.raises(GitHubUnavailable):
        dispatch(actions)


# --- the branches of the gate's reads -------------------------------------------------------------------------------


def test_only_a_labeled_event_of_ci_with_a_time_counts() -> None:
    events: list[Any] = [
        "not an event",
        {"event": "unlabeled", "label": {"name": "ci"}, "created_at": "2026-12-14T12:01:00Z"},
        labeled("2026-12-14T12:02:00Z", "bug"),
        {"event": "labeled", "label": "ci", "created_at": "2026-12-14T12:03:00Z"},
        {"event": "labeled", "label": {"name": "ci"}, "created_at": 1_800_000_000},  # no text: no time (`_at`)
        {"event": "labeled", "label": {"name": "ci"}, "created_at": "yesterday"},
        {"event": "labeled", "label": {"name": "ci"}, "created_at": "2026-12-14T12:04:00"},  # without a zone
        labeled("2026-12-14T12:05:00Z", "Ci"),
    ]
    assert [ci_github._iso(moment) for moment in ci_github._ci_labeled(events)] == ["2026-12-14T12:05:00Z"]


def test_another_error_of_the_gate_runs_is_unavailable() -> None:
    actions = Actions()
    actions.failing["/ci-after-review-1.yml/runs"] = 403
    with pytest.raises(GitHubUnavailable):
        due(actions, draft=False)


def test_runs_that_are_no_list_are_an_invalid_response() -> None:
    class Broken(Actions):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/ci-after-review-1.yml/runs"):
                return httpx.Response(200, json={"total_count": 1, "workflow_runs": {"name": OWN}})
            return super().__call__(request)

    with pytest.raises(GitHubUnavailable, match="invalid_response"):
        due(Broken(), draft=False)


def test_every_page_full_without_the_own_run_is_not_due(monkeypatch: pytest.MonkeyPatch) -> None:
    """At most `COMMENT_PAGES` pages of runs are read; the own run on none of them: not due."""
    monkeypatch.setattr(ci_github, "COMMENT_PAGES", 2)
    monkeypatch.setattr(ci_github, "RUNS_PAGE", 3)
    actions = Actions()
    actions.gate_runs = [run(f"gate pr 30 comment {index}") for index in range(10)] + [run(OWN)]
    assert due(actions, draft=False) is False
    pages = [asked for asked in actions.asked if "ci-after-review-1.yml" in asked]
    assert len(pages) == 2
    assert "per_page=3" in pages[0]


# --- Review 2 of #1145 at 8f7d3f54 ----------------------------------------------------------------------------------

LATER = datetime(2026, 12, 14, 12, 10, 1, tzinfo=UTC).timestamp()
"""One second after the window in which the gate's run of the comment of `REVIEWED_AT` is looked for."""


def test_a_defect_free_review_2_is_not_taken_for_the_review_1_whose_gate_is_queued() -> None:
    """The Review 1 comment's gate is still queued, then a defect-free Review 2 of the head is posted, whose gate run
    has ended (it dispatches nothing for a second run): the Review 2 is no Review 1, so nothing is due."""
    actions = Actions()
    actions.comments = [review_comment(), review_comment(at="2026-12-14T12:03:00Z", comment_id=2, second=True)]
    actions.gate_runs = [run("gate pr 9 comment 2"), run(OWN, "queued")]
    assert due(actions, draft=False) is False
    assert due(actions, draft=True) is False
    actions.gate_runs = [run("gate pr 9 comment 2"), run(OWN)]  # the Review 1's own run ended without a dispatch
    assert due(actions, draft=False) is True


def test_a_review_2_after_the_platform_s_own_dispatch_holds_it_while_that_is_queued() -> None:
    """`gate pr 9 dispatch` is queued after the label `ci` came after the Review 1 comment, then a defect-free Review 2
    is posted: the label still came after the Review 1, so the queued dispatch holds the gate."""
    actions = Actions()
    actions.comments = [review_comment(), review_comment(at="2026-12-14T12:07:00Z", comment_id=2, second=True)]
    actions.events = [labeled("2026-12-14T12:05:00Z")]
    actions.dispatch_runs = [run(DISPATCH, "queued")]
    actions.gate_runs = [run("gate pr 9 comment 2")]
    assert due(actions) is False
    assert not any("event=issue_comment" in asked for asked in actions.asked)


def test_a_review_2_alone_is_never_the_review_1_of_the_head() -> None:
    actions = Actions()
    actions.comments = [review_comment(comment_id=2, second=True)]
    actions.gate_runs = [run("gate pr 9 comment 2")]
    assert due(actions, draft=False, now=LATER) is False
    assert not ci_github._block_ok(actions.comments[0]["body"], SHA)


def test_the_comment_s_run_is_looked_for_only_within_its_creation_window() -> None:
    """More than `COMMENT_PAGES` full pages of later comment runs never push the comment's own run off the pages read:
    only the runs created within `GATE_RUN_CREATED_S` of the comment are listed."""
    actions = Actions()
    asyncio.run(app_of(actions).gate_due(config().repositories[0], 9, SHA, False))
    gate = [asked for asked in actions.asked if "ci-after-review-1.yml" in asked]
    assert gate
    assert all("created=2026-12-14T12%3A00%3A00Z..2026-12-14T12%3A10%3A00Z" in asked for asked in gate)
    assert ci_github.GATE_RUN_CREATED_S == 600


@pytest.mark.parametrize(
    "runs",
    [
        [],  # GitHub never created the run, or did so outside the window
        [run("Review 1 gate"), run("gate pr 30 comment 3")],  # a run named before the gate's `run-name`
    ],
)
def test_a_comment_whose_run_is_not_listed_once_its_window_passed_is_due(runs: list[Any]) -> None:
    """Review 2 of #1145 at 8f7d3f54: a comment whose run cannot be found is no longer paged every poll forever - once
    the window has passed the head is due, and the controller dispatches it once and keeps it in its ledger."""
    actions = Actions()
    actions.gate_runs = list(runs)
    assert due(actions, draft=False) is False  # the window is still open
    assert due(actions, draft=False, now=LATER) is True
    actions.gate_runs = [*runs, run(OWN, "queued")]
    assert due(actions, draft=False, now=LATER) is False  # listed and still queued: it may dispatch yet


def test_every_page_full_without_the_own_run_is_due_once_the_window_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_github, "COMMENT_PAGES", 2)
    monkeypatch.setattr(ci_github, "RUNS_PAGE", 3)
    actions = Actions()
    actions.gate_runs = [run(f"gate pr 30 comment {index}") for index in range(10)] + [run(OWN)]
    assert due(actions, draft=False, now=LATER) is True


def test_a_head_whose_run_is_never_found_is_dispatched_once_and_kept(tmp_path: Path) -> None:
    """The controller's side: `gate_due` answers due once the window passed, the gate is dispatched once and the head
    is kept in `gated` (and the ledger), so GitHub is not paged for it again."""
    control, _link, github, clock, _logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    pull = labelled(NEW, number=9, draft=False, labels=())
    github.reviewed.add(NEW)
    github.due = False  # the window is open and the run is not listed
    asyncio.run(control._gate(repository, pull))
    github.due = True  # the window passed without the run
    clock[0] += control.config.poll_seconds
    asyncio.run(control._gate(repository, pull))
    clock[0] += control.config.poll_seconds
    asyncio.run(control._gate(repository, pull))
    assert github.gates == [(9, "develop")]
    assert github.due_asked == [(9, NEW, False), (9, NEW, False)]
    assert (repository.key, 9, NEW) in control.gated
