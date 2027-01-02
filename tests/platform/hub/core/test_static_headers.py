"""Security headers and CSP on every response type (03-api.md section 1), delivery of the web build and the SPA
fallback (06-web.md sections 2.4, 10.1, 10.2), and the absence of the legacy routes."""

from __future__ import annotations

import gc
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.responses import JSONResponse
from psycopg_pool import ConnectionPool

from agent_hub.auth.keys import ANONYMOUS, KeyContext, Principal, ResolvedKey
from agent_hub.config import HubConfig, load_config
from agent_hub.errors import HubError
from agent_hub.http.context import PRINCIPAL_KEY, ROUTE_AUTH_KEY
from agent_hub.http.headers import CSP, server_timing, signed_in
from agent_hub.http.routing import HubRouter
from agent_hub.static_routes import SPA_ROUTES, asset_path
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, Timer, figures
from tests.platform.hub.conftest import FixedClock, HubDatabase, HubHarness, hub_environ, start_hub

EXPECTED_CSP = (
    "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; "
    "form-action 'self' http://127.0.0.1:*; frame-ancestors 'none'"
)
EXPECTED_HEADERS = {
    "content-security-policy": EXPECTED_CSP,
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cross-origin-opener-policy": "same-origin",
    "permissions-policy": "publickey-credentials-get=(self), publickey-credentials-create=(self)",
}
MERGE_HISTORY = (
    "/github/DFXswiss/agent/pull/1526/merge-history/0193002d-0000-7000-8000-000000000001"
    "/0193002d-0000-7000-8000-000000000002"
)
RELEASE = MERGE_HISTORY.replace("merge-history", "release")
RELEASE_STEPS = MERGE_HISTORY.replace("merge-history", "release-steps")
RELEASE_SIGN = MERGE_HISTORY.replace("merge-history", "release-sign")
INDEX_HTML = b'<!doctype html><html><head><script type="module" src="/assets/app-1a2b.js"></script></head></html>'

router = HubRouter()


@router.get("/v1/test/loose-csp", auth="anon", right="anon")
async def loose_csp() -> JSONResponse:
    return JSONResponse({}, headers={"Content-Security-Policy": "default-src *", "Cache-Control": "max-age=60"})


def failing_resolver(_context: KeyContext, _key_id: str) -> ResolvedKey | None:
    raise RuntimeError("resolver bug")


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_bytes(INDEX_HTML)
    (tmp_path / "assets" / "app-1a2b.js").write_text("console.log(1)\n")
    (tmp_path / "assets" / "app-3c4d.css").write_text("body{}\n")
    (tmp_path / "secret.txt").write_text("outside assets\n")
    return tmp_path


@pytest.fixture
def web(
    migrated_db: HubDatabase, static_dir: Path, hub_pool: ConnectionPool[Any], clock: FixedClock
) -> Iterator[HubHarness]:
    config = load_config(hub_environ(migrated_db, AGENT_HUB_STATIC_DIR=str(static_dir)))
    resolvers = {"device.": failing_resolver}
    yield from start_hub(config, hub_pool, clock, routers=[("test", router)], resolvers=resolvers)


def assert_security_headers(response: httpx.Response) -> None:
    for name, value in EXPECTED_HEADERS.items():
        assert response.headers.get_list(name) == [value], name


def test_csp_constant_is_the_specified_one() -> None:
    assert EXPECTED_CSP == CSP


def test_script_source_allows_only_same_origin_scripts_and_their_webassembly() -> None:
    """ADR-019 as amended by ADR-563 section 11.2: `'wasm-unsafe-eval'` is the only exception of `script-src`."""
    directives = dict(part.split(" ", 1) for part in CSP.split("; "))
    assert directives["script-src"] == "'self' 'wasm-unsafe-eval'"
    assert "'unsafe-inline'" not in CSP
    assert "'unsafe-eval'" not in CSP.replace("'wasm-unsafe-eval'", "")


def test_headers_on_every_response_type(web: HubHarness) -> None:
    responses = [
        web.anon.get("/v1/config"),
        web.anon.get("/v1/nothing"),
        web.anon.post("/v1/nothing"),
        web.anon.get("/assets/app-1a2b.js"),
        web.anon.get("/assets/missing.js"),
        web.anon.get("/"),
        web.anon.get("/o/123/unknown/screen"),
        web.anon.request("HEAD", "/v1/config"),
        web.anon.post("/v1/nothing", content=b"x" * (1024 * 1024 + 1)),
        web.base.get("/v1/config", headers={"Agent-Key": "x"}),
        web.root.get("/v1/config"),
        web.anon.get("/v1/test/loose-csp"),
    ]
    for response in responses:
        assert_security_headers(response)


def test_route_headers_cannot_weaken_the_policy(web: HubHarness) -> None:
    response = web.anon.get("/v1/test/loose-csp")
    assert response.headers["content-security-policy"] == EXPECTED_CSP
    assert response.headers["cache-control"] == "max-age=60"


def test_api_responses_are_not_stored(web: HubHarness) -> None:
    assert web.anon.get("/v1/config").headers["cache-control"] == "no-store"
    assert web.anon.get("/v1/nothing").headers["cache-control"] == "no-store"


SERVER_TIMING_RE = re.compile(r"^hub;dur=[0-9]+\.[0-9]$")


@router.get("/v1/test/own-timing", auth="anon", right="anon")
async def own_timing() -> JSONResponse:
    return JSONResponse({}, headers={"Server-Timing": "db;dur=1"})


@router.get("/v1/test/signed-timing", auth="browser", right="user", read_resource="monitoring.overview")
async def signed_timing() -> JSONResponse:
    return JSONResponse({}, headers={"Server-Timing": "db;dur=1"})


@router.get("/v1/test/signed-failure", auth="browser", right="user", read_resource="monitoring.overview")
async def signed_failure() -> JSONResponse:
    raise HubError("conflict")


@pytest.fixture
def signed_web(
    migrated_db: HubDatabase, static_dir: Path, hub_pool: ConnectionPool[Any], clock: FixedClock
) -> Iterator[HubHarness]:
    """The hub with the test routes and the test keys' own resolvers (browser sessions resolve)."""
    config = load_config(hub_environ(migrated_db, AGENT_HUB_STATIC_DIR=str(static_dir)))
    yield from start_hub(config, hub_pool, clock, routers=[("test", router)])


