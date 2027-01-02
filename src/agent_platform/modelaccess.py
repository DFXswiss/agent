"""Model access with fallback and visible quotas (ADR-081 sections 1, 5 and 6; twins of
`web/src/core/credentials/orgQuotas.ts`, `web/src/core/credentials/model.ts`, the section "Model access and quotas"
of the page "Model access" (ADR-642) and the card `quota_choice` of the situation view).

- `quotas --org`: `GET /v1/orgs/{org}/quotas` (members of the org): the caller's own subscriptions (`own.providers`, one
  entry per provider: its windows, the newest read per window as `quotas` shows them, since when it is not readable, the
  latest limit; empty from a hub of an older release, which names one provider alone, in the fields beside it),
  whether the organization may use the operator's subscriptions (`operator.granted`) and whether DFX
  access over OpenRouter is available. No count: the one count of the subscriptions is that of "My subscriptions"
  (ADR-091 section 3b); a `summary` of a hub of an older release is ignored. "Not readable" stays visible with the last
  observed limit time; nothing is estimated. Rows that do not have the web's form are left out; an answer without the
  two flags or the own part is `response_invalid`. A hub of an older release has no such route and answers
  `not_found`.
- `task model-consent --task`: `POST /v1/tasks/{task}/model-consent` (writers of the task's workgroup): the task may
  continue on DFX access while its owner's own subscription is used up (the card's "Continue with DFX access"; the
  hub audits it as `task.model_consent` and hands it to the task's sessions).
- `settings set --fallback on|off --fallback-platform on|off` (`fallback_body`): the two settings of the user,
  `fallback.own_to_dfx` (default off: an own subscription that is used up never moves to paid DFX access silently)
  and `fallback.operator_to_platform` (default on: from used-up operator subscriptions to DFX access over
  OpenRouter). A hub whose settings carry no `fallback` is of an older release and gets the body it knows unless an
  option asks for the setting.
- `settings set --subagent-model <model-id|default>` (`subagent_body`, ADR-1032): the model of the user's subagents,
  `settings.subagent_model_id` - the child sessions of `subagent.request` of the user's tasks that name no model
  themselves run it, before the task's model; `default` clears it (like the main agent). `status` shows it in
  `settings` next to `model_id`.

The task's model (ADR-641; twin of the web's model picker):

- `models [--org]`: `GET /v1/orgs/{org}/models` (members of the org; without `--org` the account's only
  organization, else `org_ambiguous`): the caller's default (`settings`), every model of the catalog with its label,
  retirement day, context window, output limit, list prices and per access (`subscription`, `operator`, `api_key`,
  `platform`) whether it offers the model now and why not (`not_offered`, `no_access`, `quota_used_up` with `until`,
  `not_preferred`: the person's access preference does not use that access, `dfx_setting`: the person's fallback
  settings bar that DFX access),
  the hub's result for a picker (`state`, `until`, `selectable`, KONZEPT E-58: the tool computes none of it, as the web
  client; for a model that only DFX access runs also `unpinned`, the hub's result for a task without a pinned
  combination), and the models the provider does not offer at all with their reason (`withheld`). The hub's list is
  the one source: the tool holds no list of models. The hub computes the list in the background and stores it
  (ADR-5092): `computed_at` is the time of that computation as the hub names it, null with a `note` while the hub has
  stored none for the caller yet (the list is then empty), absent from a hub of an older release.
  Each model shows its provider family (`provider_family`, ADR-1027: named
  by a hub with the feature `multi_agent` on, which then also lists the models of the relayed families `openai` and
  `google` - only a task pinned to such a family takes one; null from a hub that names none); the own subscription and
  API key and the organization's subscriptions of a model are named by its provider, in the same words for every one
  (`access_text`): a subscription by its name (`PROVIDER_NAMES`), an API key by its company (`COMPANY_NAMES`). Rows
  that do not have the contract's form are left out; an answer without the default or the two lists is
  `response_invalid`.
- `task model --task --model <model_id|default>`: `PUT /v1/tasks/{task}/model`, by the task's owner only (the task
  runs on its owner's accesses; the hub's `403 forbidden` for everyone else, also every other writer of its workgroup,
  is shown with the reason `task_owner_only`); `default` clears it (null: the person's default). The task's next main
  session runs on it; a running session keeps the model it was started on (ADR-791).
- `--model` of `task create`, `task start` and `window new` chooses it with the task (`model_choice`). Here only the
  form of a model ID is checked (`contracts/common.json` `model_id`, `invalid_argument` `model_invalid`); a model the
  hub does not offer is its refusal `params_invalid` at `/model_id`, shown as `invalid_argument` `model_unknown`,
  whose next step names `agent-platform models` (`model_refusal`). An outdated execution device refuses no choice: the
  hub runs the task only on a device that announced `task.model`, and the task waits `device_outdated` while none
  does (ADR-641 section 2 as amended 2026-12-12).
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

from agent_platform import weblinks
from agent_platform.account import Account, unverified
from agent_platform.billing import number
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_runner.subscription_kinds import SUBSCRIPTIONS

WINDOW_RE = re.compile(r"five_hour|seven_day|weekly:[A-Za-z0-9._-]{1,64}")
FALLBACK_DEFAULTS = {"own_to_dfx": False, "operator_to_platform": True}
"""The settings of ADR-081 section 1 when the hub has none stored."""


# --- quota rows (the user's own, `GET /v1/me/quotas`, and the own part of an org's) ---


def parsed_time(value: object) -> datetime | None:
    """An ISO time of an answer, None when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def quota_bar(value: dict[str, Any]) -> dict[str, Any] | None:
    """One row as a bar, or None when it is malformed."""
    window, used = value.get("window"), value.get("used_percent")
    if not isinstance(window, str) or not WINDOW_RE.fullmatch(window):
        return None
    if isinstance(used, bool) or not isinstance(used, int | float) or not math.isfinite(used) or used < 0:
        return None
    fetched, resets = parsed_time(value.get("fetched_at")), value.get("resets_at")
    if fetched is None or (resets is not None and parsed_time(resets) is None):
        return None
    severity = value.get("severity")
    return {
        "window": window,
        "model": window.removeprefix("weekly:") if window.startswith("weekly:") else None,
        "used_percent": used,
        "resets_at": resets,
        "severity": severity if isinstance(severity, str) else None,
        "fetched_at": value["fetched_at"],
        "_fetched": fetched,
    }


