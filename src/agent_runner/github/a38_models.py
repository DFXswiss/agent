"""The model of an A38 review record (KONZEPT E-80, the owner's decision of 2026-12-11 on the model fields).

Every pass lane of a review record the platform posts names the model its review session actually ran with, never a
session ID or a placeholder: `provider`, `model` and `model_number` of the lane in the machine block (the guard keeps
the visible lane lines and the titles equal to them, `agent_cli.a38_review`). Before `github.comment` registers an A38
review comment (`text_rules.kind` `review`), `checked` reads the models of the subagent sessions of the posting
session's own task from the hub (`device_api.session_models`, the hub's `session_row.model_id`) and requires of every
pass lane:

- `model_number`: the `model_id` of one of those sessions (a subagent session of this task ran with it; the hub
  records no role of a session, so the check cannot tell the review subagent from another subagent of the task; a
  subagent counts with the model the hub recorded once it started - the requested `model_id`, else the model the hub
  or the runner chose for it - and one whose session has no recorded model counts for nothing);
- `model`: that model's label in the packaged model catalog (`model.catalog.PACKAGED`, `models.<id>.label`);
- `provider`: the provider of that model's family (`PROVIDERS`; a model of a family not listed there has none and is
  refused).

One more source counts for a model no subagent session of the task ran with: the model the hub attests for exactly
the record's head because an isolated review task handed that record over to this task (ADR-1882 as amended on
2026-12-23, `device_api.handed_models`); the isolated task never posts, since the A38 guard counts only the pull
request author's comments, so the pull request's own task posts the record, and the hub accepts it only with the
handed record's facts.

A refusal is `params_invalid` with `MESSAGE` and every broken lane; a hub that cannot be asked is `upstream_error`;
nothing is posted unchecked. The three verified texts of each lane are the only names of a vendor or model of AI the
name rule (ADR-657, `vendor_names`) lets through, and only in the record's exact title and lane lines and machine-block
fields (`vendor_names.masked`, `PERMITTED`); the pre-check hands them to the executor in its data (`DATA_KEY`).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from functools import cache
from typing import Any

from agent_cli.a38_review import ReviewError, parse_review_block
from agent_runner.model import catalog
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest
from agent_runner.queries import device_api
from agent_runner.queries.rights import ReadRefused

PROVIDERS: tuple[tuple[str, str], ...] = (("claude-", "Anthropic"), ("deepseek/", "DeepSeek"), ("gpt-", "OpenAI"))
"""The provider of a model by the start of its ID (the families of the packaged catalog, and the family `openai` of the
second agent program, ADR-1882)."""
PROGRAM_LABELS: Mapping[str, str] = {"gpt-6.3-astra": "GPT-6.3 Astra"}
"""The labels of the models of a further program's family that a review record may name (ADR-1882): the preferred
Review 2 model. The packaged catalog lists only the first program's models; a test keeps every key a model of the hub's
family table (`agent_hub.agents.programs.FAMILY_MODELS`) and every preferred model of the approval policy a key."""
FIELDS = ("provider", "model", "model_number")
DATA_KEY = "a38_models"
POINTER = "/params/body"
MESSAGE = (
    "a38_models: every pass lane of a review record names the model its review session ran with (KONZEPT E-80):"
    " Provider, Model and Model number of a subagent session of this task, never a session ID; start the review"
    " subagent with an explicit model_id, so the platform records its model; "
)
UNREADABLE = "a38_models: the models of this task's sessions could not be read at the platform, so nothing is posted."


@cache
def labels() -> Mapping[str, str]:
    """Model ID -> label of the packaged model catalog, and of `PROGRAM_LABELS`."""
    data = json.loads(catalog.PACKAGED.read_text(encoding="utf-8"))
    return {**{model: str(info["label"]) for model, info in data["models"].items()}, **PROGRAM_LABELS}


def provider_of(model: str) -> str | None:
    """The provider of `model` (`PROVIDERS`), None for a family not listed."""
    return next((name for start, name in PROVIDERS if model.startswith(start)), None)


def expected(model: str) -> dict[str, str] | None:
    """The three lane fields of a lane run with `model`; None when the catalog or `PROVIDERS` does not know it."""
    label, provider = labels().get(model), provider_of(model)
    if label is None or provider is None:
        return None
    return {"provider": provider, "model": label, "model_number": model}


def pass_lanes(body: str) -> list[Mapping[str, Any]]:
    """The lanes of the review record `body` that name a model: every lane object but an `n_a` one (which names none).
    A body whose machine block does not parse has none here: the guard's parser refuses it with its own reason."""
    try:
        payload = parse_review_block(body)
    except ReviewError:
        return []
    lanes = payload.get("lanes")
    found = lanes if isinstance(lanes, list) else []
    return [lane for lane in found if isinstance(lane, Mapping) and lane.get("result") != "n_a"]