def test_signed_in_answers_name_the_hub_time_once(signed_web: HubHarness) -> None:
    """06-web.md section 12.2a: every API answer to a signed-in caller, also an error, names the hub's own time once
    (`Server-Timing`, a route's own value replaced)."""
    session = signed_web.client(signed_web.keys.session())
    for response in (session.get("/v1/test/signed-timing"), session.get("/v1/test/signed-failure")):
        values = response.headers.get_list("server-timing")
        assert len(values) == 1, (response.status_code, response.text, values)
        assert SERVER_TIMING_RE.fullmatch(values[0]), values


def test_routes_open_to_anonymous_callers_name_no_hub_time_to_a_signed_caller(signed_web: HubHarness) -> None:
    """A signed caller of a route open to anonymous callers - the configuration, a route of its own, the sign-in
    ceremony, an unrouted path - gets no hub time either: the time of an anonymous-class route stays in the noise of the
    network for everyone (ADR-563)."""
    session = signed_web.client(signed_web.keys.session())
    answers = [
        session.get("/v1/config"),
        session.get("/v1/test/own-timing"),
        session.post("/v1/passkeys/login/begin", json={}),
        session.get("/v1/nothing"),
    ]
    for response in answers:
        assert "server-timing" not in response.headers, (response.request.url, response.status_code)


def test_signed_in_needs_a_signed_caller_of_a_signed_route() -> None:
    """`signed_in` from the scope the pipeline leaves: both the caller and the route's class count."""
    session = Principal(kind="session", key_id="s", principal_id=None, actor_kind="user")
    assert signed_in({PRINCIPAL_KEY: session, ROUTE_AUTH_KEY: "browser"})
    assert not signed_in({PRINCIPAL_KEY: session, ROUTE_AUTH_KEY: "anon"})
    assert not signed_in({PRINCIPAL_KEY: session, ROUTE_AUTH_KEY: "anon_or_browser"})
    assert not signed_in({PRINCIPAL_KEY: session, ROUTE_AUTH_KEY: "device_enroll"})
    assert not signed_in({PRINCIPAL_KEY: session})
    assert not signed_in({PRINCIPAL_KEY: ANONYMOUS, ROUTE_AUTH_KEY: "browser"})
    assert not signed_in({ROUTE_AUTH_KEY: "browser"})


def test_anonymous_answers_and_the_build_name_no_hub_time(web: HubHarness) -> None:
    """An anonymous answer never names the hub's time (ADR-563: an unknown handle answers in the timing class of a real
    one), a route's own value removed; nor do the web build and the SPA page."""
    answers = [
        web.anon.get("/v1/config"),
        web.anon.get("/v1/nothing"),
        web.anon.get("/v1/test/loose-csp"),
        web.anon.get("/v1/test/own-timing"),
        web.anon.get("/v1/test/signed-timing"),
        web.anon.get("/assets/app-1a2b.js"),
        web.anon.get("/"),
    ]
    for response in answers:
        assert "server-timing" not in response.headers, response.request.url


def test_server_timing_value() -> None:
    assert server_timing(0.01234) == (b"server-timing", b"hub;dur=12.3")
    assert server_timing(-1.0) == (b"server-timing", b"hub;dur=0.0")


def test_failure_below_the_pipeline_is_unavailable_with_headers(
    web: HubHarness, caplog: pytest.LogCaptureFixture
) -> None:
    response = web.client(web.keys.device()).get("/v1/config")
    assert response.status_code == 503
    assert response.json() == {"error": "unavailable"}
    assert "resolver bug" not in response.text
    assert_security_headers(response)
    # a failure before the authentication names no hub time (no caller is known yet)
    assert "server-timing" not in response.headers
    assert "failed before a response" in caplog.text
    head = web.base.request("HEAD", "/v1/config", headers=dict(response.request.headers))
    assert head.status_code == 503
    assert head.content == b""
    assert head.headers["content-length"] == response.headers["content-length"] == str(len(response.content))


def test_assets_are_immutable(web: HubHarness) -> None:
    response = web.anon.get("/assets/app-1a2b.js")
    assert response.status_code == 200
    assert response.text == "console.log(1)\n"
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.headers["content-type"].startswith("text/javascript")
    assert web.anon.get("/assets/app-3c4d.css").headers["content-type"].startswith("text/css")


@pytest.mark.parametrize(
    "path",
    ["/assets/missing.js", "/assets/../secret.txt", "/assets/%2e%2e/secret.txt", "/assets/..%2fsecret.txt", "/assets/"],
)
def test_assets_outside_or_missing(web: HubHarness, path: str) -> None:
    response = web.base.get(path)
    assert response.status_code == 404
    assert "outside assets" not in response.text
    if response.request.url.path.startswith("/assets/"):
        assert response.json() == {"error": "not_found"}


def test_asset_path_stays_inside(static_dir: Path) -> None:
    assert asset_path(static_dir, "app-1a2b.js") == (static_dir / "assets" / "app-1a2b.js").resolve()
    assert asset_path(static_dir, "../secret.txt") is None
    assert asset_path(static_dir, "/etc/hosts") is None
    assert asset_path(static_dir, "") is None


def concrete(path: str) -> str:
    return (
        path.replace("{org}", "0192f3a0-0000-7000-8000-000000000001")
        .replace("{wg}", "wg1")
        .replace("{task}", "task1")
        .replace("{session}", "s1")
        .replace("{subscription}", "0192f3a0-0000-7000-8000-000000000002")
        .replace("{device}", "0192f3a0-0000-7000-8000-000000000003")
        .replace("{owner}", "dfxswiss")
        .replace("{name}", "agent")
        .replace("{former}", "manage")
        .replace("{member}", "0192f3a0-0000-7000-8000-000000000005")
        .replace("{target}", "0192f3a0-0000-7000-8000-000000000006")
        .replace("{request}", "0" * 64)
    )


@pytest.mark.parametrize("path", SPA_ROUTES)
def test_every_spa_route_serves_the_page(web: HubHarness, path: str) -> None:
    response = web.anon.get(concrete(path))
    assert response.status_code == 200
    assert response.content == INDEX_HTML
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["content-type"] == "text/html; charset=utf-8"


