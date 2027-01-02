"""`agent-platform release reviews` and `release review-start` (ADR-4749 B6, `agent_platform.release_reviews`) as the
user's agent runs them against the hub double: the state is the hub's own, the start is one task with the fixed order
and the hub's values, wrong options send nothing, each refusal says what to do, and a hub that fails is no refusal.
An answer of the hub counts only with every field of its contract and commits in the form of a commit hash, a refusal
only with its HTTP status, and a workgroup named with `--wg` only when the hub names it.

The orders are held to the files the web client's twin is held to (`web/tests/core/release/orders/`). The hub's own
side of the start: `tests/platform/hub/release/test_release_reviews.py`; both together:
`tests/platform/tool/realhub/test_release_review_realhub.py`.

Red on the old state: the tool knows neither command."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import release_reviews
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.release_review_order import RELEASE_REVIEW, SECURITY_REVIEW, Facts, review_order, review_title
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, Json, User
from .seeding import assign_device

ORDERS = Path(__file__).resolve().parents[3] / "web" / "tests" / "core" / "release" / "orders"
REPO, NUMBER = "dfxswiss/agent", 2292
BASE, HEAD, EARLIER = "c" * 40, "a" * 40, "b" * 40
EARLIER_TASK = "0190f000-0000-7000-8000-000000000001"
FACTS = Facts(REPO, NUMBER, BASE, HEAD)
ADDED = Facts(REPO, NUMBER, BASE, HEAD, from_sha=EARLIER, builds_on=(EARLIER_TASK, EARLIER))
OTHER = Facts("dfxswiss/app", 1207, BASE, HEAD)
ME, TASKS = "/v1/me/release-reviews", "/v1/tasks"
PULL = ("--pull", str(NUMBER))


def review(kind: str, **change: Any) -> Json:
    shown = {"type": kind, "state": "not_started", "can_start": True, "findings": None, "at": None, "head_sha": None}
    return {**shown, "task": None, "record_id": None, "from_sha": BASE, "builds_on": None, **change}


def view(wg: str, *, security: Json | None = None, **change: Any) -> Json:
    """What the hub answers of the open release pull request, both reviews not started, unless changed."""
    reviews = [review(RELEASE_REVIEW), review(SECURITY_REVIEW, **(security or {}))]
    kept = {"repo": REPO, "number": NUMBER, "open": True, "head_sha": HEAD, "base_sha": BASE, "start_in": [wg]}
    return {**kept, "reviews": reviews, **change}


class Scene:
    """The user's organization and workgroup with a device, and the hub's answers of the release pull request."""

    def __init__(self, tool: Tool, hub: HubFake, account: User) -> None:
        self.tool, self.hub = tool, hub
        self.org, self.wg, _device = assign_device(tool, hub, account)
        self.before = 0

    def keeps(self, *views: Json) -> None:
        """The hub keeps the release in these organizations; the first is the user's own."""
        orgs = [self.org, *(uuid7() for _ in views[1:])][: len(views)]
        listed = [{"org_id": org, **kept} for org, kept in zip(orgs, views, strict=True)]
        across = {"reviews": listed, "reviews_total": len(listed), "reviews_next_before": None}
        self.serve("GET", ME, 200, {**across, "places": [], "places_total": 0, "places_next_before": None})
        for org, kept in zip(orgs, views, strict=True):
            self.serve("GET", f"/v1/orgs/{org}/release-reviews", 200, kept)
        self.before = len(self.hub.requests)

    def serve(self, method: str, path: str, status: int, answer: Any) -> None:
        self.hub.hooks[(method, path)] = lambda body, request: (status, answer)

    def start(self, kind: str = RELEASE_REVIEW, *more: str) -> tuple[int, dict[str, Any]]:
        return self.tool.run("release", "review-start", *PULL, "--repo", REPO, "--type", kind, *more)

    def sent(self, path: str = TASKS) -> list[Any]:
        return [request for request in self.hub.requests[self.before :] if request.path == path]

    def asked(self) -> list[Any]:
        """Every request of the two commands since the hub's answers were set: the reads of the state and the start
        (the upkeep of the account before a command that writes is none of them)."""
        found = self.hub.requests[self.before :]
        return [request for request in found if request.path == TASKS or request.path.endswith("/release-reviews")]


