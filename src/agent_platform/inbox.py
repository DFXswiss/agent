"""Notifications, quotas, monitoring and audit (11-agent-access.md section 8.4; twins of
`web/src/core/notifications/actions.ts`, `credentials/quotas.ts`, `store/slices/monitoring.ts`, `monitoring/series.ts`,
`store/slices/audit.ts`, `monitoring/audit.ts` and `agents/activity.ts`).

- `notifications list`: `GET /v1/notifications?account=1` newest first (with the account-level rows, as the web),
  with `--unread` `&unread=1` (the hub filters); each row is printed with the hub's `detail` and `target` (rule E-58:
  the tool splits no reference itself, so the row's `ref` is left out); `unread` is the count of `GET /v1/me`.
- `notifications read`: `POST /v1/notifications/read` with `{ids}` (at most 200) or `{all: true}`; `unread` is the
  hub's count after it.
- `notifications push-devices`: `GET /v1/me/push-subscriptions`, the installed apps and browsers that get push
  notifications (malformed rows left out); `notifications push-remove --id`: `DELETE /v1/me/push-subscriptions/{id}`.
  Subscribing is the browser's own step (its consent and its service worker), so the tool has no command for it.
- `quotas`: `GET /v1/me/quotas`, the newest row per window (`five_hour`, `seven_day`, `weekly:<model>`), malformed rows
  left out, ordered five hours, week, then by model; no rows: not available. `unreadable_since` (KOR-40): since when
  the subscription refuses the read (a long-lived token of `claude setup-token` may not read quotas; sessions still
  run), else null. With `--org` the model access of an org (`agent_platform.modelaccess`, ADR-081).
- `monitoring --org`: `GET /v1/monitoring/overview?org=` (devices with the hub's capacity figures, VMs, sessions with
  their VM and `context_share`, their work VMs, every sample with its network rates, its shares of memory and disk and
  `stale_at`, and the hub's `summary`); with
  `--entity-kind/--entity-id/--metric` one series of a range (`GET /v1/monitoring/series?range=`: the hub answers the
  window - `from`, `to`, `step`, `rollup` - which is printed as it came, with the points).
- `monitoring --org --capacity|--runner-usage --range`: the device capacity charts of the monitoring page (feature
  `device_capacity_charts`, twin of `monitoring/capacity.ts`): `GET /v1/monitoring/capacity?org=&range=` (the free
  device capacity over time, in total and per device) or `GET /v1/monitoring/runner-usage?org=&range=` (the runner
  capacity per person in core-seconds with the total); the hub computes every figure, the tool prints its answer as it
  came. An answer without its lists is `response_invalid`.
- `audit`: the account audit (`GET /v1/me/audit`) or with `--org` the org audit with the hub's filters
  (`GET /v1/orgs/{org}/audit`); `--verify` asks the hub to verify the org's audit chain
  (`GET /v1/orgs/{org}/audit/verify`, org admins). Malformed rows are left out. `--from`/`--to` (ISO-8601 with a time
  zone, both inclusive) is the hub's time window of either audit (rule E-58: the hub applies it, as for the web).
  KOR-52 (ADR-095 section 4): `--on-behalf-of USER` filters the org audit by the person an agent acted for, and every
  row whose actor is a main agent or a subagent gets `actor_text` ("Main agent <name> #42 on behalf of <person>",
  "Subagent #42.1 of <name> #42 on behalf of <person>", `agentnames.actor_text`) from the page's `actors`, with the
  handles the hub computed (`handle`, `main_handle`).
"""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlencode

from agent_platform import weblinks
from agent_platform.account import Account, unverified
from agent_platform.agentnames import AUTOMATIC_EMPTY, actor_text, labeled, task_names
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.modelaccess import newest_bars, org_quotas, parsed_time
from agent_platform.optimize import iso, parse_time
from agent_runner.crypto.ids import is_uuid7