def test_the_list_pages_of_a_task_a_whiteboard_entry_and_the_muted_users_are_answered() -> None:
    # each shows every entry of a list another page shows ten of (06-web.md section 12.3c C3)
    task = "/o/{org}/t/{task}"
    assert {
        f"{task}/links",
        f"{task}/fields",
        f"{task}/labels",
        f"{task}/queue",
        f"{task}/operations",
        f"{task}/sessions",
        f"{task}/sessions/{{session}}/record",
        f"{task}/charges",
        f"{task}/charges/people",
        f"{task}/consumption/sessions",
        f"{task}/consumption/machines",
        f"{task}/sessions/{{session}}/files",
        f"{task}/operations/{{operation}}/result",
        f"{task}/people",
        f"{task}/history",
        f"{task}/whiteboard",
        f"{task}/whiteboard/{{entry}}/history",
    } <= set(SPA_ROUTES)
    assert {"/o/{org}/whiteboard/{entry}/history", "/o/{org}/w/{wg}/whiteboard/{entry}/history"} <= set(SPA_ROUTES)
    assert "/community/mutes" in SPA_ROUTES
    # the list pages of the linked pull requests and of the own CI of a task, and of the GitHub accounts
    lists = ("pulls/linked", "ci", "ci/checks", "ci/waiting")
    assert {f"/o/{{org}}/t/{{task}}/{name}" for name in lists} <= set(SPA_ROUTES)
    assert {"/o/{org}/github/all", "/settings/connections/github"} <= set(SPA_ROUTES)
    support = "/support/{org}/{wg}/{task}"
    assert {f"{support}/sessions/{{session}}/files", f"{support}/operations/{{operation}}/result"} <= set(SPA_ROUTES)


