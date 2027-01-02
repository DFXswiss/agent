"""Workgroup settings: the repository allow-list and the other settings of a workgroup (06-web.md section 8.1, 03-api.md
sections 9 and 10, ADR-054; twin of `web/src/core/wg-settings/settings.ts`).

The settings are a `settings.workgroup` event of the workgroup scope, sealed with the workgroup's current key and
signed by the user (`POST /v1/events`); the newest verified one wins by its signed header (`ts`, then the event ID),
never by the hub's `scope_seq`, as the runner decides (ADR-039); a body that does not fit the contract counts as
`invalid` and the defaults apply. A new event is signed at least one millisecond after the latest signed one of the
scope, also one under an epoch this user holds no key of, so it wins also when this device's clock is behind the one
that wrote it. As the runner does, an event signed more than the hub's request window (`TIME_WINDOW_S`, 120 seconds)
after the hub received it is left out (`signed_in_time`), and a save is refused (`hub_refused`, `time_skew`) when the
latest signed event is that far ahead of this device's clock. Writing needs `wg:write` (checked here against the
verified log, and again by the hub). Repositories are `owner/name` (stored lower case, duplicates dropped, at most
500); an empty list allows every repository the user's GitHub connection reaches. Protected branch patterns: at most
100.

- `repos list|allow|disallow --wg`: the list, and a change of it;
- `wg settings --wg`: shows the settings, or with `--protected-branch` / `--pr-draft-default` sets them; the merge
  criteria and the separation of duties (KOR-51, ADR-094 sections 5 and 6, all optional and off by default) with
  `--merge-verdicts N`, `--merge-verdict-profile NAME`, `--merge-checks-green true|false`, `--merge-approvals N` and
  `--separate-duties true|false`; whether a task may leave a commit unsigned on request (FIX-03, off by default) with
  `--unsigned-commits true|false`; the fixed task of a repository (CI-04, spec 16 sections 17.3 and 17.9, none by
  default) with `--fixed-task owner/name=<task_id>` (repeatable; an empty task ID removes the repository's entry);
- `wg settings publish --wg`: publishes the merge constraints of the newest settings again, without a new event;
- `wg rename --wg --name`: the workgroup's name, a `wg.profile` event of the org scope sealed with the org key (admins).

**A save and its publication.** The hub cannot open the settings, so every save is followed by a second request that
publishes their merge constraints in the clear (`publish_constraints`, ADR-1316 D-7), and the hub merges nothing for the
workgroup until it holds those of the newest settings event. The publication is the same for the same event, so a
failure that may pass is repeated (`PUBLISH_RETRIES`). One that stays is the failure of the command
(`constraints_unpublished`): it names the stored event (`seq`, `event_id`) and why (`reason`), and `wg settings publish`
is the step after it. No command answers `ok` for a save whose constraints are not published: a publication counts only
with the hub's answer that names them as current, and a change that changes nothing only with their confirmed state
(`_confirmed_state`). The plain `wg settings` shows the hub's state of them (`constraints_state`) and succeeds without.
Every settings event names the digest of its merge constraints in its signed header field `ref` (`constraints_ref`),
and the hub sets the constraints of the event only for a publication with that digest.

**The kept constraints are those of the saved settings.** Whoever reads the settings with this tool also reads what the
hub keeps for exactly that settings event and compares the two in the form of the publication (`kept_differs`,
`constraints_body`). When they differ, a caller with `wg:write` publishes the constraints of the saved settings
(`_contest`): the hub then holds two publications of one event that differ, stops the workgroup's merges and tells the
organization's admins, until the settings are saved again. The hub's `constraints_mismatch` is that wanted outcome
(`refusals.settled`); any other refusal of this publication is named as a part not done (`refusals.refuse`). Settings
this user cannot read, settings that do not fit the contract and constraints of another event are never compared, and
nothing is published for them.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_platform import refusals
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import NEXT, NEXT_FOR_REASON, PlatformError, unanswered
from agent_platform.eventio import open_all, post_event, pull, seal, uuid_argument
from agent_platform.orgs import display_name, find_org
from agent_runner.crypto.encoding import canonical, format_time, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.log.state import ORG, WG
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.http import TIME_WINDOW_S

KIND = "settings.workgroup"
DEFAULT_PROTECTED: tuple[str, ...] = ()
"""No default (ADR-079 section 3): GitHub's own branch protection applies."""
MAX_REPOSITORIES = 500
MAX_PATTERNS = 100
REPO_RE = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
LOWER_REPO_RE = re.compile(r"[a-z0-9-]{1,39}/[a-z0-9._-]{1,100}")
PATTERN_RE = re.compile(r"[A-Za-z0-9._/*+-]{1,200}")
DEFAULTS: dict[str, Any] = {"repositories": [], "protected_branches": list(DEFAULT_PROTECTED), "pr_draft_default": True}