NOTIFICATIONS_PAGE = 50
READ_MAX = 200
PUSH_SERVICES = ("apple", "google", "mozilla", "microsoft")
AUDIT_PAGE = 100
ACTION_RE = re.compile(r"[a-z_]+(?:\.[a-z_]+)*")
ACTION_MAX = 96
METRICS = (
    "cpu_ratio",
    "mem_used_bytes",
    "mem_limit_bytes",
    "disk_used_bytes",
    "disk_limit_bytes",
    "net_rx_bytes",
    "net_tx_bytes",
    "net_rx_rate",
    "net_tx_rate",
    "cpu_busy_ratio",
    "cpu_job_busy_ratio",
    "cpu_psi_some_avg10",
    "cpu_psi_some_total_usec",
    "load1",
    "guest_mem_total_bytes",
    "guest_mem_available_bytes",
    "swap_total_bytes",
    "mem_psi_some_avg10",
    "mem_psi_full_avg10",
    "mem_psi_some_avg60",
    "mem_psi_full_avg60",
    "oom_kills",
)
"""The series `monitoring --metric` reads; the CPU health of a VM or work VM (CPU-HEALTH) from the guest and the memory
inside it (08-monitoring.md section 1.1)."""
DEFAULT_RANGE = "1h"
WINDOW_FIELDS = ("from", "to", "step", "rollup")
ENTITY_KINDS = ("device", "vm", "session", "workvm")
ENTITY_ID_RES = {"vm": re.compile(r"vm-[0-9a-f]{8}"), "workvm": re.compile(r"wvm-[0-9a-f]{8}")}
CAPACITY_LISTS = {"capacity": ("points", "available", "devices"), "runner-usage": ("people",)}
"""The lists every answer of `GET /v1/monitoring/capacity` and `/runner-usage` carries (`monitoring/capacity.ts`)."""
AGENT_ACTORS = ("main_agent", "subagent")
# `api/objects.json#/$defs/audit_agent`: the hub's handles of an agent actor
HANDLE_RE = re.compile(r"#[1-9][0-9]{0,15}(\.[1-9][0-9]{0,8})*")
MAIN_HANDLE_RE = re.compile(r"#[1-9][0-9]{0,15}")
AUDIT_NULLABLE = (
    "actor_id",
    "org_id",
    "wg_id",
    "task_id",
    "session_id",
    "device_id",
    "target_kind",
    "target_id",
    "event_id",
)


# --- notifications ---


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _notification(account: Account, row: dict[str, Any]) -> dict[str, Any]:
    """A row as printed: the hub's fields without `ref` (the hub's `detail` says what it refers to), with the link of
    its task's page `url` after `task_id` (null for a notification of no task; `agent_platform.weblinks`)."""
    shown = {key: value for key, value in row.items() if key != "ref"}
    return weblinks.beside(shown, weblinks.linked(account, row.get("org_id"), row))


def notifications_list(account: Account, unread: bool, before: str | None) -> dict[str, Any]:
    query = {
        "account": "1",
        "limit": NOTIFICATIONS_PAGE,
        **({"unread": "1"} if unread else {}),
        **({"before": before} if before else {}),
    }
    answer = account.call("GET", f"/v1/notifications?{urlencode(query)}")
    rows = [
        _notification(account, row)
        for row in rows_of(answer, "notifications")
        if isinstance(row.get("notification_id"), str)
        and (row.get("detail") is None or isinstance(row.get("detail"), dict))
        and isinstance(row.get("target"), dict)
    ]
    following = answer.get("next_before")
    return {
        "notifications": rows,
        "next_before": following if isinstance(following, str) else None,
        "unread": _count(account.me().get("unread_notifications")),
    }


def notifications_read(account: Account, ids: list[str], every: bool) -> dict[str, Any]:
    if every == bool(ids) or len(ids) > READ_MAX:
        raise PlatformError("invalid_argument")
    body: dict[str, Any] = {"all": True} if every else {"ids": [uuid_argument(item) for item in ids]}
    answer = account.call("POST", "/v1/notifications/read", body)
    return {"read": "all" if every else len(ids), "unread": _count(answer.get("unread"))}


def _push_row(row: dict[str, Any]) -> bool:
    return (
        isinstance(row.get("subscription_id"), str)
        and row.get("service") in PUSH_SERVICES
        and parsed_time(row.get("created_at")) is not None
        and (row.get("last_used_at") is None or parsed_time(row.get("last_used_at")) is not None)
    )


def push_devices(account: Account) -> dict[str, Any]:
    """The push subscriptions of the account (the installed apps and browsers that get push notifications)."""
    answer = account.call("GET", "/v1/me/push-subscriptions")
    rows = [row for row in rows_of(answer, "subscriptions") if _push_row(row)]
    return {"subscriptions": rows}


