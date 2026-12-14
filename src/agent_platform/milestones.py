"""Milestones in the agent tool (ADR-1049 sections 2, 5, 7, 10 and 11; twin of the web pages `/o/:org/milestones…`):
`milestone create|list|show|edit|close|link-pr|unlink-pr|link-task|unlink-task` and `milestone item add|done|remove`.

A milestone is a dated goal of an organization (optionally of one workgroup) with a responsible member; the pull
requests linked to it and its checklist decide whether it is reached, its tasks are the work that leads there. The hub
holds IDs, times, codes and counts and computes the state with its one function (`state`, `reasons`, `figures`); the
tool prints them as the hub serves them and computes no state (KONZEPT E-58).

- **The switch.** Every command asks the hub first (`features.milestones` of the signed `GET /v1/config`, as
  `agent_platform.deviceretire` asks for its feature): while it is not true the command ends as `hub_refused` with
  `reason` `milestones_off`, before any other request.
- **The organization.** `--org` may be left out when the user is a member of one organization only (several:
  `org_ambiguous` naming them); `create --wg` and `list --wg` take the organization of the workgroup.
- **Sealed names.** The title and goal are the sealed `milestone.profile` (`ref` the milestone, in the organization's
  scope for a milestone of the organization, else in its workgroup's), the text of a checklist item the sealed
  `milestone.item` (`ref` the item, in the milestone's scope). The tool seals them with the user's keys and sends them
  with the hub route that takes them; it opens the newest event of each `ref` the hub serves (`profiles`,
  `item_texts`) with the reader (`eventio.open_item`). An opened text says how it was read: `available`, `locked` (a
  key the user does not hold), `none` (no event) or `unverified` (an event that does not verify, names another object
  or kind, or whose body does not fit the contract); its text is then null.
- **Pull requests.** A pull request of a milestone is a link row of `hub.pr_link` (`wg_id`, `epoch`, `tag`); the tool
  opens its repository and number with `agent_platform.pulls.open_row` (`details` as `pr list` names it, `missing` when
  the link row is gone). `link-pr <owner>/<name>#<n>` looks the link row up with `pulls.lookup` in the milestone's
  workgroup, for a milestone of the organization in every workgroup of it the user reads (`--wg` chooses one): none is
  `pr_not_linked` (link it to a task first, `pr link --task`), links in several workgroups are `invalid_argument` with
  `reason` `ambiguous` and the workgroups (`wgs`) unless `--wg` names one. A pull request the milestone holds already
  under another link row is refused (`pr_in_milestone`, with that row's `link_id`): the hub cannot compare repository
  and number, the tool compares the opened links. `unlink-pr` ends every live row of the milestone that opens to the
  pull request (`not_in_milestone` without one).
- **Refusals of the hub.** `409 conflict` with `detail.reason` `milestone_ended` is `hub_refused` with `reason`
  `milestone_ended`; a `400 request_invalid` at one pointer of a milestone field is `hub_refused` with `reason`
  `milestone_field` and the `field` (`target`, `time` - a local time the clock skips -, `tz`, `responsible`, `wg`,
  `task`); every other refusal comes as it is (`forbidden`, `not_found`, `quota_exceeded`, `id_conflict`). The tool
  checks the fields before the hub is asked (`invalid_argument` with `reason` `milestone_field` and the `field`).
- **The target.** `--target YYYY-MM-DD` (1900-2999), an optional `--time HH:MM` (without one: the end of the day) and
  the zone `--tz` (`UTC` or a region's zone, `querydays.zone_of`); `create` takes the machine's zone by default
  (`querydays.machine_zone`), `edit` keeps the stored zone, day and time unless they are given (`--no-time` clears the
  time).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlencode

from agent_platform import pulls, querydays, weblinks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, rows_of, seal, uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import ORG, WG

FEATURE = "milestones"
CONFIG = "/v1/config"
SWITCHED_OFF = "milestones_off"
ENDED = "milestone_ended"
FIELD = "milestone_field"
PROFILE_KIND = "milestone.profile"
ITEM_KIND = "milestone.item"
STATES = ("open", "at_risk", "overdue", "reached", "cancelled")
LISTS = ("open", "ended")
TITLE_RE = re.compile(r"[^\r\n]{1,120}")
GOAL_MAX = 500
TEXT_MAX = 300
TIME_RE = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
PAGE = 50
PAGES = 20
"""`list` reads pages of `PAGE` (the hub's most) and at most `PAGES` of them: the 500 open milestones of an
organization (ADR-1049 section 1) and as many ended ones."""
POINTERS = {
    "/target/day": "target",
    "/target/time": "time",
    "/target/zone": "tz",
    "/responsible_id": "responsible",
    "/wg_id": "wg",
    "/task_id": "task",
}
"""The fields of the hub's pointers of a refused milestone request (ADR-1049 section 7)."""
Opened = tuple[str, dict[str, Any] | None]
"""How a sealed text was read (module docstring) and its body when `available`."""


# --- the switch, the organization, the hub ---


def enabled(account: Account) -> bool:
    """Whether the hub has milestones switched on: `features.milestones` of its signed `GET /v1/config` is true.
    Anything else - false, no `features`, another value - is off; a failure of the request stays what it is."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


Work = Callable[[Account, Any, Context], dict[str, Any]]


def command(work: Work) -> Work:
    """A command's work that asks the switch once, before any other request of it."""

    def run(account: Account, args: Any, context: Context) -> dict[str, Any]:
        if not enabled(account):
            raise PlatformError("hub_refused", reason=SWITCHED_OFF)
        return work(account, args, context)

    return run


def org_of(account: Account, org: str | None) -> str:
    """`--org`, else the user's only organization (`no_org`; several: `org_ambiguous` naming them)."""
    if org is not None:
        return uuid_argument(org)
    candidates = [str(item.get("org_id")) for item in account.me().get("orgs", []) if isinstance(item, dict)]
    if not candidates:
        raise PlatformError("no_org")
    if len(candidates) > 1:
        raise PlatformError("invalid_argument", reason="org_ambiguous", orgs=candidates)
    return candidates[0]


def refusal(error: PlatformError) -> PlatformError:
    """A refusal of the hub in the tool's words (module docstring), else as it came."""
    code, detail = error.fields.get("hub_error"), error.detail
    pointers = detail.get("pointers")
    if code == "conflict" and detail.get("reason") == ENDED:
        return PlatformError("hub_refused", hub_error=code, status=error.fields.get("status"), reason=ENDED)
    if code == "request_invalid" and isinstance(pointers, list) and len(pointers) == 1 and pointers[0] in POINTERS:
        field = POINTERS[pointers[0]]
        return PlatformError(
            "hub_refused", hub_error=code, status=error.fields.get("status"), reason=FIELD, field=field
        )
    return error


def call(account: Account, method: str, path: str, body: object | None = None) -> dict[str, Any]:
    """One request to a milestone route, its refusal in the tool's words (`refusal`)."""
    try:
        return account.call(method, path, body)
    except PlatformError as error:
        raise refusal(error) from None


def base(org: str, milestone: str | None = None) -> str:
    path = f"/v1/orgs/{segment(org)}/milestones"
    return path if milestone is None else f"{path}/{segment(uuid_argument(milestone))}"


def _field(name: str) -> PlatformError:
    return PlatformError("invalid_argument", reason=FIELD, field=name)


# --- sealed texts ---


def profile_fits(body: object) -> bool:
    """The body of `milestone.profile` (`body_milestone_profile`): a title of 1-120 characters on one line, a goal of
    1-500 characters."""
    return (
        isinstance(body, dict)
        and set(body) == {"title", "goal"}
        and isinstance(body["title"], str)
        and TITLE_RE.fullmatch(body["title"]) is not None
        and isinstance(body["goal"], str)
        and 1 <= len(body["goal"]) <= GOAL_MAX
    )


def item_fits(body: object) -> bool:
    """The body of `milestone.item` (`body_milestone_item`): a text of 1-300 characters."""
    return (
        isinstance(body, dict)
        and set(body) == {"text"}
        and isinstance(body["text"], str)
        and 1 <= len(body["text"]) <= TEXT_MAX
    )


def scope_of(org: str, milestone: dict[str, Any]) -> tuple[str, str]:
    """The scope of a milestone's sealed events: its workgroup, else its organization."""
    wg = milestone["wg_id"]
    return (ORG, org) if wg is None else (WG, str(wg))


def opened(
    account: Account,
    org: str,
    scope: tuple[str, str],
    *,
    kind: str,
    ref: str,
    stored: object,
    fits: Callable[[object], bool],
) -> Opened:
    """How the newest stored event of `ref` reads (module docstring) and its body."""
    if stored is None:
        return "none", None
    event = open_item(account, org, scope, stored) if isinstance(stored, dict) else None
    if event is None or event["kind"] != kind or event["ref"] != ref:
        return "unverified", None
    if event.get("locked") is True:
        return "locked", None
    body = event.get("body")
    return ("available", body) if fits(body) else ("unverified", None)


def checked(value: object, org: str) -> dict[str, Any]:
    """The hub's `milestone` object of the organization (`response_invalid` when it does not have its form)."""
    if not (
        isinstance(value, dict)
        and isinstance(value.get("id"), str)
        and is_uuid7(value["id"])
        and value.get("org_id") == org
        and (value.get("wg_id") is None or isinstance(value.get("wg_id"), str))
        and value.get("state") in STATES
        and isinstance(value.get("target"), dict)
        and isinstance(value.get("figures"), dict)
        and isinstance(value.get("reasons"), list)
    ):
        raise unverified("response_invalid")
    return dict(value)


def with_profile(account: Account, org: str, milestone: dict[str, Any], stored: object) -> dict[str, Any]:
    """The milestone with its opened `title`, `goal` and how they read (`profile`)."""
    ref = str(milestone["id"])
    scope = scope_of(org, milestone)
    how, body = opened(account, org, scope, kind=PROFILE_KIND, ref=ref, stored=stored, fits=profile_fits)
    title, goal = (body["title"], body["goal"]) if body is not None else (None, None)
    return {**milestone, "title": title, "goal": goal, "profile": how}


def _profiles(answer: dict[str, Any]) -> dict[str, Any]:
    found = answer.get("profiles")
    if not isinstance(found, dict):
        raise unverified("response_invalid")
    return found


# --- reads ---


def read(account: Account, org: str, milestone: str) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/milestones/{milestone}`: the milestone and its lists as the hub serves them, checked."""
    answer = call(account, "GET", base(org, milestone))
    found = checked(answer.get("milestone"), org)
    if found["id"] != milestone:
        raise unverified("response_invalid")
    texts = answer.get("item_texts")
    if not isinstance(texts, dict) or not isinstance(answer.get("hidden"), dict):
        raise unverified("response_invalid")
    return {
        "milestone": found,
        "prs": rows_of(answer, "prs"),
        "tasks": rows_of(answer, "tasks"),
        "items": rows_of(answer, "items"),
        "hidden": answer["hidden"],
        "missing": answer.get("missing"),
        "profiles": _profiles(answer),
        "item_texts": texts,
    }


def open_pr(account: Account, org: str, row: dict[str, Any]) -> dict[str, Any]:
    """A pull request of the milestone with its repository and number opened from its link row (`pulls.open_row`):
    `details` `available`, `locked`, `unavailable` (`pr list`), `missing` (the link row is gone) or `unverified`."""
    shown = {key: row.get(key) for key in ("id", "wg_id", "epoch", "tag", "task_id", "state", "added_at", "added_by")}
    shown = weblinks.beside(shown, weblinks.linked(account, org, row))  # the task's page (`agent_platform.weblinks`)
    shown |= {"session_id": row.get("session_id"), "repo": None, "number": None}
    link = row.get("link")
    if link is None:
        return {**shown, "outcome": None, "details": "missing"}
    item = None
    if isinstance(link, dict) and isinstance(row.get("wg_id"), str):
        item = pulls.open_row(org, row["wg_id"], row.get("epoch"), row.get("tag"), link, ring=account.keys(org))
    if item is None:
        return {**shown, "outcome": None, "details": "unverified"}
    return {
        **shown,
        "repo": item["repo"],
        "number": item["number"],
        "outcome": item["outcome"],
        "details": item["details"],
    }


def open_items(
    account: Account, org: str, scope: tuple[str, str], rows: list[dict[str, Any]], texts: dict[str, Any]
) -> list[dict[str, Any]]:
    """The checklist items with their opened `text` and how it reads (`text_state`)."""
    found = []
    for row in rows:
        ref = str(row.get("id"))
        how, body = opened(account, org, scope, kind=ITEM_KIND, ref=ref, stored=texts.get(ref), fits=item_fits)
        found.append({**row, "text": None if body is None else body["text"], "text_state": how})
    return found


def milestone_show(account: Account, org: str | None, milestone: str) -> dict[str, Any]:
    """`milestone show`: the milestone with title and goal, its pull requests (repository and number opened), tasks,
    checklist items (texts opened), what the user cannot read (`hidden`) and what is missing (`missing`)."""
    place = org_of(account, org)
    found = read(account, place, milestone)
    shown = with_profile(account, place, found["milestone"], found["profiles"].get(milestone))
    scope = scope_of(place, shown)
    return {
        "org_id": place,
        "milestone": shown,
        "prs": [open_pr(account, place, row) for row in found["prs"]],
        "tasks": [_linked(account, place, row) for row in found["tasks"]],
        "items": open_items(account, place, scope, found["items"], found["item_texts"]),
        "hidden": found["hidden"],
        "missing": found["missing"],
    }


def milestone_list(account: Account, org: str | None, wg: str | None, state: str, task: str | None) -> dict[str, Any]:
    """`milestone list`: the open milestones by target (or, `--state ended`, the ended ones, newest change first) of
    the organization the user reads, of one workgroup (`--wg`) or those a task belongs to (`--task`), with title and
    goal, and the hub's `counts` of the open ones."""
    place = org_of(account, org) if org is not None or wg is None else find_org(account, uuid_argument(wg))
    query = {
        "state": state,
        **({"wg": uuid_argument(wg)} if wg else {}),
        **({"task": uuid_argument(task)} if task else {}),
    }
    found: list[dict[str, Any]] = []
    counts: object = None
    cursor: str | None = None
    complete = False
    for _page in range(PAGES):
        params = urlencode({**query, "limit": PAGE, **({"cursor": cursor} if cursor else {})})
        answer = call(account, "GET", f"{base(place)}?{params}")
        stored = _profiles(answer)
        counts = answer.get("counts") if counts is None else counts
        for row in rows_of(answer, "items"):
            item = checked(row, place)
            found.append(with_profile(account, place, item, stored.get(item["id"])))
        following = answer.get("next_cursor")
        if not isinstance(following, str) or not following or following == cursor:
            complete = True
            break
        cursor = following
    if not isinstance(counts, dict):
        raise unverified("response_invalid")
    return {"org_id": place, "state": state, "counts": counts, "milestones": found, "complete": complete}


# --- writes ---


def checked_title(text: str) -> str:
    if TITLE_RE.fullmatch(text) is None or _halves(text):
        raise _field("title")
    return text


def checked_goal(text: str) -> str:
    if not 1 <= len(text) <= GOAL_MAX or _halves(text):
        raise _field("goal")
    return text


def _halves(text: str) -> bool:
    """Half of a surrogate pair: no character an event can be sealed with."""
    return any("\ud800" <= char <= "\udfff" for char in text)


def target_of(day: str, at: str | None, zone: str) -> dict[str, Any]:
    """The target of a request, checked as the hub checks it (module docstring)."""
    if querydays.parse_day(day) is None:
        raise _field("target")
    if at is not None and TIME_RE.fullmatch(at) is None:
        raise _field("time")
    if querydays.zone_of(zone) is None:
        raise _field("tz")
    return {"day": day, **({"time": at} if at is not None else {}), "zone": zone}


def person_of(account: Account, value: str) -> str:
    """`--responsible`: a user ID, or `me`."""
    return account.user_id if value == "me" else uuid_argument(value)


def _sealed(
    account: Account, org: str, scope: tuple[str, str], kind: str, body: dict[str, Any], *, ref: str
) -> dict[str, object]:
    extra = {"wg": scope[1]} if scope[0] == WG else {}
    return seal(account, org, scope, kind, body, ref=ref, **extra)


def _answered(account: Account, org: str, answer: dict[str, Any], profile: dict[str, Any] | None) -> dict[str, Any]:
    """The milestone of a write's answer, with the title and goal the command knows (`profile`) or none."""
    found = checked(answer.get("milestone"), org)
    if profile is None:
        return found
    return {**found, "title": profile["title"], "goal": profile["goal"], "profile": "available"}


def milestone_create(
    account: Account,
    place: tuple[str | None, str | None],
    text: tuple[str, str],
    when: tuple[str, str | None, str | None],
    responsible: str,
) -> dict[str, Any]:
    """`milestone create`: a milestone of the organization (or, `--wg`, of a workgroup) with its sealed title and goal,
    its target and its responsible member."""
    org_given, wg = place
    body = {"title": checked_title(text[0]), "goal": checked_goal(text[1])}
    day, at, tz = when
    target = target_of(day, at, querydays.machine_zone() if tz is None else tz)
    person = person_of(account, responsible)
    org = find_org(account, uuid_argument(wg)) if wg is not None else org_of(account, org_given)
    milestone = uuid7()
    scope = (ORG, org) if wg is None else (WG, wg)
    event = _sealed(account, org, scope, PROFILE_KIND, body, ref=milestone)
    request = {
        "id": milestone,
        **({"wg_id": wg} if wg else {}),
        "responsible_id": person,
        "target": target,
        "event": event,
    }
    answer = call(account, "POST", base(org), request)
    return {"org_id": org, "milestone": _answered(account, org, answer, body)}


def milestone_edit(account: Account, org: str | None, milestone: str, changes: dict[str, Any]) -> dict[str, Any]:
    """`milestone edit`: a new title or goal (a new sealed profile; the other one is kept from the opened one), a new
    target (what is not given is kept, `--no-time` clears the time) or a new responsible member. A change of only one
    of title and goal needs the other one opened (`profile_locked` otherwise)."""
    place = org_of(account, org)
    found = read(account, place, milestone)
    current = with_profile(account, place, found["milestone"], found["profiles"].get(milestone))
    request: dict[str, Any] = {}
    profile: dict[str, Any] | None = None
    if changes["title"] is not None or changes["goal"] is not None:
        title = current["title"] if changes["title"] is None else checked_title(changes["title"])
        goal = current["goal"] if changes["goal"] is None else checked_goal(changes["goal"])
        if title is None or goal is None:
            raise PlatformError("invalid_argument", reason="profile_locked")
        profile = {"title": title, "goal": goal}
        request["event"] = _sealed(account, place, scope_of(place, current), PROFILE_KIND, profile, ref=milestone)
    if any(changes[key] is not None for key in ("target", "time", "tz")) or changes["no_time"]:
        stored = current["target"]
        at = None if changes["no_time"] else changes["time"] or stored.get("time")
        request["target"] = target_of(
            changes["target"] or str(stored.get("day")), at, changes["tz"] or str(stored.get("zone"))
        )
    if changes["responsible"] is not None:
        request["responsible_id"] = person_of(account, changes["responsible"])
    if not request:
        raise PlatformError("invalid_argument", reason="nothing_to_change")
    answer = call(account, "PUT", base(place, milestone), request)
    kept = profile or {"title": current["title"], "goal": current["goal"]}
    shown = _answered(account, place, answer, None)
    return {"org_id": place, "milestone": {**shown, **kept, "profile": "available" if profile else current["profile"]}}


def milestone_close(account: Account, org: str | None, milestone: str) -> dict[str, Any]:
    """`milestone close`: cancel a milestone that is neither reached nor cancelled (`milestone_ended` otherwise)."""
    place = org_of(account, org)
    answer = call(account, "POST", base(place, milestone) + "/cancel", {})
    return {"org_id": place, "milestone": _answered(account, place, answer, None)}


def _workgroups(account: Account, org: str, milestone: dict[str, Any], wg: str | None) -> list[str]:
    """Where `link-pr` looks: the milestone's workgroup, else `--wg` or every workgroup of the organization the user
    reads."""
    own = milestone["wg_id"]
    if own is not None:
        if wg is not None and wg != own:
            raise _field("wg")
        return [str(own)]
    if wg is not None:
        return [uuid_argument(wg)]
    state = account.org_log(org).state
    return [found for found in sorted(state.workgroups) if state.can_read(account.user_id, WG, found)]


def _chosen(links: list[dict[str, Any]]) -> dict[str, Any]:
    """The link row of the pull request: none `pr_not_linked`, links in several workgroups `ambiguous` (`wgs`); of
    several rows of one workgroup (epochs) the newest."""
    if not links:
        raise PlatformError("pr_not_linked")
    wgs = sorted({str(link["wg_id"]) for link in links})
    if len(wgs) > 1:
        raise PlatformError("invalid_argument", reason="ambiguous", wgs=wgs)
    return max(links, key=lambda link: int(link["epoch"]))


def _same(row: dict[str, Any], link: dict[str, Any]) -> bool:
    return (row.get("wg_id"), row.get("epoch"), row.get("tag")) == (link["wg_id"], link["epoch"], link["tag"])


def _matching(rows: Iterable[dict[str, Any]], pull: pulls.Pull) -> list[dict[str, Any]]:
    """The opened pull requests of the milestone that are `pull` (repository and number as GitHub compares them)."""
    return [
        row
        for row in rows
        if row["repo"] is not None and pulls.key_of(str(row["repo"]), int(row["number"])) == pulls.key_of(*pull)
    ]


def link_pr(account: Account, org: str | None, milestone: str, ref: str, wg: str | None) -> dict[str, Any]:
    """`milestone link-pr` (module docstring)."""
    pull = pulls.parse_ref(ref)
    place = org_of(account, org)
    found = read(account, place, milestone)
    links = [
        link
        for where in _workgroups(account, place, found["milestone"], wg)
        for link in pulls.lookup(account, pull, where)
    ]
    link = _chosen(links)
    held = [row for row in found["prs"] if not _same(row, link)]
    twins = _matching((open_pr(account, place, row) for row in held), pull)
    if twins:
        raise PlatformError("invalid_argument", reason="pr_in_milestone", link_id=str(twins[0]["id"]))
    body = {"wg_id": link["wg_id"], "epoch": link["epoch"], "tag": link["tag"]}
    answer = call(account, "POST", base(place, milestone) + "/prs", body)
    pr = answer.get("pr")
    if not isinstance(pr, dict) or not _same(pr, link):
        raise unverified("response_invalid")
    return {
        "org_id": place,
        "created": answer.get("created") is True,
        "pr": open_pr(account, place, pr),
        "milestone": _answered(account, place, answer, None),
    }


def unlink_pr(account: Account, org: str | None, milestone: str, ref: str) -> dict[str, Any]:
    """`milestone unlink-pr`: end every live row of the milestone that opens to the pull request."""
    pull = pulls.parse_ref(ref)
    place = org_of(account, org)
    found = read(account, place, milestone)
    rows = _matching((open_pr(account, place, row) for row in found["prs"]), pull)
    if not rows:
        raise PlatformError("not_found", reason="not_in_milestone")
    answer: dict[str, Any] = {}
    for row in rows:
        answer = call(account, "POST", f"{base(place, milestone)}/prs/{segment(str(row['id']))}/end", {})
    return {"org_id": place, "unlinked": rows, "milestone": _answered(account, place, answer, None)}


def link_task(account: Account, org: str | None, milestone: str, task: str) -> dict[str, Any]:
    """`milestone link-task`: a task of the milestone (the same live link again: `created` false)."""
    place = org_of(account, org)
    answer = call(account, "POST", base(place, milestone) + "/tasks", {"task_id": uuid_argument(task)})
    linked = answer.get("task")
    if not isinstance(linked, dict) or linked.get("task_id") != task:
        raise unverified("response_invalid")
    return {
        "org_id": place,
        "created": answer.get("created") is True,
        "task": _linked(account, place, linked),
        "milestone": _answered(account, place, answer, None),
    }


def unlink_task(account: Account, org: str | None, milestone: str, task: str) -> dict[str, Any]:
    """`milestone unlink-task`: end the task's live link (`not_in_milestone` without one)."""
    place = org_of(account, org)
    wanted = uuid_argument(task)
    found = read(account, place, milestone)
    rows = [row for row in found["tasks"] if row.get("task_id") == wanted]
    if not rows:
        raise PlatformError("not_found", reason="not_in_milestone")
    answer = call(account, "POST", f"{base(place, milestone)}/tasks/{segment(str(rows[0].get('id')))}/end", {})
    unlinked = answer.get("task")
    shown = _linked(account, place, unlinked) if isinstance(unlinked, dict) else unlinked
    return {"org_id": place, "unlinked": shown, "milestone": _answered(account, place, answer, None)}


def _linked(account: Account, org: str, row: dict[str, Any]) -> dict[str, Any]:
    """A task row of the milestone with the link of the task's page `url` after its `task_id`
    (`agent_platform.weblinks`)."""
    return weblinks.beside(row, weblinks.linked(account, org, row))


def item_add(account: Account, org: str | None, milestone: str, text: str) -> dict[str, Any]:
    """`milestone item add`: a checklist item with its sealed text, at the end of the list."""
    if not 1 <= len(text) <= TEXT_MAX or _halves(text):
        raise _field("text")
    place = org_of(account, org)
    found = read(account, place, milestone)
    item = uuid7()
    event = _sealed(account, place, scope_of(place, found["milestone"]), ITEM_KIND, {"text": text}, ref=item)
    answer = call(account, "POST", base(place, milestone) + "/items", {"id": item, "event": event})
    added = answer.get("item")
    if not isinstance(added, dict) or added.get("id") != item:
        raise unverified("response_invalid")
    return {"org_id": place, "item": {**added, "text": text}, "milestone": _answered(account, place, answer, None)}


def item_done(account: Account, org: str | None, milestone: str, item: str, done: bool) -> dict[str, Any]:
    """`milestone item done`: tick an item, or (`--undo`) take the tick back."""
    place = org_of(account, org)
    path = f"{base(place, milestone)}/items/{segment(uuid_argument(item))}/done"
    answer = call(account, "PUT", path, {"done": done})
    return {"org_id": place, "item": answer.get("item"), "milestone": _answered(account, place, answer, None)}


def item_remove(account: Account, org: str | None, milestone: str, item: str) -> dict[str, Any]:
    """`milestone item remove`: end an item (its row stays at the hub)."""
    place = org_of(account, org)
    answer = call(account, "POST", f"{base(place, milestone)}/items/{segment(uuid_argument(item))}/end", {})
    return {"org_id": place, "item": answer.get("item"), "milestone": _answered(account, place, answer, None)}


# --- commands ---


def _create(account: Account, args: Any, context: Context) -> dict[str, Any]:
    when = (args.target, args.time, args.tz)
    return milestone_create(account, (args.org, args.wg), (args.title, args.goal), when, args.responsible)


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return milestone_list(account, args.org, args.wg, args.state, args.task)


def _show(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return milestone_show(account, args.org, args.milestone)


def _edit(account: Account, args: Any, context: Context) -> dict[str, Any]:
    names = ("title", "goal", "target", "time", "no_time", "tz", "responsible")
    return milestone_edit(account, args.org, args.milestone, {name: getattr(args, name) for name in names})


def _close(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return milestone_close(account, args.org, args.milestone)


def _link_pr(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return link_pr(account, args.org, args.milestone, args.pull, args.wg)


def _unlink_pr(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return unlink_pr(account, args.org, args.milestone, args.pull)


def _link_task(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return link_task(account, args.org, args.milestone, args.task)


def _unlink_task(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return unlink_task(account, args.org, args.milestone, args.task)


def _item_add(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return item_add(account, args.org, args.milestone, args.text)


def _item_done(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return item_done(account, args.org, args.milestone, args.item, not args.undo)


def _item_remove(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return item_remove(account, args.org, args.milestone, args.item)


WORDS = "milestone meilenstein ziel termin stichtag frist deadline goal target due"
ORG_HELP = "the organization (may be left out when the user is a member of one organization only)"
MILESTONE_HELP = "the milestone ID (`milestone list`)"


def _common(sub: Any, milestone: bool = True) -> None:
    sub.add_argument("--org", help=ORG_HELP)
    if milestone:
        sub.add_argument("--milestone", required=True, help=MILESTONE_HELP)


def register(tree: Tree) -> None:
    group = tree.group(
        "milestone", "milestones: a dated goal that linked pull requests and a checklist decide (ADR-1049)"
    )
    _register_milestone(tree, group)
    _register_links(tree, group)
    _register_items(tree, group)


def _register_milestone(tree: Tree, group: Any) -> None:
    sub = tree.command(
        group,
        "create",
        command(_create),
        "create a milestone of the organization (or of a workgroup) with title, goal, target and responsible member",
        writes=True,
        example='agent-platform milestone create --org <org_id> --title "<title>" --goal "<goal>" --target'
        " <YYYY-MM-DD> --responsible me",
        words=f"meilenstein anlegen {WORDS} anlegen erstellen neu create new plan",
        then="agent-platform milestone link-pr <owner>/<name>#<n> --milestone <milestone_id>",
    )
    _common(sub, milestone=False)
    sub.add_argument("--wg", help="a milestone of this workgroup (default: of the organization)")
    sub.add_argument("--title", required=True, help="one line, 1-120 characters (sealed)")
    sub.add_argument("--goal", required=True, help="1-500 characters (sealed)")
    sub.add_argument("--target", required=True, help="the target day YYYY-MM-DD")
    sub.add_argument("--time", help="the local time HH:MM on the target day (default: the end of the day)")
    sub.add_argument("--tz", help="the zone of the target: UTC or a region's zone (default: this machine's)")
    sub.add_argument("--responsible", required=True, help="the responsible member's user ID, or me")
    sub = tree.command(
        group,
        "list",
        command(_list),
        "the open milestones by target with state, reasons and figures (or the ended ones), and the open counts",
        example="agent-platform milestone list --org <org_id>",
        words=f"meilensteine übersicht {WORDS} liste offen gefährdet überfällig list overview at risk overdue ended",
        then="agent-platform milestone show --milestone <milestone_id>",
        trim="first",
    )
    _common(sub, milestone=False)
    sub.add_argument("--wg", help="only the milestones of this workgroup")
    sub.add_argument("--task", help="only the milestones the task (or one of its pull requests) belongs to")
    sub.add_argument("--state", choices=LISTS, default="open", help="open (default) or ended")
    sub = tree.command(
        group,
        "show",
        command(_show),
        "a milestone: state with reasons, target, its pull requests, tasks and checklist, and what is missing",
        example="agent-platform milestone show --milestone <milestone_id>",
        words=f"meilenstein ansehen {WORDS} ansehen details fehlt checkliste show detail missing checklist",
        then="agent-platform milestone item done --milestone <milestone_id> --item <item_id>",
    )
    _common(sub)
    sub = tree.command(
        group,
        "edit",
        command(_edit),
        "change title, goal, target or responsible member of a milestone (managers)",
        writes=True,
        example="agent-platform milestone edit --milestone <milestone_id> --target <YYYY-MM-DD>",
        words=f"meilenstein verschieben {WORDS} ändern bearbeiten verschieben edit change move rename",
        then="agent-platform milestone show --milestone <milestone_id>",
    )
    _common(sub)
    sub.add_argument("--title", help="a new title, one line of 1-120 characters")
    sub.add_argument("--goal", help="a new goal, 1-500 characters")
    sub.add_argument("--target", help="a new target day YYYY-MM-DD")
    times = sub.add_mutually_exclusive_group()
    times.add_argument("--time", help="a new local time HH:MM")
    times.add_argument("--no-time", action="store_true", help="no time: the end of the target day")
    sub.add_argument("--tz", help="a new zone of the target: UTC or a region's zone")
    sub.add_argument("--responsible", help="a new responsible member's user ID, or me")
    sub = tree.command(
        group,
        "close",
        command(_close),
        "cancel a milestone that is not reached (managers; it stays readable in the ended list)",
        writes=True,
        example="agent-platform milestone close --milestone <milestone_id>",
        words=f"meilenstein absagen {WORDS} schliessen abbrechen absagen close cancel drop",
        then="agent-platform milestone list --state ended",
    )
    _common(sub)


def _register_links(tree: Tree, group: Any) -> None:
    sub = tree.command(
        group,
        "link-pr",
        command(_link_pr),
        "add a pull request that is linked to a task to a milestone (its merge decides the milestone)",
        writes=True,
        example="agent-platform milestone link-pr <owner>/<name>#<n> --milestone <milestone_id>",
        words=f"meilenstein-pullrequest verknüpfen {WORDS} pullrequest verknüpfen zuordnen link pull request add",
        then="agent-platform milestone show --milestone <milestone_id>",
    )
    sub.add_argument("pull", help=pulls.PULL_HELP)
    _common(sub)
    sub.add_argument("--wg", help="the workgroup of the pull request's link (needed when it is linked in several)")
    sub = tree.command(
        group,
        "unlink-pr",
        command(_unlink_pr),
        "take a pull request out of a milestone (its link to the task stays)",
        writes=True,
        example="agent-platform milestone unlink-pr <owner>/<name>#<n> --milestone <milestone_id>",
        words=f"meilenstein-pullrequest herausnehmen {WORDS} pullrequest entfernen lösen unlink remove pull request",
    )
    sub.add_argument("pull", help=pulls.PULL_HELP)
    _common(sub)
    sub = tree.command(
        group,
        "link-task",
        command(_link_task),
        "add a task to a milestone: the work that leads to it",
        writes=True,
        example="agent-platform milestone link-task --milestone <milestone_id> --task <task_id>",
        words=f"meilenstein-aufgabe verknüpfen {WORDS} aufgabe verknüpfen zuordnen link task add work",
        then="agent-platform milestone show --milestone <milestone_id>",
    )
    _common(sub)
    sub.add_argument("--task", required=True, help="the task ID")
    sub = tree.command(
        group,
        "unlink-task",
        command(_unlink_task),
        "take a task out of a milestone",
        writes=True,
        example="agent-platform milestone unlink-task --milestone <milestone_id> --task <task_id>",
        words=f"meilenstein-aufgabe herausnehmen {WORDS} aufgabe entfernen lösen unlink remove task",
    )
    _common(sub)
    sub.add_argument("--task", required=True, help="the task ID")


def _register_items(tree: Tree, group: Any) -> None:
    items = tree.group("item", "the checklist of a milestone: steps without a pull request", group)
    sub = tree.command(
        items,
        "add",
        command(_item_add),
        "add a checklist item (a step without a pull request) to a milestone",
        writes=True,
        example='agent-platform milestone item add --milestone <milestone_id> --text "<step without a pull request>"',
        words=f"checklistenpunkt hinzufügen {WORDS} checkliste punkt schritt hinzufügen checklist item step add todo",
        then="agent-platform milestone item done --milestone <milestone_id> --item <item_id>",
    )
    _common(sub)
    sub.add_argument("--text", required=True, help="1-300 characters (sealed)")
    sub = tree.command(
        items,
        "done",
        command(_item_done),
        "tick a checklist item of a milestone, or take the tick back (--undo)",
        writes=True,
        example="agent-platform milestone item done --milestone <milestone_id> --item <item_id>",
        words=f"checklistenpunkt abhaken {WORDS} checkliste abhaken erledigt rückgängig checklist tick done undo",
        then="agent-platform milestone show --milestone <milestone_id>",
    )
    _common(sub)
    sub.add_argument("--item", required=True, help="the item ID (`milestone show`)")
    sub.add_argument("--undo", action="store_true", help="take the tick back")
    sub = tree.command(
        items,
        "remove",
        command(_item_remove),
        "remove a checklist item from a milestone (its row stays at the hub)",
        writes=True,
        example="agent-platform milestone item remove --milestone <milestone_id> --item <item_id>",
        words=f"checklistenpunkt entfernen {WORDS} checkliste punkt entfernen löschen checklist item remove delete",
    )
    _common(sub)
    sub.add_argument("--item", required=True, help="the item ID (`milestone show`)")