KEYS = frozenset({"pr_draft_default", "protected_branches", "repositories"})
OPTIONAL_KEYS = frozenset({"merge_criteria", "separate_duties", "unsigned_commits", "fixed_tasks"})
CRITERIA_KEYS = frozenset({"passed_verdicts", "verdict_profile", "checks_green", "github_approvals"})
PROFILE_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}")
CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
UNPUBLISHED = "constraints_unpublished"
"""The code of a command whose settings are stored while their merge constraints are not published."""
MISMATCH = "constraints_mismatch"
CONSTRAINTS_REF = "mc1:"
"""What the `ref` of a settings event begins with: the digest of its merge constraints follows (`constraints_ref`)."""
TOOL_OUTDATED = "settings_tool_outdated"
"""The reason of `hub_refused` when the hub did not take the settings event because of its form (`409
client_outdated`): nothing was stored and the workgroup is as it was; a newer `agent-platform` saves it."""
INVALID = "settings_invalid"
UNCONFIRMED = "state_unconfirmed"
"""The reason of `constraints_unpublished` when the hub does not confirm that they are published (`cause` says why)."""
OUTDATED = "hub_outdated"
DIFFER = "constraints_differ"
"""The reason of a state the tool does not take as `current`: the hub keeps other constraints for the settings event
than the saved settings hold (`kept_differs`), and the dispute of them is not confirmed (`cause` says why)."""
OTHER_EVENT = "settings_event_differs"
"""The cause of `state_unconfirmed` when the hub's `current` is of another settings event than the one read here."""
CURRENT, STALE, DISPUTED, NONE_KEPT = "current", "stale", "disputed", "unpublished"
KEPT_STATES = (CURRENT, STALE, DISPUTED, NONE_KEPT)
"""The hub's states of a workgroup's merge constraints: those of the newest settings event; of an older one, or none
although settings are stored; contested for their event, so never set again for it; none, and no settings stored."""
PUBLISH_RETRIES = 3
"""How often a publication is repeated after a failure that may pass (`_may_pass`)."""
PUBLISH_BACKOFF_CAP_S = 8.0
"""The longest wait before one repetition; without a `Retry-After` of the hub about 1, 2 and 4 seconds."""
SLEEP: Callable[[float], None] = time.sleep
"""The wait between them (tests replace it)."""


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _fixed_tasks_valid(value: object) -> bool:
    return (
        isinstance(value, dict)
        and len(value) <= MAX_REPOSITORIES
        and all(
            isinstance(repo, str) and LOWER_REPO_RE.fullmatch(repo) is not None and is_uuid7(task)
            for repo, task in value.items()
        )
    )


def _criteria_valid(value: object) -> bool:
    if not isinstance(value, dict) or not set(value) <= CRITERIA_KEYS:
        return False
    profile = value.get("verdict_profile", "review")
    return (
        all(_count(value.get(name, 0)) for name in ("passed_verdicts", "github_approvals"))
        and isinstance(value.get("checks_green", False), bool)
        and isinstance(profile, str)
        and PROFILE_RE.fullmatch(profile) is not None
    )


def check_body(body: object) -> dict[str, Any] | None:
    """A body exactly as `contracts/events/settings.workgroup.json` allows it, else None."""
    if not isinstance(body, dict) or not KEYS <= set(body) <= KEYS | OPTIONAL_KEYS:
        return None
    if ("merge_criteria" in body and not _criteria_valid(body["merge_criteria"])) or (
        "fixed_tasks" in body and not _fixed_tasks_valid(body["fixed_tasks"])
    ):
        return None
    if not all(isinstance(body.get(name, False), bool) for name in ("separate_duties", "unsigned_commits")):
        return None

    def listed(value: object, pattern: re.Pattern[str], most: int) -> bool:
        return (
            isinstance(value, list)
            and len(value) <= most
            and all(isinstance(item, str) and pattern.fullmatch(item) for item in value)
        )

    repositories, patterns = body["repositories"], body["protected_branches"]
    if not listed(repositories, LOWER_REPO_RE, MAX_REPOSITORIES) or not listed(patterns, PATTERN_RE, MAX_PATTERNS):
        return None
    if not isinstance(body["pr_draft_default"], bool):
        return None
    return dict(body)


def _place(account: Account, wg: str) -> str:
    return find_org(account, uuid_argument(wg))