@pytest.fixture
def scene(tool: Tool, hub: HubFake, account: User) -> Scene:
    return Scene(tool, hub, account)


# --- the fixed orders ---


@pytest.mark.parametrize(
    ("name", "kind", "facts"),
    [
        ("release-review", RELEASE_REVIEW, FACTS),
        ("security-review", SECURITY_REVIEW, FACTS),
        ("security-review-added", SECURITY_REVIEW, ADDED),
        ("release-review-other", RELEASE_REVIEW, OTHER),
        ("security-review-other", SECURITY_REVIEW, OTHER),
    ],
)
def test_an_order_is_the_text_the_web_client_sends(name: str, kind: str, facts: Facts) -> None:
    assert review_order(kind, facts) == (ORDERS / f"{name}.txt").read_text(encoding="utf-8").removesuffix("\n")


def test_a_release_review_never_adds_to_an_earlier_run_and_the_title_names_the_head() -> None:
    assert review_order(RELEASE_REVIEW, ADDED) == review_order(RELEASE_REVIEW, FACTS)
    half = Facts(REPO, NUMBER, BASE, HEAD, from_sha=EARLIER)  # the start alone names no earlier run
    assert review_order(SECURITY_REVIEW, half) == review_order(SECURITY_REVIEW, FACTS)
    assert review_title(RELEASE_REVIEW, FACTS) == f"Release review: {REPO}#{NUMBER} at {HEAD[:12]}"
    assert review_title(SECURITY_REVIEW, FACTS) == f"Security review: {REPO}#{NUMBER} at {HEAD[:12]}"


# --- the state ---


def test_the_state_is_the_hubs_answer_of_every_organization(scene: Scene) -> None:
    kept = view(scene.wg)
    scene.keeps(kept)
    code, found = scene.tool.run("release", "reviews", *PULL)
    assert (code, found["pull"], found["cut"]) == (0, f"{REPO}#{NUMBER}", False)
    assert found["orgs"] == [{"org_id": scene.org, **kept}]
    [asked] = scene.sent(ME)
    assert asked.query == {"repo": REPO, "number": str(NUMBER)}  # DFXswiss/agent unless named, in lower case


def test_the_state_of_the_named_organization_and_of_a_release_nobody_keeps(scene: Scene) -> None:
    scene.keeps(view(scene.wg))
    found = scene.tool.run("release", "reviews", *PULL, "--org", scene.org)[1]
    assert [item["org_id"] for item in found["orgs"]] == [scene.org]
    assert (len(scene.sent(ME)), len(scene.sent(f"/v1/orgs/{scene.org}/release-reviews"))) == (0, 1)
    scene.serve("GET", f"/v1/orgs/{scene.org}/release-reviews", 404, {"error": "not_found"})
    refused = scene.tool.run("release", "reviews", *PULL, "--org", scene.org)[1]
    assert (refused["reason"], refused["next"]) == (
        release_reviews.NOT_KEPT,
        NEXT_FOR_REASON[("hub_refused", release_reviews.NOT_KEPT)],
    )
    scene.keeps()
    code, found = scene.tool.run("release", "reviews", *PULL)
    assert (code, found["orgs"]) == (0, [])


def test_the_state_reads_every_page(scene: Scene) -> None:
    first, second, other = view(scene.wg), view(scene.wg, open=False), uuid7()
    pages = {
        None: {"reviews": [{"org_id": scene.org, **first}], "reviews_total": 2, "reviews_next_before": "next"},
        "next": {"part": "reviews", "reviews": [{"org_id": other, **second}], "total": 2, "next_before": None},
    }
    scene.hub.hooks[("GET", ME)] = lambda body, request: (200, pages[request.query.get("before")])
    found = scene.tool.run("release", "reviews", *PULL)[1]
    assert ([item["org_id"] for item in found["orgs"]], found["cut"]) == ([scene.org, other], False)
    assert scene.sent(ME)[-1].query == {"repo": REPO, "number": str(NUMBER), "part": "reviews", "before": "next"}