def newest_bars(rows: list[Any]) -> list[dict[str, Any]]:
    """The newest bar per window of quota rows, ordered five hours, week, then by model; malformed rows left out."""
    newest: dict[str, dict[str, Any]] = {}
    for row in rows:
        bar = quota_bar(row) if isinstance(row, dict) else None
        if bar is None:
            continue
        known = newest.get(bar["window"])
        if known is None or known["_fetched"] < bar["_fetched"]:
            newest[bar["window"]] = bar

    def rank(bar: dict[str, Any]) -> tuple[int, str]:
        order = {"five_hour": 0, "seven_day": 1}
        return order.get(bar["window"], 2), bar["window"]

    return [{k: v for k, v in bar.items() if k != "_fetched"} for bar in sorted(newest.values(), key=rank)]


# --- settings, the org's model access, the task's consent ---


def fallback_body(current: object, own: str | None, platform: str | None) -> dict[str, bool] | None:
    """The `fallback` of a `PUT /v1/me/settings`: the given options over the stored settings over the defaults; None
    for a hub of an older release (no stored `fallback`) when no option asks for it."""
    stored = current.get("fallback") if isinstance(current, dict) else None
    if own is None and platform is None and not isinstance(stored, dict):
        return None
    known: dict[str, Any] = stored if isinstance(stored, dict) else {}

    def pick(name: str, given: str | None) -> bool:
        if given is not None:
            return given == "on"
        value = known.get(name)
        return value if isinstance(value, bool) else FALLBACK_DEFAULTS[name]

    return {"own_to_dfx": pick("own_to_dfx", own), "operator_to_platform": pick("operator_to_platform", platform)}