def signed_in_time(ts: object, received_at: object) -> bool:
    """True when the signed `ts` is at most `TIME_WINDOW_S` seconds after `received_at`, the time the hub received the
    event (module docstring); a time that does not parse is not in time. The twin of
    `agent_runner.operations.settings.signed_in_time`, which this tool does not import: that module needs the
    database driver of the runner."""
    try:
        signed, received = parse_time(ts), parse_time(received_at)
    except CryptoError:
        return False
    return signed <= received + timedelta(seconds=TIME_WINDOW_S)


def current(account: Account, wg: str) -> dict[str, Any]:
    """`{status: none|set|invalid, seq, event_id, ts, settings, author}` of the newest readable verified settings event
    signed in time (module docstring), and `newest_ts`, the latest signed time of every such event, also of one sealed
    under an epoch this user holds no key of: a new event is signed after it. `unverified` counts the events left out,
    also those signed out of time."""
    org = _place(account, wg)
    items, _last = pull(account, wg, {"kinds": KIND})
    received = {item.get("scope_seq"): item.get("received_at") for item in items if isinstance(item, dict)}
    opened, skipped = open_all(account, org, (WG, wg), items)
    events = [event for event in opened if signed_in_time(event["ts"], received.get(event["seq"]))]
    skipped += len(opened) - len(events)
    newest_ts = max((str(event["ts"]) for event in events), default=None)
    found: dict[str, Any] = {
        "status": "none",
        "seq": 0,
        "event_id": None,
        "ts": None,
        "settings": DEFAULTS,
        "author": None,
    }
    readable = [event for event in events if not event.get("locked")]
    if readable:
        event = max(readable, key=lambda item: (str(item["ts"]), str(item["id"])))
        settings = check_body(event.get("body"))
        found = {
            "status": "invalid" if settings is None else "set",
            "seq": event["seq"],
            "event_id": event["id"],
            "ts": event["ts"],
            "settings": settings or DEFAULTS,
            "author": event["author"],
        }
    writable = account.org_log(org).state.can_write_wg(account.user_id, wg)
    return {
        "org_id": org,
        "wg_id": wg,
        **found,
        "newest_ts": newest_ts,
        "writable": writable,
        "unverified": skipped,
    }


def signed_after(newest: str | None) -> str:
    """The time to sign a new settings event at: now, but at least one millisecond after `newest` (module docstring);
    `hub_refused` with `time_skew` when that is `TIME_WINDOW_S` seconds or more ahead of this device's clock, as
    readers would leave such an event out."""
    now = datetime.now(UTC)
    if newest is None:
        return format_time(now)
    latest = parse_time(newest)
    if latest >= now + timedelta(seconds=TIME_WINDOW_S):
        raise PlatformError("hub_refused", hub_error="time_skew")
    return format_time(max(now, latest + timedelta(milliseconds=1)))


def constraints_body(settings: dict[str, Any], seq: int, event_id: str | None) -> dict[str, Any]:
    """The publication of the merge constraints of `settings` (`PUT /v1/workgroups/{wg}/merge-constraints`, ADR-1316
    D-7): the settings event's `scope_seq` and ID, every criterion named with its default."""
    criteria = settings.get("merge_criteria", {})
    return {
        "scope_seq": seq,
        "event_id": event_id,
        "merge_criteria": {
            "passed_verdicts": criteria.get("passed_verdicts", 0),
            "verdict_profile": criteria.get("verdict_profile", "review"),
            "checks_green": criteria.get("checks_green", False),
            "github_approvals": criteria.get("github_approvals", 0),
        },
        "separate_duties": settings.get("separate_duties", False),
        "protected_branches": list(settings.get("protected_branches", [])),
    }


def constraints_ref(settings: dict[str, Any]) -> str:
    """The signed header field `ref` of the settings event of `settings`: `mc1:` and the SHA-256, in hex, of the
    canonical JSON of their merge constraints in the form of the publication (`constraints_body` without the event's
    `scope_seq` and ID). The hub sets the constraints of the event only for a publication with exactly this digest
    (`agent_hub.mergepolicy.constraints.reference`, its twin)."""
    named = constraints_body(settings, 0, None)
    del named["scope_seq"], named["event_id"]
    return CONSTRAINTS_REF + hashlib.sha256(canonical(named)).hexdigest()


def _constraints_path(wg: str) -> str:
    return f"/v1/workgroups/{wg}/merge-constraints"


def _may_pass(error: PlatformError) -> bool:
    """Whether the same publication may succeed a moment later: no answer (`unanswered`), an answer that does not verify
    (such as one of a proxy before the hub) or a `5xx`. The limit of the key is waited out by the client itself
    (`agent_platform.hub`); every other refusal is the hub's decision."""
    if error.code == "hub_refused" and not isinstance(error.fields.get("hub_error"), str):
        return True
    status = error.fields.get("status")
    return unanswered(error) or (isinstance(status, int) and status >= 500)