@pytest.mark.parametrize(
    "change",
    [
        {"number": NUMBER + 1},
        {"repo": "dfxswiss/app"},
        {"open": "yes"},
        {"start_in": ["no id"]},
        {"reviews": [review(SECURITY_REVIEW), review(RELEASE_REVIEW)]},
        {"reviews": [review(RELEASE_REVIEW), review(SECURITY_REVIEW, can_start="yes")]},
        {"reviews": [review(RELEASE_REVIEW), review(SECURITY_REVIEW, builds_on={"task_id": "x", "head_sha": "a"})]},
        {"reviews": [review(RELEASE_REVIEW, state=None), review(SECURITY_REVIEW)]},
    ],
    ids=["number", "repo", "open", "place", "order", "can_start", "earlier", "state"],
)
def test_an_answer_out_of_form_is_not_shown_and_starts_nothing(scene: Scene, change: Json) -> None:
    scene.keeps({**view(scene.wg), **change})
    assert scene.tool.run("release", "reviews", *PULL)[1]["reason"] == "response_invalid"
    assert scene.start()[1]["reason"] == "response_invalid"
    assert scene.sent() == []


def without(kind: str, *names: str, **change: Any) -> Json:
    """A review of the hub's answer that lacks the named fields."""
    return {name: value for name, value in review(kind, **change).items() if name not in names}


def adding(**change: Any) -> Json:
    """A security review that adds to an earlier run, the fields of that run changed."""
    built = {"task_id": EARLIER_TASK, "head_sha": EARLIER, **change}
    return review(SECURITY_REVIEW, from_sha=EARLIER, builds_on=built)


@pytest.mark.parametrize(
    "reviews",
    [
        [without(RELEASE_REVIEW, "from_sha"), review(SECURITY_REVIEW)],
        [without(RELEASE_REVIEW, "builds_on"), review(SECURITY_REVIEW)],
        [review(RELEASE_REVIEW), without(SECURITY_REVIEW, "from_sha", "builds_on")],
        [review(RELEASE_REVIEW), without(SECURITY_REVIEW, "findings")],
        [without(RELEASE_REVIEW, "head_sha"), review(SECURITY_REVIEW)],
        [review(RELEASE_REVIEW), review(SECURITY_REVIEW, from_sha=EARLIER, builds_on={"head_sha": EARLIER})],
    ],
    ids=["from_sha", "builds_on", "both", "findings", "shown-head", "earlier-task"],
)
def test_a_review_without_a_field_of_the_contract_is_not_shown_and_starts_nothing(
    scene: Scene, reviews: list[Json]
) -> None:
    """Every field of a review in the hub's contract is there before the answer is shown or a task is sealed. Red
    without that check: a missing field was read as null, or the start ended in a KeyError."""
    scene.keeps(view(scene.wg, reviews=reviews))
    assert scene.tool.run("release", "reviews", *PULL)[1]["reason"] == "response_invalid"
    for kind in (RELEASE_REVIEW, SECURITY_REVIEW):
        code, refused = scene.start(kind)
        assert (code != 0, refused["error"], refused["reason"]) == (True, "hub_refused", "response_invalid")
    assert scene.sent() == []


@pytest.mark.parametrize(
    "change",
    [
        {"head_sha": "a" * 39},
        {"head_sha": "A" * 40},
        {"head_sha": "staging"},
        {"base_sha": "main"},
        {"base_sha": "c" * 41},
        {"reviews": [review(RELEASE_REVIEW, from_sha="g" * 40), review(SECURITY_REVIEW)]},
        {"reviews": [review(RELEASE_REVIEW, head_sha="abc"), review(SECURITY_REVIEW)]},
        {"reviews": [review(RELEASE_REVIEW), adding(head_sha="b" * 12)]},
    ],
    ids=["head-short", "head-upper", "head-name", "base-name", "base-long", "from", "shown-head", "earlier-head"],
)
def test_a_commit_out_of_form_is_not_shown_and_starts_nothing(scene: Scene, change: Json) -> None:
    """Every commit of the hub's answer has the form of a commit hash (40 or 64 lower-case hex digits) before it is
    shown or put into an order. Red without that check: any text passed as a commit."""
    scene.keeps({**view(scene.wg), **change})
    assert scene.tool.run("release", "reviews", *PULL)[1]["reason"] == "response_invalid"
    for kind in (RELEASE_REVIEW, SECURITY_REVIEW):
        assert scene.start(kind)[1]["reason"] == "response_invalid"
    assert scene.sent() == []


