"""The target of a Ready the runner names for the hub, and the hub's answer it passes on (WP-29b, item RG-01 of
ADR-1932; ADR-1298).

The owner's rule of 2026-12-21 (ADR-1932): "sowas hat nichts auf einem runner software verloren, runner sind lim vm
runner, sie lassen eine lim vm laufen". When a pull request may leave draft is the **hub's** decision
(`agent_hub.operations.readying`, check H3e of the registration), made from its own facts of exactly the head - a link
of the session's own task, no person's draft hold, Review 1 and a clean Review 2 of the head with the Review 2 model
the hub decided - and the hub's own writer marks it ready (`agent_hub.prflow.ready`). This device decides nothing about
Ready and writes no Ready: the GitHub client refuses every write that would take a pull request out of draft
(`ready_shapes`, no permit is ever set for it).

- `read(request)`: the pre-check of `github.update_pull_request` names the target in its data (`DATA`): `wanted`
  false for an update without `draft` false or of a pull request that is no draft now (GitHub's answer), else `wanted`
  true with the repository, the number and the head GitHub answered. It refuses nothing.
- `registration(found, workgroup_key, epoch)`: `ready_target` of the registration, only towards a hub that takes it
  (`hub_takes`, `limits.api` `HUB_API`): with `wanted` true also the pull request's link tag (`pull`,
  `crypto.context.pr_link_tag` under the workgroup's current epoch, as `merge_target` of ADR-1905 names it).
- `parse(value)` / `parse_refused(value)`: the hub's answer `ready_target` - `{accepted: true}` or, with a rejection,
  `{refused: <reason>}` -; `message(reason)` is the session's sentence of a refusal, `ready_rule=<reason>: ...`.
- `carried_out(ctx, current)`: the executor's check for `draft` false on a draft: the hub accepted this Ready (its
  answer kept with the checks under `DATA`), then the device writes nothing - the hub marks it ready; without that
  answer (a hub older than `HUB_API`, which decided nothing) `rights_denied` with `ready_rule=hub_outdated`, and
  nothing is written either. The device never falls back on a rule of its own.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.crypto import context as crypto_context
from agent_runner.github import ops, ready_rule
from agent_runner.operations.failures import OperationFailed

TYPE = "github.update_pull_request"
DATA = "ready_target"
"""The key of the target in the pre-check data, in the registration, in the hub's answer and in the operation's
`checked` (`True` once the hub accepted)."""
HUB_API = 9
"""`limits.api` of a hub that takes `ready_target` (ADR-1905's `merge_target` is 8)."""
POINTER = "/params/draft"


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `ready_target` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def facts_of(params: Mapping[str, Any], pull: Mapping[str, Any] | None) -> dict[str, Any]:
    """The target of the pre-check data (module docstring, `read`) from the parameters and GitHub's answer of the pull
    request (None: GitHub knows none, the update fails there)."""
    if params.get("draft") is not False or pull is None or pull.get("draft") is not True:
        return {"wanted": False}
    head = ops.obj(pull.get("head")).get("sha")
    if not isinstance(head, str) or not ops.SHA_RE.fullmatch(head):
        return {"wanted": False}
    return {"wanted": True, "repo": str(params["repo"]), "number": int(str(params["number"])), "head_sha": head.lower()}


def registration(found: object, *, workgroup_key: bytes, epoch: int) -> dict[str, Any] | None:
    """`ready_target` of the registration (module docstring), None for pre-check data without a target."""
    if not isinstance(found, Mapping) or not isinstance(found.get("wanted"), bool):
        return None
    if found["wanted"] is not True:
        return {"wanted": False}
    repo, number = str(found["repo"]), int(found["number"])
    tag = crypto_context.pr_link_tag(crypto_context.pr_link_key(workgroup_key), repo, number)
    return {
        "wanted": True,
        "repo": repo,
        "number": number,
        "head_sha": str(found["head_sha"]),
        "pull": {"epoch": epoch, "tag": tag},
    }


REFUSED_SENTENCES: Mapping[str, str] = {
    "not_own": "The pull request is not one of this task's own pull requests; it stays a draft.",
    "not_coordinated": (
        "The hub keeps no facts of this repository's pull requests, so it never marks one ready; a person does."
    ),
    "not_open": "The pull request is not open.",
    "stale_head": "The pull request's head moved since it was read; read it again and ask for exactly its head.",
    "facts_unavailable": (
        "The hub has no fresh facts of exactly this head yet (its reader builds them after each change, also of a"
        " person's draft hold and of the draft state), so it marks nothing ready; ask again in a minute."
    ),
    "guard_unreadable": (
        "The trusted .github/pr-guard.json of this repository could not be read in the guard's form, so who owns Ready"
        " is not known; the pull request stays a draft."
    ),
    "guard_owns_ready": (
        "The trusted .github/pr-guard.json of this repository gives Ready to its A38 guard (lifecycle.auto_ready): the"
        " platform never marks its pull requests ready for review; the guard or a person does."
    ),
    "draft_hold": "A person set this pull request back to draft after its last Ready; it stays a draft.",
    "review_unreadable": (
        "The approval policy did not load when the hub read this head, so the model Review 2 must name is not decided;"
        " the pull request stays a draft until the hub reads it again."
    ),
    "review1_missing": ready_rule.CODES["review1_missing"],
    "review2_defects": ready_rule.CODES["review2_defects"],
    "review2_missing": (
        "Review 2 of this head is missing, or does not name the model the hub decided for its base on every pass lane:"
        " a pull request leaves draft only after a clean Review 2 comment of exactly its current head."
    ),
    "hub_writer_unavailable": (
        "The hub cannot write to this organization's repositories now (its merge executor's writer is not in place),"
        " so it marks nothing ready; ask a person."
    ),
    "replayed": "The hub refused this request before; read the pull request again and ask anew.",
    "hub_outdated": (
        "The hub does not decide Ready yet (it is older than the runner): the device never marks a pull request ready"
        " itself, so it stays a draft until the hub is updated."
    ),
}
"""The hub's reasons of a refusal of H3e (`ready_target: {refused}`) and the device's own `hub_outdated`, with their
sentences."""


def message(reason: str | None) -> str:
    """`ready_rule=<reason>: <sentence>` of a refusal (module docstring); `replayed` for an answer without a known
    reason."""
    found = reason if reason is not None and reason in REFUSED_SENTENCES else "replayed"
    return f"{ready_rule.PREFIX}{found}: {REFUSED_SENTENCES[found]}"


def parse(value: object) -> bool:
    """The hub accepted the Ready (`{accepted: true}`); False when the answer names none, `ValueError` otherwise."""
    if value is None:
        return False
    if not isinstance(value, Mapping) or set(value) != {"accepted"} or value["accepted"] is not True:
        raise ValueError("decision")
    return True


def parse_refused(value: object) -> str | None:
    """The reason of a rejected answer's `ready_target` (`{refused}`), None when absent; `ValueError` otherwise."""
    if value is None:
        return None
    reason = value.get("refused") if isinstance(value, Mapping) and set(value) == {"refused"} else None
    if not isinstance(reason, str) or reason not in REFUSED_SENTENCES:
        raise ValueError("decision")
    return reason


def carried_out(checked: Mapping[str, Any] | None) -> None:
    """For `draft` false on a draft (module docstring): the hub accepted, so nothing is written here; else
    `rights_denied` with `ready_rule=hub_outdated`."""
    if (checked or {}).get(DATA) is not True:
        raise OperationFailed("rights_denied", message=message("hub_outdated"))