def _put_constraints(account: Account, wg: str, body: dict[str, Any]) -> dict[str, Any]:
    """The hub's answer to the publication, repeated at most `PUBLISH_RETRIES` times while its failure may pass: after
    the hub's `Retry-After`, else after the shared backoff, both at most `PUBLISH_BACKOFF_CAP_S`. The hub answers the
    repetition of one it already took with the constraints it keeps, so a lost answer does no harm. Only the last
    attempt stands for the publication in the command's answer (`refusals`)."""
    backoff = Backoff(cap=PUBLISH_BACKOFF_CAP_S)
    for _ in range(PUBLISH_RETRIES):
        try:
            return account.call("PUT", _constraints_path(wg), body)
        except PlatformError as error:
            if not _may_pass(error):
                raise
            refusals.settled(error)  # the same request follows: its outcome is the one of this publication
            after = error.fields.get("retry_after")
            SLEEP(min(float(after), backoff.cap) if isinstance(after, int) else backoff.next())
    return account.call("PUT", _constraints_path(wg), body)


def refusal_reason(error: PlatformError) -> str:
    """Why the hub did not take or show the constraints, always a code: the reason of its refusal (`settings_stale`,
    `constraints_mismatch`, `not_settings_author` ...), else the refusal's own code, else the tool's."""
    for value in (error.detail.get("reason"), error.fields.get("hub_error"), error.fields.get("reason")):
        if isinstance(value, str) and CODE_RE.fullmatch(value):
            return value
    return error.code


def unpublished(shown: dict[str, Any], reason: str, **extra: object) -> PlatformError:
    """The failure of a command whose settings event is stored while its merge constraints are not published: `shown`
    names the event (`org_id`, `wg_id`, `seq`, `event_id`), `stored` is false only for a workgroup without one."""
    place = {name: shown[name] for name in ("org_id", "wg_id", "seq", "event_id")}
    return PlatformError(UNPUBLISHED, reason=reason, stored=shown["seq"] > 0, **place, **extra)


def publish_constraints(account: Account, shown: dict[str, Any]) -> dict[str, Any]:
    """Publish the merge constraints of the settings `shown` (`settings` with the place and the event, as `current` and
    `save` name them) to the hub, which keeps them for its own merges (ADR-1316 D-7): the state it keeps now, or
    `constraints_unpublished` (module docstring). `settings_stale` is no success either: a newer settings event took the
    place of this one, whose own author publishes it. A failure never undoes the save. No device publishes them
    (KONZEPT E-88)."""
    seq = shown["seq"]
    try:
        body = constraints_body(shown["settings"], seq, shown["event_id"])
        kept = _put_constraints(account, shown["wg_id"], body)
    except PlatformError as error:
        told = {name: error.fields[name] for name in ("hub_error", "status") if name in error.fields}
        raise unpublished(shown, refusal_reason(error), **told) from None
    if kept.get("scope_seq") != seq or kept.get("current") is not True or kept.get("disputed") is not False:
        raise unpublished(shown, UNCONFIRMED, cause="response_invalid")
    return {"state": CURRENT, "scope_seq": seq, "newest_seq": seq}


def _kept_state(answer: dict[str, Any]) -> str | None:
    """The state the hub names, else (a hub from before the field) the one its other fields say, by the hub's own
    rule (`agent_hub.mergepolicy.kept.state_of`): a dispute is one of its own event, so constraints of an older event
    are stale whatever they were. None for an answer that does not say it: a field is missing or malformed, the state is
    one this tool does not know, or it is named `current` against the other fields."""
    named, kept, newest = answer.get("state"), answer.get("constraints"), answer.get("newest_seq")
    if "constraints" not in answer or not _count(newest) or ("state" in answer and named not in KEPT_STATES):
        return None
    if kept is None:
        derived = STALE if newest else NONE_KEPT
    elif not isinstance(kept, dict) or not _count(kept.get("scope_seq")) or not isinstance(kept.get("disputed"), bool):
        return None
    elif kept["scope_seq"] != newest:
        derived = STALE
    else:
        derived = DISPUTED if kept["disputed"] else CURRENT
    if named is None:
        return derived
    return None if named == CURRENT and derived != CURRENT else str(named)