def push_remove(account: Account, subscription: str) -> dict[str, Any]:
    """Remove one push subscription: that app or browser gets no push notification any more."""
    account.call("DELETE", f"/v1/me/push-subscriptions/{segment(uuid_argument(subscription))}")
    return {"removed": subscription}


# --- quotas ---


def quotas(account: Account) -> dict[str, Any]:
    answer = account.call("GET", "/v1/me/quotas")
    unreadable = answer.get("unreadable")
    since = unreadable.get("since") if isinstance(unreadable, dict) else None
    bars = newest_bars(list(rows_of(answer, "quotas")))
    return {
        "available": bool(bars),
        "quotas": bars,
        "unreadable_since": since if parsed_time(since) is not None else None,
    }


# --- monitoring ---


def now_ms() -> int:
    return int(time.time() * 1000)


def monitoring(account: Account, org: str, series: tuple[str, str, str] | None, range_id: str) -> dict[str, Any]:
    uuid_argument(org)
    if series is None:
        answer = account.call("GET", f"/v1/monitoring/overview?{urlencode({'org': org})}")
        listed = {key: rows_of(answer, key) for key in ("devices", "vms", "sessions")}
        # the work VMs (KOR-29) below their sessions; a hub of before KOR-29 sends no list
        workvms = [] if answer.get("workvms") is None else rows_of(answer, "workvms")
        summary = answer.get("summary")
        if not isinstance(summary, dict):
            raise unverified("response_invalid")
        return {"org_id": org, **listed, "workvms": workvms, "summary": summary}
    kind, entity, metric = series
    pattern = ENTITY_ID_RES.get(kind)
    if pattern is None:
        uuid_argument(entity)
    elif not pattern.fullmatch(entity):
        raise PlatformError("invalid_argument")
    query = {"entity_kind": kind, "entity_id": entity, "metric": metric, "range": range_id}
    answer = account.call("GET", f"/v1/monitoring/series?{urlencode(query)}")
    points = rows_of_points(answer)
    window = {name: answer.get(name) for name in WINDOW_FIELDS}
    if not (
        all(parsed_time(window[name]) is not None for name in ("from", "to"))
        and isinstance(window["step"], int)
        and isinstance(window["rollup"], bool)
    ):
        raise unverified("response_invalid")
    return {"org_id": org, "entity_kind": kind, "entity_id": entity, "metric": metric, **window, "points": points}


def capacity(account: Account, org: str, view: str, range_id: str) -> dict[str, Any]:
    """The free device capacity (`view` `capacity`) or the runner capacity per person (`runner-usage`) of `org` over
    `range_id`, as the hub answered it."""
    query = urlencode({"org": uuid_argument(org), "range": range_id})
    answer = account.call("GET", f"/v1/monitoring/{view}?{query}")
    if not all(isinstance(answer.get(key), list) for key in CAPACITY_LISTS[view]):
        raise unverified("response_invalid")
    return {"org_id": org, **answer}


def rows_of_points(answer: dict[str, Any]) -> list[list[Any]]:
    points = answer.get("points")
    if not isinstance(points, list):
        raise unverified("response_invalid")
    return [
        point
        for point in points
        if isinstance(point, list)
        and len(point) == 2
        and isinstance(point[0], str)
        and (point[1] is None or (isinstance(point[1], int | float) and not isinstance(point[1], bool)))
    ]


# --- audit ---


def audit_row(row: dict[str, Any]) -> bool:
    """A row as `monitoring/audit.ts` `isAuditRow` allows it."""
    detail = row.get("detail")
    return (
        isinstance(row.get("seq"), int)
        and parsed_time(row.get("at")) is not None
        and all(isinstance(row.get(name), str) for name in ("actor_kind", "action", "result"))
        and all(row.get(name) is None or isinstance(row.get(name), str) for name in AUDIT_NULLABLE)
        and isinstance(detail, dict)
        and all(value is None or isinstance(value, str | int | float | bool) for value in detail.values())
        and ("agent_id" not in row or isinstance(row["agent_id"], str))
        and ("on_behalf_of" not in row or isinstance(row["on_behalf_of"], str))
    )


def _filters(args: Any) -> dict[str, str]:
    found: dict[str, str] = {}
    if args.action is not None:
        if len(args.action) > ACTION_MAX or not ACTION_RE.fullmatch(args.action):
            raise PlatformError("invalid_argument")
        found["action"] = args.action
    for name in ("actor", "wg", "task", "session", "on_behalf_of"):
        value = getattr(args, name)
        if value is not None:
            found[name] = uuid_argument(value)
    return found


