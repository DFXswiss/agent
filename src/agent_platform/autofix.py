"""The auto-fix of merge conflicts in the agent tool (ADR-1088 sections 1, 7, 8 and 10): the hub orders the platform
instruction "fix merge conflicts" for a linked pull request of its central pull request state that turned conflicting,
and the tool shows what the hub decided - it decides nothing of it (KONZEPT E-58).

- The feature is the hub's switch `auto_fix_conflicts` (ADR-906 section 11): `features.auto_fix_conflicts` of the
  signed `GET /v1/config` is read (`enabled`), and the tool holds no switch of its own. While it is off `pr auto-fix`
  ends as `hub_refused` with `reason` `auto_fix_conflicts_off` before anything else is asked, and nothing of it is
  read for `pr show` and `pr list`.
- A pull request is named to the hub by its repository and number, which the tool holds in the clear once it opened
  a link: `read` asks `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner>/<name>#<n>` (1 to `PULLS_MAX` per request,
  `auto_fix` null for one the hub's central state does not hold), `put` sets it with
  `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix {setting}` (a person: `wg:write` on the workgroup of its
  newest task link, or an admin of the organization while that workgroup is not archived or no task is linked; `404`
  only for a pull request the hub's central state does not hold in the organization: `auto_fix_not_kept`).
- `valid_auto_fix` checks an `auto_fix` of the read or of the setting's answer as the hub serves it (ADR-1088 section
  13: `setting`, `effective`, `state`, `reason`, `last_ordered_at`, `order`, `step`), `auto_fix_line` prints it in one
  line (`Auto-fix: on - last sent 2026-12-14 10:02 UTC`) and `step_of` names the step that unblocks a blocked state:
  the fixed text of its reason (`STEPS`) and the hub's link in the clear (`step {reason, url}`, for a fork the GitHub
  App's install link), shown as it is.
- `chat_line` renders the sealed chat event `pr.fix_instruction` of `task follow` in one line, as the web's chat does.
"""

from __future__ import annotations

import re
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_runner.crypto.ids import is_uuid7

FEATURE = "auto_fix_conflicts"
CONFIG = "/v1/config"
SWITCHED_OFF = "auto_fix_conflicts_off"
NOT_KEPT = "auto_fix_not_kept"
"""`pr auto-fix` for a pull request the hub's central state does not hold in the organization (a read with `auto_fix`
null, or `404`); one no task links yet is held and set by an admin of the organization."""
PULLS_MAX = 50
"""The pull requests of one read (`pull` 1 to 50 times)."""
Ref = tuple[str, int]
"""`(owner/name, number)` of a pull request, the repository as the tool holds it."""
CHAT_KIND = "pr.fix_instruction"
"""The sealed task event the device writes with the hand-over (ADR-1088 section 10)."""
SETTINGS = ("on", "off")
STATES = ("idle", "ordered", "handed", "taken", "blocked")
"""`link_states` of `enums/auto-fix-states.json`: what the hub says the pull request's auto-fix is doing."""
ORDER_STATES = ("ordered", "handed", "taken", "outdated", "superseded", "lost", "blocked")
"""`states` of `enums/auto-fix-states.json`: the states of an order (ADR-1088 sections 4 to 8)."""
REASONS = (
    "fork_unwritable",
    "branch_protected",
    "repo_not_allowed",
    "identity",
    "not_connected",
    "merge_unsupported",
    "no_task",
    "wake_failed",
    "undelivered",
)
"""`enums/auto-fix-reasons.json`: why a conflict cannot be fixed by the platform (ADR-1088 section 8)."""
KEYS = frozenset({"setting", "effective", "state", "reason", "last_ordered_at", "order", "step"})
ORDER_KEYS = frozenset({"id", "state", "at"})
STEP_KEYS = frozenset({"reason", "url"})
URL_MAX = 2048
STEPS = {
    "fork_unwritable": "install the platform's GitHub App on the owner of the fork (url), or fix the conflict by hand",
    "branch_protected": "let the task's GitHub account push to the head branch, or fix the conflict by hand",
    "repo_not_allowed": "release the repository to the task's GitHub connection, or fix the conflict by hand",
    "identity": "give the task a GitHub account that may write the repository: agent-platform github accounts",
    "not_connected": "connect GitHub for the task's owner: agent-platform github connect",
    "merge_unsupported": "the branch takes no merge commit of the platform: fix the conflict by hand",
    "no_task": "link the pull request to an open task: agent-platform pr link <pull> --task <task_id>",
    "wake_failed": "look at the task's session (agent-platform task show --task <task_id>), then send the fix by hand:"
    " agent-platform pr fix-conflicts <pull>",
    "undelivered": "the session's device refused the instruction: send the fix by hand with agent-platform pr"
    " fix-conflicts <pull>",
}
"""The step that unblocks each reason, shown to the person (ADR-1088 section 8)."""
SHA = re.compile(r"[0-9a-f]{40}")
"""A full commit of the order, as `body_pr_fix_instruction` (`contracts/events/objects.json`) takes it."""
REPO = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
REF = re.compile(r"[A-Za-z0-9._/-]{1,255}")
"""The base branch as `body_pr_fix_instruction` takes it."""
NUMBER_MAX = 2147483647
INSTRUCTION_VERSIONS = (2, 3)
"""The oldest and the newest version of the instruction text an event names (ADR-1088 section 9); any other is not the
contract's."""
WHEN = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})T([0-9]{2}:[0-9]{2})")
CHAT_KEYS = frozenset(
    {
        "order_id",
        "repo",
        "number",
        "head_sha",
        "base_ref",
        "base_sha",
        "instruction_version",
        "priority",
        "session_id",
    }
)
SHORT = 12
"""The characters of a commit the chat line shows."""