def kept_differs(shown: dict[str, Any], answer: dict[str, Any]) -> bool:
    """Whether the hub keeps other merge constraints for the settings event `shown` (`current`) than its settings hold.
    Both sides are compared in the form of the publication (`constraints_body`: every criterion named with its default,
    the patterns in their order), so settings that name no criterion equal kept defaults. False whenever there is
    nothing to compare: the settings do not fit the contract, a settings event exists that this user cannot read or
    verify, the kept constraints are of another event than `shown`, the hub's newest event is another one, or the
    answer does not name them."""
    kept = answer.get("constraints")
    unread = shown["status"] == "none" and (shown.get("newest_ts") is not None or bool(shown.get("unverified")))
    if shown["status"] == "invalid" or unread or not isinstance(kept, dict):
        return False
    if answer.get("newest_seq") != shown["seq"] or (kept.get("scope_seq"), kept.get("event_id")) != (
        shown["seq"],
        shown["event_id"],
    ):
        return False
    named = {name: kept[name] for name in ("merge_criteria", "separate_duties", "protected_branches") if name in kept}
    criteria, patterns = named.get("merge_criteria", {}), named.get("protected_branches", [])
    if not isinstance(criteria, dict) or not isinstance(patterns, list):
        return False
    theirs = constraints_body(named, shown["seq"], shown["event_id"])
    return theirs != constraints_body(shown["settings"], shown["seq"], shown["event_id"])


def _contest(account: Account, shown: dict[str, Any]) -> dict[str, Any]:
    """The state after the hub was found to keep other constraints than the settings `shown` hold (`kept_differs`): a
    caller with `wg:write` publishes those of the settings, which the hub answers with `constraints_mismatch` and the
    dispute of the kept ones (`disputed`), or with the kept ones when they are the settings' own by now (`current`).
    Anybody else, and a publication the hub did not answer that way, leaves the state open (`state` null, `reason`
    `constraints_differ`, with the `cause`): it is never reported as `current`."""
    seq = shown["seq"]
    if not shown["writable"]:
        return {"state": None, "reason": DIFFER, "cause": "no_write_access", "scope_seq": seq, "newest_seq": seq}
    try:
        return publish_constraints(account, shown)
    except PlatformError as error:
        cause = error.fields.get("reason")
        if cause == MISMATCH:
            refusals.settled(error)  # the wanted effect: with this answer the hub disputes the kept constraints
        else:
            refusals.refuse("contest_merge_constraints", error)  # the kept constraints stay undisputed
    if cause != MISMATCH:
        return {"state": None, "reason": DIFFER, "cause": cause, "scope_seq": seq, "newest_seq": seq}
    found = {"state": DISPUTED, "scope_seq": seq, "newest_seq": seq}
    return {**found, "next": NEXT_FOR_REASON[(UNPUBLISHED, MISMATCH)]}


def constraints_state(account: Account, wg: str, shown: dict[str, Any] | None = None) -> dict[str, Any]:
    """`{state, scope_seq, newest_seq}` of the merge constraints the hub keeps (`KEPT_STATES`; the settings event they
    are of, null for none, and the newest one), with the `next` step while the state is not `current`. One request, and
    it never fails the plain read of the settings, which promises nothing: `state` is null with the `reason` when the
    hub does not say. With the settings `shown` (`current`), constraints the hub calls `current` are compared with them,
    and a difference is contested (`kept_differs`, `_contest`, module docstring). A command whose success depends on
    the state asks `_confirmed_state`."""
    try:
        answer = account.call("GET", _constraints_path(wg))
    except PlatformError as error:
        if error.code != "hub_refused" and not unanswered(error):
            raise
        return {"state": None, "reason": refusal_reason(error)}
    state = _kept_state(answer)
    if state is None:
        return {"state": None, "reason": "response_invalid"}
    if shown is not None and state == CURRENT and kept_differs(shown, answer):
        return _contest(account, shown)
    kept = answer.get("constraints")
    found = {
        "state": state,
        "scope_seq": kept.get("scope_seq") if isinstance(kept, dict) else None,
        "newest_seq": answer.get("newest_seq"),
    }
    if state == CURRENT:
        return found
    return {**found, "next": NEXT_FOR_REASON[(UNPUBLISHED, MISMATCH)] if state == DISPUTED else NEXT[UNPUBLISHED]}


def _route_missing(account: Account, wg: str) -> bool:
    """Whether a `404 not_found` of the constraints' route means a hub without that route. The hub answers a missing
    route and a workgroup the caller may not read alike, so the workgroup itself is read, which needs the same right
    (`wg:read`): served, only the route can be missing; refused or not answered, it was a refusal."""
    try:
        account.call("GET", f"/v1/workgroups/{wg}")
    except PlatformError:
        return False
    return True


