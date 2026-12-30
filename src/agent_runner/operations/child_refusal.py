"""The hub's reason for a refused `subagent.request` and the sentence the session reads (ADR-4487,
contracts/changes/CHILD-REFUSED.md).

The hub's answer carries `child_refused` beside the error code (`agent_hub.operations.child_refusal`): the reason, the
agent program and the access kind the child would run on, and the models they allow. `parse` reads it, `message` names
the refused parameter, why it is refused and what is allowed. The hub decides; nothing is judged here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from agent_runner.operations.failures import conforming_message

FIELD = "child_refused"
"""The field of a rejection that names its reason, answered only to a runner that announced `child.refusal`
(`agent_runner.sync.ws.FEATURES`)."""
OUTSIDE, NOT_OFFERED, IMPLEMENTER = "outside_combination", "not_offered", "implementer_program"
CODES = {OUTSIDE: "params_invalid", NOT_OFFERED: "model_not_allowed", IMPLEMENTER: "combination_unavailable"}
"""The error code each reason comes with."""
POINTER = "/params/model_id"
"""The parameter of `subagent.request` the hub refuses."""
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
"""A model ID (`contracts/common.json#/$defs/model_id`)."""
NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,63}")
MAX_MODELS = 64
REVIEW_2 = (
    "Of the models of another program only the one of a Review 2 may be named: profile review with the review2_model"
    " of github.get_pull_request as model_id."
)
NEUTRAL = (
    "The hub refused the parameter model_id of this subagent.request: the agent program and the model access of the"
    f" task do not run that model. Name one of its own program or leave model_id out. {REVIEW_2} Nothing was done."
)
"""The sentence of `params_invalid` without the field, for a repeated registration or an older hub: a model outside the
task's combination is the only thing the hub refuses a `subagent.request` for with that code."""


@dataclass(frozen=True)
class Refused:
    """`child_refused` of the answer (module docstring)."""

    reason: str
    program: str | None
    kind: str | None
    models: tuple[str, ...]


def parse(data: Mapping[str, object], state: object, code: object) -> Refused | None:
    """The field of the answer `data`, None without it; ValueError for any other form, for a reason that does not come
    with `code`, and on anything but a rejection."""
    if FIELD not in data:
        return None
    value = data[FIELD]
    if not isinstance(value, Mapping) or set(value) != {"reason", "agent_program", "access_kind", "models"}:
        raise ValueError("decision")
    reason, models = value["reason"], value["models"]
    if not isinstance(reason, str) or (state, code) != ("rejected", CODES.get(reason)):
        raise ValueError("decision")
    if not isinstance(models, list) or len(models) > MAX_MODELS:
        raise ValueError("decision")
    if not all(isinstance(model, str) and MODEL_RE.fullmatch(model) for model in models):
        raise ValueError("decision")
    return Refused(reason, _name(value["agent_program"]), _name(value["access_kind"]), tuple(models))


def _name(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not NAME_RE.fullmatch(value):
        raise ValueError("decision")
    return value


def message(refused: Refused) -> str:
    """The sentence of a refusal; the allowed models come last, so a list too long for a message is what is cut."""
    allowed = ", ".join(refused.models) or "none"
    if refused.reason == IMPLEMENTER:
        text = (
            f"The hub refused this Review 1: it runs the implementer's agent program {refused.program}, and no device"
            f" of the workgroup opens an access ({refused.kind}) of that program, or that program runs no subagent."
            " It never runs another program instead. Nothing was done."
        )
    elif refused.reason == NOT_OFFERED:
        text = (
            "The hub refused the parameter model_id of this subagent.request: the platform's catalog does not offer"
            f" that model. Nothing was done. Leave model_id out or name one of: {allowed}"
        )
    else:
        text = (
            "The hub refused the parameter model_id of this subagent.request: a subagent that names a model runs its"
            f" task's agent program {refused.program} with the access {refused.kind}, which does not run that model."
            f" {REVIEW_2} Nothing was done. Leave model_id out or name one of: {allowed}"
        )
    return conforming_message(text, CODES[refused.reason])


def pointers(refused: Refused | None) -> list[str]:
    """The refused parameter; none for a Review 1 whose program has no access."""
    return [] if refused is not None and refused.reason == IMPLEMENTER else [POINTER]