def _when(value: object) -> tuple[bool, str | None]:
    """`(well_formed, value)` of an optional time: null is well-formed, a malformed time is not."""
    if value is None:
        return True, None
    return (parsed_time(value) is not None, value if isinstance(value, str) else None)


def _record(value: object) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _limited(value: object) -> dict[str, Any] | None:
    """The latest observed limit `{at, until, readable}`, None when there is none or it is malformed."""
    found = _record(value)
    if found is None or not isinstance(found.get("readable"), bool):
        return None
    at, until = _when(found.get("at")), _when(found.get("until"))
    if not at[0] or at[1] is None or not until[0]:
        return None
    return {"at": at[1], "until": until[1], "readable": found["readable"]}


def provider_quotas(value: object) -> list[dict[str, Any]]:
    """The quotas of the caller's own subscription of each provider (`providers` of `GET /v1/me/quotas` and of `own` in
    `GET /v1/orgs/{org}/quotas`), malformed entries left out; none from a hub of an older release."""
    found = []
    for item in value if isinstance(value, list) else []:
        row = _record(item)
        provider = None if row is None else row.get("provider")
        if row is None or not isinstance(provider, str) or not FAMILY.fullmatch(provider):
            continue
        windows, unreadable = row.get("windows"), _record(row.get("unreadable"))
        since = None if unreadable is None else unreadable.get("since")
        found.append(
            {
                "provider": provider,
                "quotas": newest_bars(windows if isinstance(windows, list) else []),
                "unreadable_since": since if parsed_time(since) is not None else None,
                "limited": _limited(row.get("limited")),
            }
        )
    return found


def org_quotas(account: Account, org: str) -> dict[str, Any]:
    answer = account.call("GET", f"/v1/orgs/{segment(uuid_argument(org))}/quotas")
    own, operator = _record(answer.get("own")), _record(answer.get("operator"))
    platform = _record(answer.get("platform"))
    if own is None or operator is None or platform is None:
        raise unverified("response_invalid")
    granted, available = operator.get("granted"), platform.get("available")
    if not isinstance(granted, bool) or not isinstance(available, bool):
        raise unverified("response_invalid")
    windows = own.get("windows")
    unreadable = _record(own.get("unreadable"))
    since = None if unreadable is None else unreadable.get("since")
    return {
        "org_id": org,
        "own": {
            "quotas": newest_bars(windows if isinstance(windows, list) else []),
            "unreadable_since": since if parsed_time(since) is not None else None,
            "limited": _limited(own.get("limited")),
            "providers": provider_quotas(own.get("providers")),
        },
        "operator": {"granted": granted},
        "platform": {"available": available},
    }


def model_consent(account: Account, task: str) -> dict[str, Any]:
    answer = account.call("POST", f"/v1/tasks/{segment(uuid_argument(task))}/model-consent", {})
    if answer.get("model_consent") is not True:
        raise unverified("response_invalid")
    return {"task_id": task, "model_consent": True}