def test_spa_routes_are_the_routes_of_the_web_spec() -> None:
    # 27 + the support area (ADR-096) + the hosted orchestrator, unassigned monitoring, "Who used how much" and the
    # platform overview of devices and VMs, and the way into the app next to the landing page (06-web.md section 2.4a),
    # and the pages of the categories (ADR-642): two of the account, two of "AI subscriptions", the organization credit;
    # "Who started whom" (ADR-715); "Organization skills" (ADR-433 section 6); and the sub-pages of the calm pages
    # (ADR-796): the full list of the people (ADR-103 section 7), the full list and one subscription of "Who used how
    # much", the full list of "Manage subscriptions", the full list of "My subscriptions", every device and one device
    # of the platform overview, and the full list of one collection of the agent vault (ADR-904 S1e); the repository
    # overview (ADR-1035 section 7, ADR-1137 sections 7 and 9): its landing page, every repository, one repository and
    # the addresses of before; the four sub-pages of the task pages (calm pages WP-1, ADR-796); the full list of a
    # task's pull requests at a glance (TASK-GLANCE); the four pages of direct messages (ADR-1050): the conversations,
    # their full list, one conversation and its full list; the eight pages of milestones (ADR-1049 section 9: the
    # overview, the full list, new, one milestone, its edit and its three full lists); cost monitoring (ADR-1010,
    # 06-web.md section 9.3): its six routes; the organization's task handling (ADR-1012, 06-web.md section 8.6); the
    # full lists of the pull requests of the default and of a workgroup (calm pages WP-6); and the page "Monitors" and
    # its full list (ADR-940, 06-web.md section 5.1d); the AI value overview (ADR-1164 section 7): its six routes;
    # the refusals and limits of one own subscription (SUB-LIMITS);
    # the full list of the runner usage of the monitoring page (08-monitoring.md section 6.3); the public page of the
    # offers and prices (06-web.md section 2.4b, KONZEPT E-84 point 8); every responsible person of the old pull
    # requests of the default and of a workgroup (PR-STALE-BY-PERSON); the merged pull requests with reviews or fixes
    # pending of the default and of a workgroup (ADR-1153 decision 8); and the task's pull requests on their own
    # sub-page of the task at a glance (#1245: a deep link was answered 404); and the GitHub-shaped deep link of one
    # pull request and its sub-page of every link (PR-DEEP-LINK, 06-web.md section 5.6b); and the open pull request
    # overview with its setting (ADR-1516) and the sub-page of its full table (owner decision of 2026-12-18); and every
    # device with central work starts of the platform overview (WORK-DISK, 06-web.md section 7.6); and the full list of
    # a task's children (WM-08, a route of work management: the web client shows not-found while it is off); and the
    # one entry "Pull Requests" (ADR-1516 section 5): every repository of the overview and one repository's open pull
    # requests; and the full lists of a task's watchers and work logs (WM-17, #1838) and the topics of work management
    # with their full list and one open topic (ADR-906 section 10, WM-18), routes of work management as well; and the
    # organization's issue types and resolutions with their full lists (WM-19a), routes of work management too; and the
    # timeline of a topic, a view of the topic shell, and its full list (WM-22, #2179: a direct load of either was
    # answered 404), routes of work management as well; and the settings of a topic, a view of the topic shell, and the
    # full list of the types it offers (WM-19b), routes of work management too; and the approval page of a production
    # deploy request and its sub-page of every approval key (ADR-849 section 7); and the automation rules (WM-15a): the
    # organization's page and its full list, the page of a rule and the full list of its runs, and a topic's view
    # "Automation" with its full list, routes of work management as well; and the sub-page of every start of checks of a
    # pull request in one workgroup (its section "Start checks"); and the status board of a topic, a view of the topic
    # shell, with the full list of one of its columns and the list of its lanes (WM-20), routes of work management too;
    # and the full list of the runs of the rules on a task (WM-15b), a route of work management as well; and the deploy
    # requests waiting for the reader (ADR-849 section 7); and the full to-do list of a task and the full list of the
    # organizations' KAS logins (ADR-418): a direct load of either was answered 404; and the backlog of a topic, a view
    # of the topic shell, with the full lists of one sprint and of the backlog proper (WM-21), routes of work management
    # too; and the list of the organizations' subscriptions that wait for an admin (ADR-796 section 13, ADR-1892);
    # and the full list of the notes of tasks about a pull request (ADR-2925); and the overview page of a GitHub
    # owner with the three lists behind its figures (ADR-2895); and the full list of the person's approval keys below
    # a workgroup's pull requests page (ADR-1821); and the organization's setting of when the hub merges with its
    # full list (ADR-1153, amendment of 2026-12-26); and the measuring runs of develop with their full list (ADR-2852)
    # and the workgroups one item of the agent vault may be used in (06-web.md section 8.5); and the repositories of a
    # GitHub owner with how much each ignores (ADR-3234); and the list pages of the administration, the account and the
    # settings (06-web.md section 12.3c); and the list pages of a task, of the versions of a whiteboard entry and of the
    # muted users, each every entry of a list another page shows ten of (06-web.md section 12.3c C3), with the two of a
    # released task that its conversation in the support area leads to (ADR-096); and the full list of the platform's
    # GitHub identities with their free share (06-web.md section 4.0); and the nights without a measuring run with the
    # rows of develop that need a person (ADR-2852); and everything behind the red branches of a repository (ADR-4679);
    # and the platform's alert rules (ADR-4754); and the operations page with its list page (ADR-4753)
    assert len(SPA_ROUTES) == 226
    assert {
        "/platform/alerts",
        "/platform/operations",
        "/platform/operations/all",
        "/o/{org}/repos/measuring",
        "/o/{org}/repos/measuring/runs/all",
        "/o/{org}/repos/measuring/nights/all",
        "/o/{org}/repos/measuring/given/all",
        "/o/{org}/w/{wg}/pulls/release-keys",
    } <= set(SPA_ROUTES)
    assert {"/o/{org}/t/{task}/todos", "/subscriptions/access/kas"} <= set(SPA_ROUTES)
    assert {
        "/o/{org}/topics/{topic}/board",
        "/o/{org}/topics/{topic}/board/columns/{column}",
        "/o/{org}/topics/{topic}/board/lanes",
    } <= set(SPA_ROUTES)
    assert {
        "/o/{org}/topics/{topic}/backlog",
        "/o/{org}/topics/{topic}/backlog/sprints/{sprint}",
        "/o/{org}/topics/{topic}/backlog/tasks",
    } <= set(SPA_ROUTES)
    assert {
        "/o/{org}/settings/automation",
        "/o/{org}/settings/automation/all",
        "/o/{org}/settings/automation/rules/{rule}",
        "/o/{org}/settings/automation/rules/{rule}/runs",
        "/o/{org}/topics/{topic}/automation",
        "/o/{org}/topics/{topic}/automation/all",
    } <= set(SPA_ROUTES)
    assert {"/o/{org}/t/{task}/watchers", "/o/{org}/t/{task}/worklogs"} <= set(SPA_ROUTES)
    assert "/o/{org}/t/{task}/rule-runs" in SPA_ROUTES
    assert {"/o/{org}/topics", "/o/{org}/topics/all", "/o/{org}/topics/{topic}"} <= set(SPA_ROUTES)
    assert {"/o/{org}/topics/{topic}/timeline", "/o/{org}/topics/{topic}/timeline/all"} <= set(SPA_ROUTES)
    assert {"/o/{org}/topics/{topic}/settings", "/o/{org}/topics/{topic}/settings/types"} <= set(SPA_ROUTES)
    assert {
        "/o/{org}/settings/issue-types",
        "/o/{org}/settings/issue-types/all",
        "/o/{org}/settings/resolutions",
        "/o/{org}/settings/resolutions/all",
    } <= set(SPA_ROUTES)
    assert {"/o/{org}/pulls/repos", "/o/{org}/pulls/repos/{owner}/{name}"} <= set(SPA_ROUTES)
    assert {"/deploy/{target}/{request}", "/deploy/{target}/{request}/keys"} <= set(SPA_ROUTES)
    assert "/o/{org}/t/{task}/children" in SPA_ROUTES
    pull = "/github/{owner}/{repo}/pull/{number}"
    assert {pull, f"{pull}/all", f"{pull}/ci-starts/{{wg}}", f"{pull}/notes/{{org}}"} <= set(SPA_ROUTES)
    lists = ("", "/tests", "/endpoints", "/ignored", "/ignored/repositories")
    assert {f"/github/{{owner}}{name}" for name in lists} <= set(SPA_ROUTES)
    assert {
        "/o/{org}/open-pulls",
        "/o/{org}/open-pulls/all",
        "/o/{org}/settings/pull-overview",
        "/o/{org}/settings/merge-rules",
        "/o/{org}/settings/merge-rules/all",
    } <= set(SPA_ROUTES)
    assert {"/o/{org}/repos/{owner}/{name}", "/o/{org}/repos/{former}", "/o/{org}/t/{task}/pulls"} <= set(SPA_ROUTES)
    assert {"/o/{org}/pulls/obligations", "/o/{org}/w/{wg}/pulls/obligations"} <= set(SPA_ROUTES)
    assert {"/subscriptions/limits/{subscription}", "/offers"} <= set(SPA_ROUTES)
    assert {"/monitors", "/monitors/all"} <= set(SPA_ROUTES)
    assert "/o/{org}/settings/task-handling" in SPA_ROUTES
    assert {
        "/o/{org}/costs",
        "/o/{org}/costs/people",
        "/o/{org}/costs/people/{user}",
        "/o/{org}/costs/people/{user}/tasks",
        "/o/{org}/costs/people/{user}/models",
        "/o/{org}/costs/tasks",
        "/o/{org}/costs/models",
        "/o/{org}/costs/value",
        "/o/{org}/costs/value/tasks",
        "/o/{org}/costs/value/people",
        "/o/{org}/costs/value/models",
        "/o/{org}/costs/value/assumptions",
        "/o/{org}/costs/value/subscriptions",
    } <= set(SPA_ROUTES)
    # the sub-pages of the task pages (calm pages WP-1, ADR-796): every task of one situation, every person of the
    # start page by person, every task of every readable workgroup and of one workgroup
    assert {"/o/{org}/situation", "/o/{org}/people", "/o/{org}/tasks/all", "/o/{org}/w/{wg}/all"} <= set(SPA_ROUTES)
    # the full lists of the pull requests of a workgroup (calm pages WP-6)
    assert {"/o/{org}/pulls/all", "/o/{org}/w/{wg}/pulls/all"} <= set(SPA_ROUTES)
    # and every responsible person of their pull requests older than 24 hours (PR-STALE-BY-PERSON)
    assert {"/o/{org}/pulls/people", "/o/{org}/w/{wg}/pulls/people"} <= set(SPA_ROUTES)
    assert "/o/{org}/messages/{member}/all" in SPA_ROUTES
    assert {"/settings/connections/vault", "/settings/connections/vault/workgroups"} <= set(SPA_ROUTES)
    assert "/o/{org}/skills" in SPA_ROUTES
    assert "/o/{org}/starts" in SPA_ROUTES
    assert "/app" in SPA_ROUTES
    assert "/orchestrator" in SPA_ROUTES
    assert "/platform/fleet" in SPA_ROUTES
    assert "/o/{org}/monitoring/unassigned" in SPA_ROUTES
    assert "/o/{org}/monitoring/runner-usage" in SPA_ROUTES
    assert "/subscriptions" in SPA_ROUTES
    assert "/subscriptions/usage" in SPA_ROUTES
    assert {
        "/subscriptions/usage/people",
        "/subscriptions/usage/all",
        "/subscriptions/usage/{subscription}",
    } <= set(SPA_ROUTES)
    assert {"/subscriptions/manage/all", "/subscriptions/all", "/subscriptions/orgs"} <= set(SPA_ROUTES)
    assert {"/platform/fleet/all", "/platform/fleet/{device}"} <= set(SPA_ROUTES)
    assert {"/settings/preferences", "/settings/connections", "/subscriptions/manage", "/subscriptions/access"} <= set(
        SPA_ROUTES
    )
    assert "/o/{org}/billing" in SPA_ROUTES
    assert "/o/{org}/skills" in SPA_ROUTES
    assert "/invite" in SPA_ROUTES
    assert "/connect" in SPA_ROUTES
    assert "/o/{org}/s/{session}" in SPA_ROUTES
    assert "/o/{org}/tasks" in SPA_ROUTES


