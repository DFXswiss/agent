"""E-93 evaluation router: register API routes in the Agent API.

The `router` attribute is discovered by the hub's registry and mounted at startup.
Routes serve Agent DB data only — no GitHub access.
"""

from __future__ import annotations

from agent_hub.evaluation.routes import (
    get_decision,
    get_pull_checks,
    get_pull_reviews,
    get_pull_state,
    get_repo_evaluation,
    list_blocked_pulls,
)
from agent_hub.http.routing import HubRouter

router = HubRouter()

# E-93 evaluation routes
router.add_api_route(
    "/v1/pulls/{owner}/{name}/{number}/decision",
    get_decision,
    methods=["GET"],
    name="get_decision",
)
router.add_api_route(
    "/v1/pulls/{owner}/{name}/{number}",
    get_pull_state,
    methods=["GET"],
    name="get_pull_state",
)
router.add_api_route(
    "/v1/pulls/{owner}/{name}/{number}/reviews",
    get_pull_reviews,
    methods=["GET"],
    name="get_pull_reviews",
)
router.add_api_route(
    "/v1/pulls/{owner}/{name}/commits/{sha}/checks",
    get_pull_checks,
    methods=["GET"],
    name="get_pull_checks",
)
router.add_api_route(
    "/v1/pulls/{owner}/{name}/evaluation",
    get_repo_evaluation,
    methods=["GET"],
    name="get_repo_evaluation",
)
router.add_api_route(
    "/v1/pulls/{owner}/{name}/blocked",
    list_blocked_pulls,
    methods=["GET"],
    name="list_blocked_pulls",
)
