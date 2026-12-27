"""`subscriptions limits`: the history of the limits the hub made of one own subscription - because the provider or the
platform refused it or held it back, with which status, and what ended it (SUB-LIMITS; twin of
`web/src/core/subscriptions/limits.ts` and the page "Refusals and limits" of a subscription on "My subscriptions"). A
refusal the hub did not count makes no limit and is not listed. The name `subscriptions history` is the course of "net
free" (`subsummary`).

`subscriptions limits --id <record> [--cursor <next_cursor>]` reads `GET /v1/subscriptions/{id}/limits`: newest first,
at most 50 limits a page, each with its `kind` (`blocked`, `exhausted`, `deferred`, `refused_model`, `runner_refused`),
`at`, the `status` that made it (`401`, `403`, `429`, `402`, `model_not_in_plan`; none for a refusal of the runner's own
check), the `model` of a refused model, the `reason`, the record version it was made for (`identity`), `until`, the
session and its task, and `end`: what ended it (`until`, `reading`, `success`, `version`) and when - null while it
holds; an end by a new version whose time the hub does not keep has `at` null; `other_version` (no time): it was made
for a version the record does not hold, so it does not hold. The workgroup, organization and device of
the session come only when the user reads that workgroup (`readable`). The provider's own error text is not stored, so
the status is all there is. Every value is the hub's, checked and given as it is; with `next_cursor` the answer names
the command of the next page (`next`). Only the owner of the record reads it: for anybody else and an unknown record the
hub answers `404 not_found`. A malformed answer of the hub is `response_invalid`.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.modelaccess import parsed_time

KINDS = ("blocked", "exhausted", "deferred", "refused_model", "runner_refused")
"""The kinds of a limit (`agent_hub.models.limits`)."""
STATUSES = ("401", "403", "429", "402", "model_not_in_plan", None)
"""The statuses of an observation that makes a limit; None for a refusal of the runner's own check."""
CAUSES = ("until", "reading", "success", "version", "other_version")
"""What ends a limit (SUB-LIMITS)."""
FIELDS = (
    "id",
    "at",
    "kind",
    "status",
    "model",
    "reason",
    "identity",
    "until",
    "session_id",
    "task_id",
    "readable",
    "wg_id",
    "org_id",
    "device_id",
    "end",
)


def _time_or_none(value: object) -> bool:
    return value is None or parsed_time(value) is not None


def _text_or_none(value: object) -> bool:
    return value is None or (isinstance(value, str) and value != "")


def _end(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or value.get("cause") not in CAUSES
        or "at" not in value
        or not _time_or_none(value["at"])
    ):
        raise unverified("response_invalid")
    return {"cause": value["cause"], "at": value["at"]}


def _limit(value: object) -> dict[str, Any]:
    """One limit of the answer, checked: its fields as the hub sends them."""
    if not isinstance(value, dict) or any(name not in value for name in FIELDS):
        raise unverified("response_invalid")
    texts = ("model", "reason", "identity", "session_id", "task_id", "wg_id", "org_id", "device_id")
    if (
        not isinstance(value["id"], str)
        or value["id"] == ""
        or value["kind"] not in KINDS
        or value["status"] not in STATUSES
        or parsed_time(value["at"]) is None
        or not _time_or_none(value["until"])
        or not isinstance(value["readable"], bool)
        or not all(_text_or_none(value[name]) for name in texts)
    ):
        raise unverified("response_invalid")
    return {**{name: value[name] for name in FIELDS}, "end": _end(value["end"])}


def history(account: Account, record: str, cursor: str | None) -> dict[str, Any]:
    """`subscriptions limits` (module docstring)."""
    query = "" if cursor is None else f"?{urlencode({'cursor': cursor})}"
    answer = account.call("GET", f"/v1/subscriptions/{segment(uuid_argument(record))}/limits{query}")
    listed, after, version = answer.get("limits"), answer.get("next_cursor"), answer.get("version")
    # the hub answers for the record asked for: its `subscription_id` is that record
    if (
        answer.get("subscription_id") != record
        or not isinstance(listed, list)
        or not isinstance(answer.get("primary"), bool)
        or isinstance(version, bool)
        or not isinstance(version, int)
        or version < 0
        or parsed_time(answer.get("at")) is None
        or not _text_or_none(after)
    ):
        raise unverified("response_invalid")
    found: dict[str, Any] = {
        "subscription_id": answer["subscription_id"],
        "primary": answer["primary"],
        "version": answer["version"],
        "at": answer["at"],
        "limits": [_limit(item) for item in listed],
        "next_cursor": after,
    }
    if after is not None:
        found["next"] = f"agent-platform subscriptions limits --id {record} --cursor {after}"
    return found


def _history(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    return history(account, args.id, args.cursor)


def register(tree: Tree) -> None:
    group = tree.group("subscriptions", "Claude and ChatGPT subscriptions logged in on a platform device")
    sub = tree.command(
        group,
        "limits",
        _history,
        "the history of a subscription's limits: every limit the hub made because the provider or the platform refused"
        " it or held it back, with which status, and what ended it (newest first)",
        example="agent-platform subscriptions limits --id <subscription_id>",
        words=(
            "verlauf ablehnung gesperrt blockiert abgelehnt 401 403 429 limit abo history refusal refused blocked "
            "exhausted deferred limits subscription status"
        ),
    )
    sub.add_argument("--id", required=True, help="the subscription record (the `id` of `subscriptions list`)")
    sub.add_argument("--cursor", default=None, help="the `next_cursor` of the page before")