def test_commits_of_64_digits_and_an_earlier_run_in_form_are_shown(scene: Scene) -> None:
    long = {"head_sha": "a" * 64, "base_sha": "c" * 64}
    kept = {**view(scene.wg), **long, "reviews": [review(RELEASE_REVIEW, from_sha="c" * 64), adding()]}
    scene.keeps(kept)
    code, found = scene.tool.run("release", "reviews", *PULL)
    assert (code, found["orgs"]) == (0, [{"org_id": scene.org, **kept}])


def test_an_answer_without_a_field_or_a_list_out_of_form_is_not_shown(scene: Scene) -> None:
    part = {name: value for name, value in view(scene.wg).items() if name != "start_in"}
    scene.keeps(part)
    assert scene.tool.run("release", "reviews", *PULL)[1]["reason"] == "response_invalid"
    assert scene.tool.run("release", "reviews", *PULL, "--org", scene.org)[1]["reason"] == "response_invalid"
    for listed in (None, ["no entry"], [{"org_id": "no id", **view(scene.wg)}]):
        scene.serve("GET", ME, 200, {"reviews": listed, "reviews_total": 1, "reviews_next_before": None})
        assert scene.tool.run("release", "reviews", *PULL)[1]["reason"] == "response_invalid"
    scene.serve("GET", ME, 200, {"reviews": [], "reviews_total": 0, "reviews_next_before": 7})
    assert scene.tool.run("release", "reviews", *PULL)[1]["reason"] == "response_invalid"
    assert scene.sent() == []


def test_the_state_says_when_more_organizations_follow_than_it_read(scene: Scene) -> None:
    listed = [{"org_id": scene.org, **view(scene.wg)}]
    scene.serve("GET", ME, 200, {"reviews": listed, "reviews_next_before": "next", "next_before": "next"})
    found = scene.tool.run("release", "reviews", *PULL)[1]
    assert (len(found["orgs"]), found["cut"]) == (release_reviews.PAGES_MAX, True)
    assert len(scene.sent(ME)) == release_reviews.PAGES_MAX


def test_a_release_no_organization_keeps_starts_nothing(scene: Scene) -> None:
    scene.keeps()
    code, refused = scene.start()
    assert (code != 0, refused["error"], refused["reason"]) == (True, "hub_refused", release_reviews.NOT_KEPT)
    assert scene.sent() == []
    scene.serve("GET", f"/v1/orgs/{scene.org}/release-reviews", 503, {"error": "unavailable"})
    failed = scene.start(RELEASE_REVIEW, "--org", scene.org)[1]
    assert (failed["ok"], "reason" in failed) == (False, False)  # a hub that fails is no release nobody keeps


# --- the start ---


@pytest.mark.parametrize("kind", [RELEASE_REVIEW, SECURITY_REVIEW])
def test_the_agent_starts_a_review_with_the_hubs_values_and_the_fixed_order(scene: Scene, kind: str) -> None:
    scene.keeps(view(scene.wg))
    code, started = scene.start(kind)
    assert code == 0, started
    asked = {"repo": REPO, "number": NUMBER, "type": kind, "head_sha": HEAD, "base_sha": BASE, "from_sha": BASE}
    assert started["review"] == {**asked, "builds_on": None}
    assert (started["wg_id"], started["title"]) == (scene.wg, review_title(kind, FACTS))
    [sent] = scene.sent()
    assert sent.agent is not None  # the agent's own key signed the start
    body = scene.hub.tasks[started["task_id"]]["body"]
    assert (body["wg_id"], body["release_review"]) == (scene.wg, started["review"])
    assert {"modes", "handling", "todos", "start", "analysis"} & set(body) == set()  # a review takes none of them
    shown = scene.tool.run("task", "show", "--task", started["task_id"])[1]
    assert (shown["title"], shown["events"][-1]["body"]["text"]) == (started["title"], review_order(kind, FACTS))