def _confirmed_state(account: Account, shown: dict[str, Any]) -> dict[str, Any]:
    """The state of the constraints for a command that saves nothing because the stored settings `shown` are the wanted
    ones already: with a settings event (`shown`'s, or one only the hub names) only `current` for exactly that event
    and with the constraints of `shown` (`kept_differs`) is returned, everything else is `constraints_unpublished` with
    `changed` false; a state the hub does not say, or says of another settings event than `shown`'s, has the reason
    `state_unconfirmed` and its `cause`. Two cases have none to confirm: a workgroup without any settings event, and a
    hub without the route (`_route_missing`; `state` null, `reason` `hub_outdated`)."""
    kept = constraints_state(account, shown["wg_id"], shown)
    state, seq = kept["state"], shown["seq"] or kept.get("newest_seq", 0)
    if seq == 0 or (state == CURRENT and (not shown["seq"] or kept.get("newest_seq") == shown["seq"])):
        return kept
    stored = {**shown, "seq": seq}
    if state == CURRENT:
        raise unpublished(stored, UNCONFIRMED, cause=OTHER_EVENT, changed=False)
    if state is not None:
        raise unpublished(stored, MISMATCH if state == DISPUTED else state, changed=False)
    if kept["reason"] == "not_found" and _route_missing(account, shown["wg_id"]):
        return {"state": None, "reason": OUTDATED}
    if kept["reason"] == DIFFER:
        raise unpublished(stored, DIFFER, cause=kept["cause"], changed=False)
    raise unpublished(stored, UNCONFIRMED, cause=kept["reason"], changed=False)


def save(account: Account, wg: str, settings: dict[str, Any], newest: str | None = None) -> dict[str, Any]:
    """Seal and send new settings, signed after `newest`, the latest signed time of the scope's settings events
    (`current`'s `newest_ts`; `no_write_access` without `wg:write`), and publish their merge constraints to the hub: the
    result only when both are done, else the failure of `publish_constraints`, which names the stored event."""
    org = _place(account, wg)
    if not account.org_log(org).state.can_write_wg(account.user_id, wg):
        raise PlatformError("no_write_access")
    ref = constraints_ref(settings)
    event = seal(account, org, (WG, wg), KIND, settings, ts=signed_after(newest), wg=wg, ref=ref)
    try:
        seq = post_event(account, event)
    except PlatformError as error:
        if error.code == "hub_refused" and error.fields.get("hub_error") == "client_outdated":
            # the hub takes a settings event of a connected agent only in a form this version does not write
            raise PlatformError("hub_refused", **{**error.fields, "reason": TOOL_OUTDATED}) from error
        raise
    saved = {
        "org_id": org,
        "wg_id": wg,
        "status": "set",
        "seq": seq,
        "event_id": str(event["header"]["id"]),  # type: ignore[index]
        "settings": settings,
        "author": account.user_id,
    }
    return {**saved, "merge_constraints": publish_constraints(account, saved)}


def publish_again(account: Account, wg: str) -> dict[str, Any]:
    """`wg settings publish`: the merge constraints of the newest settings to the hub once more, without a new settings
    event (`scope_seq` 0 and no event for a workgroup without one: the defaults). Settings that do not fit the contract
    are not published as the defaults readers apply: those may be weaker than what was meant (`settings_invalid`)."""
    shown = current(account, wg)
    if not shown["writable"]:
        raise PlatformError("no_write_access")
    if shown["status"] == "invalid":
        raise unpublished(shown, INVALID)
    kept = publish_constraints(account, shown)
    body = constraints_body(shown["settings"], shown["seq"], shown["event_id"])
    return {
        **{name: shown[name] for name in ("org_id", "wg_id", "status", "seq", "event_id")},
        **{name: body[name] for name in ("merge_criteria", "separate_duties", "protected_branches")},
        "merge_constraints": kept,
    }


def repository(text: str) -> str:
    """`owner/name` lower case (`invalid_argument` otherwise)."""
    value = text.strip()
    if not REPO_RE.fullmatch(value):
        raise PlatformError("invalid_argument", reason="repo_invalid")
    return value.lower()


def _repos_result(result: dict[str, Any]) -> dict[str, Any]:
    repositories = result["settings"]["repositories"]
    found = {
        "org_id": result["org_id"],
        "wg_id": result["wg_id"],
        "repositories": repositories,
        "all_repositories_allowed": not repositories,
        "seq": result["seq"],
    }
    return {**found, "merge_constraints": result["merge_constraints"]} if "merge_constraints" in result else found


def repos_list(account: Account, wg: str) -> dict[str, Any]:
    return _repos_result(current(account, wg))


