"""What the browser's background jobs do on every sync, done by the tool around its commands (11-agent-access.md
section 8.4; 06-web.md section 11 jobs 3-5, `web/src/core/jobs/catch-up.ts`, `rotation.ts`, `credential-rewrap.ts`;
owner rule E-04: an account with only an agent gets the protection a browser gives).

A browser runs the pending rotations, the catch-up wrapping and the credential-key check after every log change and
every ten minutes. The tool has no background of its own besides `claude watch`, so it runs them around commands:

- `prepare`, before every command that writes into an org or stores a credential (an event, a log entry, a record):
  the removal of revoked agents of the user that are still active in a log (`revoke.cleanup`, ADR-082 section 4) and
  the agent's own `agent_add` where its user is a member and it is missing (`selfadd`); for the agent that holds the
  account's identity, the full access one log states for an agent of the account in every log that names it without
  a kind (`stateaccess.carry`);
  for every org of the user whose verified log owes a batch the user may send (`membership.owed_planner`: for an admin
  the unassignment of decertified platform devices; the rotation of every scope a member left by itself, `pending`,
  and of every released workgroup the hub flags after a person left support, ADR-096, for an admin or a writer of the
  workgroup) the pending-rotation job `membership.rotate_pending`; then the
  credential-key check `credkey.rotate_if_owed`, then `credkey.follow_replacements` (the further records of an agent of
  the user that a new pairing replaced, re-signed once also when another client rotated first; ADR-082 section 9.14).
  Sealing never uses an epoch whose rotation is still owed
  (`rotation_pending`, `orgs.seal_epoch`), so when the user may not rotate or the rotation fails, nothing new is
  written that a member who left could read.
- `follow_up`, after such a command succeeded: catch-up wrapping (`keywraps.org_catch_up`) of every org of the user,
  so members and devices that are entitled now get their keys (the user's `CK` for newly entitled devices included,
  and every epoch of a released workgroup for the persons of the support roster, ADR-096).
- `sync` (both): `status` and every round of `claude watch` (which the background service runs).

When nothing is owed nothing is sent; the reads are those that find it out (the user's orgs, their verified logs, the
wraps; the platform log only for an admin of an org with platform devices or for an org with a support release; one
`GET /v1/orgs/{org}/catch-up` per org, and `GET /v1/orgs/{org}` for an org with a support release).
A failing step never stops the command, but the command does not answer success then: the step stands in `refused` as
`upkeep.<step>` (`agent_platform.refusals`: `ok: false`, `partly_refused`, everything the command did stays in the
answer). The result gets `upkeep` only when a step did something or failed, with
`removed_agents` (`{org_id, agent_id, changed, seq, rotated}`), `agent_added` (`{org_id, seq}`), `agent_access`
(`{org_id, agents}`), `rotated` (`{org_id,
scope, scope_id, epoch}`), `unassigned_devices`, `credentials` (the check's result when it rotated, is blocked or
waits), `resigned` (`{agents, <name>_resealed?, <name>_rewrap_error?}` when replaced agents were handled),
`unconfirmed_orgs` (`trust.pending`: the organizations an agent of the user joined that wait for the person's
confirmation, `org catch-up --trust`, ADR-082 section 9.1 as amended), `wrapped` and `errors` (`{step, org_id?, error,
...fields}`). `org rotate`, `org catch-up` and `credentials rotate` are these jobs themselves and do not run them
around.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any

from agent_platform import credkey, keywraps, membership, refusals, revoke, selfadd, stateaccess, trust
from agent_platform.account import Account
from agent_platform.errors import PlatformError

Report = dict[str, Any]


def _note(report: Report, step: str, org: str | None, error: PlatformError) -> None:
    """A step that failed: in the report, and in `refused` of the command it ran around (`agent_platform.refusals`)."""
    where = {} if org is None else {"org_id": org}
    refusals.refuse(f"upkeep.{step}", error, **where)
    report.setdefault("errors", []).append({"step": step, **where, "error": error.code, **error.fields})


def _orgs(account: Account, report: Report) -> list[str]:
    try:
        listed = account.me().get("orgs", [])
    except PlatformError as error:
        _note(report, "orgs", None, error)
        return []
    return [str(item["org_id"]) for item in listed if isinstance(item, dict) and isinstance(item.get("org_id"), str)]


def owes(account: Account, org: str) -> bool:
    """Whether the verified log of `org` owes a batch the user may send (decided locally, nothing is sent)."""
    log = account.org_log(org)
    state = log.state
    devices = any(principal.platform_seq is not None for principal in state.principals.values())
    admin = state.is_admin(account.user_id)
    platform = account.platform() if account.platform_root and admin and devices else None
    return membership.owed_planner(platform, membership.flagged(account, org))(log, account.user_id) is not None


def prepare(account: Account, report: Report) -> None:
    """The removal of revoked agents, the agent's own additions, the owed rotations of every org of the user, then the
    credential-key check (module docstring)."""
    try:
        removed = revoke.cleanup(account)
    except PlatformError as error:
        _note(report, "agents", None, error)
        removed = []
    if removed:
        report["removed_agents"] = removed
    added, failed = selfadd.add_everywhere(account)
    for org, refusal in failed:
        _note(report, "agent_add", org, refusal)
    if added:
        report["agent_added"] = added
    orgs = _orgs(account, report)
    read: list[str] = []
    for org in orgs:
        try:
            owed = owes(account, org)
            read.append(org)  # its verified log is held now
            if not owed:
                continue
            done = membership.rotate_pending(account, org)
        except PlatformError as error:
            _note(report, "rotation", org, error)
            continue
        report.setdefault("rotated", []).extend({"org_id": org, **item} for item in done["rotated"])
        if done["unassigned_devices"]:
            report.setdefault("unassigned_devices", []).extend(done["unassigned_devices"])
    # only the logs that were read: one that was not is named above, and nothing is asked of the hub twice
    stated, unstated = stateaccess.carry(account, read) if read else ([], [])
    for org, refusal in unstated:
        _note(report, "agent_access", org, refusal)
    if stated:
        report["agent_access"] = stated
    try:
        waiting = trust.pending(account, orgs)
    except PlatformError as error:
        _note(report, "trust", None, error)
        waiting = []
    if waiting:  # the person is asked, org by org; nothing confirms by itself (ADR-082 section 9.1 as amended)
        report["unconfirmed_orgs"] = waiting
    _credentials(account, report)


def _credentials(account: Account, report: Report) -> None:
    """The credential-key check, then the re-sign of a replaced agent's further records (module docstring)."""
    try:
        checked = credkey.rotate_if_owed(account)
    except PlatformError as error:
        _note(report, "credentials", None, error)
        return
    if checked["status"] != "not_owed" or "reason" in checked:
        report["credentials"] = checked
    resigned = credkey.follow_replacements(account)  # every step reports its own failure
    if resigned:
        report["resigned"] = resigned


def follow_up(account: Account, report: Report) -> None:
    """Catch-up wrapping of every org of the user (module docstring)."""
    for org in _orgs(account, report):
        try:
            wrapped = keywraps.org_catch_up(account, org)["wrapped"]
        except PlatformError as error:
            _note(report, "catch_up", org, error)
            continue
        if wrapped:
            report["wrapped"] = report.get("wrapped", 0) + wrapped


def around(account: Account, work: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """`prepare`, the command, `follow_up`; the report as `upkeep` when it is not empty."""
    report: Report = {}
    prepare(account, report)
    result = work()
    follow_up(account, report)
    return {**result, "upkeep": report} if report else result


def sync(account: Account) -> Report:
    """`prepare` and `follow_up` without a command (`claude watch`); failures also go to stderr as codes."""
    report: Report = {}
    prepare(account, report)
    follow_up(account, report)
    for error in report.get("errors", []):
        print(f"agent-platform: {error['step']} failed: {error['error']}", file=sys.stderr)
    return report