WEB_SCREENS = Path(__file__).resolve().parents[4] / "web" / "src" / "ui" / "screens"
ROUTE_PATH = re.compile(r"\bpath:\s*'([^']*)'")


def route_pattern(path: str) -> str:
    """A route with its parameters unnamed: `/o/:org/t/:task` and `/o/{org}/t/{task}` are both `/o/{}/t/{}`."""
    return re.sub(r":[A-Za-z]\w*|\{[A-Za-z]\w*\}", "{}", path)


TOPIC_ROUTE = "/o/:org/topics/:topic"


def screen_paths() -> list[str]:
    """Every `path: '…'` of `ui/screens/*/routes.tsx`, the not-found route `*` left out."""
    return [
        path
        for file in sorted(WEB_SCREENS.glob("*/routes.tsx"))
        for path in ROUTE_PATH.findall(file.read_text(encoding="utf-8"))
        if path != "*"
    ]


def topic_view_routes() -> list[str]:
    """The routes of the views of a topic: every `path: '…'` of `ui/screens/*/topic-views.ts` is a child of the topic
    shell `/o/:org/topics/:topic` (`ui/work/topicViews.tsx`), and `''` is the topic itself (its summary)."""
    return [
        TOPIC_ROUTE if path == "" else f"{TOPIC_ROUTE}/{path}"
        for file in sorted(WEB_SCREENS.glob("*/topic-views.ts"))
        for path in ROUTE_PATH.findall(file.read_text(encoding="utf-8"))
    ]


def web_routes() -> set[str]:
    """The route patterns of the web client's screens: the routes of `ui/screens/*/routes.tsx` and the views of a topic
    below the topic shell (`ui/screens/*/topic-views.ts`), the two places a screen registers an address."""
    return {route_pattern(path) for path in [*screen_paths(), *topic_view_routes()]}


def test_spa_routes_have_the_list_pages_behind_ten_entries() -> None:
    # the pages every entry stands on where another page shows ten of them (06-web.md section 12)
    pull, settings = "/github/{owner}/{repo}/pull/{number}", "/o/{org}/w/{wg}/settings"
    assert {
        "/o/{org}/situation/organizations",
        "/o/{org}/people/{person}",
        "/o/{org}/github-quota",
        "/o/{org}/pulls/open",
        "/o/{org}/repos/{owner}/{name}/pulls",
        "/o/{org}/repos/{owner}/{name}/branches",
        # the merge section of a workgroup's settings, its deploy targets and the people to ask of one
        f"{settings}/merge-grants",
        f"{settings}/merge-managers",
        f"{settings}/deploy-targets",
        f"{settings}/deploy-targets/{{target}}/people",
        # a pull request's merge, what a release brings with its rollout, and its approval
        f"{pull}/merge-history/{{org}}/{{wg}}",
        f"{pull}/release/{{org}}/{{wg}}",
        f"{pull}/release-steps/{{org}}/{{wg}}",
        f"{pull}/release-sign/{{org}}/{{wg}}",
    } <= set(SPA_ROUTES)


def test_spa_routes_are_the_routes_of_the_web_client() -> None:
    """Every screen route loads directly (KOR-35): a new screen that the hub does not serve fails here, also a view of a
    topic, which is a child route of the topic shell and no entry of a `routes.tsx` (WM-22: the timeline)."""
    assert route_pattern("/o/:org/t/:task") == route_pattern("/o/{org}/t/{task}") == "/o/{}/t/{}"
    # a relative child path of a `routes.tsx` would name no address this test can place: a nested route is registered
    # as a view of a topic (`topic-views.ts`) or with its full path
    assert all(path.startswith("/") for path in screen_paths())
    assert {"/o/{}/topics/{}", "/o/{}/topics/{}/timeline"} <= {route_pattern(path) for path in topic_view_routes()}
    routes = web_routes()
    assert {"/", "/o/{}", "/o/{}/tasks", "/security"} <= routes
    assert {route_pattern(path) for path in SPA_ROUTES} == routes


@pytest.mark.parametrize(
    "path",
    [
        # the example of PR-DEEP-LINK, as GitHub spells it and as a person may type it
        "/github/DFXswiss/agent/pull/1526",
        "/github/dfxswiss/AGENT/pull/1526",
        # a trailing slash and a case variant of the static segments: the route of `SPA_ROUTES` matches neither, the
        # catch-all serves them with 200 (`DEEP_LINK`)
        "/github/DFXswiss/agent/pull/1526/",
        "/GitHub/DFXswiss/agent/PULL/1526",
        # a malformed number still loads the page: the web client says that it is no pull request address
        "/github/DFXswiss/agent/pull/abc",
        # the sub-page of every link, also in another spelling
        "/github/DFXswiss/agent/pull/1526/all",
        "/GITHUB/DFXswiss/agent/pull/1526/ALL/",
        # the sub-page of every start of checks in one workgroup (its route of `SPA_ROUTES`)
        "/github/DFXswiss/agent/pull/1526/ci-starts/0193002d-0000-7000-8000-000000000002",
        # the list page of the notes of tasks in one organization (ADR-2925)
        "/github/DFXswiss/agent/pull/1526/notes/0193002d-0000-7000-8000-000000000002",
        # the sub-page of every transition of its newest merge in one workgroup (its route of `SPA_ROUTES`)
        MERGE_HISTORY,
        # the sub-pages of its release section: everything it brings, every step of its rollout and its approval
        RELEASE,
        RELEASE_STEPS,
        RELEASE_SIGN,
        # the list page of the repositories of a GitHub owner, in its route and in another spelling (ADR-3234)
        "/github/DFXswiss/ignored/repositories",
        "/GitHub/DFXswiss/Ignored/Repositories/",
    ],
)
def test_the_deep_link_of_a_pull_request_serves_the_page(web: HubHarness, path: str) -> None:
    _served(web, path)