def _unchanged(account: Account, shown: dict[str, Any]) -> dict[str, Any]:
    """The answer of a change that changes nothing. It may be the repetition of a command whose save was stored and not
    published, so with stored settings it is a success only while the hub confirms their constraints as `current`."""
    kept = _confirmed_state(account, shown)
    return {**_repos_result({**shown, "merge_constraints": kept}), "changed": False}


def repos_change(account: Account, wg: str, names: list[str], allow: bool) -> dict[str, Any]:
    wanted = [repository(name) for name in names]
    if not wanted:
        raise PlatformError("invalid_argument")
    shown = current(account, wg)
    settings = dict(shown["settings"])
    repositories = list(settings["repositories"])
    for name in wanted:
        if allow and name not in repositories:
            repositories.append(name)
        if not allow and name in repositories:
            repositories.remove(name)
    if repositories == settings["repositories"]:
        return _unchanged(account, shown)
    if len(repositories) > MAX_REPOSITORIES:
        raise PlatformError("invalid_argument", reason="too_many")
    saved = save(account, wg, {**settings, "repositories": repositories}, shown["newest_ts"])
    return {**_repos_result(saved), "changed": True}


def merge_settings(settings: dict[str, Any], merge: dict[str, Any]) -> dict[str, Any]:
    """`settings` with the given merge criteria and separation (`None` values are left as they are)."""
    criteria = dict(settings.get("merge_criteria", {}))
    for name in ("passed_verdicts", "github_approvals"):
        if merge.get(name) is not None:
            if merge[name] < 0:
                raise PlatformError("invalid_argument", reason="count_invalid")
            criteria[name] = merge[name]
    if merge.get("verdict_profile") is not None:
        if PROFILE_RE.fullmatch(merge["verdict_profile"]) is None:
            raise PlatformError("invalid_argument", reason="profile_invalid")
        criteria["verdict_profile"] = merge["verdict_profile"]
    if merge.get("checks_green") is not None:
        criteria["checks_green"] = merge["checks_green"] == "true"
    out = {**settings, "merge_criteria": criteria} if criteria else dict(settings)
    if merge.get("separate_duties") is not None:
        out["separate_duties"] = merge["separate_duties"] == "true"
    if merge.get("unsigned_commits") is not None:
        out["unsigned_commits"] = merge["unsigned_commits"] == "true"
    return out


def fixed_task_settings(settings: dict[str, Any], items: list[str]) -> dict[str, Any]:
    """`settings` with each `owner/name=<task_id>` of `items` set in `fixed_tasks` (an empty task ID removes the
    repository's entry; no entry left: no `fixed_tasks`)."""
    tasks = dict(settings.get("fixed_tasks", {}))
    for item in items:
        name, separator, task = item.partition("=")
        if not separator:
            raise PlatformError("invalid_argument", reason="fixed_task_invalid")
        repo, task = repository(name), task.strip()
        if task:
            tasks[repo] = uuid_argument(task)
        else:
            tasks.pop(repo, None)
    if len(tasks) > MAX_REPOSITORIES:
        raise PlatformError("invalid_argument", reason="too_many")
    out = {key: value for key, value in settings.items() if key != "fixed_tasks"}
    return {**out, "fixed_tasks": tasks} if tasks else out


def wg_settings(
    account: Account,
    wg: str,
    patterns: list[str] | None,
    draft: str | None,
    merge: dict[str, Any] | None = None,
    *,
    fixed: list[str] | None = None,
) -> dict[str, Any]:
    shown = current(account, wg)
    wanted = {name: value for name, value in (merge or {}).items() if value is not None}
    if patterns is None and draft is None and not wanted and not fixed:
        return {**shown, "merge_constraints": constraints_state(account, wg, shown)}
    settings = merge_settings(dict(shown["settings"]), wanted)
    if fixed:
        settings = fixed_task_settings(settings, fixed)
    if patterns is not None:
        values: list[str] = []
        for pattern in (item.strip() for item in patterns):
            if not PATTERN_RE.fullmatch(pattern):
                raise PlatformError("invalid_argument", reason="pattern_invalid")
            if pattern not in values:
                values.append(pattern)
        if len(values) > MAX_PATTERNS:
            raise PlatformError("invalid_argument", reason="too_many")
        settings["protected_branches"] = values
    if draft is not None:
        settings["pr_draft_default"] = draft == "true"
    return save(account, wg, settings, shown["newest_ts"])


