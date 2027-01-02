"""`pr release-rules`: an admin of a repository releases one pull request that changes its rules documents (ADR-4767).

The rules documents of a repository are every file in its top-level directory `rules/` and its root files
`CONTRIBUTING.md`, `REVIEW.md` and `AGENTS.md`. The hub merges a pull request that changes them only when it changes
nothing else (`rules_mixed`) and an admin of the repository released exactly it at exactly its head (`rules_release`):
an admin, on the platform, of the organization the repository belongs to, or an admin of the repository on GitHub.

- **Whose release.** The person is the user of this tool, whom the hub knows from the signed request; no option names
  another one. A local agent and the hosted orchestrator pass the release on alike (ADR-1750), the latter also with its
  operation `github.release_rules`; an agent acting as a session is refused (`mode_needs_instruction`). Whether the
  person is such an admin the hub judges alone, from the organization's members and the right it read at GitHub.
- **What it releases.** One pull request at one head: `--head`, else the head the hub keeps now, which the answer
  names. A later push needs a new release.
- **The account.** An admin of the organization needs none. For everybody else, while the hub does not know the person's
  GitHub account, the tool names it and has GitHub confirm it as `pr merge --own-account` does (`personacts`); the first
  read of the right then takes up to two minutes.
- **What follows.** The hub merges the pull request by itself once its reviews, checks and every other condition hold,
  whoever opened it and whatever its class (`not_admin`, `not_eligible`); the release lifts nothing else.

The tool never calls GitHub and decides nothing (KONZEPT E-58).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from agent_platform import mergerequests, personacts, prmerge, pulls, refusals
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.pullstate import Hub

RELEASE = "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release"
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
"""The wait for the read of the right and its clock (tests replace them)."""
TEXTS = {
    "not_kept": (
        "The hub keeps no such pull request, so it merges none there and takes no release: an admin of the repository"
        " merges it with their own GitHub account (pr merge --own-account)."
    ),
    "pull_unknown": "The hub keeps no such pull request of the repository.",
    "not_open": "The pull request is not open.",
    "stale_head": "The head of the pull request moved: look at the new head and release that one.",
    "account_unknown": (
        "The hub does not know you as an admin of the organization this repository belongs to, and no GitHub account of"
        " yours is connected that could be an admin of the repository instead. An admin of that organization releases"
        " it."
    ),
    "account_unconfirmed": (
        "The hub does not know you as an admin of the organization this repository belongs to, and GitHub has not"
        " confirmed your connected account, which could be an admin of the repository instead. Run the command again,"
        " or an admin of that organization releases it."
    ),
    "right_unread": (
        "The hub does not know you as an admin of the organization this repository belongs to, and it has not read your"
        " right on GitHub yet, which could count instead; run the command again in two minutes."
    ),
    "right_missing": (
        "You are no admin of the organization this repository belongs to, and GitHub does not name your account an"
        " admin of the repository, so you cannot release it."
    ),
    "facts_missing": (
        "The hub does not know all changed files of this head: it has not read them yet, or could not read all of them."
        " Run the command again in a few minutes; a pull request of 3,000 files or more stays unread, so split it."
    ),
    "rules_mixed": (
        "The pull request changes rules documents and other files; no release helps: put the rules documents into a"
        " pull request of their own."
    ),
    "rules_unchanged": "The pull request changes no rules document, so there is nothing to release.",
    "led_by_other": prmerge.LOCAL_TEXTS["led_by_other"],
    "mode_needs_instruction": (
        "An agent acting as a session releases no rules documents: an admin of the repository does it through their"
        " own agent."
    ),
}
"""One sentence per refusal of the hub (`agent_hub.personacts.rules`)."""


def _blocked(ref: str, code: str, head: str | None) -> dict[str, Any]:
    """The answer of a release that did not come about, which is no success of the command (`personacts.named`)."""
    text = TEXTS[code]
    result = {
        "pull": ref,
        "outcome": "blocked",
        "head_sha": head,
        "released_at": None,
        "blockers": [{"code": code, "text": text}],
        "lines": [f"blocked: {ref}", f"  - {code}: {text}"],
    }
    return personacts.named(result, "rules_release")


def _ask(account: Account, path: str, head: str) -> dict[str, Any] | str:
    """The release the hub keeps now, or the code of its refusal; any other error is raised."""
    try:
        found = account.call("POST", path, {"head_sha": head}).get("release")
    except PlatformError as error:
        reason = error.detail.get("reason") or error.fields.get("reason") or error.fields.get("hub_error")
        if error.code != "hub_refused" or reason not in TEXTS:
            raise
        refusals.settled(error)  # the blocked release names it (`_blocked`), or it is asked once more (`_release`)
        return str(reason)
    if not isinstance(found, dict) or found.get("head_sha") != head or not isinstance(found.get("released_at"), str):
        raise unverified("response_invalid")
    return found


def _release(account: Account, path: str, head: str) -> dict[str, Any] | str:
    """`_ask`, and once more after the person's account is known and as long as their right is being read."""
    found = _ask(account, path, head)
    if isinstance(found, str) and found in personacts.UNPROVEN:
        if personacts.name_account(account) is None:
            return "account_unknown"
        if not personacts.prove(account):
            return "account_unconfirmed"
        found = _ask(account, path, head)
    ends = CLOCK() + personacts.RIGHT_WAIT_S
    while found == "right_unread" and CLOCK() < ends:
        SLEEP(personacts.POLL_S)
        found = _ask(account, path, head)
    return found


