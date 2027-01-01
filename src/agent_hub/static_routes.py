"""Delivery of the web build (06-web.md sections 2.4, 10.1 and 10.2).

`npm run build` writes `index.html` and the content-hashed `assets/` into the static directory
(`AGENT_HUB_STATIC_DIR`, default the package's `static/`). `/assets/<file>` is served with
`Cache-Control: public, max-age=31536000, immutable`; `index.html` with `Cache-Control: no-cache` for every SPA route
of 06-web.md section 2.4 (status 200, also every spelling of the page of a GitHub owner and of the deep link of a pull
request, `DEEP_LINK`) and, for any other path outside `/v1/` and `/assets/`, with status 404 so the client shows its
not-found screen. Unknown API and asset paths get the JSON `404 not_found`; without a build the page is
`503 unavailable`.
`GET /build-manifest.json` delivers the build manifest unchanged and revalidated (`no-cache`): the security page
hashes its exact bytes into the build hash (06-web.md sections 10.3 and 10.5); without a build it is the JSON
`404 not_found`. `GET /agents.md` delivers the guide for AI agents of the build (its one source
`src/agent_platform/guide.md`, written into the build by the web client; ADR-056, ADR-492) as `text/markdown`,
revalidated; without it the JSON `404 not_found`. The installable app (06-web.md section 10.6):
`GET /manifest.webmanifest` (the web app manifest, `application/manifest+json`) and `GET /sw.js` (the push-only
service worker, `text/javascript`; a worker's script must stay at the root to control the whole origin) are delivered
revalidated (`no-cache`), so a new build reaches every installed app with its next start; `GET /icons/<name>.png`
delivers the app icons for a day. Without the file each is the JSON `404 not_found`. The security headers (CSP) are
set by `agent_hub.http.headers` on every response.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.responses import FileResponse, Response

from agent_hub.errors import HubError
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import API_PREFIX, HubRouter

MANIFEST_FILE = "build-manifest.json"
GUIDE_FILE = "agents.md"
ASSET_CACHE = "public, max-age=31536000, immutable"
PAGE_CACHE = "no-cache"
APP_MANIFEST_FILE = "manifest.webmanifest"
WORKER_FILE = "sw.js"
ICON_CACHE = "public, max-age=86400"
ICON_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\.png")
# 06-web.md section 2.4, path parameters as single segments; the same set as the route patterns of the web client
# (`web/src/ui/screens/*/routes.tsx`, checked by `test_spa_routes_are_the_routes_of_the_web_client`).
SPA_ROUTES = (
    "/",
    "/app",
    "/invite",
    "/connect",
    "/login",
    "/recover",
    "/o/{org}",
    "/o/{org}/situation",
    "/o/{org}/situation/organizations",
    "/o/{org}/people",
    "/o/{org}/people/{person}",
    "/o/{org}/deploys",
    "/o/{org}/github-quota",
    "/o/{org}/tasks",
    "/o/{org}/tasks/all",
    "/o/{org}/w/{wg}",
    "/o/{org}/w/{wg}/all",
    "/o/{org}/t/{task}",
    "/o/{org}/t/{task}/pulls",
    "/o/{org}/t/{task}/pulls/linked",
    "/o/{org}/t/{task}/ci",
    "/o/{org}/t/{task}/ci/checks",
    "/o/{org}/t/{task}/ci/waiting",
    # the list pages of a task: every entry of a list its page shows ten of (06-web.md section 12.3c C3)
    "/o/{org}/t/{task}/links",
    "/o/{org}/t/{task}/fields",
    "/o/{org}/t/{task}/labels",
    "/o/{org}/t/{task}/queue",
    "/o/{org}/t/{task}/operations",
    "/o/{org}/t/{task}/sessions",
    "/o/{org}/t/{task}/sessions/{session}/record",
    "/o/{org}/t/{task}/charges",
    "/o/{org}/t/{task}/charges/people",
    "/o/{org}/t/{task}/consumption/sessions",
    "/o/{org}/t/{task}/consumption/machines",
    "/o/{org}/t/{task}/sessions/{session}/files",
    "/o/{org}/t/{task}/operations/{operation}/result",
    "/o/{org}/t/{task}/people",
    "/o/{org}/t/{task}/history",
    "/o/{org}/t/{task}/whiteboard",
    "/o/{org}/t/{task}/whiteboard/{entry}/history",
    "/o/{org}/t/{task}/children",
    # the full lists of a task's watchers and work logs (WM-17, #1838); the web client hides them while the feature is
    # off
    "/o/{org}/t/{task}/watchers",
    "/o/{org}/t/{task}/worklogs",
    # the full to-do list of a task (docs/platform/pull-request-records.md); the web client hides it while the feature
    # is off
    "/o/{org}/t/{task}/todos",
    # the full list of the runs of the rules on a task (ADR-906 section 10, WM-15b); the web client hides it while the
    # feature is off
    "/o/{org}/t/{task}/rule-runs",
    # the navigation of work management (ADR-906 section 10, WM-18): the topics, their full list and one open topic
    "/o/{org}/topics",
    "/o/{org}/topics/all",
    "/o/{org}/topics/{topic}",
    # a topic's view "Timeline" and its full list (ADR-906 sections 5 and 10, WM-22); the view is a child route of the
    # topic shell (`web/src/ui/screens/timeline/topic-views.ts`), the full list a route of its own
    "/o/{org}/topics/{topic}/timeline",
    "/o/{org}/topics/{topic}/timeline/all",
    # a topic's view "Board", the full list of one of its columns and the list of its lanes (ADR-906 sections 3 and 10,
    # WM-20); the view is a child route of the topic shell (`web/src/ui/screens/board/topic-views.ts`), the lists
    # routes of their own
    "/o/{org}/topics/{topic}/board",
    "/o/{org}/topics/{topic}/board/columns/{column}",
    "/o/{org}/topics/{topic}/board/lanes",
    # a topic's view "Backlog" and the full lists of one sprint and of the backlog proper (ADR-906 sections 4 and 10,
    # WM-21); the view is a child route of the topic shell (`web/src/ui/screens/backlog/topic-views.ts`), the lists
    # routes of their own
    "/o/{org}/topics/{topic}/backlog",
    "/o/{org}/topics/{topic}/backlog/sprints/{sprint}",
    "/o/{org}/topics/{topic}/backlog/tasks",
    # a topic's view "Settings" and the full list of the types it offers (ADR-906 section 10, WM-19b); the view is a
    # child route of the topic shell (`web/src/ui/screens/topic-settings/topic-views.ts`), the full list a route of
    # its own
    "/o/{org}/topics/{topic}/settings",
    "/o/{org}/topics/{topic}/settings/types",
    # the organization's configuration of work management (ADR-906 section 10, WM-19a): issue types and resolutions
    "/o/{org}/settings/issue-types",
    "/o/{org}/settings/issue-types/all",
    "/o/{org}/settings/resolutions",
    "/o/{org}/settings/resolutions/all",
    # the automation rules (ADR-906 section 8, WM-15a): the organization's page and its full list, the page of a rule
    # and the full list of its runs, and a topic's view "Automation" - a child route of the topic shell
    # (`web/src/ui/screens/automation/topic-views.ts`) - with its full list, a route of its own
    "/o/{org}/settings/automation",
    "/o/{org}/settings/automation/all",
    "/o/{org}/settings/automation/rules/{rule}",
    "/o/{org}/settings/automation/rules/{rule}/runs",
    "/o/{org}/topics/{topic}/automation",
    "/o/{org}/topics/{topic}/automation/all",
    "/o/{org}/s/{session}",
    "/o/{org}/whiteboard",
    "/o/{org}/w/{wg}/whiteboard",
    # every version of one whiteboard entry
    "/o/{org}/whiteboard/{entry}/history",
    "/o/{org}/w/{wg}/whiteboard/{entry}/history",
    "/o/{org}/members",
    "/o/{org}/members/all",
    "/o/{org}/members/invites",
    "/o/{org}/members/{member}/access/{kind}",
    "/o/{org}/messages",
    "/o/{org}/messages/all",
    "/o/{org}/messages/{member}",
    "/o/{org}/messages/{member}/all",
    "/o/{org}/workgroups",
    "/o/{org}/workgroups/{wg}/vms",
    "/o/{org}/pulls",
    # every open pull request of the core repositories, the list page behind the ten of `/pulls` (06-web.md 12.3c)
    "/o/{org}/pulls/open",
    # the one entry "Pull Requests" (ADR-1516 section 5): every repository of the overview and one repository's
    "/o/{org}/pulls/repos",
    "/o/{org}/pulls/repos/{owner}/{name}",
    "/o/{org}/pulls/all",
    "/o/{org}/pulls/people",
    "/o/{org}/pulls/obligations",
    "/o/{org}/w/{wg}/pulls",
    "/o/{org}/w/{wg}/pulls/all",
    "/o/{org}/w/{wg}/pulls/people",
    "/o/{org}/w/{wg}/pulls/obligations",
    # every approval key of the person, the full list of the card "Production release" (ADR-1821 section 2)
    "/o/{org}/w/{wg}/pulls/release-keys",
    "/o/{org}/repos",
    "/o/{org}/repos/all",
    # the measuring runs of develop, the list of every one of them, the list of the nights without one and the list of
    # the rows that need a person (ADR-2852)
    "/o/{org}/repos/measuring",
    "/o/{org}/repos/measuring/runs/all",
    "/o/{org}/repos/measuring/nights/all",
    "/o/{org}/repos/measuring/given/all",
    "/o/{org}/repos/{owner}/{name}",
    "/o/{org}/repos/{owner}/{name}/pulls",
    # everything behind the red branches of the repository (ADR-4679)
    "/o/{org}/repos/{owner}/{name}/branches",
    # an address of before (the watched repository, the retired manage page) that the web client leads to `/repos`
    "/o/{org}/repos/{former}",
    # the former addresses of the open pull request overview (ADR-1516), which the web client leads to `/pulls`
    "/o/{org}/open-pulls",
    "/o/{org}/open-pulls/all",
    "/o/{org}/starts",
    "/o/{org}/w/{wg}/settings",
    "/o/{org}/w/{wg}/settings/logs",
    "/o/{org}/w/{wg}/settings/profiles",
    "/o/{org}/w/{wg}/settings/merge-grants",
    "/o/{org}/w/{wg}/settings/merge-managers",
    # the deploy targets of the workgroup and the people to ask of one of them (ADR-849 section 4)
    "/o/{org}/w/{wg}/settings/deploy-targets",
    "/o/{org}/w/{wg}/settings/deploy-targets/{target}/people",
    "/o/{org}/devices",
    "/o/{org}/devices/all",
    "/o/{org}/devices/invites",
    "/o/{org}/devices/{device}",
    "/o/{org}/devices/{device}/vms",
    "/o/{org}/monitoring",
    "/o/{org}/monitoring/unassigned",
    "/o/{org}/monitoring/runner-usage",
    "/o/{org}/audit",
    "/o/{org}/github",
    "/o/{org}/github/all",
    "/o/{org}/billing",
    "/o/{org}/billing/credits",
    "/o/{org}/billing/days",
    "/o/{org}/billing/workgroups",
    "/o/{org}/billing/people",
    "/o/{org}/billing/prices",
    "/o/{org}/billing/market-prices",
    "/o/{org}/costs",
    "/o/{org}/costs/people",
    "/o/{org}/costs/people/{user}",
    "/o/{org}/costs/people/{user}/tasks",
    "/o/{org}/costs/people/{user}/models",
    "/o/{org}/costs/tasks",
    "/o/{org}/costs/models",
    # the pages of the AI value overview (ADR-1164 section 7); the web client hides them while the feature is off
    "/o/{org}/costs/value",
    "/o/{org}/costs/value/tasks",
    "/o/{org}/costs/value/people",
    "/o/{org}/costs/value/models",
    "/o/{org}/costs/value/assumptions",
    "/o/{org}/costs/value/subscriptions",
    "/o/{org}/skills",
    "/o/{org}/settings/task-handling",
    # the setting of the open pull request overview (ADR-1516)
    "/o/{org}/settings/pull-overview",
    # when the hub merges (ADR-1153, amendment of 2026-12-26): the first rules and the full list
    "/o/{org}/settings/merge-rules",
    "/o/{org}/settings/merge-rules/all",
    # the pages of milestones (ADR-1049 section 9); the web client hides them while the feature is off
    "/o/{org}/milestones",
    "/o/{org}/milestones/all",
    "/o/{org}/milestones/new",
    "/o/{org}/milestones/{milestone}",
    "/o/{org}/milestones/{milestone}/edit",
    "/o/{org}/milestones/{milestone}/prs",
    "/o/{org}/milestones/{milestone}/tasks",
    "/o/{org}/milestones/{milestone}/items",
    "/monitors",
    "/monitors/all",
    "/notifications",
    "/orchestrator",
    "/community",
    # every muted user, for a moderator
    "/community/mutes",
    "/support",
    "/support/{org}/{wg}",
    "/support/{org}/{wg}/{task}",
    # the two list pages of a released task, below its conversation (06-web.md section 12.3c C3)
    "/support/{org}/{wg}/{task}/sessions/{session}/files",
    "/support/{org}/{wg}/{task}/operations/{operation}/result",
    "/settings",
    "/settings/passkeys",
    "/settings/confirmations",
    "/settings/agents",
    "/settings/activity",
    "/settings/preferences",
    "/settings/preferences/push",
    "/settings/connections",
    "/settings/connections/github",
    "/settings/connections/mailboxes",
    "/settings/connections/mailboxes/workgroups",
    "/settings/connections/vault",
    "/settings/connections/vault/workgroups",
    "/subscriptions",
    "/subscriptions/all",
    # the organizations' subscriptions that need an admin (ADR-1892); the web client hides it while the feature is off
    "/subscriptions/orgs",
    "/subscriptions/paused",
    "/subscriptions/limits/{subscription}",
    "/subscriptions/usage",
    "/subscriptions/usage/people",
    "/subscriptions/usage/all",
    "/subscriptions/usage/{subscription}",
    "/subscriptions/usage/{subscription}/people/{person}",
    "/subscriptions/manage",
    "/subscriptions/manage/all",
    "/subscriptions/access",
    # the full list of the organizations' KAS logins (ADR-418); the web client hides it while the feature is off
    "/subscriptions/access/kas",
    "/platform/invites",
    "/platform/invites/all",
    "/platform/fleet",
    "/platform/fleet/all",
    "/platform/fleet/work-starts",
    "/platform/fleet/{device}",
    "/platform/fleet/{device}/orgs",
    "/platform/fleet/{device}/vms",
    "/platform/alerts",
    # the operations page and the list page of every item (ADR-4753)
    "/platform/operations",
    "/platform/operations/all",
    # the results of the registered operations sources (ADR-4755)
    "/platform/operations/sources",
    "/security",
    # the public page of the offers and prices (rule E-84 point 8), linked from the landing page
    "/offers",
    # the overview page of a GitHub owner and the lists behind its figures (ADR-2895)
    "/github/{owner}",
    "/github/{owner}/tests",
    "/github/{owner}/endpoints",
    "/github/{owner}/ignored",
    "/github/{owner}/ignored/repositories",
    # the GitHub-shaped deep link of one pull request (PR-DEEP-LINK): the path of its address on github.com
    "/github/{owner}/{repo}/pull/{number}",
    "/github/{owner}/{repo}/pull/{number}/all",
    # every start of checks of that pull request in one workgroup, the sub-page of its section "Start checks"
    # (docs/platform/pull-request-records.md, "The comments end")
    "/github/{owner}/{repo}/pull/{number}/ci-starts/{wg}",
    # every note of tasks about that pull request in one organization, the list page of its notes card (ADR-2925)
    "/github/{owner}/{repo}/pull/{number}/notes/{org}",
    # every transition of its newest merge by the hub in one workgroup, the sub-page of "Merge by the hub" (ADR-1660)
    "/github/{owner}/{repo}/pull/{number}/merge-history/{org}/{wg}",
    # everything a release brings, every step of its rollout and the page it is approved on, the sub-pages of its
    # release section (ADR-1821)
    "/github/{owner}/{repo}/pull/{number}/release/{org}/{wg}",
    "/github/{owner}/{repo}/pull/{number}/release-steps/{org}/{wg}",
    "/github/{owner}/{repo}/pull/{number}/release-sign/{org}/{wg}",
    # the approval page of a production deploy request (ADR-849 section 7), the link the people of a target receive
    "/deploy/{target}/{request}",
    # its sub-page of every approval key of the person (calm pages C3 and C4)
    "/deploy/{target}/{request}/keys",
)
DEEP_LINK = re.compile(
    r"/github/[^/]+(?:/(?:tests|endpoints|ignored(?:/repositories)?)|/[^/]+/pull/[^/]+(?:/all)?)?/?", re.IGNORECASE
)
"""Every spelling of the page of a GitHub owner, of the deep link of a pull request and of their sub-pages the web
client opens: its routes match the static segments without case and with or without a trailing slash, so the page of
such an address loads with 200 like its route of `SPA_ROUTES`; whether the owner, name and number form a pull request,
and whether the hub maintains a repository of the owner, the web client decides."""

router = HubRouter()


def page(context: HubContext, status: int) -> Response:
    """`index.html` of the build, never cached without revalidation."""
    index = context.config.static_dir / "index.html"
    if not index.is_file():
        raise HubError("unavailable")
    return Response(
        index.read_bytes(),
        status_code=status,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": PAGE_CACHE},
    )


def asset_path(static_dir: Path, name: str) -> Path | None:
    """The file `assets/<name>` inside the static directory; None for anything that leaves it or is no file."""
    root = (static_dir / "assets").resolve()
    candidate = (root / name).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


@router.get("/assets/{name:path}", auth="anon", right="anon", include_in_schema=False)
async def asset(name: str, context: Context) -> Response:
    path = asset_path(context.config.static_dir, name)
    if path is None:
        raise HubError("not_found")
    return FileResponse(path, headers={"Cache-Control": ASSET_CACHE})


@router.get(f"/{MANIFEST_FILE}", auth="anon", right="anon", include_in_schema=False)
async def build_manifest(context: Context) -> Response:
    path = context.config.static_dir / MANIFEST_FILE
    if not path.is_file():
        raise HubError("not_found")
    return Response(path.read_bytes(), media_type="application/json", headers={"Cache-Control": PAGE_CACHE})


@router.get(f"/{GUIDE_FILE}", auth="anon", right="anon", include_in_schema=False)
async def agent_guide(context: Context) -> Response:
    path = context.config.static_dir / GUIDE_FILE
    if not path.is_file():
        raise HubError("not_found")
    return Response(path.read_bytes(), media_type="text/markdown; charset=utf-8", headers={"Cache-Control": PAGE_CACHE})


@router.get(f"/{APP_MANIFEST_FILE}", auth="anon", right="anon", include_in_schema=False)
async def app_manifest(context: Context) -> Response:
    return _root_file(context, APP_MANIFEST_FILE, "application/manifest+json")


@router.get(f"/{WORKER_FILE}", auth="anon", right="anon", include_in_schema=False)
async def service_worker(context: Context) -> Response:
    return _root_file(context, WORKER_FILE, "text/javascript; charset=utf-8")


@router.get("/icons/{name}", auth="anon", right="anon", include_in_schema=False)
async def icon(name: str, context: Context) -> Response:
    if ICON_NAME.fullmatch(name) is None:
        raise HubError("not_found")
    path = context.config.static_dir / "icons" / name
    if not path.is_file():
        raise HubError("not_found")
    return Response(path.read_bytes(), media_type="image/png", headers={"Cache-Control": ICON_CACHE})


def _root_file(context: HubContext, name: str, media_type: str) -> Response:
    path = context.config.static_dir / name
    if not path.is_file():
        raise HubError("not_found")
    return Response(path.read_bytes(), media_type=media_type, headers={"Cache-Control": PAGE_CACHE})


async def spa_page(context: Context) -> Response:
    return page(context, 200)


for _path in SPA_ROUTES:
    router.get(_path, auth="anon", right="anon", include_in_schema=False)(spa_page)


@router.get("/{rest:path}", auth="anon", right="anon", include_in_schema=False)
async def not_found_page(rest: str, context: Context) -> Response:
    """The catch-all: JSON 404 below `/v1/` and `/assets/`, the page with 200 for a spelling of the page of a GitHub
    owner or of the deep link of a pull request that its route of `SPA_ROUTES` does not match (`DEEP_LINK`), else the
    page with 404. Registered last by the app."""
    if f"/{rest}".startswith((API_PREFIX, "/assets/")):
        raise HubError("not_found")
    return page(context, 200 if DEEP_LINK.fullmatch(f"/{rest}") is not None else 404)