def wg_rename(account: Account, wg: str, name: str) -> dict[str, Any]:
    """A new `wg.profile` event of the org scope (admins; twin of `renameWorkgroup`)."""
    org = _place(account, wg)
    text = display_name(name)
    log = account.org_log(org)
    if not log.state.is_admin(account.user_id):
        raise PlatformError("not_admin")
    event = seal(account, org, (ORG, org), "wg.profile", {"name": text}, wg=wg)
    return {"org_id": org, "wg_id": wg, "name": text, "seq": post_event(account, event)}


# --- commands ---


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return repos_list(account, args.wg)


def _change(allow: bool) -> Any:
    def work(account: Account, args: Any, context: Context) -> dict[str, Any]:
        return repos_change(account, args.wg, args.repo, allow)

    return work


def _settings(account: Account, args: Any, context: Context) -> dict[str, Any]:
    merge = {
        "passed_verdicts": args.merge_verdicts,
        "verdict_profile": args.merge_verdict_profile,
        "checks_green": args.merge_checks_green,
        "github_approvals": args.merge_approvals,
        "separate_duties": args.separate_duties,
        "unsigned_commits": args.unsigned_commits,
    }
    if args.step is not None:
        given = (args.protected_branch, args.pr_draft_default, args.fixed_task, *merge.values())
        if any(value is not None for value in given):
            raise PlatformError("invalid_argument", reason="publish_options")
        return publish_again(account, args.wg)
    return wg_settings(account, args.wg, args.protected_branch, args.pr_draft_default, merge, fixed=args.fixed_task)


def _rename(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return wg_rename(account, args.wg, args.name)


# `repos allow` and `repos disallow`: example and search words.
REPO_DOCS = {
    "allow": (
        "agent-platform repos allow --wg <wg_id> --repo owner/name",
        "erlauben freigeben hinzufügen repository permit add",
    ),
    "disallow": (
        "agent-platform repos disallow --wg <wg_id> --repo owner/name",
        "verbieten sperren entfernen repository block deny remove",
    ),
}


def register(tree: Tree) -> None:
    group = tree.group("repos", "the repository allow-list of a workgroup (empty: every repository)")
    sub = tree.command(
        group,
        "list",
        _list,
        "the allowed repositories",
        example="agent-platform repos list --wg <wg_id>",
        words="erlaubte repositories freigabeliste allowed allowlist",
        then="agent-platform repos allow --wg <wg_id> --repo owner/name",
        trim="first",
    )
    sub.add_argument("--wg", required=True)
    for name, allow, text in (("allow", True, "add repositories"), ("disallow", False, "remove repositories")):
        example, words = REPO_DOCS[name]
        sub = tree.command(group, name, _change(allow), text, writes=True, example=example, words=words)
        sub.add_argument("--wg", required=True)
        sub.add_argument("--repo", action="append", default=[], help="owner/name, repeatable")
    group = tree.group("wg", "workgroups")
    sub = tree.command(
        group,
        "settings",
        _settings,
        "show or set the workgroup settings, or publish their merge constraints to the hub again",
        writes=True,
        example="agent-platform wg settings --wg <wg_id> [--protected-branch main] [--pr-draft-default true]",
        words="geschützt zweig entwurf einstellungen arbeitsgruppe protected branch draft configure publish",
    )
    sub.add_argument(
        "step",
        nargs="?",
        choices=["publish"],
        help="publish: send the merge constraints of the newest settings to the hub again, without a new save (after"
        " `constraints_unpublished`, or while `merge_constraints` is not `current`); takes only --wg",
    )
    sub.add_argument("--wg", required=True)
    sub.add_argument("--protected-branch", action="append", help="branch or pattern, repeatable (replaces the list)")
    sub.add_argument("--pr-draft-default", choices=["true", "false"])
    sub.add_argument("--merge-verdicts", type=int, help="passed verdicts of review sessions a merge needs (0: none)")
    sub.add_argument("--merge-verdict-profile", help="the profile those sessions must have (default review)")
    sub.add_argument("--merge-checks-green", choices=["true", "false"])
    sub.add_argument("--merge-approvals", type=int, help="approving GitHub reviews a merge needs (0: none)")
    sub.add_argument("--separate-duties", choices=["true", "false"])
    sub.add_argument("--unsigned-commits", choices=["true", "false"], help="allow signing none on request (FIX-03)")
    sub.add_argument(
        "--fixed-task",
        action="append",
        help="owner/name=<task_id>: the repository's fixed task (CI-04), repeatable; owner/name= removes it",
    )
    sub = tree.command(
        group,
        "rename",
        _rename,
        "rename a workgroup (admins)",
        writes=True,
        example='agent-platform wg rename --wg <wg_id> --name "Research"',
        words="umbenennen arbeitsgruppe name",
    )
    sub.add_argument("--wg", required=True)
    sub.add_argument("--name", required=True)
