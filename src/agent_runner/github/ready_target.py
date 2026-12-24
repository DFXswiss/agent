"""The target of a Ready the runner names for the hub, and the hub's answer it passes on (WP-29b, item RG-01 of
ADR-1932; ADR-1298).

The owner's rule of 2026-12-21 (ADR-1932): "sowas hat nichts auf einem runner software verloren, runner sind lim vm
runner, sie lassen eine lim vm laufen". When a pull request may leave draft is the **hub's** decision
(`agent_hub.operations.readying`, check H3e of the registration), made from its own facts of exactly the head - a link
of the session's own task, no person's draft hold, Review 1 and a clean Review 2 of the head with the Review 2 model
the hub decided - and the hub's own writer marks it ready (`agent_hub.prflow.ready`). This device decides nothing about
Ready and writes no Ready of a core repository: the GitHub client refuses every write that would take a pull request
out of draft (`ready_shapes`) except the one Ready the hub accepted for this device outside the core repositories
(below).

- `facts_of(params, pull, client)`: the pre-check of `github.update_pull_request` (`text_gate.ready_checked`) names the
  target in its data (`DATA`): `wanted` false for an update without `draft` false or of a pull request that is no
  draft now (GitHub's answer), else `wanted` true with the repository, the number, the head GitHub answered and - a
  fact, never a decision - the GitHub account the operation acts as (`actor`: the token's user ID and login,
  `actor_of`), whose own draft events hold nothing at the hub (ADR-1905 section 1). It refuses nothing.
- `registration(found, workgroup_key, epoch)`: `ready_target` of the registration, only towards a hub that takes it
  (`hub_takes`, `limits.api` `HUB_API`): with `wanted` true also the pull request's link tag (`pull`,
  `crypto.context.pr_link_tag` under the workgroup's current epoch, as `merge_target` of ADR-1905 names it).
- `parse(value)` / `parse_refused(value)`: the hub's answer `ready_target` - `{accepted: true}` or, with a rejection,
  `{refused: <reason>}`, any reason of the form `REASON_RE` (a later hub may name one this runner does not know, and a
  hub release never needs a runner release, ADR-1932) -; `message(reason)` is the session's sentence of a refusal,
  `ready_rule=<reason>: ...`, with a generic sentence for a reason it does not know.
- `carried_out(checked)`: the executor's check for `draft` false on a draft: the hub accepted this Ready (its
  answer kept with the checks under `DATA`), then the device writes nothing - the hub marks it ready; without that
  answer (a hub older than `HUB_API`, which decided nothing) `rights_denied` with `ready_rule=hub_outdated`, and
  nothing is written either. The device never falls back on a rule of its own.

Outside the core repositories (docs/platform/pull-request-records.md, "Light checks, Ready and the prompts outside the
core repositories"): the hub keeps no reader there and no writer of the organization's App, so the pre-check names the
facts it read at GitHub beside the target (`OUTSIDE`, `github.ready_outside`), and an accepted answer names the
session's device as the writer and the head the hub decided for (`{accepted: true, writer: "device", head_sha}`,
`parse_device`). Only then `carried_out` returns that head, and `pull_update.ready` writes the Ready itself, under the
one permit of `ready_shapes.device_ready` and only while the pull request's head is still exactly that head.
"""

from __future__ import annotations

import re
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
REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
"""The form of a reason of the hub's refusal (`parse_refused`)."""
OUTSIDE = "outside"
"""The key of the facts of a pull request outside the core repositories in the target (`github.ready_outside`)."""
WRITER = "device"
"""The writer the hub names when the session's device writes the Ready it accepted (`parse_device`): a pull request
outside the core repositories (`ready_outside`)."""


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `ready_target` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def actor_of(client: object) -> dict[str, Any] | None:
    """The GitHub account a client acts as (module docstring, `facts_of`): the token's user ID and login (`account`,
    `login`, `ops.client_of`); None for a client without both - a company App's installation token acts as its bot,
    whose events hold nothing at the hub anyway."""
    account, login = getattr(client, "account", None), getattr(client, "login", None)
    if not isinstance(account, int) or isinstance(account, bool) or account < 1:
        return None
    if not isinstance(login, str) or not ops.LOGIN_RE.fullmatch(login):
        return None
    return {"id": account, "login": login}


def facts_of(params: Mapping[str, Any], pull: Mapping[str, Any] | None, client: object = None) -> dict[str, Any]:
    """The target of the pre-check data (module docstring) from the parameters, GitHub's answer of the pull request
    (None: GitHub knows none, the update fails there) and the client the pre-check read it with (`actor_of`)."""
    if params.get("draft") is not False or pull is None or pull.get("draft") is not True:
        return {"wanted": False}
    head = ops.obj(pull.get("head")).get("sha")
    if not isinstance(head, str) or not ops.SHA_RE.fullmatch(head):
        return {"wanted": False}
    # the repository as GitHub names it (`base.repo.full_name`), not as the session typed it: the hub compares the
    # name exactly (`readying.OWN`), and GitHub's API takes any case (Review 1 of #1939)
    base = pull.get("base")
    base_repo = base.get("repo") if isinstance(base, Mapping) else None
    named = base_repo.get("full_name") if isinstance(base_repo, Mapping) else None
    repo = named if isinstance(named, str) and ops.REPO_RE.fullmatch(named) else str(params["repo"])
    found = {
        "wanted": True,
        "repo": repo,
        "number": int(str(params["number"])),
        "head_sha": head.lower(),
    }
    actor = actor_of(client)
    return found if actor is None else {**found, "actor": actor}


