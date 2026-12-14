"""The auto-fix of merge conflicts in the agent tool (ADR-1088 sections 1, 7, 8 and 10): the hub orders the platform
instruction "fix merge conflicts" for a linked pull request that turned conflicting, and the tool shows what the hub
decided - it decides nothing of it (KONZEPT E-58).

- The feature is the hub's switch `auto_fix_conflicts` (ADR-906 section 11): `features.auto_fix_conflicts` of the
  signed `GET /v1/config` is read (`enabled`), and the tool holds no switch of its own. While it is off `pr auto-fix`
  ends as `hub_refused` with `reason` `auto_fix_conflicts_off` before anything else is asked, no recheck is sent, and
  a link carries no `auto_fix` (the hub sends none).
- `valid_auto_fix` checks a link's `auto_fix` as the hub serves it (`pr_link_auto_fix` of contracts/api/objects.json,
  contracts/changes/PR-AUTO-FIX.md: `setting`, `effective`, `state`, `reason`, `last_ordered_at`, `order`, `step`),
  `auto_fix_line` prints it in one line (`Auto-fix: on - last sent 2026-12-14 10:02 UTC`) and `step_of` names the step
  that unblocks a blocked state: the fixed text of its reason (`STEPS`) and, where the hub keeps the device's sealed
  step (`step {task_id, sealed}`, 04-crypto.md section 4.11b), its link and owner opened with the workgroup key of the
  link's epoch (`prnotice.open_step`; `opened` false while the key is not held or the step does not open).
- `chat_line` renders the sealed chat event `pr.fix_instruction` of `task follow` in one line, as the web's chat does.
"""

from __future__ import annotations

import re
from typing import Any, cast

from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_runner.crypto import prnotice
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7

FEATURE = "auto_fix_conflicts"
CONFIG = "/v1/config"
SWITCHED_OFF = "auto_fix_conflicts_off"
CHAT_KIND = "pr.fix_instruction"
"""The sealed task event the device writes with the hand-over (ADR-1088 section 10)."""
SETTINGS = ("on", "off")
STATES = ("idle", "ordered", "handed", "taken", "blocked")
"""`enums/auto-fix-states.json`: what the hub says the link's auto-fix is doing."""
ORDER_STATES = ("ordered", "handed", "taken", "outdated", "superseded", "lost", "blocked")
"""`states` of `enums/auto-fix-states.json`: the states of an order (ADR-1088 sections 4 to 8)."""
REASONS = (
    "fork_unwritable",
    "branch_protected",
    "repo_not_allowed",
    "identity",
    "not_connected",
    "no_task",
    "wake_failed",
)
"""`enums/auto-fix-reasons.json`: why a conflict cannot be fixed by the platform (ADR-1088 section 8)."""
KEYS = frozenset({"setting", "effective", "state", "reason", "last_ordered_at", "order", "step"})
ORDER_KEYS = frozenset({"id", "state", "at"})
STEP_KEYS = frozenset({"task_id", "sealed"})
SEALED = re.compile(r"[A-Za-z0-9_-]{1,4000}")
STEPS = {
    "fork_unwritable": "install the platform's GitHub App on the owner of the fork, or fix the conflict by hand",
    "branch_protected": "let the task's GitHub account push to the head branch, or fix the conflict by hand",
    "repo_not_allowed": "release the repository to the task's GitHub connection, or fix the conflict by hand",
    "identity": "give the task a GitHub account that may write the repository: agent-platform github accounts",
    "not_connected": "connect GitHub for the task's owner: agent-platform github connect",
    "no_task": "link the pull request to an open task: agent-platform pr link <pull> --task <task_id>",
    "wake_failed": "look at the task's session (agent-platform task show --task <task_id>), then send the fix by hand:"
    " agent-platform pr fix-conflicts <pull>",
}
"""The step that unblocks each reason, shown to the person (ADR-1088 section 8)."""
SHA = re.compile(r"[0-9a-f]{7,64}")
REPO = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
REF_MAX = 255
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
"""The characters of a commit the chat line and the instruction's reason line show."""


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


def _step(value: object) -> bool:
    return value is None or (
        isinstance(value, dict)
        and set(value) == STEP_KEYS
        and isinstance(value["task_id"], str)
        and is_uuid7(value["task_id"])
        and isinstance(value["sealed"], str)
        and SEALED.fullmatch(value["sealed"]) is not None
    )


