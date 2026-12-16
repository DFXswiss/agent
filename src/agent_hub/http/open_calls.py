"""The open calls of rule E-87: the calls ADR-1191 section 5 names, as they were at its snapshot.

ADR-1191 section 6: open calls are exactly the calls section 5 lists by name, at the snapshot `develop`
fc514f6a84e08204ab09ad45e6d65669b2ae58dd; a call that entered `develop` later is no open call and has the full duty,
and only the owner adds one. So this list is frozen: it is derived from that commit - every route section 5 names by
method and path, the five WebSockets it names, and every route of the web build of that commit
(`agent_hub.static_routes`: its files, the page for every route of its `SPA_ROUTES` and the catch-all) - and two of its
pages no longer exist (`/o/{org}/repos/manage`, `/o/{org}/repos/{watch}`).

An open call is open, not exempt (only the owner exempts a call): its requests are timed like every other one, a
request over the bound alarms like every other one, and the list only tells them apart
(`agent_hub_request_open_call`, 08-monitoring.md section 3.1): the open calls fire `agent-hub-open-call-over-budget`,
every other call `agent-hub-request-over-budget`, so the two can be routed apart and none is silent. The kind of a
route (`agent_hub.http.timing.KINDS`) does not decide it: every `stream`, `long_poll` and `websocket` route of the
snapshot is in this list, and such a route that enters later has the full duty.

Each entry is `(method, route template)` as `agent_hub.http.timing` labels a request: a WebSocket has the method `GET`
(its scope carries no method), and a static page has the template of its route.
"""

from __future__ import annotations

SNAPSHOT = "fc514f6a84e08204ab09ad45e6d65669b2ae58dd"
"""The commit of ADR-1191 section 6 whose calls section 5 names."""

WEBSOCKETS = frozenset(
    {
        "/v1/device/terminal/{request}",
        "/v1/device/vnc/{request}",
        "/v1/device/ws",
        "/v1/sessions/{session}/terminal/{request}",
        "/v1/vnc/{request}",
    }
)
"""The WebSockets section 5 names (labelled `GET` with the kind `websocket`)."""