def registration(found: object, *, workgroup_key: bytes, epoch: int) -> dict[str, Any] | None:
    """`ready_target` of the registration (module docstring), None for pre-check data without a target."""
    if not isinstance(found, Mapping) or not isinstance(found.get("wanted"), bool):
        return None
    if found["wanted"] is not True:
        return {"wanted": False}
    repo, number = str(found["repo"]), int(found["number"])
    tag = crypto_context.pr_link_tag(crypto_context.pr_link_key(workgroup_key), repo, number)
    target: dict[str, Any] = {
        "wanted": True,
        "repo": repo,
        "number": number,
        "head_sha": str(found["head_sha"]),
        "pull": {"epoch": epoch, "tag": tag},
    }
    actor = found.get("actor")
    if isinstance(actor, Mapping):
        target["actor"] = {"id": int(actor["id"]), "login": str(actor["login"])}
    outside = found.get(OUTSIDE)
    if isinstance(outside, Mapping):
        target[OUTSIDE] = dict(outside)  # the facts of `github.ready_outside`, read in the pre-check
    return target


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
    "draft_hold": (
        "A person set this pull request to draft after its newest Ready by a person (ADR-1905): only a person's Ready"
        " ends that hold, so it stays a draft; draft changes of the account this operation acts as, and of bots and"
        " apps, hold nothing."
    ),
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
        "The hub cannot write to this organization's repositories now (no pull request writer is registered for it),"
        " so it marks nothing ready; ask a person with human.question and the reason missing_access."
    ),
    "guard_sets_ready": (
        "The trusted .github/pr-guard.json of this repository lets the A38 guard set Ready (lifecycle.auto_ready), so"
        " the guard marks the pull request ready, not the hub."
    ),
    "merge_blockers": (
        "The hub's records name open merge blockers of this head; fix them and record the reviews again before Ready."
    ),
    "checks_not_green": "The checks of this head are not green yet; ask again once they all passed.",
    "conflict": "The pull request has a conflict with its base; resolve it first.",
    "mergeability_unknown": "GitHub has not computed whether this pull request merges yet; ask again in a minute.",
    "replayed": "The hub refused this request before; read the pull request again and ask anew.",
    "hub_outdated": (
        "The hub does not decide Ready yet (it is older than the runner): the device never marks a pull request ready"
        " itself, so it stays a draft until the hub is updated."
    ),
}
"""The hub's reasons of a refusal of H3e (`ready_target: {refused}`) and the device's own `hub_outdated`, with their
sentences."""


UNKNOWN_SENTENCE = "The hub refused to mark this pull request ready for review; it stays a draft."
"""The sentence of a reason this runner does not know (a later hub's, `parse_refused`)."""


def message(reason: str | None) -> str:
    """`ready_rule=<reason>: <sentence>` of a refusal (module docstring); `replayed` for an answer without a reason, the
    generic `UNKNOWN_SENTENCE` for a reason of the form this runner does not know."""
    if reason is None or not REASON_RE.fullmatch(reason):
        return f"{ready_rule.PREFIX}replayed: {REFUSED_SENTENCES['replayed']}"
    return f"{ready_rule.PREFIX}{reason}: {REFUSED_SENTENCES.get(reason, UNKNOWN_SENTENCE)}"


def parse(value: object) -> bool:
    """The hub accepted the Ready (`{accepted: true}`, or with `writer` `device` and `head_sha`, `parse_device`); False
    when the answer names none, `ValueError` otherwise."""
    if value is None:
        return False
    if not isinstance(value, Mapping) or value.get("accepted") is not True:
        raise ValueError("decision")
    if set(value) != {"accepted"}:
        parse_device(value)
    return True


def parse_device(value: object) -> str | None:
    """The head of an accepted Ready the session's device writes itself (`{accepted: true, writer: "device",
    head_sha}`, outside the core repositories); None for every other answer, `ValueError` for an accepted answer with
    another shape."""
    if not isinstance(value, Mapping) or set(value) == {"accepted"} or "refused" in value:
        return None
    head = value.get("head_sha")
    shaped = set(value) == {"accepted", "writer", "head_sha"} and value.get("writer") == WRITER
    if not shaped or value.get("accepted") is not True or not isinstance(head, str) or not ops.SHA_RE.fullmatch(head):
        raise ValueError("decision")
    return head.lower()


def parse_refused(value: object) -> str | None:
    """The reason of a rejected answer's `ready_target` (`{refused}`), None when absent; `ValueError` otherwise."""
    if value is None:
        return None
    reason = value.get("refused") if isinstance(value, Mapping) and set(value) == {"refused"} else None
    if not isinstance(reason, str) or not REASON_RE.fullmatch(reason):
        raise ValueError("decision")
    return reason


def kept(device_head: str | None) -> object:
    """What the operation's `checked` keeps under `DATA` once the hub accepted (`pipeline`): True when the hub writes
    the Ready, the writer and the head when the session's device writes it (`parse_device`)."""
    return True if device_head is None else {"writer": WRITER, "head_sha": device_head}


def carried_out(checked: Mapping[str, Any] | None) -> str | None:
    """For `draft` false on a draft (module docstring): the hub accepted and writes it, so nothing is written here
    (None); the hub accepted it for the session's device, so the executor writes it at exactly the head returned
    (`pull_update.ready`); else `rights_denied` with `ready_rule=hub_outdated`."""
    found = (checked or {}).get(DATA)
    if found is True:
        return None
    head = found.get("head_sha") if isinstance(found, Mapping) and found.get("writer") == WRITER else None
    if isinstance(head, str) and ops.SHA_RE.fullmatch(head):
        return head
    raise OperationFailed("rights_denied", message=message("hub_outdated"))