def _window(args: Any) -> dict[str, str]:
    """The hub's time window of the options `--from`/`--to` as header times (`invalid_argument` for another form)."""
    found: dict[str, str] = {}
    for name, value in (("from", args.time_from), ("to", args.time_to)):
        if value is not None:
            found[name] = iso(parse_time(value))
    return found


def _audit_agent(value: object) -> dict[str, Any] | None:
    """One entry of the org audit's `actors` (`api/objects.json#/$defs/audit_agent`), None when it does not fit."""
    if not isinstance(value, dict) or not is_uuid7(str(value.get("task_id"))):
        return None
    agent_handle, main = value.get("handle"), value.get("main_handle")
    if not isinstance(agent_handle, str) or not isinstance(main, str):
        return None
    return value if HANDLE_RE.fullmatch(agent_handle) and MAIN_HANDLE_RE.fullmatch(main) else None


def _main_text(account: Account, org: str, wg: object, agent: dict[str, Any]) -> str | None:
    """The main agent of `agent` as people see it, None when its workgroup is unknown or the user cannot read it."""
    if not isinstance(wg, str):
        return None
    task = str(agent["task_id"])
    try:
        return labeled(task_names(account, org, wg, task).get(task, AUTOMATIC_EMPTY), agent["main_handle"])
    except PlatformError:
        return None


def _actor_texts(account: Account, org: str, rows: list[dict[str, Any]], actors: object) -> None:
    """`actor_text` of every row whose actor is a main agent or subagent (ADR-095 section 4): the agent from the page's
    `actors`, the main agent's name from the task's verified events where the user can read them (else its handle),
    the person from the verified profiles (else the user ID)."""
    agent_rows = [row for row in rows if row["actor_kind"] in AGENT_ACTORS]
    if not agent_rows:
        return
    found = actors if isinstance(actors, dict) else {}
    people = account.names(org).members
    mains: dict[str, str | None] = {}
    for row in agent_rows:
        agent = _audit_agent(found.get(str(row.get("actor_id"))))
        if agent is None:
            continue
        task = str(agent["task_id"])
        if task not in mains:
            mains[task] = _main_text(account, org, row.get("wg_id"), agent)
        person = row.get("on_behalf_of")
        name = people.get(person, person) if isinstance(person, str) else None
        row["actor_text"] = actor_text(row["actor_kind"], agent, mains[task], name)


def audit(account: Account, args: Any) -> dict[str, Any]:
    org = args.org
    filters = _filters(args)
    if org is None and (filters or args.verify):
        raise PlatformError("invalid_argument")
    if org is not None and args.verify:
        answer = account.call("GET", f"/v1/orgs/{segment(uuid_argument(org))}/audit/verify")
        head = answer.get("head")
        if not isinstance(answer.get("ok"), bool) or not isinstance(head, dict):
            raise unverified("response_invalid")
        return {"org_id": org, "ok": answer["ok"], "head": head, "checkpoint": answer.get("checkpoint")}
    query = {**filters, **_window(args), "limit": str(AUDIT_PAGE), **({"before": args.before} if args.before else {})}
    path = "/v1/me/audit" if org is None else f"/v1/orgs/{segment(uuid_argument(org))}/audit"
    answer = account.call("GET", f"{path}?{urlencode(query)}")
    following = answer.get("next_before")
    rows = [row for row in rows_of(answer, "rows") if audit_row(row)]
    if org is not None:
        _actor_texts(account, org, rows, answer.get("actors"))
    # a row of a task with the link of its page after `task_id` (null for a row of no task; `agent_platform.weblinks`)
    rows = [weblinks.beside(row, weblinks.linked(account, row.get("org_id"), row)) for row in rows]
    return {
        "org_id": org,
        "rows": rows,
        "next_before": following if isinstance(following, str) else None,
    }


# --- commands ---


def _notifications_list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return notifications_list(account, args.unread, args.before)