@pytest.mark.parametrize(
    "path",
    [
        # the page of a GitHub owner and its sub-pages, as their routes match them and in every other spelling
        "/github/DFXswiss",
        "/github/dfxswiss/",
        "/GitHub/DFXswiss",
        "/github/DFXswiss/tests",
        "/github/DFXswiss/endpoints/",
        "/github/DFXswiss/Ignored",
    ],
)
def test_the_page_of_a_github_owner_serves_the_page(web: HubHarness, path: str) -> None:
    _served(web, path)


def _served(web: HubHarness, path: str) -> None:
    response = web.anon.get(path)
    assert response.status_code == 200
    assert response.content == INDEX_HTML
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["content-type"] == "text/html; charset=utf-8"


@pytest.mark.parametrize(
    "path",
    [
        "/github",
        "/github/DFXswiss/tests/more",
        "/github/DFXswiss//",
        "/github/DFXswiss/agent",
        "/github/DFXswiss/agent/pull",
        "/github/DFXswiss/agent/pull/1526/files",
        "/github/DFXswiss/agent/issues/1526",
        "/github/DFXswiss/agent/pull/1526//",
        "/github/DFXswiss/agent/pull/1526/all/more",
    ],
)
def test_other_github_paths_serve_the_page_with_404(web: HubHarness, path: str) -> None:
    response = web.anon.get(path)
    assert response.status_code == 404
    assert response.content == INDEX_HTML


DEEP_LINK_PATHS = (
    "/github/DFXswiss",
    "/github/DFXswiss/tests",
    "/github/DFXswiss/endpoints",
    "/github/DFXswiss/ignored",
    "/github/DFXswiss/ignored/repositories",
    "/GitHub/DFXswiss/",
    "/github/DFXswiss/agent/pull/1526",
    "/github/DFXswiss/agent/pull/1526/all",
    "/github/DFXswiss/agent/pull/1526/ci-starts/0193002d-0000-7000-8000-000000000002",
    "/github/DFXswiss/agent/pull/1526/notes/0193002d-0000-7000-8000-000000000002",
    MERGE_HISTORY,
    RELEASE,
    RELEASE_STEPS,
    RELEASE_SIGN,
    "/GitHub/DFXswiss/agent/PULL/1526/",
    "/github/DFXswiss/agent/issues/1526",
)
"""The pages of a GitHub owner, and those of the deep link of a pull request (PR-DEEP-LINK): its route and its sub-page
in `SPA_ROUTES`, a spelling the catch-all answers with 200 (`DEEP_LINK`) and another path below `/github/` the catch-all
answers with 404."""