def test_a_security_review_adds_to_the_earlier_run_the_hub_names(scene: Scene) -> None:
    earlier = {"from_sha": EARLIER, "builds_on": {"task_id": EARLIER_TASK, "head_sha": EARLIER}}
    scene.keeps(view(scene.wg, security=earlier))
    started = scene.start(SECURITY_REVIEW, "--head", HEAD)[1]
    assert (started["review"]["from_sha"], started["review"]["builds_on"]) == (EARLIER, EARLIER_TASK)
    text = scene.tool.run("task", "show", "--task", started["task_id"])[1]["events"][-1]["body"]["text"]
    assert (text, "## The earlier run" in text) == (review_order(SECURITY_REVIEW, ADDED), True)
    # the release review of the same page reads from the tip of `main`
    assert scene.start(RELEASE_REVIEW)[1]["review"]["from_sha"] == BASE


def test_the_start_goes_to_the_named_workgroup_and_organization(scene: Scene) -> None:
    other = uuid7()
    scene.keeps(view(other, start_in=[other, scene.wg]))  # the hub names another workgroup first
    started = scene.start(RELEASE_REVIEW, "--wg", scene.wg)[1]
    assert (started["ok"], started["wg_id"]) == (True, scene.wg)
    assert len(scene.sent(f"/v1/orgs/{scene.org}/release-reviews")) == 1  # the organization of the workgroup


@pytest.mark.parametrize("others", [0, 1], ids=["no-workgroup", "another-workgroup"])
def test_a_named_workgroup_the_hub_does_not_name_creates_no_task(scene: Scene, others: int) -> None:
    """`--wg` is one of `start_in`, checked before the task is created. Red without that check: the task was
    sealed and sent for a workgroup without the grant."""
    scene.keeps(view(scene.wg, start_in=[uuid7() for _ in range(others)]))
    known = set(scene.hub.tasks)
    code, refused = scene.start(RELEASE_REVIEW, "--wg", scene.wg)
    assert (code != 0, refused["error"], refused["reason"]) == (True, "hub_refused", "no_grant")
    assert refused["next"] == NEXT_FOR_REASON[("hub_refused", "release_review_no_grant")]
    assert (scene.sent(), set(scene.hub.tasks)) == ([], known)
    assert len(scene.sent(f"/v1/orgs/{scene.org}/release-reviews")) == 1  # refused after the one read of the state


def test_several_organizations_need_a_name(scene: Scene) -> None:
    scene.keeps(view(scene.wg), view(scene.wg))
    code, refused = scene.start()
    assert (code != 0, refused["error"], refused["reason"]) == (True, "invalid_argument", "org")
    assert len(refused["org_ids"]) == 2
    assert scene.sent() == []
    assert scene.start(RELEASE_REVIEW, "--org", scene.org)[1]["ok"] is True


# --- wrong options send nothing ---


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        (("--pull", "0"), "pull"),
        (("--pull", str(2**31)), "pull"),
        (("--pull", "7", "--repo", "no repository"), "repo"),
        (("--pull", "7", "--repo", "owner/name/more"), "repo"),
        (("--pull", "7", "--type", "review"), "type"),
        (("--pull", "7", "--head", "abc"), "head"),
        (("--pull", "7", "--head", "A" * 40), "head"),
        (("--pull", "7", "--org", "no-id"), "org"),
        (("--pull", "7", "--wg", "no-id"), "wg"),
        (("--pull", "7", "--org", EARLIER_TASK, "--wg", EARLIER_TASK), "org"),
    ],
)
def test_a_wrong_option_is_refused_before_anything_is_sent(scene: Scene, options: tuple[str, ...], reason: str) -> None:
    scene.keeps(view(scene.wg))
    given = options if "--type" in options else (*options, "--type", RELEASE_REVIEW)
    code, refused = scene.tool.run("release", "review-start", *given)
    assert (code != 0, refused["error"], refused["reason"]) == (True, "invalid_argument", reason)
    assert scene.asked() == []
    if {"--type", "--head", "--wg"} & set(options) == set():
        assert scene.tool.run("release", "reviews", *options)[1]["reason"] == reason
        assert scene.asked() == []


# --- refusals ---


def held(**change: Any) -> list[Json]:
    """Both reviews, the release review one that does not start now."""
    return [review(RELEASE_REVIEW, can_start=False, **change), review(SECURITY_REVIEW)]