def release_rules(account: Account, repo: str, number: int, head: str | None) -> dict[str, Any]:
    """`pr release-rules`: `released` with the head and the time, or `blocked` with the hub's reason."""
    if mergerequests.REPO.fullmatch(repo) is None:
        raise PlatformError("invalid_argument", reason="repo")
    if not 1 <= number <= pulls.NUMBER_MAX:
        raise PlatformError("invalid_argument", reason="pull_request")
    if head is not None and mergerequests.SHA.fullmatch(head) is None:
        raise PlatformError("invalid_argument", reason="head")
    ref = f"{repo.lower()}#{number}"
    hub = Hub(account)
    org = prmerge._org_of(hub, prmerge._orgs(account, None), repo)
    row = None if org is None else hub.row(org, repo, number)
    if org is None or row is None:
        return _blocked(ref, "not_kept", head)
    exact = head or str(prmerge._checked(row)["head_sha"])
    owner, name = repo.lower().split("/", 1)
    path = RELEASE.format(org=segment(org), owner=segment(owner), name=segment(name), number=number)
    found = _release(account, path, exact)
    if isinstance(found, str):
        return _blocked(ref, found, exact)
    return {
        "pull": ref,
        "outcome": "released",
        "head_sha": exact,
        "released_at": found["released_at"],
        "blockers": None,
        "lines": [
            f"released: {ref} at {exact}",
            "  > for exactly this head: a later push needs a new release; the hub merges it once every other condition"
            " holds",
        ],
    }


def _command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return release_rules(account, args.repo, args.pr, args.head)


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks (the index is sealed; the state is the hub's own)")
    sub = tree.command(
        group,
        "release-rules",
        _command,
        "release one pull request that changes rules documents, as an admin of the organization its repository belongs"
        " to or of the repository on GitHub, at exactly its head; only on your user's explicit order for exactly this pull"
        " request",
        writes=True,
        example="agent-platform pr release-rules --repo <owner>/<name> --pr <n>",
        words="regeln regeldokumente freigeben freigabe rules documents release contributing review agents admin",
        then="agent-platform pr show <owner>/<name>#<n>",
    )
    sub.add_argument("--repo", required=True, help="<owner>/<name>")
    sub.add_argument("--pr", required=True, type=int, help="the number of the pull request")
    sub.add_argument("--head", help="the head your user saw (default: the head the hub keeps now)")
