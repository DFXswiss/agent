"""One line per endpoint of the hub for which `scripts/measure_response_time.py` finds no test that gets a successful
answer: who asks, with which path values, query and body, and what the hub must hold before (`states.py`).

`test_calls.py` sends each line to a hub on a test database and accepts only the one answer the line names, so
`measure_response_time.py` measures such an endpoint by running its line. A new endpoint without a test needs its line
here and no test of its own.

- `role`: the signer, a client of the stage (`Stage.clients`).
- `state`: the function of `states.py` that prepares the hub, none for the stage as it is.
- `path`, `query`, `body`: `{name}` in a text stands for the stage's value of that name. A path parameter the line does
  not name takes the stage's value of its own name.
- `status`, `answer`: the answer of the call when it did its work; any other answer fails and is no measurement.
  `answer` names the fields that tell that work from a refusal, an endpoint that is switched off or an empty list
  with the same status: the value each has, `...` for any value that is not empty; `a.b` is the field `b` in `a`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple

from agent_hub.static_routes import SPA_ROUTES

NONE: Mapping[str, Any] = {}


class Call(NamedTuple):
    role: str = "anon"
    state: str = ""
    path: Mapping[str, str] = NONE
    query: Mapping[str, str] = NONE
    body: Any = None
    status: int = 200
    answer: Mapping[str, Any] = NONE


READING: Mapping[str, str] = {"session": "{session}", "operation": "{operation}", "right_age": "0"}

CALLS: dict[str, Call] = {
    "GET /v1/community": Call("member", "community", answer={"epoch": ..., "wrap": ...}),
    "GET /v1/device/core-local-ci/{owner}/{name}/{number}": Call(
        "device", "checked", query={"head": "{head}"}, answer={"records": True, "local_ci": ...}
    ),
    "GET /v1/device/core-pulls/{owner}/{name}/{number}": Call(
        "device", "pull", query={"session": "{session}"}, answer={"kept": True, "pull": ...}
    ),
    "GET /v1/device/core-reviews/{owner}/{name}/{head}": Call(
        "device", "pull", query={"number": "{number}"}, answer={"records": True, "review1": ..., "review2": ...}
    ),
    "GET /v1/device/core-writer/{owner}/{name}": Call(
        "device",
        "core_writer",
        query={"session": "{session}", "act": "pull", "branch": "feature"},
        answer={"writer.identity": ...},
    ),
    "GET /v1/device/github-mirror/{owner}/{name}/pulls/{number}": Call(
        "device", "mirrored", query=READING, answer={"kept": True, "pull": ...}
    ),
    "GET /v1/device/github-mirror/{owner}/{name}/issues/{number}/comments": Call(
        "device", "mirrored", query=READING, answer={"kept": True, "comments": ...}
    ),
    "GET /v1/device/github-mirror/{owner}/{name}/pulls/{number}/reviews": Call(
        "device", "mirrored", query={**READING, "operation": "{listing}"}, answer={"kept": True, "reviews": ...}
    ),
    "GET /v1/device/github-mirror/{owner}/{name}/pulls": Call(
        "device", "mirrored", query={**READING, "operation": "{pulls}"}, answer={"kept": True, "pulls": ...}
    ),
    "GET /v1/device/github-mirror/{owner}/{name}/checks": Call(
        "device", "mirrored_checks", query={**READING, "number": "{number}"}, answer={"kept": True, "check_runs": ...}
    ),
    "GET /v1/device/github-mirror/{owner}/{name}/ci-reports": Call(
        "device", "mirrored_checks", query={"head_sha": "{head}"}, answer={"kept": True, "current": True}
    ),
    "POST /v1/device/github-mirror/{owner}/{name}/ci-reports": Call(
        "device",
        "mirrored_checks",
        body={
            "head_sha": "{head}",
            "age": 0,
            "creations": [
                {
                    "id": "01a2c799-91c2-7f6d-a505-a03c691cf5f3",
                    "name": "agent/unit",
                    "age": 5,
                    "attempts": 1,
                    "known": 0,
                    "given_up": False,
                    "sent": "queued",
                    "report": "queued",
                }
            ],
            "refused": None,
        },
        answer={"kept": True, "creations": ...},
    ),
    "GET /v1/device/github-mirror/{owner}/{name}/actions/runs": Call(
        "device",
        "mirrored_checks",
        query={**READING, "operation": "{listing}", "number": "{number}"},
        answer={"kept": True, "runs": ...},
    ),
    "GET /v1/device/guest-links": Call("platform", "guest", answer={"links": ...}),
    "GET /v1/device/images": Call("platform", "images_built", answer={"images": ..., "builds": ...}),
    "GET /v1/device/launcher/orders": Call("platform", "launcher", answer={"orders": ...}),
    "GET /v1/device/release-update": Call("platform", "release_update", answer={"update": ...}),
    "GET /v1/device/workgroups/{wg}/audit": Call("device", "samples", answer={"rows": ...}),
    "GET /v1/device/workgroups/{wg}/metrics": Call(
        "device",
        "samples",
        query={
            "entity_kind": "session",
            "entity_id": "{session}",
            "metric": "cpu_ratio",
            "since": "{since}",
            "step": "60",
        },
        answer={"points": ...},
    ),
    "GET /v1/device/workgroups/{wg}/operations": Call("device", "samples", answer={"operations": ...}),
    "GET /v1/device/workgroups/{wg}/usage": Call("device", "samples", query={"since": "{since}"}, answer={"rows": ...}),
    "GET /v1/orgs/{org}/costs/people/{user}": Call("writer", "costs", answer={"tasks": ..., "models": ...}),
    "GET /v1/orgs/{org}/pulls/changes": Call("writer", "pull", answer={"changes": ...}),
    "GET /v1/orgs/{org}/pulls/ignores": Call("writer", "ignored", answer={"ignores": ...}),
    "GET /v1/orgs/{org}/pulls/states": Call("writer", "pull", answer={"pulls": ..., "repos": ...}),
    "GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}": Call(
        "writer", "pull", answer={"head_sha": ..., "head_records": ...}
    ),
    "GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/notes": Call(
        "writer", "noted", answer={"notes": ..., "total": 1}
    ),
    "GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records": Call("writer", "pull", answer={"records": ...}),
    "GET /v1/platform/images": Call("root", "images_built", answer={"images": ..., "builds": ...}),
    "GET /v1/workgroups/{wg}/attachments/{object}/chunks/{index}": Call("writer", "attachment"),
    "GET /v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions": Call(
        "writer", "merge", answer={"judged": True, "points": ...}
    ),
    # the page of an address no other route names: a deep link of a pull request with its closing slash
    "GET /{rest:path}": Call(path={"rest": "github/example-org/example-repo/pull/7/"}),
    # what only a person's or a device's write needs
    "DELETE /v1/me/approval-passkeys/{credential_id}": Call("member", "approval_key"),
    "DELETE /v1/tasks/{task}/pin": Call("writer", "pinned"),
    "POST /v1/community/join": Call("writer", body={}),
    "POST /v1/device/central-builds/reports": Call(
        "platform",
        "building",
        body={"build_id": "{build}", "outcome": "built", "size": 3, "sha256": "c" * 64},
        answer={"state": "upload"},
    ),
    "POST /v1/device/central-builds/steps": Call(
        "executor",
        "judged",
        body={"build_id": "{build}", "step": "judge", "outcome": "build"},
        answer={"state": "fetch"},
    ),
    "POST /v1/device/ci-placements/cancel": Call("device", "placement", body={"id": "{id}", "reason": "stopped"}),
    "POST /v1/device/ci-placements/poll": Call(
        "device", "placement", body={"ids": ["{id}"]}, answer={"placements": ...}
    ),
    # the report that does the most: a refused check of the hub's own queue, which the open pages of its task are told
    "POST /v1/device/ci-placements/report": Call(
        "target", "queue_placed", body={"id": "{id}", "state": "refused"}, answer={"state": "requested"}
    ),
    "POST /v1/device/ci-placements/room": Call(
        "device", "placement", body={"session_id": "{session}", "cpus": 1}, answer={"room": True}
    ),
    "POST /v1/device/contexts/{object}/commit": Call(
        "device",
        "upload_begun",
        path={"object": "{checkpoint}"},
        body={"manifest": "{manifest}", "sig": "{sig}"},
        answer={"replayed": False},
    ),
    "POST /v1/device/guest-links": Call("platform", "guest_waiting", body={"vm_kind": "work", "vm_id": "wvm-0a1b2c3f"}),
    "POST /v1/device/guest-links/end": Call(
        "platform", "guest_waiting", body={"vm_id": "wvm-0a1b2c3e"}, answer={"ended": 1}
    ),
    "POST /v1/device/image-builds/{id}/report": Call(
        "platform", "image_placed", body={"event": "started", "placements": 1}, answer={"state": "started"}
    ),
    "POST /v1/device/loki/query": Call(
        "device",
        "logs",
        body={
            "operation_id": "{operation}",
            "session_id": "{session}",
            "attempt": 1,
            "params": {"query": '{app="api"}', "since_minutes": 30, "limit": 50},
        },
        answer={"outcome": "ok", "result": ...},
    ),
    "POST /v1/device/minted-handovers/confirm": Call(
        "executor", "minted", body={"handover_id": "{handover}", "outcome": "kept"}
    ),
    "POST /v1/device/release-update/report": Call(
        "platform",
        "release_update",
        body={"request": "{request}", "state": "started", "reason": None, "exit": None, "runner": None},
    ),
    "POST /v1/device/renewal-handovers/confirm": Call(
        "executor", "renewal", body={"handover_id": "{handover}", "outcome": "written"}
    ),
    "POST /v1/guest/enroll": Call(state="guest_waiting", body="{enroll}"),
    "POST /v1/guest/health": Call(state="guest_waiting", body="{health}"),
    "POST /v1/me/approval-passkeys/register/begin": Call("member", "member", body={"assertion": "{proof}"}),
    "POST /v1/me/approval-passkeys/register/finish": Call("member", "approval_begun", body="{body}"),
    "POST /v1/me/pr-involvement": Call(
        "writer", "link", body={"at": ["{wg}.{epoch}.{tag}"], "made": True}, answer={"places": ..., "tasks": ...}
    ),
    "POST /v1/orgs/{org}/kas/move": Call("admin", "kas", body="{body}"),
    "POST /v1/orgs/{org}/merge-managers/{manager}/end": Call("admin", "merge_open", body={}),
    "POST /v1/orgs/{org}/milestones": Call("admin", "milestone", body="{new_milestone}"),
    "POST /v1/orgs/{org}/milestones/{milestone}/cancel": Call("admin", "milestone", body={}),
    "POST /v1/orgs/{org}/milestones/{milestone}/items": Call("admin", "milestone", body="{new_item}"),
    "POST /v1/orgs/{org}/milestones/{milestone}/items/{item}/end": Call("admin", "milestone", body={}),
    "POST /v1/orgs/{org}/milestones/{milestone}/prs": Call("admin", "milestone", body="{new_pull}"),
    "POST /v1/orgs/{org}/milestones/{milestone}/prs/{link}/end": Call(
        "admin", "milestone", path={"link": "{pull_link}"}, body={}
    ),
    "POST /v1/orgs/{org}/milestones/{milestone}/tasks": Call(
        "admin", "milestone", body={"task_id": "{task}"}, answer={"created": True}
    ),
    "POST /v1/orgs/{org}/milestones/{milestone}/tasks/{link}/end": Call(
        "admin", "milestone", path={"link": "{task_link}"}, body={}
    ),
    "POST /v1/orgs/{org}/pulls/ignores": Call(
        "writer", "pull", body={"repo": "{owner}/{name}", "number": 7}, answer={"added": True}
    ),
    "POST /v1/orgs/{org}/pulls/ignores/{id}/remove": Call("writer", "ignored", body={}),
    "POST /v1/orgs/{org}/repo-watches/{id}/remove": Call("admin", "watched", body={}),
    "POST /v1/platform/image-builds": Call(
        "root",
        "image_task",
        body={"kind": "golden", "source_commit": "a" * 40, "task_id": "{task}"},
        answer={"result": "ordered"},
    ),
    "POST /v1/workgroups/{wg}/attachments/{object}/commit": Call(
        "writer", "upload_begun", body="{file}", answer={"replayed": False}
    ),
    "POST /v1/workgroups/{wg}/merge-orders/{order}/end": Call("admin", "merge_open", body={}),
    "POST /v1/workgroups/{wg}/merge-requests/{request}/cancel": Call("writer", "merge_open", body={}),
    "PUT /v1/deploy-targets/{id}/status": Call("deploy", "deploy", body="{body}", status=201),
    "PUT /v1/orgs/{org}/milestones/{milestone}": Call(
        "admin", "milestone", body={"target": {"day": "2027-01-15", "time": None, "zone": "UTC"}}
    ),
    "PUT /v1/orgs/{org}/milestones/{milestone}/items/{item}/done": Call("admin", "milestone", body={"done": True}),
    "PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix": Call(
        "admin", "pull", body={"setting": "off"}, answer={"setting": "off"}
    ),
    "PUT /v1/orgs/{org}/sprints/{sprint}": Call("writer", "sprint", body={"board_id": "{board}"}),
    "PUT /v1/tasks/{task}/pin": Call("writer", body={}),
    "PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}": Call(
        "writer",
        "upload_begun",
        path={"object": "{fresh}"},
        body={"ct": "{chunk}"},
        answer={"replayed": False},
    ),
    "PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee": Call("writer", "link", body={"assignee_id": "{user}"}),
    # what the tests that name it call with the hub's largest body, 2 MiB, and not with what the runner sends, at most 1 MiB:
    # the row measures the latter. The largest body the hub takes is still over the bound; it stays accepted until the
    # runners that send it are updated (P-PR2766 of the inventory)
    "PUT /v1/device/contexts/{object}/chunks/{index}": Call(
        "device", "piece", body={"session_id": "{session}", "ct": "{ct}", "size": "{size}"}, answer={"replayed": False}
    ),
    # what the tests that name it read with pieces of a few bytes: the row measures a piece as the runner seals it
    "GET /v1/device/contexts/{object}/chunks/{index}": Call("device", "piece_stored", answer={"ct": ...}),
    # what the tests that name it call only with the feature off or to see it refused
    "GET /v1/orgs/{org}/boards/{board}/backlog": Call(
        "reader", "sprint_running", answer={"sprints": ..., "backlog": ...}
    ),
    "GET /v1/orgs/{org}/boards/{board}/columns/{column}/cards": Call("reader", "kanban", answer={"tasks": ...}),
    "GET /v1/orgs/{org}/boards/{board}/lanes": Call("reader", "kanban", answer={"lanes": ...}),
    "GET /v1/orgs/{org}/boards/{board}/reports/velocity": Call(
        "reader", "sprint_completed", answer={"report.sprints": ..., "report.rebuilding": False}
    ),
    "DELETE /v1/orgs/{org}/kas": Call("admin", "kas_stored", query={"record_id": "{record}", "version": "1"}),
    "GET /v1/orgs/{org}/costs/value": Call("admin", "costs", answer={"tasks": ..., "models": ...}),
    "GET /v1/orgs/{org}/kas": Call("admin", "kas_stored", answer={"record": ...}),
    "GET /v1/orgs/{org}/milestones": Call("admin", "milestone", answer={"items": ...}),
    "GET /v1/orgs/{org}/milestones/{milestone}/items": Call("admin", "milestone", answer={"items": ..., "total": 1}),
    "GET /v1/orgs/{org}/milestones/{milestone}/prs": Call("admin", "milestone", answer={"prs": ..., "total": 1}),
    "GET /v1/orgs/{org}/milestones/{milestone}/tasks": Call("admin", "milestone", answer={"tasks": ..., "total": 1}),
    "GET /v1/orgs/{org}/sprints/{sprint}": Call("reader", "sprint_running", answer={"sprint": ...}),
    "GET /v1/orgs/{org}/sprints/{sprint}/health": Call("reader", "sprint_running", answer={"health": ...}),
    "GET /v1/orgs/{org}/sprints/{sprint}/reports/burndown": Call(
        "reader", "sprint_running", answer={"report.figures.remaining": ..., "report.rebuilding": False}
    ),
    "GET /v1/orgs/{org}/sprints/{sprint}/reports/burnup": Call(
        "reader", "sprint_running", answer={"report.figures.scope": ..., "report.rebuilding": False}
    ),
    "GET /v1/orgs/{org}/topics/{topic}/reports/created-resolved": Call(
        "reader", "sprint_running", answer={"report.figures.created": ..., "report.rebuilding": False}
    ),
    "GET /v1/orgs/{org}/topics/{topic}/reports/cumulative-flow": Call(
        "reader", "sprint_running", answer={"report.figures.open": ..., "report.rebuilding": False}
    ),
    "POST /v1/community/epochs": Call("member", "community_empty", body="{body}"),
    "POST /v1/deploy-targets/{id}/proposals": Call("deploy", "deploy", body="{proposal}", status=201),
    "POST /v1/orgs/{org}/kas/reveal": Call("admin", "kas_stored", body={"record_id": "{record}", "version": 1}),
    "POST /v1/orgs/{org}/sprints/{sprint}/archive": Call("writer", "sprint_planned", body={}),
    "POST /v1/orgs/{org}/sprints/{sprint}/complete": Call("writer", "sprint_running", body={}),
    "POST /v1/orgs/{org}/sprints/{sprint}/start": Call(
        "writer", "sprint_planned", body={"start_date": "2026-11-16", "end_date": "2026-11-29"}
    ),
    "POST /v1/orgs/{org}/sprints/{sprint}/unarchive": Call("writer", "sprint_archived", body={}),
    "POST /v1/workgroups/{wg}/mac-booking/end": Call("writer", "mac_booked", body={"booking_id": "{booking}"}),
    "PUT /v1/workgroups/{wg}/mac-booking/holder": Call(
        "writer", "mac_booked", body={"booking_id": "{booking}", "session_id": "{session}"}
    ),
}
PAGES = tuple(f"GET {route}" for route in SPA_ROUTES)
"""The pages of the web client: one handler answers them all, for anyone and whatever the path values are."""


def test_of(endpoint: str) -> str | None:
    """The test of `test_calls.py` that sends the endpoint's call; None without a line."""
    if endpoint in CALLS:
        return f"test_the_call_is_answered[{endpoint}]"
    return "test_the_pages_are_answered" if endpoint in PAGES else None