def enabled(account: Account) -> bool:
    """Whether the hub has the auto-fix switched on: `features.auto_fix_conflicts` of its signed `GET /v1/config` is
    true. Anything else - false, no `features` (a hub from before the switch), another value - is off; a failure of
    the request stays what it is (an unreachable hub is not a switched-off one)."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


def require_on(account: Account) -> None:
    """`hub_refused` with `reason` `auto_fix_conflicts_off` while the hub has the feature off."""
    if not enabled(account):
        raise PlatformError("hub_refused", reason=SWITCHED_OFF)


def named(ref: Ref) -> str:
    """`owner/name#n` in lower case, as the hub names a pull request in the read's answer."""
    return f"{ref[0].lower()}#{ref[1]}"


def read(account: Account, org: str, refs: list[Ref]) -> tuple[dict[str, dict[str, Any] | None], int]:
    """The `auto_fix` of every pull request of `refs` by `named` (null for one the hub's central state does not hold)
    and how many the hub answered in another form, which are null as well (counted, as the web client keeps the row).
    `PULLS_MAX` per request; an answer that names other pull requests, or in another order, is `response_invalid`."""
    wanted = list(dict.fromkeys(named(ref) for ref in refs))
    found: dict[str, dict[str, Any] | None] = {}
    dropped = 0
    for start in range(0, len(wanted), PULLS_MAX):
        batch = wanted[start : start + PULLS_MAX]
        answer = account.call(
            "GET", f"/v1/orgs/{segment(org)}/pulls/auto-fix?{urlencode([('pull', p) for p in batch])}"
        )
        items = answer.get("items")
        if not isinstance(items, list) or [i.get("pull") if isinstance(i, dict) else None for i in items] != batch:
            raise unverified("response_invalid")
        for pull, item in zip(batch, items, strict=True):
            value = item.get("auto_fix")
            shaped = value is None or valid_auto_fix(value)
            found[pull] = cast(dict[str, Any], value) if shaped and value is not None else None
            dropped += 0 if shaped else 1
    return found, dropped


def put(account: Account, org: str, ref: Ref, setting: str) -> dict[str, Any]:
    """The hub's `auto_fix` after a person set `setting` (`PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix`):
    `hub_refused` `auto_fix_not_kept` for `404`, `response_invalid` for an answer of another form, every other refusal
    as the hub answered (a session's `forbidden`)."""
    owner, name = ref[0].split("/", 1)
    target = f"/v1/orgs/{segment(org)}/pulls/{segment(owner)}/{segment(name)}/{ref[1]}/auto-fix"
    try:
        answer = account.call("PUT", target, {"setting": setting})
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            raise PlatformError("hub_refused", reason=NOT_KEPT) from None
        raise
    if not valid_auto_fix(answer):
        raise unverified("response_invalid")
    return answer


def _time(value: object) -> bool:
    return value is None or isinstance(value, str)


def _order(value: object) -> bool:
    return value is None or (
        isinstance(value, dict)
        and set(value) == ORDER_KEYS
        and isinstance(value["id"], str)
        and is_uuid7(value["id"])
        and value["state"] in ORDER_STATES
        and isinstance(value["at"], str)
    )


def _url(value: object) -> bool:
    return value is None or (
        isinstance(value, str)
        and value.startswith("https://")
        and len(value) <= URL_MAX
        and value.isprintable()
        and " " not in value
    )