@pytest.mark.timing
def test_the_pages_of_the_deep_link_answer_within_the_maximum(web: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191 sections 1 and 2: every request of these pages, measured at the hub from the hand-over of the request
    to the app to the hand-over of its last byte (`Timer` of the auto-fix timing test), stays below the maximum; `WARM`
    requests of each path first, then `CALLS` measured ones; the figures are printed for the inventory (M40)."""
    timer = Timer(web.app.middleware_stack)
    monkeypatch.setattr(web.app, "middleware_stack", timer)
    for path in DEEP_LINK_PATHS:
        for _ in range(WARM):
            web.anon.get(path)
        gc.collect()
        before = len(timer.seen)
        for _ in range(CALLS):
            assert web.anon.get(path).content == INDEX_HTML
        durations = timer.seen[before:]
        assert len(durations) == CALLS
        slowest, p99, median = figures(durations)
        print(f"PR-DEEP-LINK {path}: slowest {slowest:.1f} ms, p99 {p99:.1f} ms, median {median:.1f} ms of {CALLS}")
        assert max(durations) < BOUND_SECONDS, path


PULL_REPO_PAGES = (
    "/o/0193002d-0000-7000-8000-000000000001/pulls/open",
    "/o/0193002d-0000-7000-8000-000000000001/pulls/repos",
    "/o/0193002d-0000-7000-8000-000000000001/pulls/repos/DFXswiss/agent",
    "/o/0193002d-0000-7000-8000-000000000001/w/0193002d-0000-7000-8000-000000000002/pulls/release-keys",
    "/o/0193002d-0000-7000-8000-000000000001/repos/measuring",
    "/o/0193002d-0000-7000-8000-000000000001/repos/measuring/runs/all",
    "/o/0193002d-0000-7000-8000-000000000001/repos/measuring/nights/all",
    "/o/0193002d-0000-7000-8000-000000000001/repos/measuring/given/all",
    "/o/0193002d-0000-7000-8000-000000000001/repos/DFXswiss/agent/branches",
)
"""The pages of the one entry "Pull Requests" that #1828 added to `SPA_ROUTES` (ADR-1516 section 5): every repository
of the overview and one repository's open pull requests; and the page of the person's approval keys that #2849 added
below a workgroup's pull requests (ADR-1821 section 2); and the measuring runs with their full list (ADR-2852); and the
list pages behind the ten entries of the start page, the pull requests, a repository, the settings and a release
(section 12)."""


@pytest.mark.timing
def test_the_pages_of_the_repositories_of_pull_requests_answer_within_the_maximum(
    web: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 sections 1, 2 and 6: every request of these pages, measured at the hub from the hand-over of the request
    to the app to the hand-over of its last byte, stays below the maximum; `WARM` requests of each path first, then
    `CALLS` measured ones; the figures are printed for the inventory (M62, M-PR2849, M-PR3213)."""
    timer = Timer(web.app.middleware_stack)
    monkeypatch.setattr(web.app, "middleware_stack", timer)
    for path in PULL_REPO_PAGES:
        for _ in range(WARM):
            web.anon.get(path)
        gc.collect()
        before = len(timer.seen)
        for _ in range(CALLS):
            response = web.anon.get(path)
            assert response.status_code == 200
            assert response.content == INDEX_HTML
        durations = timer.seen[before:]
        assert len(durations) == CALLS
        slowest, p99, median = figures(durations)
        print(f"PULLS-ONE-ENTRY {path}: slowest {slowest:.1f} ms, p99 {p99:.1f} ms, median {median:.1f} ms of {CALLS}")
        assert max(durations) < BOUND_SECONDS, path


LIST_PAGES = (
    "/o/0193002d-0000-7000-8000-000000000001/situation/organizations",
    "/o/0193002d-0000-7000-8000-000000000001/people/0193002d-0000-7000-8000-000000000002",
    "/o/0193002d-0000-7000-8000-000000000001/pulls/open",
    "/o/0193002d-0000-7000-8000-000000000001/repos/DFXswiss/agent/pulls",
    "/o/0193002d-0000-7000-8000-000000000001/w/0193002d-0000-7000-8000-000000000002/settings/merge-grants",
    "/o/0193002d-0000-7000-8000-000000000001/w/0193002d-0000-7000-8000-000000000002/settings/merge-managers",
    "/o/0193002d-0000-7000-8000-000000000001/w/0193002d-0000-7000-8000-000000000002/settings/deploy-targets",
    "/o/0193002d-0000-7000-8000-000000000001/w/0193002d-0000-7000-8000-000000000002/settings/deploy-targets"
    "/0193002d-0000-7000-8000-000000000003/people",
    MERGE_HISTORY,
    RELEASE,
    RELEASE_STEPS,
    RELEASE_SIGN,
    "/o/0193002d-0000-7000-8000-000000000001/github-quota",
    "/o/0193002d-0000-7000-8000-000000000001/t/0193002d-0000-7000-8000-000000000002/todos",
    "/subscriptions/access/kas",
)
"""The list pages behind the first ten entries of another page (06-web.md section 12.3c), the ones of
`test_spa_routes_have_the_list_pages_behind_ten_entries` (`github-quota`: M-PR3813), and the full lists of a task's
to-dos and of the organizations' KAS logins (M-PR5398)."""


@pytest.mark.timing
def test_the_list_pages_behind_ten_entries_answer_within_the_maximum(
    web: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 sections 1, 2 and 6, as the pages of the deep link above: `WARM` requests of each path, then `CALLS`
    measured ones at the hub, each below the maximum; the figures are printed for the inventory (M-PR3372). A page is
    `index.html` of the build and runs no statement, so the volume of the database does not change its time."""
    timer = Timer(web.app.middleware_stack)
    monkeypatch.setattr(web.app, "middleware_stack", timer)
    for path in LIST_PAGES:
        for _ in range(WARM):
            web.anon.get(path)
        gc.collect()
        before = len(timer.seen)
        for _ in range(CALLS):
            response = web.anon.get(path)
            assert (response.status_code, response.content) == (200, INDEX_HTML)
        durations = timer.seen[before:]
        assert len(durations) == CALLS
        slowest, p99, median = figures(durations)
        print(f"LIST-PAGES {path}: slowest {slowest:.1f} ms, p99 {p99:.1f} ms, median {median:.1f} ms of {CALLS}")
        assert max(durations) < BOUND_SECONDS, path


DEPLOY_PAGES = (
    "/deploy/0193002d-0000-7000-8000-000000000001/" + "a" * 64,
    "/deploy/0193002d-0000-7000-8000-000000000001/" + "a" * 64 + "/keys",
)
"""The approval page of a production deploy request and its sub-page of every approval key (ADR-849 section 7) that
#1924 added to `SPA_ROUTES`."""


@pytest.mark.timing
def test_the_pages_of_a_deploy_request_answer_within_the_maximum(
    web: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 sections 1, 2 and 6: every request of these pages, measured at the hub from the hand-over of the request
    to the app to the hand-over of its last byte, stays below the maximum; `WARM` requests of each path first, then
    `CALLS` measured ones; the figures are printed for the inventory (M-PR2211)."""
    timer = Timer(web.app.middleware_stack)
    monkeypatch.setattr(web.app, "middleware_stack", timer)
    for path in DEPLOY_PAGES:
        for _ in range(WARM):
            web.anon.get(path)
        gc.collect()
        before = len(timer.seen)
        for _ in range(CALLS):
            response = web.anon.get(path)
            assert response.status_code == 200
            assert response.content == INDEX_HTML
        durations = timer.seen[before:]
        assert len(durations) == CALLS
        slowest, p99, median = figures(durations)
        print(f"DEPLOY-APPROVAL {path}: slowest {slowest:.1f} ms, p99 {p99:.1f} ms, median {median:.1f} ms of {CALLS}")
        assert max(durations) < BOUND_SECONDS, path


DEPLOYS_PAGE = "/o/0193002d-0000-7000-8000-000000000001/deploys"
"""The full list of the reader's open deploy requests (ADR-849 section 7) that #1925 added to `SPA_ROUTES`."""


@pytest.mark.timing
def test_the_page_of_the_open_deploy_requests_answers_within_the_maximum(
    web: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 sections 1, 2 and 6: every request of the page, measured at the hub from the hand-over of the request to
    the app to the hand-over of its last byte, stays below the maximum; `WARM` requests first, then `CALLS` measured
    ones; the figures are printed for the inventory (M-PR1925)."""
    timer = Timer(web.app.middleware_stack)
    monkeypatch.setattr(web.app, "middleware_stack", timer)
    for _ in range(WARM):
        web.anon.get(DEPLOYS_PAGE)
    gc.collect()
    before = len(timer.seen)
    for _ in range(CALLS):
        response = web.anon.get(DEPLOYS_PAGE)
        assert response.status_code == 200
        assert response.content == INDEX_HTML
    durations = timer.seen[before:]
    assert len(durations) == CALLS
    slowest, p99, median = figures(durations)
    print(f"DEPLOYS-PAGE {DEPLOYS_PAGE}: slowest {slowest:.1f} ms, p99 {p99:.1f} ms, median {median:.1f} ms of {CALLS}")
    assert max(durations) < BOUND_SECONDS


WORK_STARTS_PAGE = "/platform/fleet/work-starts"
"""The sub-page of the central work starts of the platform overview (WORK-DISK, 06-web.md section 7.6) in
`SPA_ROUTES`."""


@pytest.mark.timing
def test_the_page_of_the_central_work_starts_answers_within_the_maximum(
    web: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 sections 1, 2 and 6: every request of the page, measured at the hub from the hand-over of the request to
    the app to the hand-over of its last byte, stays below the maximum; `WARM` requests first, then `CALLS` measured
    ones; the figures are printed for the inventory (M47)."""
    timer = Timer(web.app.middleware_stack)
    monkeypatch.setattr(web.app, "middleware_stack", timer)
    for _ in range(WARM):
        web.anon.get(WORK_STARTS_PAGE)
    gc.collect()
    before = len(timer.seen)
    for _ in range(CALLS):
        response = web.anon.get(WORK_STARTS_PAGE)
        assert response.status_code == 200
        assert response.content == INDEX_HTML
    durations = timer.seen[before:]
    assert len(durations) == CALLS
    slowest, p99, median = figures(durations)
    print(
        f"WORK-DISK {WORK_STARTS_PAGE}: slowest {slowest:.1f} ms, p99 {p99:.1f} ms, median {median:.1f} ms of {CALLS}"
    )
    assert max(durations) < BOUND_SECONDS


CHILDREN_PATH = "/o/01930000-0000-7000-8000-000000000001/t/01930000-0000-7000-8000-000000000002/children"
"""The page of the full list of a task's children (WM-08), a route of `SPA_ROUTES` since #1604."""


@pytest.mark.timing
def test_the_page_of_a_tasks_children_answers_within_the_maximum(
    web: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 sections 1 and 2, as the pages of the deep link above: `WARM` requests, then `CALLS` measured ones at
    the hub, each below the maximum; the figures are printed for the inventory (M48)."""
    timer = Timer(web.app.middleware_stack)
    monkeypatch.setattr(web.app, "middleware_stack", timer)
    for _ in range(WARM):
        web.anon.get(CHILDREN_PATH)
    gc.collect()
    before = len(timer.seen)
    for _ in range(CALLS):
        response = web.anon.get(CHILDREN_PATH)
        assert (response.status_code, response.content) == (200, INDEX_HTML)
    durations = timer.seen[before:]
    assert len(durations) == CALLS
    slowest, p99, median = figures(durations)
    print(f"WM-08 {CHILDREN_PATH}: slowest {slowest:.1f} ms, p99 {p99:.1f} ms, median {median:.1f} ms of {CALLS}")
    assert max(durations) < BOUND_SECONDS


@pytest.mark.parametrize("path", ["/o", "/unknown", "/o/1/t/2/extra", "/assets", "/favicon.ico"])
def test_other_paths_serve_the_page_with_404(web: HubHarness, path: str) -> None:
    response = web.anon.get(path)
    assert response.status_code == 404
    assert response.content == INDEX_HTML
    assert response.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/state"),
        ("GET", "/api/key/whoami"),
        ("POST", "/sync/push"),
        ("GET", "/auth/me"),
        ("GET", "/auth/login"),
        ("GET", "/pair"),
        ("POST", "/pair/claim"),
        ("GET", "/health"),
        ("GET", "/v1/nothing"),
    ],
)
def test_legacy_routes_do_not_exist(web: HubHarness, method: str, path: str) -> None:
    response = web.anon.request(method, path)
    assert response.status_code == 404
    if method == "GET" and not path.startswith("/v1/"):
        assert response.content == INDEX_HTML
    else:
        assert response.json() == {"error": "not_found"}


def test_without_a_build_the_page_is_unavailable(
    migrated_db: HubDatabase, tmp_path: Path, hub_pool: ConnectionPool[Any], clock: FixedClock
) -> None:
    # An empty static directory (only `.keep`), independent of a web build in the package directory (WEB-01).
    (tmp_path / ".keep").write_text("")
    config = load_config(hub_environ(migrated_db, AGENT_HUB_STATIC_DIR=str(tmp_path)))
    for hub in start_hub(config, hub_pool, clock):
        response = hub.anon.get("/login")
        assert response.status_code == 503
        assert response.json() == {"error": "unavailable"}
        assert hub.anon.get("/unknown").status_code == 503


def test_the_installable_app_files(web: HubHarness, static_dir: Path) -> None:
    """06-web.md section 10.6: the manifest and the service worker revalidated at the root, the icons for a day."""
    for path in ("/manifest.webmanifest", "/sw.js", "/icons/icon-192.png"):
        missing = web.anon.get(path)
        assert (missing.status_code, missing.json()) == (404, {"error": "not_found"}), path
    (static_dir / "manifest.webmanifest").write_text('{"name":"agent.dfx.swiss"}', encoding="utf-8")
    (static_dir / "sw.js").write_text("self.addEventListener('push', () => {});\n", encoding="utf-8")
    (static_dir / "icons").mkdir()
    (static_dir / "icons" / "icon-192.png").write_bytes(b"\x89PNG\r\n")
    manifest = web.anon.get("/manifest.webmanifest")
    assert (manifest.status_code, manifest.json()) == (200, {"name": "agent.dfx.swiss"})
    assert manifest.headers["content-type"] == "application/manifest+json"
    assert manifest.headers["cache-control"] == "no-cache"
    worker = web.anon.get("/sw.js")
    assert worker.status_code == 200
    assert worker.text.startswith("self.addEventListener")
    assert worker.headers["content-type"] == "text/javascript; charset=utf-8"
    assert worker.headers["cache-control"] == "no-cache"
    icon = web.anon.get("/icons/icon-192.png")
    assert (icon.status_code, icon.content) == (200, b"\x89PNG\r\n")
    assert (icon.headers["content-type"], icon.headers["cache-control"]) == ("image/png", "public, max-age=86400")
    for response in (manifest, worker, icon):
        assert_security_headers(response)
    for path in ("/icons/missing.png", "/icons/..%2fsecret.txt", "/icons/Icon.png", "/icons/icon.svg", "/icons/.png"):
        response = web.base.get(path)
        assert response.status_code == 404, path
        assert "outside assets" not in response.text


def test_static_dir_of_the_config(migrated_db: HubDatabase, static_dir: Path) -> None:
    config: HubConfig = load_config(hub_environ(migrated_db, AGENT_HUB_STATIC_DIR=str(static_dir)))
    assert config.static_dir == static_dir.resolve()
