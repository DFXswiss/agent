"""The figures of the pull request process of named tasks, as the hub serves them:

- `POST /v1/workgroups/{wg}/coordinator-figures {tasks, since, until}` (members of the workgroup, `404 not_found`
  otherwise): `computing` for the first question, `computed` with `ANSWER` when the same one is asked again.
"""

from __future__ import annotations

import json
from typing import Any, cast

from ..hubfake import HubFake, Json, Request, now_ms_text


def figure(count: int | None, why: str | None = None) -> Json:
    return {"count": count, "median": count, "p90": count, "max": count, "not_measured": why, "left_out": 0}


def group(merge: int) -> Json:
    return {"tasks": 1, "pulls": 1, "figures": {"merge": figure(merge), "lost": figure(None, "no_mode")}}


ANSWER: Json = {
    "tasks": [],
    "all": group(3),
    "mode": group(1),
    "no_mode": None,
    "items": [],
    "items_left_out": 0,
    "hub": {"github_waits": figure(0), "sweep_passes": figure(None, "not_stored")},
}


def install(hub: HubFake) -> None:
    asked: dict[str, str] = {}

    def ask(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        org = hub.org_of_wg(wg)
        found = None if org is None else hub._member(request, org)
        if found is None or found.log.state.wg_access(cast(str, request.user), wg) is None:
            return 404, {"error": "not_found"}
        key = json.dumps(body, sort_keys=True)
        if key not in asked:
            asked[key] = now_ms_text()
            return 200, {"state": "computing", "asked_at": asked[key], "computed_at": None, "figures": None}
        return 200, {"state": "computed", "asked_at": asked[key], "computed_at": now_ms_text(), "figures": ANSWER}

    hub.add_route("POST", r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/coordinator-figures", ask)