@pytest.mark.parametrize(
    ("change", "more", "reason"),
    [
        ({"head_sha": EARLIER}, ("--head", HEAD), "stale_head"),
        ({"open": False}, (), "not_open"),
        ({"reviews": held(state="running")}, (), "exists"),
        ({"reviews": held(state="passed")}, (), "exists"),
        ({"start_in": []}, (), "no_grant"),
        ({"reviews": held()}, (), release_reviews.NOT_OFFERED),
        ({"base_sha": None}, (), release_reviews.NOT_OFFERED),
    ],
    ids=["head", "closed", "running", "passed", "grant", "not-offered", "base"],
)
def test_what_the_hubs_state_rules_out_seals_no_task(
    scene: Scene, change: Json, more: tuple[str, ...], reason: str
) -> None:
    scene.keeps({**view(scene.wg), **change})
    code, refused = scene.start(RELEASE_REVIEW, *more)
    assert (code != 0, refused["error"], refused["reason"]) == (True, "hub_refused", reason)
    key = ("hub_refused", f"release_review_{reason.removeprefix('release_review_')}")
    assert refused["next"] == NEXT_FOR_REASON[key]
    assert scene.sent() == []


def test_the_earlier_run_the_hub_does_not_name_starts_nothing(scene: Scene) -> None:
    scene.keeps(view(scene.wg, security={"from_sha": EARLIER, "builds_on": {"task_id": None, "head_sha": EARLIER}}))
    assert scene.start(SECURITY_REVIEW)[1]["reason"] == release_reviews.NOT_OFFERED
    assert scene.sent() == []


def test_an_agent_of_a_session_stays_refused(scene: Scene) -> None:
    scene.keeps(view(scene.wg))
    scene.serve("POST", TASKS, 403, {"error": "mode_needs_instruction"})
    code, refused = scene.start()
    assert (code != 0, refused["error"], refused["reason"]) == (True, "hub_refused", "release_review_session")
    assert (refused["hub_error"], refused["status"]) == ("mode_needs_instruction", 403)
    assert refused["next"] == NEXT_FOR_REASON[("hub_refused", "release_review_session")]
    assert len(scene.sent()) == 1  # sent once, never again in another form
    assert scene.hub.tasks.get(refused.get("task_id", "")) is None


@pytest.mark.parametrize(
    ("status", "code", "reason"),
    [
        (403, "forbidden", "no_grant"),
        *((409, "conflict", reason) for reason in release_reviews.REASONS),
    ],
)
def test_the_hubs_refusal_comes_with_its_reason_and_what_to_do(
    scene: Scene, status: int, code: str, reason: str
) -> None:
    scene.keeps(view(scene.wg))
    scene.serve("POST", TASKS, status, {"error": code, "detail": {"reason": reason}})
    refused = scene.start()[1]
    assert (refused["error"], refused["hub_error"], refused["status"]) == ("hub_refused", code, status)
    assert refused["reason"] == reason
    assert refused["next"] == NEXT_FOR_REASON[("hub_refused", f"release_review_{reason}")]


def test_every_reason_has_its_own_next_step() -> None:
    named = [*release_reviews.REASONS, *release_reviews.FORBIDDEN, *release_reviews.CODES.values()]
    named += [release_reviews.NOT_KEPT, release_reviews.NOT_OFFERED, release_reviews.NOT_TAKEN]
    keys = [("hub_refused", f"release_review_{name.removeprefix('release_review_')}") for name in named]
    assert len({NEXT_FOR_REASON[key] for key in keys}) == len(named)


# --- a hub that fails is no refusal ---


@pytest.mark.parametrize(
    "error",
    [
        PlatformError("hub_unreachable"),
        PlatformError("hub_timeout"),
        PlatformError("hub_refused", hub_error="rate_limited", status=429, retry_after=3),
        PlatformError("hub_refused", hub_error="unavailable", status=503),
        PlatformError("hub_refused", hub_error="internal", status=500),
        PlatformError("hub_refused", hub_error="conflict", status=409),
        PlatformError("hub_refused", hub_error="forbidden", status=403),
    ],
    ids=["unreachable", "timeout", "429", "503", "500", "conflict-without-reason", "forbidden-without-reason"],
)
def test_a_failure_that_is_no_refusal_of_the_start_is_passed_on(error: PlatformError) -> None:
    assert release_reviews.refusal(error) is error