def valid_auto_fix(value: object) -> bool:
    """The link's `auto_fix` as the hub serves it (module docstring): the setting, whether it is in effect, the state
    with the reason of a blocked one, when it last fired, the newest order and the sealed step."""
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


Place = tuple[str, int, str, bytes | None]
"""`(wg, epoch, tag, the workgroup key of that epoch or None)` of a link: what opens its sealed step."""


def open_sealed(place: Place | None, step: dict[str, Any]) -> dict[str, str] | None:
    """`{owner, reason, url}` of the sealed step (`prnotice.open_step`, bound to workgroup, epoch, tag and task), None
    without the key or when it does not open."""
    if place is None:
        return None
    wg, epoch, tag, key = place
    if key is None:
        return None
    try:
        return prnotice.open_step(
            prnotice.fix_step_key(key), wg_id=wg, epoch=epoch, tag=tag, task_id=step["task_id"], sealed=step["sealed"]
        )
    except CryptoError:
        return None


def step_of(value: dict[str, Any] | None, place: Place | None = None) -> dict[str, Any] | None:
    """The step that unblocks a blocked auto-fix, None without a reason: `{reason, text, url, owner, opened}` - the
    fixed text of the reason (`STEPS`) and, for a sealed step the hub keeps, its link and owner (`opened` true; the
    fixed text alone while it is not held or does not open)."""
    if value is None or value["reason"] is None:
        return None
    reason = value["reason"]
    found: dict[str, Any] = {"reason": reason, "text": STEPS[reason], "url": None, "owner": None, "opened": False}
    sealed = value["step"]
    if sealed is None:
        return found
    opened = open_sealed(place, sealed)
    if opened is not None:
        found.update(url=opened["url"], owner=opened["owner"], opened=True)
    return found


def auto_fix_line(value: dict[str, Any] | None) -> str | None:
    """`Auto-fix: <setting>` with what the hub decided (module docstring): `not in effect`, the state of an open order,
    `blocked: <reason>` and when it last sent the instruction; null without an `auto_fix` (an older hub, or the feature
    off)."""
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


def fields(value: object, place: Place | None = None) -> dict[str, Any] | None:
    """`auto_fix`, `auto_fix_line` and `auto_fix_step` of a link row's `auto_fix` (absent: all null; `place` opens the
    sealed step), None when it has not the contract's shape (the row is then left out and counted, as for
    `auto_merge`)."""
    if value is None:
        return {"auto_fix": None, "auto_fix_line": None, "auto_fix_step": None}
    if not valid_auto_fix(value):
        return None
    shaped = dict(cast(dict[str, Any], value))
    return {"auto_fix": shaped, "auto_fix_line": auto_fix_line(shaped), "auto_fix_step": step_of(shaped, place)}


def _count(value: object, low: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def chat_line(body: object) -> str | None:
    """The one line of a `pr.fix_instruction` event (ADR-1088 section 10): "agent.dfx.swiss sent the instruction 'fix
    merge conflicts' (priority 1) for owner/name#n: head abc, base develop at def"; None for a body of another form."""
    if (
        not isinstance(body, dict)
        or set(body) != CHAT_KEYS
        or not (isinstance(body["order_id"], str) and is_uuid7(body["order_id"]))
        or not (isinstance(body["session_id"], str) and is_uuid7(body["session_id"]))
        or not (isinstance(body["repo"], str) and REPO.fullmatch(body["repo"]))
        or not _count(body["number"], 1)
        or not _count(body["instruction_version"], 1)
        or not _count(body["priority"], 1)
        or not all(isinstance(body[key], str) and SHA.fullmatch(body[key]) for key in ("head_sha", "base_sha"))
        or not (isinstance(body["base_ref"], str) and 1 <= len(body["base_ref"]) <= REF_MAX)
        or not body["base_ref"].isprintable()
    ):
        return None
    return (
        f"agent.dfx.swiss sent the instruction 'fix merge conflicts' (priority {body['priority']}) for"
        f" {body['repo']}#{body['number']}: head {body['head_sha'][:SHORT]}, base {body['base_ref']} at"
        f" {body['base_sha'][:SHORT]}"
    )
