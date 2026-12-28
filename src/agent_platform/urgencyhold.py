"""The urgency hold in the agent tool (ADR-1148 section 7): `task show` names the open hold of the task's main session
and `subscriptions summary` how many tasks the rule holds now per organization in the workgroups the caller reads,
with the thresholds.

The hub holds a task's main session while the net free figure of the subscriptions its organization's sessions may
use is below the threshold of the task's urgency, and releases it by itself; raising the urgency lifts the hold at once
when the figure reaches the new threshold, and always with `urgent`. The tool shows the hub's figures as they are and
computes none: the threshold, the variant and the figure come from the hub's answer (`urgency_hold` of `GET
/v1/tasks/{task}`, whose urgency and threshold are the task's current ones, the threshold that decides the release;
`urgency_holds` of `GET /v1/me/subscriptions/summary`). The sentence of a hold never says that the figure is below
the threshold: a hold stands for its minimum time also while the figure is at the threshold or above. A hub with the
switch `urgency_quota_pause` off, or of an older release, names neither field, and a malformed value counts as
missing: the tool then prints nothing of it.
"""

from __future__ import annotations

from typing import Any, TypeGuard

# the module, not its names: `subsummary` imports this module for its answer
from agent_platform import subsummary

HELD = ("low", "normal", "high")
"""The urgencies the rule may hold (`urgent` never pauses), in the order of the hub's thresholds."""
VARIANTS = {
    "general": "Claude subscription quota",
    "fable": "Claude subscription quota for Fable",
    "openai": "ChatGPT subscription quota",
}
"""The variant of the figure the held session draws on, and how a sentence names it: by its provider, as the page does
(`model.urgency.quota.*` of the web)."""
RAISE = "agent-platform task edit --task {task} --urgency urgent"
"""The command that always lifts a hold: `urgent` is never held."""


def percent(value: float) -> str:
    """A share as the page writes it (`subsummary.percent`)."""
    return subsummary.percent(value)


def _number(value: object) -> TypeGuard[float]:
    """A number of the hub's answer (a flag is none)."""
    return type(value) in (int, float)


def figure(value: object) -> dict[str, Any] | None:
    """The hub's figure `{free_percent, measured_at}`, None without one (or a malformed one)."""
    if not isinstance(value, dict):
        return None
    free, measured = value.get("free_percent"), value.get("measured_at")
    if not _number(free) or not isinstance(measured, str):
        return None
    return {"free_percent": free, "measured_at": measured}


def _now(found: dict[str, Any] | None) -> str:
    if found is None:
        return "no figure is measured now"
    return f"now net {percent(found['free_percent'])} free (measured {found['measured_at']})"


def task_hold(answer: dict[str, Any]) -> dict[str, Any]:
    """`urgency_hold` of `task show` (module docstring): the hub's open hold with its sentence and the command that
    lifts it, `{}` without one."""
    found = answer.get("urgency_hold")
    if not isinstance(found, dict):
        return {}
    session, urgency, threshold = found.get("session_id"), found.get("urgency"), found.get("threshold")
    variant, since = found.get("variant"), found.get("held_since")
    if (
        not isinstance(session, str)
        or urgency not in HELD
        or not _number(threshold)
        or variant not in VARIANTS
        or not isinstance(since, str)
    ):
        return {}
    now = figure(found.get("figure"))
    command = RAISE.format(task=answer["task"]["task_id"])
    text = (
        f"Paused by its urgency ({urgency}) since {since}: the threshold of this urgency for the free"
        f" {VARIANTS[variant]} of its organization is {percent(threshold)}; {_now(now)}."
        f" It continues by itself once the figure is at {percent(threshold)} or above and the pause has lasted at least"
        f" 15 minutes; raising the urgency lifts the pause at once when the figure reaches the new threshold, and"
        f" always with urgent ({command})."
    )
    return {
        "urgency_hold": {
            "session_id": session,
            "urgency": urgency,
            "threshold": threshold,
            "variant": variant,
            "held_since": since,
            "figure": now,
            "raise": command,
            "text": text,
        }
    }


def _thresholds(value: object) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not all(_number(value.get(name)) for name in HELD):
        return None
    return {name: value[name] for name in HELD}


def _org(entry: object, thresholds: dict[str, Any]) -> dict[str, Any] | None:
    """One organization of `urgency_holds` with its line, None when it does not fit the hub's shape or holds no task
    (the hub names only organizations that hold one)."""
    if not isinstance(entry, dict) or not isinstance(entry.get("org_id"), str) or type(entry.get("held")) is not int:
        return None
    if entry["held"] < 1:
        return None
    held, general, fable = entry["held"], _share(entry.get("general")), _share(entry.get("fable"))
    # an older hub names no figure of the ChatGPT subscriptions
    second = {"openai": _share(entry["openai"])} if "openai" in entry else {}
    chatgpt = "".join(f", ChatGPT {_short(free)}" for free in second.values())
    below = ", ".join(f"{name} below {percent(thresholds[name])}" for name in HELD)
    line = (
        f"Paused by urgency in organization {entry['org_id']}: {held} task{'' if held == 1 else 's'} held now"
        f" in the workgroups you read (pauses {below}, urgent never); net free: Claude {_short(general)},"
        f" Claude for Fable {_short(fable)}{chatgpt}"
    )
    return {"org_id": entry["org_id"], "held": held, "general": general, "fable": fable, **second, "line": line}


def _share(value: object) -> float | None:
    """The net free figure of a variant of an organization (`VARIANTS`: a number, null without one)."""
    return value if _number(value) else None


def _short(found: float | None) -> str:
    return "no figure" if found is None else percent(found)


def summary_holds(answer: dict[str, Any]) -> dict[str, Any]:
    """`urgency_holds` of `subscriptions summary` (module docstring): the thresholds and per organization that holds a
    task now how many tasks the rule holds, with the figure of each variant and the line of "My subscriptions", in the
    hub's order (the most held first, then by ID); `{}` without the field or with a malformed one. An organization that
    does not fit the shape, or holds no task, is left out; the tool names every one the hub gives (the page shows ten
    and the rest on request)."""
    found = answer.get("urgency_holds")
    if not isinstance(found, dict):
        return {}
    thresholds, orgs = _thresholds(found.get("thresholds")), found.get("orgs")
    if thresholds is None or not isinstance(orgs, list):
        return {}
    shown = [item for item in (_org(entry, thresholds) for entry in orgs) if item is not None]
    return {"urgency_holds": {"thresholds": thresholds, "orgs": shown}}