REFUSALS = [
    ("conflict", {"reason": "exists"}),
    ("conflict", {"reason": "stale_head"}),
    ("forbidden", {"reason": "no_grant"}),
    ("mode_needs_instruction", {}),
]
"""Bodies of the hub that name a refusal of a start."""
NOT_TAKEN = NEXT_FOR_REASON[("hub_refused", release_reviews.NOT_TAKEN)]


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
@pytest.mark.parametrize(("code", "detail"), REFUSALS, ids=["exists", "stale-head", "no-grant", "session"])
def test_a_refusal_in_the_body_of_a_429_or_5xx_is_no_refusal(status: int, code: str, detail: Json) -> None:
    """A code is a refusal only with its HTTP status. Red without that rule: the body of a failing hub ended the start
    as refused for good, and the task ID of the send was dropped."""
    error = PlatformError("hub_refused", hub_error=code, status=status, task_id=EARLIER_TASK)
    error.detail = dict(detail)
    passed = release_reviews.refusal(error)
    assert passed is error
    shown = passed.to_json()
    assert (shown["error"], shown["hub_error"], shown["status"]) == ("hub_refused", code, status)
    assert ("reason" in shown, shown["task_id"], shown["next"]) == (False, EARLIER_TASK, NOT_TAKEN)


@pytest.mark.parametrize(
    ("code", "status", "detail"),
    [
        ("conflict", 403, {"reason": "exists"}),
        ("conflict", 400, {"reason": "not_open"}),
        ("forbidden", 409, {"reason": "no_grant"}),
        ("forbidden", 401, {"reason": "no_grant"}),
        ("mode_needs_instruction", 409, {}),
        ("conflict", None, {"reason": "exists"}),
    ],
)
def test_a_refusal_with_another_status_than_its_own_is_passed_on(code: str, status: int | None, detail: Json) -> None:
    """Red without the rule of the status: the code and the reason alone made the refusal."""
    error = PlatformError("hub_refused", hub_error=code, status=status, task_id=EARLIER_TASK)
    error.detail = dict(detail)
    assert release_reviews.refusal(error) is error
    assert ("reason" in error.fields, error.fields["task_id"]) == (False, EARLIER_TASK)


def test_the_next_step_of_a_start_the_hub_did_not_take_names_the_task_and_the_way_on() -> None:
    assert all(word in NOT_TAKEN for word in ("`task_id`", "`status`", "release reviews --pull", "again"))
    rate = PlatformError("hub_refused", hub_error="rate_limited", status=429, retry_after=3, task_id=EARLIER_TASK)
    shown = release_reviews.refusal(rate).to_json()
    assert (shown["next"], shown["retry_after"], shown["task_id"]) == (NOT_TAKEN, 3, EARLIER_TASK)
    lost = PlatformError("hub_timeout", task_id=EARLIER_TASK)  # no answer at all keeps its own next step
    assert release_reviews.refusal(lost).to_json()["next"] != NOT_TAKEN


@pytest.mark.parametrize("status", [500, 503])
def test_a_failing_hub_that_names_a_refusal_keeps_the_task_id_of_the_send(scene: Scene, status: int) -> None:
    """Red without the rule of the status: the command answered `exists` and named no task."""
    scene.keeps(view(scene.wg))
    scene.serve("POST", TASKS, status, {"error": "conflict", "detail": {"reason": "exists"}})
    code, failed = scene.start()
    assert (code != 0, failed["ok"], failed["error"], "reason" in failed) == (True, False, "hub_refused", False)
    assert (failed["hub_error"], failed["status"], failed["next"]) == ("conflict", status, NOT_TAKEN)
    sent = [json.loads(request.raw)["task_id"] for request in scene.sent()]
    assert set(sent) == {failed["task_id"]}  # the start was sent, and every send used this ID


@pytest.mark.parametrize(("method", "path"), [("POST", TASKS), ("GET", ME)])
def test_a_failing_hub_is_never_shown_as_a_refusal(scene: Scene, method: str, path: str) -> None:
    scene.keeps(view(scene.wg))
    scene.serve(method, path, 503, {"error": "unavailable"})
    code, failed = scene.start()
    assert (code != 0, failed["ok"], "reason" in failed) == (True, False, False)
    if method == "GET":
        assert scene.sent() == []
        shown = scene.tool.run("release", "reviews", *PULL)[1]
        assert (shown["ok"], "reason" in shown) == (False, False)
