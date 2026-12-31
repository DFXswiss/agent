"""The merge constraints of a workgroup at the hub fake as the hub keeps them (ADR-1316 D-7,
`agent_hub.mergepolicy.constraints`):

- `PUT /v1/workgroups/{wg}/merge-constraints`: taken only for exactly the newest `settings.workgroup` event the fake
  holds (`scope_seq` 0 without one), else `409 conflict` `settings_stale`; the same constraints again change nothing,
  other ones for the same event dispute the row (`409 conflict` `constraints_mismatch`), also every later one for it;
- `GET` of the same path: `{constraints, newest_seq, state}`; `KeptConstraints.old_hub` leaves out `state`, as a hub
  from before that field.

The author of the event is not checked (`not_settings_author`): a test that needs the refusal sets a hook.
Every body is checked against its contract."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from tests.platform.runner.sync.fakehub import SCHEMAS

from ..hubfake import HubFake, Json, Request, now_ms_text

PUT_REQUEST = "api/workgroup-merge-constraints-put.request.json"
PATH = r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/merge-constraints"
VALUES = ("merge_criteria", "separate_duties", "protected_branches")


@dataclass
class KeptConstraints:
    rows: dict[str, Json] = field(default_factory=dict)
    """The kept constraints per workgroup, without `current`."""
    old_hub: bool = False


def kept_constraints(hub: HubFake) -> KeptConstraints:
    found = getattr(hub, "kept_constraints", None)
    if found is None:
        found = KeptConstraints()
        setattr(hub, "kept_constraints", found)  # noqa: B010
    return cast(KeptConstraints, found)


def newest(hub: HubFake, wg: str) -> tuple[int, str | None]:
    """The number and the ID of the newest settings event of the workgroup scope (`(0, None)` without one)."""
    for item in reversed(hub.events.get(wg, [])):
        header = item["event"]["header"]
        if header["kind"] == "settings.workgroup":
            return int(item["scope_seq"]), str(header["id"])
    return 0, None


def _conflict(reason: str) -> tuple[int, Json]:
    return 409, {"error": "conflict", "detail": {"reason": reason}}


def _state(row: Json | None, seq: int) -> str:
    if row is None:
        return "stale" if seq else "unpublished"
    if row["scope_seq"] != seq:
        return "stale"
    return "disputed" if row["disputed"] else "current"


def install(hub: HubFake) -> None:
    kept = kept_constraints(hub)

    def put(request: Request, body: Json, wg: str) -> tuple[int, Any]:
        assert SCHEMAS.errors(PUT_REQUEST, body) == []
        if hub.org_of_wg(wg) is None:
            return 404, {"error": "not_found"}
        if (body["scope_seq"], body["event_id"]) != newest(hub, wg):
            return _conflict("settings_stale")
        row = kept.rows.get(wg)
        if row is not None and row["scope_seq"] == body["scope_seq"]:
            if row["disputed"] or any(row[name] != body[name] for name in VALUES):
                row["disputed"] = True
                return _conflict("constraints_mismatch")
            return 200, {**row, "current": True}
        published = {"published_kind": "user", "published_by": request.user, "published_at": now_ms_text()}
        kept.rows[wg] = {**body, **published, "disputed": False}
        return 200, {**kept.rows[wg], "current": True}

    def get(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        if hub.org_of_wg(wg) is None:
            return 404, {"error": "not_found"}
        seq, row = newest(hub, wg)[0], kept.rows.get(wg)
        shown = None if row is None else {**row, "current": row["scope_seq"] == seq}
        answer: Json = {"constraints": shown, "newest_seq": seq}
        return 200, answer if kept.old_hub else {**answer, "state": _state(row, seq)}

    hub.add_route("PUT", PATH, put)
    hub.add_route("GET", PATH, get)