def _step(value: object) -> bool:
    return value is None or (
        isinstance(value, dict) and set(value) == STEP_KEYS and value["reason"] in REASONS and _url(value["url"])
    )


def valid_auto_fix(value: object) -> bool:
    """The `auto_fix` as the hub serves it (module docstring): the setting, whether it is in effect, the state with the
    reason of a blocked one, when it last fired, the newest order and the hub's step."""
    return (
        isinstance(value, dict)
        and set(value) == KEYS
        and value["setting"] in SETTINGS
        and isinstance(value["effective"], bool)
        and value["state"] in STATES
        and (value["reason"] is None or value["reason"] in REASONS)
        and _time(value["last_ordered_at"])
        and _order(value["order"])
        and _step(value["step"])
    )


def shown_time(value: str) -> str:
    """`2026-12-14 10:02 UTC` of the hub's time `2026-12-14T10:02:33.000Z`; another form as it is."""
    found = WHEN.match(value)
    return value if found is None else f"{found.group(1)} {found.group(2)} UTC"


def step_of(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """The step that unblocks a blocked auto-fix, None without a reason and without a step: `{reason, text, url}` -
    the reason of the hub's step (else of the state), the fixed text of that reason (`STEPS`) and the hub's link as it
    is (null without one)."""
    if value is None:
        return None
    step = value["step"]
    if step is None:
        reason = value["reason"]
        return None if reason is None else {"reason": reason, "text": STEPS[reason], "url": None}
    return {"reason": step["reason"], "text": STEPS[step["reason"]], "url": step["url"]}


def auto_fix_line(value: dict[str, Any] | None) -> str | None:
    """`Auto-fix: <setting>` with what the hub decided (module docstring): `not in effect`, the state of an open order,
    `blocked: <reason>` and when it last sent the instruction; null without an `auto_fix` (an older hub, the feature
    off, or a pull request the hub keeps no state of)."""
    if value is None:
        return None
    text = f"Auto-fix: {value['setting']}"
    if value["setting"] == "on" and not value["effective"]:
        text += " (not in effect)"
    if value["state"] == "blocked":
        text += f" - blocked: {value['reason']}" if value["reason"] is not None else " - blocked"
    elif value["state"] != "idle":
        text += f" - {value['state']}"
    if value["last_ordered_at"] is not None:
        text += f" - last sent {shown_time(value['last_ordered_at'])}"
    return text


def fields(value: object) -> dict[str, Any] | None:
    """`auto_fix`, `auto_fix_line` and `auto_fix_step` of an `auto_fix` (absent: all null), None when it has not the
    contract's shape (a link row then keeps no auto-fix field and is counted, `pulls.open_row`)."""
    if value is None:
        return {"auto_fix": None, "auto_fix_line": None, "auto_fix_step": None}
    if not valid_auto_fix(value):
        return None
    shaped = dict(cast(dict[str, Any], value))
    return {"auto_fix": shaped, "auto_fix_line": auto_fix_line(shaped), "auto_fix_step": step_of(shaped)}


def _count(value: object, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def chat_line(body: object) -> str | None:
    """The one line of a `pr.fix_instruction` event (ADR-1088 section 10): "agent.dfx.swiss sent the instruction 'fix
    merge conflicts' (priority 1) for owner/name#n: head abc, base develop at def"; None for a body of another form
    than the contract's `body_pr_fix_instruction` (instruction v2 or v3, priority 1, full commits), as the web's
    chat."""
    if (
        not isinstance(body, dict)
        or set(body) != CHAT_KEYS
        or not (isinstance(body["order_id"], str) and is_uuid7(body["order_id"]))
        or not (isinstance(body["session_id"], str) and is_uuid7(body["session_id"]))
        or not (isinstance(body["repo"], str) and REPO.fullmatch(body["repo"]))
        or not _count(body["number"], 1, NUMBER_MAX)
        or not _count(body["instruction_version"], *INSTRUCTION_VERSIONS)
        or not _count(body["priority"], 1, 1)
        or not all(isinstance(body[key], str) and SHA.fullmatch(body[key]) for key in ("head_sha", "base_sha"))
        or not (isinstance(body["base_ref"], str) and REF.fullmatch(body["base_ref"]))
    ):
        return None
    return (
        f"agent.dfx.swiss sent the instruction 'fix merge conflicts' (priority {body['priority']}) for"
        f" {body['repo']}#{body['number']}: head {body['head_sha'][:SHORT]}, base {body['base_ref']} at"
        f" {body['base_sha'][:SHORT]}"
    )