OPEN_CALLS = frozenset(
    {
        ("GET", "/"),
        ("GET", "/agents.md"),
        ("GET", "/app"),
        ("GET", "/assets/{name:path}"),
        ("GET", "/build-manifest.json"),
        ("GET", "/community"),
        ("GET", "/connect"),
        ("GET", "/downloads/runner/{name}"),
        ("GET", "/icons/{name}"),
        ("GET", "/invite"),
        ("GET", "/login"),
        ("GET", "/manifest.webmanifest"),
        ("GET", "/monitors"),
        ("GET", "/monitors/all"),
        ("GET", "/notifications"),
        ("GET", "/o/{org}"),
        ("GET", "/o/{org}/audit"),
        ("GET", "/o/{org}/billing"),
        ("GET", "/o/{org}/costs"),
        ("GET", "/o/{org}/costs/models"),
        ("GET", "/o/{org}/costs/people"),
        ("GET", "/o/{org}/costs/people/{user}"),
        ("GET", "/o/{org}/costs/people/{user}/models"),
        ("GET", "/o/{org}/costs/tasks"),
        ("GET", "/o/{org}/devices"),
        ("GET", "/o/{org}/github"),
        ("GET", "/o/{org}/members"),
        ("GET", "/o/{org}/messages"),
        ("GET", "/o/{org}/messages/all"),
        ("GET", "/o/{org}/messages/{member}"),
        ("GET", "/o/{org}/messages/{member}/all"),
        ("GET", "/o/{org}/milestones"),
        ("GET", "/o/{org}/milestones/all"),
        ("GET", "/o/{org}/milestones/new"),
        ("GET", "/o/{org}/milestones/{milestone}"),
        ("GET", "/o/{org}/milestones/{milestone}/edit"),
        ("GET", "/o/{org}/milestones/{milestone}/items"),
        ("GET", "/o/{org}/milestones/{milestone}/prs"),
        ("GET", "/o/{org}/milestones/{milestone}/tasks"),
        ("GET", "/o/{org}/monitoring"),
        ("GET", "/o/{org}/monitoring/unassigned"),
        ("GET", "/o/{org}/people"),
        ("GET", "/o/{org}/pulls"),
        ("GET", "/o/{org}/pulls/all"),
        ("GET", "/o/{org}/repos"),
        ("GET", "/o/{org}/repos/all"),
        ("GET", "/o/{org}/repos/manage"),
        ("GET", "/o/{org}/repos/{watch}"),
        ("GET", "/o/{org}/s/{session}"),
        ("GET", "/o/{org}/settings/task-handling"),
        ("GET", "/o/{org}/situation"),
        ("GET", "/o/{org}/skills"),
        ("GET", "/o/{org}/starts"),
        ("GET", "/o/{org}/t/{task}"),
        ("GET", "/o/{org}/tasks"),
        ("GET", "/o/{org}/tasks/all"),
        ("GET", "/o/{org}/w/{wg}"),
        ("GET", "/o/{org}/w/{wg}/all"),
        ("GET", "/o/{org}/w/{wg}/pulls"),
        ("GET", "/o/{org}/w/{wg}/pulls/all"),
        ("GET", "/o/{org}/w/{wg}/settings"),
        ("GET", "/o/{org}/w/{wg}/whiteboard"),
        ("GET", "/o/{org}/whiteboard"),
        ("GET", "/o/{org}/workgroups"),
        ("GET", "/orchestrator"),
        ("GET", "/platform/fleet"),
        ("GET", "/platform/fleet/all"),
        ("GET", "/platform/fleet/{device}"),
        ("GET", "/platform/invites"),
        ("GET", "/recover"),
        ("GET", "/security"),
        ("GET", "/settings"),
        ("GET", "/settings/connections"),
        ("GET", "/settings/connections/vault"),
        ("GET", "/settings/preferences"),
        ("GET", "/subscriptions"),
        ("GET", "/subscriptions/access"),
        ("GET", "/subscriptions/all"),
        ("GET", "/subscriptions/manage"),
        ("GET", "/subscriptions/manage/all"),
        ("GET", "/subscriptions/usage"),
        ("GET", "/subscriptions/usage/all"),
        ("GET", "/subscriptions/usage/people"),
        ("GET", "/subscriptions/usage/{subscription}"),
        ("GET", "/support"),
        ("GET", "/support/{org}/{wg}"),
        ("GET", "/support/{org}/{wg}/{task}"),
        ("GET", "/sw.js"),
        ("POST", "/v1/agent/identity"),
        ("GET", "/v1/device/attachments/{object}/chunks/{index}"),
        ("GET", "/v1/device/contexts/{object}/chunks/{index}"),
        ("PUT", "/v1/device/contexts/{object}/chunks/{index}"),
        ("POST", "/v1/device/host/request"),
        ("POST", "/v1/device/loki/query"),
        ("POST", "/v1/device/outbox"),
        ("POST", "/v1/device/platform-key/wraps"),
        ("POST", "/v1/device/pr-watch"),
        ("GET", "/v1/device/pull"),
        ("POST", "/v1/device/renewal-handovers"),
        ("PUT", "/v1/device/tasks/{task}/monitor/runs/{run}"),
        ("GET", "/v1/device/terminal/{request}"),
        ("GET", "/v1/device/vnc/{request}"),
        ("GET", "/v1/device/ws"),
        ("POST", "/v1/events"),
        ("PUT", "/v1/github-identities/{id}"),
        ("PUT", "/v1/mailboxes/{id}"),
        ("POST", "/v1/me/agents"),
        ("POST", "/v1/me/credentials/rotate"),
        ("POST", "/v1/me/host/poll"),
        ("POST", "/v1/orgs"),
        ("POST", "/v1/orgs/{org}/log"),
        ("PUT", "/v1/personal-rules/{id}"),
        ("POST", "/v1/platform/key"),
        ("GET", "/v1/scopes/{scope_id}/events"),
        ("GET", "/v1/sessions/{session}/terminal/{request}"),
        ("GET", "/v1/stream"),
        ("PUT", "/v1/subscriptions/{id}"),
        ("GET", "/v1/tasks/{task}/logs/{object}/chunks/{index}"),
        ("PUT", "/v1/vault/items/{id}"),
        ("GET", "/v1/vnc/{request}"),
        ("GET", "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"),
        ("PUT", "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"),
        ("POST", "/v1/wraps"),
        ("GET", "/{rest:path}"),
    }
)
"""The 124 open calls of ADR-1191 section 5 at `SNAPSHOT` (module docstring)."""