def _notifications_read(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return notifications_read(account, args.id, args.all)


def _push_devices(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return push_devices(account)


def _push_remove(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return push_remove(account, args.id)


def _quotas(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.org is not None:
        return org_quotas(account, args.org)
    return quotas(account)


def _monitoring(account: Account, args: Any, context: Context) -> dict[str, Any]:
    named = (args.entity_kind, args.entity_id, args.metric)
    if any(value is not None for value in named) and not all(value is not None for value in named):
        raise PlatformError("invalid_argument")
    if args.capacity or args.runner_usage:
        if (args.capacity and args.runner_usage) or args.entity_kind is not None:
            raise PlatformError("invalid_argument")
        return capacity(account, args.org, "capacity" if args.capacity else "runner-usage", args.range)
    series = (args.entity_kind, args.entity_id, args.metric) if args.entity_kind is not None else None
    return monitoring(account, args.org, series, args.range)


def _audit(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return audit(account, args)


def register(tree: Tree) -> None:
    group = tree.group("notifications", "the user's notifications")
    sub = tree.command(
        group,
        "list",
        _notifications_list,
        "notifications newest first",
        example="agent-platform notifications list [--unread]",
        words="benachrichtigungen mitteilungen lesen anzeigen ungelesen nachrichten inbox messages unread alerts",
        then="agent-platform notifications read --all",
        trim="first",
    )
    sub.add_argument("--unread", action="store_true", help="only unread ones")
    sub.add_argument("--before", help="next_before of the previous page")
    sub = tree.command(
        group,
        "read",
        _notifications_read,
        "mark notifications read",
        example="agent-platform notifications read --all",
        words="gelesen markieren erledigt benachrichtigungen mark seen dismiss",
    )
    sub.add_argument("--id", action="append", default=[], help="notification ID, repeatable")
    sub.add_argument("--all", action="store_true", help="every notification")
    tree.command(
        group,
        "push-devices",
        _push_devices,
        "the installed apps and browsers that get push notifications",
        example="agent-platform notifications push-devices",
        words="push geräte handy app browser abo benachrichtigungen devices phone subscriptions",
        then="agent-platform notifications push-remove --id <subscription_id>",
    )
    sub = tree.command(
        group,
        "push-remove",
        _push_remove,
        "stop push notifications to one app or browser",
        example="agent-platform notifications push-remove --id <subscription_id>",
        words="push abschalten entfernen gerät handy stop remove device unsubscribe",
    )
    sub.add_argument("--id", required=True, help="subscription_id of `notifications push-devices`")
    sub = tree.command(
        tree.commands,
        "quotas",
        _quotas,
        "the subscription quotas of the user, or with --org the model access of an org (own subscription and the "
        "organization's subscriptions, DFX access, next release)",
        example="agent-platform quotas [--org <org_id>]",
        words=(
            "kontingent limit nutzung abo verbrauch erschöpft freigabe abos-der-organisation modellzugang usage limits "
            "subscription exhausted release organization model access"
        ),
    )
    sub.add_argument("--org", help="the model access and quotas of this org (ADR-081)")
    text = "devices, VMs, sessions and work VMs of an org, a series, or the device and runner capacity over time"
    sub = tree.command(
        tree.commands,
        "monitoring",
        _monitoring,
        text,
        example="agent-platform monitoring --org <org_id>",
        words="auslastung überwachung metriken zustand speicher kapazität metrics load health capacity runner",
        trim="first",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--entity-kind", choices=list(ENTITY_KINDS))
    sub.add_argument("--entity-id")
    sub.add_argument("--metric", choices=list(METRICS))
    sub.add_argument("--range", default=DEFAULT_RANGE, help="a range of the hub's charts, for example 1h or 7d")
    sub.add_argument("--capacity", action="store_true", help="the free device capacity over the range, per device")
    sub.add_argument("--runner-usage", action="store_true", help="the runner capacity per person over the range")
    sub = tree.command(
        tree.commands,
        "audit",
        _audit,
        "the account audit, or an org's audit (--org)",
        example="agent-platform audit",
        words="protokoll prüfpfad aktivitäten sicherheit log activity trail",
        trim="first",
    )
    sub.add_argument("--org")
    sub.add_argument("--verify", action="store_true", help="verify the org's audit chain (org admins)")
    sub.add_argument("--action", help="an action or a group (`operation` matches `operation.*`)")
    for name in ("actor", "wg", "task", "session"):
        sub.add_argument(f"--{name}")
    sub.add_argument("--on-behalf-of", help="only what agents did on behalf of this person (user ID, ADR-095)")
    sub.add_argument("--from", dest="time_from", help="only rows at or after this time, ISO-8601 with a time zone")
    sub.add_argument("--to", dest="time_to", help="only rows at or before this time, ISO-8601 with a time zone")
    sub.add_argument("--before", help="next_before of the previous page")