def _consent(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return weblinks.first(account, args.task, lambda: model_consent(account, args.task))


# --- the task's model (ADR-641) ---

MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
"""The form of a model ID (`contracts/common.json` `model_id`); which models exist only the hub says."""
DEFAULT = "default"
"""`task model --model default`: back to the person's default (`settings.model_id`)."""
RETIRES = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
FAMILY = re.compile(r"[a-z][a-z0-9_-]{0,31}")
"""The form of a provider family (`provider_family`, ADR-1027); which families exist only the hub says."""
PROVIDER_NAMES = {entry.family: entry.name for entry in SUBSCRIPTIONS} | {"google": "Google"}
"""Provider family -> its subscription as a person reads it, from the registry of the kinds
(`contracts/subscriptions/kinds.json`)."""
COMPANY_NAMES = {entry.family: entry.company for entry in SUBSCRIPTIONS} | {"google": "Google"}
"""Provider family -> the provider itself, by whose name its API keys go, from the same registry."""
ACCESS_TEXT = {
    "subscription": "your own {provider} subscription",
    "operator": "the organization's {provider} subscriptions",
    "api_key": "your own {provider} API key",
    "platform": "DFX access over OpenRouter",
}
"""How `models` names an access of a model, the same sentence for every provider."""


def access_text(kind: str, family: str | None) -> str:
    """How `models` names the access `kind` of a model of `family`. A model of DFX access (`openrouter`) and one of a
    hub that names no family are in the catalog of the registry's first provider, whose accesses it names; a family this
    tool does not know is named as the hub names it."""
    known = SUBSCRIPTIONS[0].family if family is None or family == "openrouter" else family
    names = COMPANY_NAMES if kind == "api_key" else PROVIDER_NAMES
    return ACCESS_TEXT[kind].format(provider=names.get(known, known))


MODEL_STATES = ("available", "quota_used_up", "dfx_setting", "not_preferred", "no_access", "not_offered")
REASON_TEXT = {
    "not_offered": "does not offer this model",
    "no_access": "you have no such access for tasks of this organization",
    "quota_used_up": "its quota for this model is used up",
    "not_preferred": "your model access setting does not use it for your tasks",
    "dfx_setting": "your settings for DFX access do not use it for your tasks now",
}
WITHHELD_TEXT = {
    "verified_organizations_only": "the provider offers it only to organizations it verified",
    "retired": "the provider no longer serves it",
}


def model_choice(value: str | None) -> str | None:
    """A model ID given on the command line, checked for its form only (None: none chosen)."""
    if value is not None and not MODEL_ID.fullmatch(value):
        raise PlatformError("invalid_argument", reason="model_invalid")
    return value


def model_of(value: object) -> str | None:
    """The model ID of an answer (a task or session row), None for none or a malformed one."""
    return value if isinstance(value, str) and MODEL_ID.fullmatch(value) else None


def model_refusal(error: PlatformError, pointer: str = "/model_id") -> PlatformError:
    """The hub's refusal of an unknown model (`params_invalid` at `pointer`: `/model_id`, or `/subagent_model_id` of
    the settings) as `invalid_argument` `model_unknown`, whose next step names `agent-platform models`; any other
    error unchanged."""
    pointers = error.detail.get("pointers")
    if error.fields.get("hub_error") == "params_invalid" and isinstance(pointers, list) and pointer in pointers:
        return PlatformError("invalid_argument", hub_error="params_invalid", reason="model_unknown")
    return error


SUBAGENT_POINTER = "/subagent_model_id"
"""Where the hub refuses the subagents' model of `PUT /v1/me/settings`."""


def subagent_body(value: str | None) -> dict[str, str | None]:
    """`subagent_model_id` of a `PUT /v1/me/settings` for `settings set --subagent-model <model-id|default>`
    (ADR-1032): the model of the person's subagents - the child sessions of `subagent.request` of the person's tasks
    that name no model themselves. `default` clears it (null: like the main agent); without the option the body
    names no such field and the hub keeps the stored one. Only the form of a model ID is checked here
    (`model_choice`); which models exist only the hub says (`model_refusal` with `SUBAGENT_POINTER`)."""
    if value is None:
        return {}
    return {"subagent_model_id": None if value == DEFAULT else model_choice(value)}


def set_task_model(account: Account, task: str, model: str | None) -> dict[str, Any]:
    """`PUT /v1/tasks/{task}/model`: the task's model, or None for the person's default. Only the task's owner may
    (the hub's `403 forbidden` keeps its code and gets the reason `task_owner_only`, whose next step says so); every
    other refusal passes through as everywhere in the tool."""
    path = f"/v1/tasks/{segment(uuid_argument(task))}/model"
    try:
        account.call("PUT", path, {"model_id": model_choice(model)})
    except PlatformError as error:
        if error.fields.get("hub_error") == "forbidden":
            raise PlatformError("hub_refused", **{**error.fields, "reason": "task_owner_only"}) from None
        raise model_refusal(error) from None
    return {"task_id": task, "model_id": model}


def chosen_org(account: Account, org: str | None) -> str:
    """`--org`, else the account's only organization (`no_org`; several: `org_ambiguous` naming them)."""
    if org is not None:
        return uuid_argument(org)
    candidates = [str(item["org_id"]) for item in account.me().get("orgs", [])]
    if not candidates:
        raise PlatformError("no_org")
    if len(candidates) > 1:
        raise PlatformError("invalid_argument", reason="org_ambiguous", orgs=candidates)
    return candidates[0]


def _access(value: object, family: str | None) -> dict[str, Any] | None:
    """One access of a model of `family` with its state as a sentence (`text`, `access_text`), None when it is
    malformed."""
    row = _record(value)
    if row is None or row.get("kind") not in ACCESS_TEXT or not isinstance(row.get("available"), bool):
        return None
    reason = row.get("reason")
    ok, until = _when(row.get("until"))
    if (reason is not None and reason not in REASON_TEXT) or not ok:
        return None
    kind = str(row["kind"])
    name = access_text(kind, family)
    if row["available"]:
        text = f"{name}: offered now"
    elif reason is None:
        text = f"{name}: not offered now"
    else:
        text = f"{name}: {REASON_TEXT[str(reason)]}" + (f" until {until}" if until is not None else "")
    return {"kind": kind, "available": row["available"], "reason": reason, "until": until, "text": text}


def _unpinned(value: object) -> dict[str, Any] | None:
    """The hub's result of a model for a task without a pinned combination (`unpinned`, ADR-1027 amendment of
    2026-12-31: named for a model that only DFX access runs, whose own result says what a new task gets), None when it
    is malformed."""
    row = _record(value)
    if row is None:
        return None
    ok, until = _when(row.get("until"))
    if row.get("state") not in MODEL_STATES or not isinstance(row.get("selectable"), bool) or not ok:
        return None
    return {"state": row["state"], "until": until, "selectable": row["selectable"]}


def _model(value: object) -> dict[str, Any] | None:
    """One model of the list, None when it is malformed."""
    row = _record(value)
    if row is None or model_of(row.get("model_id")) is None:
        return None
    unpinned = _unpinned(row["unpinned"]) if "unpinned" in row else None
    if "unpinned" in row and unpinned is None:
        return None
    label, retires, available = row.get("label"), row.get("retires"), row.get("available")
    if not isinstance(label, str) or not isinstance(available, bool):
        return None
    state, selectable = row.get("state"), row.get("selectable")
    ok, until = _when(row.get("until"))
    if state not in MODEL_STATES or not isinstance(selectable, bool) or not ok:
        return None
    if retires is not None and not (isinstance(retires, str) and RETIRES.fullmatch(retires)):
        return None
    named = row.get("provider_family")
    family = named if isinstance(named, str) and FAMILY.fullmatch(named) else None
    listed = row.get("access")
    found = (_access(item, family) for item in (listed if isinstance(listed, list) else []))
    access = [item for item in found if item]
    prices = row.get("price_per_mtok")
    return {
        "model_id": row["model_id"],
        "provider_family": family,
        "label": label,
        "retires": retires,
        "available": available,
        "state": state,
        "until": until,
        "selectable": selectable,
        **({} if unpinned is None else {"unpinned": unpinned}),
        "context_window": number(row.get("context_window")),
        "max_output": number(row.get("max_output")),
        "price_per_mtok": prices if isinstance(prices, dict) else None,
        "access": access,
    }


def _withheld(value: object) -> dict[str, Any] | None:
    """One model the provider does not offer, with its reason as a sentence; None when it is malformed."""
    row = _record(value)
    if row is None or model_of(row.get("model_id")) is None or not isinstance(row.get("label"), str):
        return None
    reason = row.get("reason")
    if reason not in WITHHELD_TEXT:
        return None
    return {"model_id": row["model_id"], "label": row["label"], "reason": reason, "text": WITHHELD_TEXT[str(reason)]}


def org_models(account: Account, org: str | None) -> dict[str, Any]:
    """`models [--org]`: the models one can choose for a task of the organization (module docstring)."""
    found = chosen_org(account, org)
    answer = account.call("GET", f"/v1/orgs/{segment(found)}/models")
    default, models, withheld = _record(answer.get("default")), answer.get("models"), answer.get("withheld")
    if default is None or not isinstance(models, list) or not isinstance(withheld, list):
        raise unverified("response_invalid")
    access, model = default.get("model_access"), default.get("model_id")
    if not isinstance(access, str) or (model is not None and model_of(model) is None):
        raise unverified("response_invalid")
    return {
        "org_id": found,
        "default": {"model_access": access, "model_id": model},
        "models": [row for row in (_model(item) for item in models) if row is not None],
        "withheld": [row for row in (_withheld(item) for item in withheld) if row is not None],
        **_computed(answer),
    }


NOT_COMPUTED = "the hub has not stored the list of models for you yet: ask again in a moment"
"""What `models` says while the hub names no time of a computation (`computed_at` null)."""


def _computed(answer: dict[str, Any]) -> dict[str, Any]:
    """`computed_at` of the list as the hub names it (ADR-5092: a job of the hub computes the list and stores it, the
    request reads the stored one): the time, or null with the sentence `note` while the hub has stored none for the
    caller yet; nothing from a hub of an older release, which names none. A value that is no time is
    `response_invalid`."""
    if "computed_at" not in answer:
        return {}
    ok, computed = _when(answer["computed_at"])
    if not ok:
        raise unverified("response_invalid")
    return {"computed_at": computed} if computed is not None else {"computed_at": None, "note": NOT_COMPUTED}


def _task_model(account: Account, args: Any, context: Context) -> dict[str, Any]:
    model = None if args.model == DEFAULT else model_choice(args.model)  # checked before anything is asked
    return weblinks.first(account, args.task, lambda: set_task_model(account, args.task, model))


def _models(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return org_models(account, args.org)


def register(tree: Tree) -> None:
    sub = tree.command(
        tree.commands,
        "models",
        _models,
        "the models you can choose for a task, per access whether it offers each now and why not",
        example="agent-platform models [--org <org_id>]",
        words=(
            "modelle modell auswählen wählen liste verfügbar opus sonnet haiku fable models model choose list "
            "available withheld retired"
        ),
        then="agent-platform task model --task <task_id> --model <model_id>",
    )
    sub.add_argument("--org", help="the organization (default: the only one)")
    sub = tree.command(
        tree.group("task", "tasks (sealed and opened on this computer)"),
        "model",
        _task_model,
        "choose the task's model, or default: the task's next session runs on it (a running session keeps the model it"
        " was started on)",
        writes=True,
        example="agent-platform task model --task <task_id> --model <model_id>",
        words="modell wechseln ändern aufgabenmodell taskmodel change model switch default",
        then="agent-platform task show --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument(
        "--model", required=True, help="a model ID of `agent-platform models`, or default (the settings' default)"
    )
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "model-consent",
        _consent,
        "let the task continue on DFX access while its owner's own subscription is used up",
        example="agent-platform task model-consent --task <task_id>",
        words=(
            "abo erschöpft kontingent weiterarbeiten dfx-zugang zustimmen modellzugang ausweichen quota exhausted "
            "continue consent fallback openrouter"
        ),
        then="agent-platform task follow --task <task_id>",
    )
    sub.add_argument("--task", required=True)
