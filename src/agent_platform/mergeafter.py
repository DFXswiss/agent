"""The release of one pull request, or of one task, to merge after a clean Review 1 (ADR-1153, amendment of 2026-12-30).

A release says for one pull request what `repo merge-rule set --merge-after review1` says for a repository and base: the
hub merges after a clean Review 1 and Review 2 follows the merge. The hub decides everything; the tool shows its answer.

- `pr merge-after --pr <pull>` reads `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release` and `task
  merge-after --task <id>` reads `GET /v1/tasks/{task}/merge-release`. With `review1` (release) or `inherit` (take back:
  the next level decides) the same route's `PUT` sets it: an admin of the organization, never a session of a task
  (`mode_needs_instruction`), as `repo merge-rule set`.
- The pull request is looked up in `--org`, else in the first organization of the user whose hub keeps the repository
  (`pullstate.Hub.repos`), else in the user's first one. A pull request that takes no release, or none yet, is refused
  with the hub's reason (`REASONS`).
- A task's release holds for the pull requests the task created or adopted, which the hub knows by GitHub's ID.
- `pr show` prints the pull request's answer as `merge_release` with the one line of `line`, which names the level that
  decides, the person and the time, also after the merge: a release stands until it is taken back. A read that fails is
  `merge_release_error`, stands in `not_read` (`agent_platform.refusals`) and never fails the command; a hub from
  before the routes, and a pull request it does not keep, answer null.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from agent_platform import refusals
from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.hub import segment

SETTINGS = ("review1", "inherit")
LEVELS = (None, "pull", "task", "org")
PULL_KEYS = frozenset({"repo", "number", "base", "merge_after", "set_by", "set_at", "task", "level", "releasable"})
TASK_KEYS = frozenset({"task_id", "merge_after", "set_by", "set_at"})
RELEASE_KEYS = frozenset({"task_id", "set_by", "set_at"})
REASONS = ("not_core", "release_pull", "release_base", "pull_unread")
"""Why the hub refuses the release of a pull request (`409 conflict`, `detail.reason`)."""


def _text(value: object, *, null: bool = False) -> bool:
    return isinstance(value, str) or (null and value is None)


def _setting(value: dict[str, Any]) -> bool:
    return value["merge_after"] in SETTINGS and _text(value["set_by"], null=True) and _text(value["set_at"], null=True)


def valid_pull(value: object) -> bool:
    """Whether `value` is the hub's answer for a pull request (`merge_release_pull` of contracts/api/objects.json)."""
    if not isinstance(value, dict) or set(value) != PULL_KEYS or not _setting(value):
        return False
    task = value["task"]
    released = task is None or (
        isinstance(task, dict)
        and set(task) == RELEASE_KEYS
        and _text(task["task_id"], null=True)
        and _text(task["set_by"])
        and _text(task["set_at"])
    )
    return (
        released
        and _text(value["repo"])
        and type(value["number"]) is int
        and _text(value["base"])
        and value["level"] in LEVELS
        and isinstance(value["releasable"], bool)
    )


def valid_task(value: object) -> bool:
    """Whether `value` is the hub's answer for a task (`merge_release_task` of contracts/api/objects.json)."""
    return isinstance(value, dict) and set(value) == TASK_KEYS and _text(value["task_id"]) and _setting(value)


def _by(release: dict[str, Any]) -> str:
    return f"by {release['set_by']} at {release['set_at']}"


def line(value: dict[str, Any] | None) -> str | None:
    """By whose word Review 2 follows the merge of the pull request, or that the hub waits for both reviews."""
    if value is None:
        return None
    level = value["level"]
    if level == "pull":
        return f"Merge after Review 1: this pull request was released {_by(value)}; Review 2 follows the merge"
    if level == "task" and value["task"] is not None:
        named = value["task"]["task_id"] or "of another workgroup"
        return f"Merge after Review 1: its task {named} was released {_by(value['task'])}; Review 2 follows the merge"
    if level == "org":
        return f"Merge after Review 1: the organization's setting for {value['base']}; Review 2 follows the merge"
    return "Merge after both reviews"


def task_line(value: dict[str, Any]) -> str:
    """What the task's setting says of its pull requests."""
    if value["merge_after"] == "review1":
        by = _by(value)
        return f"Merge after Review 1: every pull request the task created, released {by}; Review 2 follows the merge"
    return "Not released: each pull request follows its own release, else the organization's setting"


def refused(error: PlatformError) -> PlatformError:
    """The hub's `409` with its reason as the reason of the refusal, any other error as it is."""
    reason = error.detail.get("reason")
    if error.fields.get("hub_error") == "conflict" and reason in REASONS:
        return PlatformError("hub_refused", hub_error="conflict", reason=f"merge_release_{reason}")
    return error


def _target(org: str, repo: str, number: int) -> str:
    owner, name = repo.lower().split("/", 1)
    return f"/v1/orgs/{segment(org)}/pulls/{segment(owner)}/{segment(name)}/{number}/merge-release"


def _pull_answer(answer: Any) -> dict[str, Any]:
    if not valid_pull(answer):
        raise unverified("response_invalid")
    return cast(dict[str, Any], answer)


def read_pull(account: Account, org: str, repo: str, number: int) -> dict[str, Any]:
    """The hub's answer for one pull request; it only reads."""
    return _pull_answer(account.call("GET", _target(org, repo, number)))


def of_pull(account: Account, org: str, repo: str, number: int, setting: str | None = None) -> dict[str, Any]:
    """The hub's answer for one pull request, after setting `setting` when it is given."""
    if setting is None:
        return read_pull(account, org, repo, number)
    try:
        answer = account.call("PUT", _target(org, repo, number), {"merge_after": setting})
    except PlatformError as error:
        raise refused(error) from None
    return _pull_answer(answer)


def of_task(account: Account, task: str, setting: str | None = None) -> dict[str, Any]:
    """The hub's answer for one task, after setting `setting` when it is given."""
    target = f"/v1/tasks/{segment(task)}/merge-release"
    body = None if setting is None else {"merge_after": setting}
    answer = account.call("GET", target) if body is None else account.call("PUT", target, body)
    if not valid_task(answer):
        raise unverified("response_invalid")
    return answer


def shown(account: Account, keeper: Callable[[], str | None], repo: str, number: int) -> dict[str, Any]:
    """`merge_release`, `merge_release_line` and `merge_release_error` of `pr show` (module docstring). `keeper` finds
    the organization whose hub keeps the repository, None without one."""
    found: dict[str, Any] | None = None
    failed: str | None = None
    try:
        org = keeper()
        found = None if org is None else read_pull(account, org, repo, number)
    except PlatformError as error:
        named = error.fields.get("hub_error")
        if named != "not_found":
            failed = str(named or error.fields.get("reason") or error.code)
            refusals.not_read("merge_release", error)
    return {"merge_release": found, "merge_release_line": line(found), "merge_release_error": failed}