def verdict(body: str, ran: Iterable[str]) -> tuple[list[str], list[str]]:
    """`(reasons, permitted)` of the review record `body` against the models `ran` (module docstring): every broken
    pass lane (`pass_lanes`), and the verified texts of the lanes."""
    known = sorted(set(ran))
    reasons: list[str] = []
    permitted: set[str] = set()
    for lane in pass_lanes(body):
        name = str(lane.get("id"))
        number = lane.get("model_number")
        if not isinstance(number, str) or number not in known:
            reasons.append(
                f"lane {name}: model number {str(number)[:80]!r} is no model a subagent session of this task ran with"
                f" ({', '.join(known) or 'none recorded'})"
            )
            continue
        want = expected(number)
        if want is None:
            reasons.append(f"lane {name}: model {number[:80]!r} has no label in the model catalog or no provider")
            continue
        wrong = [field for field in FIELDS if lane.get(field) != want[field]]
        if wrong:
            reasons.append(f"lane {name}: " + ", ".join(f"{field} must be {want[field]!r}" for field in wrong))
            continue
        permitted.update(want.values())
    return reasons, sorted(permitted)


async def ran_models(request: PrecheckRequest) -> list[str]:
    """The models the subagent sessions of the posting session's task ran with (`device_api.session_models`)."""
    try:
        found = await device_api.session_models(request.context, request.session.task_id)
    except ReadRefused:
        raise CheckFailed("upstream_error", message=UNREADABLE) from None
    return sorted(set(found.values()))


def record_head(body: str) -> str | None:
    """The head the machine block of the review record `body` names, None without one."""
    try:
        head = parse_review_block(body).get("head")
    except ReviewError:
        return None
    return head if isinstance(head, str) else None


async def handed(request: PrecheckRequest, head: str | None) -> list[str]:
    """The models the hub attests for the record's head from an isolated review task's hand-over to this task
    (`device_api.handed_models`, module docstring), empty without a head."""
    if head is None:
        return []
    try:
        return await device_api.handed_models(request.context, request.session.task_id, head)
    except ReadRefused:
        raise CheckFailed("upstream_error", message=UNREADABLE) from None


async def checked(request: PrecheckRequest, body: str) -> list[str]:
    """The verified texts of the review record `body` (module docstring); `CheckFailed` `params_invalid` when a pass
    lane does not name the model its review session ran with. A record without a pass lane asks the hub nothing. A model
    no subagent session of the task ran with counts only when the hub attests it for exactly the record's head from
    the hand-over of an isolated review task (ADR-1882 as amended on 2026-12-23); the hub is asked for that only then,
    and it accepts the registration only with exactly the handed record's facts."""
    if not pass_lanes(body):
        return []
    ran = await ran_models(request)
    lanes = {lane.get("model_number") for lane in pass_lanes(body)}
    if not lanes <= set(ran):
        ran = [*ran, *await handed(request, record_head(body))]
    reasons, permitted = verdict(body, ran)
    if reasons:
        text = MESSAGE + "; ".join(reasons) + "."
        text = "".join(char if " " <= char <= "~" else "?" for char in text)
        raise CheckFailed("params_invalid", pointers=[POINTER], message=text[:1024])
    return permitted


def permitted_of(data: Mapping[str, Any]) -> list[str]:
    """The verified texts the pre-check handed on (`DATA_KEY`), empty without."""
    found = data.get(DATA_KEY)
    return [item for item in found if isinstance(item, str)] if isinstance(found, list) else []
