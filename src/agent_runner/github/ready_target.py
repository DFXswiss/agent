"""The target of a Ready the runner names for the hub, and the hub's answer it passes on (WP-29b, item RG-01 of
ADR-1932; ADR-1298).

The owner's rule of 2026-12-21 (ADR-1932): "sowas hat nichts auf einem runner software verloren, runner sind lim vm
runner, sie lassen eine lim vm laufen". When a pull request may leave draft is the **hub's** decision
(`agent_hub.operations.readying`, check H3e of the registration), made from its own facts of exactly the head - a link
of the session's own task, no person's draft hold, Review 1 and a clean Review 2 of the head with the Review 2 model
the hub decided - and the hub's own writer marks it ready (`agent_hub.prflow.ready`). This device decides nothing about
Ready and writes no Ready: the GitHub client refuses every write that would take a pull request out of draft
(`ready_shapes`, no permit is ever set for it).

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
    return target


REFUSED_SENTENCES: Mapping[str, str] = {
    "not_own": "The pull request is not one of this task's own pull requests; it stays a draft.",
    "not_coordinated": (
        "The hub keeps no facts of this repository's pull requests, so it marks none of them ready for a session. A"
        " person does it with their own GitHub account: on the pull request's page at agent.dfx.swiss, or with"
        " `agent-platform pr ready <owner/name#number>`. Wait for nobody: finish the rest of your work."
    ),
    "other_organization": (
        "The hub's GitHub App acts for another organization than the one of this workgroup, so the hub marks nothing"
        " ready here and no setting changes that. A person does it with their own GitHub account: on the pull request's"
        " page at agent.dfx.swiss, or with `agent-platform pr ready <owner/name#number>`. Wait for nobody: finish the"
        " rest of your work."
    ),
    "repository_not_reached": (
        "The hub's GitHub App does not reach this repository, so the hub reads and marks nothing there. An admin of the"
        " repository's owner installs the App or adds the repository at"
        " https://github.com/organizations/<owner>/settings/installations; for an owner the hub does not know yet an"
        " admin also names that installation in `further` of `PUT /v1/github-identities/{id}/installation`. Wait for"
        " nobody: finish the rest of your work."
    ),
    "overview_only": (
        "The organization lists this repository for the overview only, so the hub marks none of its pull requests"
        " ready. An admin takes the repository off the overview list, then the hub decides its pull requests by itself. Wait"
        " for nobody: finish the rest of your work."
    ),
    "no_record": (
        "The hub keeps no record of this pull request: no task created it or pushed to it through the platform so that"
        " its head is known. A push of this task to its branch with github.push makes the record; then have that head"
        " reviewed."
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
    "waits_for": (
        "The hub keeps that this pull request waits for a person, so it stays a draft; a person ends the wait with the"
        " auto-merge setting of the pull request on agent.dfx.swiss. Wait for nobody: finish the rest of your work."
    ),
    "earlier_open": (
        "The line Merge order of the pull request's text names an earlier pull request that is still open, so it stays"
        " a draft; it is free once the earlier one is merged or closed, or the text no longer names it."
    ),
    "no_change_yet": (
        "The head of this pull request changes no file against its base, so there is nothing to review or to merge and"
        " it stays a draft: push the change of the task, then have that head reviewed."
    ),
    "summary_missing": (
        "The pull request text lacks the English or the German summary block, or breaks another rule its repository"
        " states for the text (CONTRIBUTING.md): correct it with github.update_pull_request, then ask again; it is no"
        " review finding."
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
        " so it marks nothing ready; say in your answer that the pull request stays a draft for this reason."
    ),
    "guard_sets_ready": (
        "The repository's trusted .github/pr-guard.json lets its A38 guard set Ready, so the hub marks nothing ready;"
        " the guard does."
    ),
    "merge_blockers": "Records of this head name open merge blockers: fix them in the pull request first.",
    "no_checks": (
        "This repository runs no checks on this head, which never counts as green, so the hub neither marks it ready"
        " nor merges it: say in your answer that it is not merged for this reason; ask nobody."
    ),
    "checks_not_green": "The checks of this head are not green yet; the pull request stays a draft until they are.",
    "conflict": "GitHub cannot merge this pull request into its base: resolve the conflict first.",
    "mergeability_unknown": (
        "GitHub has not computed yet whether this pull request merges into its base; ask again in a minute."
    ),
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
    if not isinstance(reason, str) or not REASON_RE.fullmatch(reason):
        raise ValueError("decision")
    return reason


def carried_out(checked: Mapping[str, Any] | None) -> None:
    """For `draft` false on a draft (module docstring): the hub accepted, so nothing is written here; else
    `rights_denied` with `ready_rule=hub_outdated`."""
    if (checked or {}).get(DATA) is not True:
        raise OperationFailed("rights_denied", message=message("hub_outdated"))
