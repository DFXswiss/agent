"""`subscriptions summary` and `subscriptions history`: the figures of "My subscriptions" as the hub computes them
(SUB-SUMMARY, ADR-091 sections 3b-3d; the page shows the same answer, `web/src/core/subscriptions/summary.ts`).

Nothing here computes a figure: every number comes from `GET /v1/me/subscriptions/summary` as it is (2026-12-04: "Ich
erwarte nicht von dir, dass du das berechnest. Ich erwarte von dir, dass du das nachguckst."), and depends only on the
database (2026-12-10: the hub decides itself which records verify). The tool only brings, as the page does (`query`),
per record with a name the key of its name (`names`: the first 16 hex digits of the SHA-256 of the name in lower
case; the primary record by its own sealed name), so the hub recognises a token file named like a record - only for
the holder of the platform role `operator` with an organization the platform log grants (`token_files`): nobody else
has token files, and the hub would learn a guessable name for nothing. Names, the order by name and the texts are the
tool's.

- `subscriptions summary [--fable] [--sort name|least-free|usable-again]`: per category of the page ("DFX Workspace":
  what sessions may use, "View only": measure only) its line as the page shows it (`lines`: the number of
  subscriptions, "usable now: x of y", "net x% free", the next release, when it is 50, 75 and 100 % free again without
  further use, and the subscriptions that do not recover without an action per reason, each named - "not recovering
  without an action (left out of the preview): 2 refused by the provider (a new login: Zeta, seat-b)") and its figures
  (`categories`, with `free_again` and `not_recovering`: per reason `reason`, `count` and, from a hub that names them,
  `subscriptions` - each `id` (the hub's key), `provider` and `name` as in `accounts`, and `next`, the command that
  logs it in again, exactly when its entry of `subscriptions list` has that command as `next` (`login_command`); none
  for one the platform renews, the primary record, a token file or a shared one; `preview_lines`: every line of the
  category's preview, one per provider, each with its own `free_again` and `not_recovering` - with several lines the
  category's two lists hold every line's items, each with its `provider`, and its line names each provider,
  `_per_line`), with every subscription (`accounts`): its `provider` (SUB-PROVIDER), its net free figure, usable or
  not and when (usable again, or the reset of its tightest window), its counted windows. `--fable`: only what is
  left for Fable (the switch of the page). `--sort` (the control "Sorted by" of the page, 2026-12-04; sorting only,
  nothing is left out):
  `name` (the default, as on the page: the own subscription first, then by the name in lower case - a token file by its
  label, a record without a name or one that does not open by its key -, then by key), `least-free` (the hub's rank by
  the figure, none last) or `usable-again` (the hub's rank: usable now first, then the soonest usable again); the
  subscriptions of one rank by name. The subscriptions of other owners follow the own ones apart, in the same order
  among themselves, as on the page. Every figure is the page's; the names behind a reason and their `next` are the
  tool's own: the page's sentence below the chart gives the count per reason (a written exception of
  `docs/platform/agent-parity.md`, rows `subscriptions-summary` and `subscriptions-preview`). From a hub that sends
  `owner_requests` (SUB-REFUSED) also the subscriptions that ask the caller for a login or a check - the figure
  "Action needed" of the page and its list "Waiting for your login or check": `owner_requests` with the hub's `count`
  as it is and its `subscriptions` in the hub's order, each as in `not_recovering`
  (`_held_one`), and the line "Action needed: 2 (seat-a, Team)" after the lines of the categories ("Action needed: 0"
  without one); from an older hub neither.
- `subscriptions history [--range 1h|5h|24h|7d|30d|90d] [--fable] [--preview]`: the course of "net x% free" per category
  and provider (the chart of the page, ADR-091 section 3c) in the steps of the web (1, 5, 24 h in 5 min, 7 days in 30
  min, 30 days in 2 h, 90 days in 6 h; the window ends with the step that holds now), `null` for a step without a
  measurement; `since`, `until` and `step` are those of the hub's course; with `note` while the hub still prepares the
  course (SUB-COURSE-PREPARED, ADR-2721: a step may miss its value); with `--preview` also the next 7 days without
  further use and when each line is 50, 75 and 100 % free (ADR-091 section 3d), with the subscriptions that do not
  recover without an action per reason (`held`, named as `not_recovering` of `summary` names them;
  in `summary` each category's `not_recovering` and the end of its line).
- A subscription of another owner the user's sessions may use (ADR-703; the hub's source `shared`) counts in "DFX
  Workspace" as on the page: it is named by its address as `subscriptions list` names it (the address the hub returns
  with its row, opened with the organization's member key, `agent_platform.subaddresses`), else by its ID, never by its
  owner, and marked `shared`; every one counts (the hub cuts none, ADR-788 section 2 l).
- `summary_lines(account, entries)`: the lines of `subscriptions summary` for `subscriptions list`: the line of every
  category and the line "Action needed".
- ADR-1148: while the hub names it, `subscriptions summary` also gives `urgency_holds` - the thresholds of the urgency
  rule and, per organization of the user, how many tasks it holds now, the figure of each variant and the line of the
  page (`urgencyhold.summary_holds`); nothing of it without the field.

A malformed answer of the hub is `response_invalid`.
"""

from __future__ import annotations

import hashlib
import math
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from agent_platform import subaddresses, urgencyhold
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import format_time


def now_ms() -> int:
    """The device's time in milliseconds. Defined here and not taken from `agent_platform.inbox`: that import closed
    the cycle `inbox` -> `optimize` -> `tasks` -> `urgencyhold` -> `subsummary` -> `inbox`, so a process whose first
    import was `inbox` (or a module that imports it first, such as `orgskills`) failed with an ImportError."""
    return int(time.time() * 1000)


ROUTE = "/v1/me/subscriptions/summary"
OPERATOR = "operator"
SHARED = "shared"
"""The source of a subscription of another owner the user's sessions may use (ADR-703)."""
PROGRAM = "program"
"""The source of the user's own subscription login of the second agent program (while the hub has `multi_agent` on)."""
SORTS = ("name", "least-free", "usable-again")
"""The choices of "Sorted by" (2026-12-04), the page's default first."""
HUB_ORDER = {"least-free": "least_free", "usable-again": "usable_again"}
CATEGORY_NAMES = {"workspace": "DFX Workspace", "view": "View only"}
PROVIDER_NAMES = {"claude": "Claude", "openai": "ChatGPT"}
"""A provider by ID: its name (`PROVIDERS` of `web/src/core/subscriptions/subscriptions.ts`); unknown IDs name
themselves."""
RANGES = {
    "1h": (3_600, 300),
    "5h": (18_000, 300),
    "24h": (86_400, 300),
    "7d": (604_800, 1_800),
    "30d": (2_592_000, 7_200),
    "90d": (7_776_000, 21_600),
}
"""Per range its length and step in seconds: `HISTORY_RANGES` of the web (`web/src/core/subscriptions/summary.ts`)."""
DEFAULT_RANGE = "24h"
NOTE = (
    'figures of the hub (GET /v1/me/subscriptions/summary), exactly as the page "My subscriptions" shows them:'
    " quote them, never compute them yourself; the names of the subscriptions that do not recover without an action"
    " and their login command are the tool's own (the page gives the count per reason)"
)


def name_key(name: str) -> str:
    """The key the hub recognises a name by (module docstring)."""
    return hashlib.sha256(name.lower().encode()).hexdigest()[:16]


def _record_name(entry: dict[str, Any]) -> str | None:
    """The sealed name of a listed record (the primary one's own name, not `own sessions`)."""
    name = entry.get("record_name") if entry.get("primary") else entry.get("name")
    return name if isinstance(name, str) else None


def query(entries: list[dict[str, Any]], *, names: bool) -> dict[str, str]:
    """The keys of the sealed names from the entries of `subscriptions list` (module docstring), only with `names`
    (`token_files`); never what the tool could open: the hub decides itself which records verify (owner rule
    2026-12-10)."""
    keys = [
        f"{entry['id']}:{name_key(name)}"
        for entry in entries
        if names and entry.get("status") != "unverifiable" and (name := _record_name(entry)) is not None
    ]
    return {"names": ",".join(keys)} if keys else {}


def token_files(account: Account) -> bool:
    """Whether the hub lists token files for the caller and so needs the keys of the names: the holder of the platform
    role `operator` who is a member of an organization the verified platform log grants the operator's subscriptions
    (as the page, `operatorOrgs`, and the hub's own choice of the organizations). Nobody else sends a key: the hub would
    learn a guessable name for nothing."""
    platform = account.platform()
    if not platform.has_role(account.user_id, OPERATOR):
        return False
    orgs = {str(item.get("org_id")) for item in account.me().get("orgs", [])}
    return any(platform.operator_subscriptions.get(org, False) for org in orgs)


ORDER_PAUSES = (0.1, 0.15, 0.25, 0.4, 0.5)
"""The pauses before the figures are asked for again in seconds, the last one for every later time
(SUB-SUMMARY-ORDER, SUB-HOURS-ORDER, SUB-USAGE-ORDER)."""
ORDER_SECONDS = 60.0
"""How long the figures are asked for again, from the first request on, however long the answers take."""
ORDER_ASKS = 120
"""How often they are asked for again at most: the pauses of about a minute."""
SLEEP: Callable[[float], None] = time.sleep
ELAPSED: Callable[[], float] = time.monotonic


def ordered(account: Account, route: str, params: dict[str, str], *, waiting: str) -> dict[str, Any]:
    """The answer of `route` with its figures (SUB-SUMMARY-ORDER, SUB-USAGE-ORDER; SUB-HOURS-ORDER,
    `agent_platform.subhours`): the hub makes them after the request and names an `order` until they are there, by which
    they are asked for again - with every answer's own one, as the hub starts a new order for one it no longer keeps.
    `hub_refused` (`waiting`) after `ORDER_SECONDS` or `ORDER_ASKS` times."""
    order: dict[str, str] = {}
    end = ELAPSED() + ORDER_SECONDS
    for turn in range(ORDER_ASKS + 1):
        if turn:
            pause = ORDER_PAUSES[min(turn, len(ORDER_PAUSES)) - 1]
            if ELAPSED() + pause > end:
                break
            SLEEP(pause)
            if ELAPSED() > end:  # a pause may end late, as on a suspended machine
                break
        query = urlencode({**params, **order})
        # no `?` without a query: the hub signs and checks the target as received, where an empty query has no `?`
        answer: dict[str, Any] = account.call("GET", route + (f"?{query}" if query else ""))
        if "order" not in answer:
            return answer
        placed = answer["order"]
        if not isinstance(placed, dict) or not isinstance(placed.get("id"), str):
            raise unverified("response_invalid")
        order = {"order": placed["id"]}
    raise PlatformError("hub_refused", reason=waiting)


def read(account: Account, entries: list[dict[str, Any]], span: dict[str, str] | None = None) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/summary` for the listed records (and the span of the course)."""
    found = query(entries, names=bool(entries) and token_files(account))
    answer = ordered(account, ROUTE, {**found, **(span or {})}, waiting="summary_waiting")
    if not all(isinstance(answer.get(name), dict) for name in ("general", "fable")):
        raise unverified("response_invalid")
    return answer


UNPREPARED = "the hub still prepares this course: some of its values may be missing"
"""`note` of `subscriptions history` while `history_page.prepared` is false (SUB-COURSE-PREPARED)."""
RESTARTS = 3
"""How often the course may start again (`history_page.restarted`: the subscriptions changed between two pages) before
the tool reports it instead of the course."""


def whole_course(account: Account, entries: list[dict[str, Any]], span: dict[str, str]) -> dict[str, Any]:
    """The answer of `read` with the span whose course is complete: this hub's one answer; the pages of an earlier hub
    (SUB-COURSE-PAGED, ADR-2469) one after the other (`history_page.next` as `cursor`), each the course of the
    subscriptions of the pages so far, summed by the hub; the last one's is the course of all of them. A course that
    keeps starting again is `hub_refused` (`course_changing`), never printed as complete."""
    answer = read(account, entries, span)
    restarts = 0
    while True:
        page = answer.get("history_page")
        if page is None:
            return answer  # an older hub: one answer holds the whole course
        if (
            not isinstance(page, dict)
            or not isinstance(page.get("restarted"), bool)
            or not isinstance(page.get("prepared", True), bool)
        ):
            raise unverified("response_invalid")
        restarts += page["restarted"]
        if restarts > RESTARTS:
            raise PlatformError("hub_refused", reason="course_changing")
        following = page.get("next")
        if following is None:
            return answer
        if not isinstance(following, str):
            raise unverified("response_invalid")
        answer = read(account, entries, {**span, "cursor": following})


def percent(value: float) -> str:
    """A share as the page writes it: one decimal, rounded half up (`percent` of `web/src/ui/subscriptions`)."""
    rounded = math.floor(value * 10 + 0.5) / 10
    return f"{int(rounded)}%" if rounded == int(rounded) else f"{rounded}%"


def _variant(answer: dict[str, Any], fable: bool) -> dict[str, Any]:
    found: dict[str, Any] = answer["fable" if fable else "general"]
    if not all(isinstance(found.get(name), list) for name in ("subscriptions", "sections")):
        raise unverified("response_invalid")
    return found


FAILURE_TEXTS = {
    "rate_limited": "Measurement failed: the provider refuses further requests for now (429); the next round reads it.",
    "unreachable": "Measurement failed: the provider did not answer; the next round reads it.",
    "provider_error": "Measurement failed: the provider answered with an error; the next round reads it.",
    "invalid_answer": "Measurement failed: the provider's answer could not be read.",
    "no_windows": "Measurement failed: the provider named no quota for this subscription.",
    "unopened": "Measurement failed: the measuring device cannot open this subscription.",
    "no_login": "Measurement failed: the subscription holds no login; log it in.",
    "no_device": "Measurement failed: no device reported a reading.",
    "unnamed": "Measurement failed: the device named no cause.",
}
"""Why the newest measurement of a subscription failed, by the hub's cause (ADR-1892 section 6d; the page's
`subscriptions.failure.*`)."""
FAILURE_OTHER = "Measurement failed."


def failure_of(found: object) -> dict[str, Any] | None:
    """The hub's `failure` of a row as the tool shows it, `{cause, at, text}`; None for a row whose newest
    measurement gave a reading or from an older hub, `response_invalid` when malformed."""
    if found is None:
        return None
    cause = found.get("cause") if isinstance(found, dict) else None
    at = found.get("at") if isinstance(found, dict) else None
    if not isinstance(cause, str) or not (at is None or isinstance(at, str)):
        raise unverified("response_invalid")
    return {"cause": cause, "at": at, "text": FAILURE_TEXTS.get(cause, FAILURE_OTHER)}


def _named(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {entry["id"]: entry for entry in entries}


NAMING_REASONS = ("address_fallback",)
"""The fields that give the reason of a title (`naming_of`)."""


def _titled(by_id: dict[str, dict[str, Any]], titles: dict[str, dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """The entries with the naming of `titles` (`naming_of`): its title, and its reason or none."""
    for key, naming in (titles or {}).items():
        entry = {name: value for name, value in by_id.get(key, {}).items() if name not in NAMING_REASONS}
        by_id[key] = {**entry, **naming_of(naming)}
    return by_id


def _naming(item: dict[str, Any], entries: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The naming of a subscription as the page names it (owner order of 2026-12-23, `agent_platform.subaddresses`):
    `title`, its e-mail address - an own record's from the opened record, one of another owner from the address the
    hub returns with its row, the own login of the second program from its opened record (`title`, `program_titles`) -,
    else its ID; a token file, which is no stored subscription, by its label (as the page); one that does not verify by
    its ID, never by what it claims; never an owner's name."""
    key = str(item["key"])
    if item["source"] == "operator":
        return {"title": key.removeprefix("operator:")}
    entry = entries.get(key, {})
    if item["verdict"] == "unverifiable" or entry.get("status") == "unverifiable":
        return subaddresses.title(key, None)
    if isinstance(entry.get("title"), str):
        return naming_of(entry)
    # the titles name every subscription of another owner and every program login the caller's lists hold
    return subaddresses.own_title({"id": key, **entry})


def naming_of(found: dict[str, Any]) -> dict[str, Any]:
    """The naming of a title (`agent_platform.subaddresses`): `title` and `address_fallback` when it names a reason, so
    the reason reaches every row of the summary and of the history as a field of its own, never only inside a text."""
    naming = {"title": str(found["title"])}
    for reason in NAMING_REASONS:
        if isinstance(found.get(reason), str):
            naming[reason] = found[reason]
    return naming


def _line_name(part: dict[str, Any]) -> str:
    """The name of a subscription inside a line, with the reason of a stored address behind it
    (`subaddresses.fallback_mark`): `subscriptions list` gives the lines alone."""
    return subaddresses.fallback_mark(str(part["name"]), part.get("address_fallback"))


def _named_fields(item: dict[str, Any], entries: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """What a summary row says of its naming (11-agent-access.md, ADR-1892 section 6c): `title`, `address_fallback` when
    it is the stored one of an undecodable token, and `name`, the same text as `title`, which earlier answers
    carried."""
    naming = naming_of(_naming(item, entries))
    return {"name": naming["title"], **naming}


def _sort_name(item: dict[str, Any], entries: dict[str, dict[str, Any]]) -> str:
    """What "alphabetical" sorts a subscription by, as the page (`byName` of `web/src/core/subscriptions`): a token file
    by its label, a record by its own sealed name, one the hub names not verified or not loaded, or one without a name,
    by its key."""
    if item["source"] == "operator":
        return str(item["key"]).removeprefix("operator:")
    entry = entries.get(item["key"], {})
    name = _record_name(entry) if item["verdict"] == "verified" and entry.get("status") != "unverifiable" else None
    return name or str(item["key"])


def _order(keys: list[str], variant: dict[str, Any], sort: str, entries: dict[str, dict[str, Any]]) -> list[str]:
    """The keys in the order of "Sorted by" (2026-12-04): "alphabetical" - the own subscription first, then by the name
    in lower case (code point order), then by key, as the page -, or the hub's rank of a figure, the subscriptions of
    one rank alphabetical. The subscriptions of other owners (ADR-703, source `shared`) follow the own ones apart, in
    the same order among themselves, as the page lists them (`/subscriptions/all`)."""
    items = {item["key"]: item for item in variant["subscriptions"]}
    names = {key: _sort_name(item, entries) for key, item in items.items()}

    def apart(key: str) -> bool:
        return key in items and items[key]["source"] == SHARED

    def by_name(key: str) -> tuple[bool, str, str]:
        return (not entries.get(key, {}).get("primary", False), names.get(key, key).lower(), key)

    if sort not in HUB_ORDER:
        return sorted(keys, key=lambda key: (apart(key), *by_name(key)))
    ranks = {item["key"]: item["rank"] for item in variant["orders"][HUB_ORDER[sort]]}
    return sorted(keys, key=lambda key: (apart(key), ranks.get(key, len(ranks)), *by_name(key)))


def _provider(item: dict[str, Any], entries: dict[str, dict[str, Any]]) -> str | None:
    """The provider family of a subscription (`claude` or `openai`, SUB-PROVIDER): the one its item of the hub's answer
    names, else the one its entry of `subscriptions list` names; None when neither does, never a guess."""
    found = item.get("provider") or entries.get(str(item["key"]), {}).get("provider")
    return found if isinstance(found, str) else None


def _account(item: dict[str, Any], entries: dict[str, dict[str, Any]]) -> dict[str, Any]:
    figure = item["figure"]
    return {
        "key": item["key"],
        "provider": _provider(item, entries),
        **_named_fields(item, entries),
        "net_free": None if figure is None else percent(figure["free_percent"]),
        "net_free_percent": None if figure is None else figure["free_percent"],
        "usable": None if figure is None else figure["usable"],
        # not usable: when it is usable again; usable: when its tightest window resets
        "at": None if figure is None else figure["at"],
        "view_only": item["category"] == "view",
        # a subscription of another owner the user's sessions may use (`shared` of `subscriptions list`)
        "shared": item["source"] == SHARED,
        "measured_at": item["measured_at"],
        # why it has no reading (ADR-1892 section 6d), null with one
        "failure": failure_of(item.get("failure")),
        "windows": [
            {
                "window": factor["window"],
                "free": percent(factor["free"]),
                "resets_at": factor["resets_at"],
                "counted": factor["binds"],
            }
            for factor in item["factors"]
        ],
    }


def _preview_lines(variant: dict[str, Any], category: str) -> list[dict[str, Any]]:
    """Every line of the hub's preview of a category, in the hub's order: one per provider (the first program's and,
    while the hub has `multi_agent` on, the second agent program's own login)."""
    lines: list[dict[str, Any]] = variant.get("preview", {}).get("lines", [])
    return [line for line in lines if line["category"] == category]


Json = dict[str, Any]
HELD_TEXTS: dict[str, tuple[str, str | None]] = {
    "blocked": ("refused by the provider", "a new login"),
    "unknown_release": ("not usable without a known end", None),
}
"""Why a subscription does not recover without further use (the hub's `held` of a line of the preview): the text and
the action it needs, if any."""


def _preview_line(
    line: dict[str, Any], items: dict[str, dict[str, Any]], entries: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """One line of the preview of a category as `summary` shows it: its provider and the provider's name (`_line`),
    when it is free again (the hub's milestones, none without a figure or from an older hub) and the subscriptions that
    do not recover without an action (`_not_recovering` of the hub's `held`; an older hub: none)."""
    return {
        "provider": line["provider"],
        "name": _line(line)["name"],
        "free_again": line.get("milestones") or [],
        "not_recovering": _not_recovering(line.get("held", []), items, entries),
    }


def _per_line(lines: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    """`free_again` or `not_recovering` of a category: the one line's as it is, or - a category with a line per provider
    (the second agent program's own login while the hub has `multi_agent` on) - every line's items in the hub's order,
    each with its `provider`, so none of them is missing and none stands for the whole category."""
    if len(lines) == 1:
        found: list[dict[str, Any]] = lines[0][field]
        return found
    return [{**item, "provider": line["provider"]} for line in lines for item in line[field]]


def login_command(record_id: str) -> str:
    """The command that logs an own further subscription in again, as `next` of its entry in `subscriptions list`."""
    return f"agent-platform subscriptions login --id {record_id}"


def _held_one(key: str, items: dict[str, dict[str, Any]], entries: dict[str, dict[str, Any]]) -> Json:
    """One subscription behind a reason of `held`: its key; its provider (`_provider`); its name by `_naming` from its
    item of `subscriptions[]`, or for a key not there (the hub sends none) as a verified record: by the tool's entry
    of it (its address, else its ID); and `next` exactly when that entry has the login command as `next`
    (`login_command`) - the list's rule decides alone, so no entry (a token file, a shared one, an unlisted key), an
    entry without `next` (renewed, the primary one) or another command (a `duplicate` one's removal) gives none."""
    item = items.get(key, {"key": key, "source": "record", "verdict": "verified"})
    found: Json = {"id": key, "provider": _provider(item, entries), **_named_fields(item, entries)}
    # only the own records of `subscriptions list` are entries: a token file or a shared one never is
    if entries.get(key, {}).get("next") == login_command(key):
        found["next"] = login_command(key)
    return found


def _not_recovering(
    held: list[dict[str, Any]], items: dict[str, dict[str, Any]], entries: dict[str, dict[str, Any]]
) -> list[Json]:
    """`held` as the tool shows it: per reason its count and, from a hub that names them, the subscriptions behind it
    in the hub's order (`_held_one`); an older hub names none, so the item has no `subscriptions`. Keys that are not a
    list of texts are `response_invalid`."""
    found: list[Json] = []
    for item in held:
        shown: Json = {"reason": item["reason"], "count": item["count"]}
        keys = item.get("subscriptions")
        if keys is not None:
            if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
                raise unverified("response_invalid")
            shown["subscriptions"] = [_held_one(key, items, entries) for key in keys]
        found.append(shown)
    return found


ASKING_TEXT = "Action needed"
"""The figure of the page that counts the subscriptions asking their owner for a login or a check."""


def _owner_requests(
    answer: dict[str, Any], items: dict[str, dict[str, Any]], entries: dict[str, dict[str, Any]]
) -> Json | None:
    """`owner_requests` of the hub's answer (SUB-REFUSED: the subscriptions that ask the caller to act, behind the
    figure "Action needed" and the list "Waiting for your login or check" of the page) as the tool shows it: `count`
    the hub's number as it is - the tool counts nothing - and each key named by `_held_one` in the hub's order, so its
    `next` follows the list's rule; None from an older hub, which sends none. A field that is not `{count: integer,
    subscriptions: [texts]}` with `count` their number is `response_invalid`."""
    found = answer.get("owner_requests")
    if found is None:
        return None
    count = found.get("count") if isinstance(found, dict) else None
    keys = found.get("subscriptions") if isinstance(found, dict) else None
    if not isinstance(count, int) or isinstance(count, bool) or not isinstance(keys, list):
        raise unverified("response_invalid")
    # the keys are texts and `count` is their number, as the page's parser requires (`asking` of `summary.ts`)
    if not all(isinstance(key, str) for key in keys) or count != len(keys):
        raise unverified("response_invalid")
    return {"count": count, "subscriptions": [_held_one(key, items, entries) for key in keys]}


def _asking_line(found: Json) -> str:
    """The line of the figure "Action needed": the hub's count and in brackets the names of the subscriptions behind
    it in the hub's order, e.g. "Action needed: 2 (seat-a, Team)"; "Action needed: 0" when none asks."""
    names = ", ".join(_line_name(part) for part in found["subscriptions"])
    return f"{ASKING_TEXT}: {found['count']}" + (f" ({names})" if names else "")


def _held_text(item: dict[str, Any]) -> str:
    """One reason of the line: its count and text, then in brackets the action it needs and the names of the
    subscriptions behind it, e.g. "3 refused by the provider (a new login: Zeta, seat-b)"; a reason the
    tool does not know as the hub names it."""
    text, action = HELD_TEXTS.get(item["reason"], (item["reason"], None))
    names = ", ".join(_line_name(part) for part in item.get("subscriptions", []))
    details = [part for part in (action, names) if part]
    return f"{item['count']} {text}" + (f" ({': '.join(details)})" if details else "")


def _preview_parts(milestones: list[dict[str, Any]], held: list[dict[str, Any]] | None, prefix: str = "") -> list[str]:
    """When a line is free again and what of it does not recover without an action, as the line of a category says
    it; `prefix` names the provider of the line ("ChatGPT: ") when its category has several lines."""
    parts = []
    reached = [f"{item['mark']}% at {item['at']}" for item in milestones if item["at"] is not None]
    if reached:
        parts.append(f"{prefix}free again without further use: " + ", ".join(reached))
    if held:
        parts.append(
            f"{prefix}not recovering without an action (left out of the preview): "
            + ", ".join(_held_text(item) for item in held)
        )
    return parts


def _sentence(
    section: dict[str, Any],
    milestones: list[dict[str, Any]],
    held: list[dict[str, Any]] | None = None,
    lines: list[dict[str, Any]] | None = None,
) -> str:
    """The line of a category: the figures as the page shows them, how many subscriptions each provider has when there
    are several (the hub's `groups`), and per reason of `held` the subscriptions behind it
    by name (`_held_text`, the tool's own: the page's sentence gives the count per reason). With `lines` (the lines of
    a category that has one per provider, `_preview_line`) the milestones and `held` of each line follow, each named by
    its provider, in place of `milestones` and `held`."""
    count = len(section["subscriptions"])
    named = [f"{len(group['subscriptions'])} {provider_name(group['provider'])}" for group in section["groups"]]
    parts = [f"{count} subscription{'s' if count != 1 else ''}" + (f" ({' + '.join(named)})" if len(named) > 1 else "")]
    if section["counted"] > 0:
        parts.append(f"usable now: {section['usable']} of {section['counted']}")
    headline = section["headline"]
    parts.append("no figure" if headline is None else f"net {percent(headline['free_percent'])} free")
    if section["next_release"] is not None:
        parts.append(f"next release {section['next_release']}")
    if section["unverifiable"] > 0:
        parts.append(f"{section['unverifiable']} not verifiable")
    if lines is None:
        parts += _preview_parts(milestones, held)
    else:
        for line in lines:
            parts += _preview_parts(line["free_again"], line["not_recovering"], f"{line['name']}: ")
    return f"{CATEGORY_NAMES.get(section['category'], section['category'])}: " + ", ".join(parts)


def overview(
    answer: dict[str, Any],
    entries: list[dict[str, Any]],
    *,
    fable: bool,
    sort: str,
    titles: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The answer of `subscriptions summary` from the hub's answer (module docstring); `titles`: the naming of each
    subscription of another owner and of the own login of the second program by its key (`naming_of`,
    `agent_platform.subaddresses`, owner order of 2026-12-23)."""
    variant = _variant(answer, fable)
    by_id = _titled(_named(entries), titles)
    items = {item["key"]: item for item in variant["subscriptions"]}
    categories = []
    for section in variant["sections"]:
        keys = _order([part["key"] for part in section["subscriptions"]], variant, sort, by_id)
        headline = section["headline"]
        # every line of the category's preview, one per provider: none is left out, none stands for the category
        lines = [_preview_line(line, items, by_id) for line in _preview_lines(variant, section["category"])]
        milestones, held = _per_line(lines, "free_again"), _per_line(lines, "not_recovering")
        categories.append(
            {
                "category": section["category"],
                "name": CATEGORY_NAMES.get(section["category"], section["category"]),
                "line": _sentence(section, milestones, held, lines if len(lines) > 1 else None),
                "subscriptions": len(section["subscriptions"]),
                "usable": section["usable"],
                "counted": section["counted"],
                "net_free": None if headline is None else percent(headline["free_percent"]),
                "net_free_percent": None if headline is None else headline["free_percent"],
                "next_release": section["next_release"],
                "unreadable": section["unreadable"],
                "unverifiable": section["unverifiable"],
                "free_again": milestones,
                "not_recovering": held,
                "preview_lines": lines,
                "accounts": [_account(items[key], by_id) for key in keys],
            }
        )
    asking = _owner_requests(answer, items, by_id)
    found: dict[str, Any] = {
        "at": answer["at"],
        "fable": fable,
        "sort": sort,
        "note": NOTE,
        # the line of the figure "Action needed" after the categories' lines; none from an older hub
        "lines": [category["line"] for category in categories] + ([] if asking is None else [_asking_line(asking)]),
        "categories": categories,
        # ADR-1148: how many tasks the urgency rule holds now per organization, only while the hub names it
        **urgencyhold.summary_holds(answer),
    }
    if asking is not None:
        found["owner_requests"] = asking
    return found


def summary_lines(
    account: Account, entries: list[dict[str, Any]], titles: dict[str, dict[str, Any]] | None = None
) -> list[str]:
    """The lines of `subscriptions summary` for `subscriptions list` (as the page shows them, switch "Fable" off): the
    line of every category and, from a hub that sends `owner_requests`, the line "Action needed"; `titles` as in
    `overview`."""
    answer = read(account, entries)
    found = overview(answer, entries, fable=False, sort="name", titles=program_titles(account, answer, titles))
    lines: list[str] = found["lines"]
    return lines


def program_titles(
    account: Account, answer: dict[str, Any], titles: dict[str, dict[str, Any]] | None
) -> dict[str, dict[str, Any]]:
    """`titles` with the naming of the own login of the second program when the hub's answer names one (a key of the
    source `PROGRAM`): its address from the opened own record, read once and only then (`subaddresses.own_program`;
    the owner's second-program address is never taken from an address stored for the members); its key when it does not
    open or is another login."""
    titles = dict(titles or {})
    keys = sorted(
        {
            str(item["key"])
            for name in ("general", "fable")
            for item in answer[name].get("subscriptions", [])
            if isinstance(item, dict) and item.get("source") == PROGRAM
        }
    )
    if not keys:
        return titles
    found = subaddresses.own_program(account)
    return {**titles, **{key: naming_of(subaddresses.program_title(found, key)) for key in keys}}


def _listed(account: Account) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """The own records of `subscriptions list` and the titles of the subscriptions of other owners (`titles_of`)."""
    # a module, not its names: `subscriptions` imports this module for the line of `subscriptions list`
    from agent_platform import subscriptions  # noqa: PLC0415

    # the own records; of the shared ones their addresses, never their owners' names (owner order of 2026-12-23)
    addresses: dict[str, object] = {}
    found = subscriptions.overview(account, named=False, addresses=addresses)
    entries: list[dict[str, Any]] = found["subscriptions"]
    shared = [item for group in found["shared"] for item in group["subscriptions"]]
    opener = subaddresses.Opener(account)
    titles = {
        str(item["id"]): naming_of(subaddresses.named(opener, str(item["id"]), addresses.get(str(item["id"]))))
        for item in shared
    }
    return entries, titles


def _summary(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    if args.sort not in SORTS:
        raise PlatformError("invalid_argument", reason="sort")
    entries, titles = _listed(account)
    answer = read(account, entries)
    return overview(answer, entries, fable=args.fable, sort=args.sort, titles=program_titles(account, answer, titles))


def _text(ms: int) -> str:
    return format_time(datetime.fromtimestamp(ms / 1000, UTC))


def _points(x: list[str], values: list[float | None]) -> list[dict[str, Any]]:
    return [{"at": at, "free_percent": value} for at, value in zip(x, values, strict=True)]


def provider_name(provider: str) -> str:
    """The name of a provider by its ID (`PROVIDER_NAMES`)."""
    return PROVIDER_NAMES.get(provider, provider)


def _line(line: dict[str, Any]) -> dict[str, Any]:
    return {"category": line["category"], "provider": line["provider"], "name": provider_name(line["provider"])}


def history(account: Account, range_id: str, fable: bool, ahead: bool) -> dict[str, Any]:
    """`subscriptions history` (module docstring)."""
    if range_id not in RANGES:
        raise PlatformError("invalid_argument", reason="range")
    seconds, step = RANGES[range_id]
    # the window ends with the step that holds now, as the web's `historyWindow`
    until = (now_ms() // (step * 1000) + 1) * step * 1000
    since = until - seconds * 1000
    span = {"since": _text(since), "until": _text(until), "step": str(step)}
    entries, titles = _listed(account)
    answer = whole_course(account, entries, span)
    variant = _variant(answer, fable)
    titles = program_titles(account, answer, titles)
    course = variant.get("history")
    if not isinstance(course, dict):
        raise unverified("response_invalid")
    lines = [{**_line(line), "points": _points(course["x"], line["values"])} for line in course["lines"]]
    held = {name: course[name] for name in ("since", "until", "step")}
    result: dict[str, Any] = {"range": range_id, **held, "fable": fable, "lines": lines}
    if not (answer.get("history_page") or {}).get("prepared", True):
        result["note"] = UNPREPARED
    if ahead:
        items, by_id = {item["key"]: item for item in variant["subscriptions"]}, _titled(_named(entries), titles)
        # the 7 days of the milestones, whatever the range: the answer has no axis to centre, unlike the page's chart
        # (its `ahead`, as long as the range; a written exception of `docs/platform/agent-parity.md`)
        preview = variant["preview"]
        result["preview"] = {
            "from": preview["from"],
            "until": preview["to"],
            "lines": [
                {
                    **_line(line),
                    "points": _points(preview["x"], line["values"]),
                    "milestones": line["milestones"] or [],
                    # as `not_recovering` of `summary`: with the subscriptions behind each reason
                    "held": _not_recovering(line.get("held", []), items, by_id),
                }
                for line in preview["lines"]
            ],
        }
    return result


def _history(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    return history(account, args.range, args.fable, args.preview)


def register(tree: Tree) -> None:
    group = tree.group("subscriptions", "Claude and ChatGPT subscriptions logged in on a platform device")
    sub = tree.command(
        group,
        "summary",
        _summary,
        'how much is left of the subscriptions, with the figures exactly as the page "My subscriptions" shows them: per'
        ' category "usable now: x of y", "net x% free", the next release, when it is free again, the subscriptions that'
        " do not recover without an action (by name, the tool's own: the page gives the count per reason), the ones"
        ' that need your login or check ("Action needed", by name), and every subscription',
        example="agent-platform subscriptions summary",
        words=(
            "restguthaben rest übrig wie viel frei netto nutzbar abos cloud-abos kontingent zusammenfassung sortiert"
            " left remaining how much free net usable subscriptions quota summary sorted"
        ),
    )
    sub.add_argument("--fable", action="store_true", help="only what is left for Fable (the switch of the page)")
    sub.add_argument(
        "--sort",
        default=SORTS[0],
        help="name (default: the own subscription first, then by name), least-free or usable-again",
    )
    sub = tree.command(
        group,
        "history",
        _history,
        'the course of "net free" per category and provider over 1, 5, 24 hours, 7, 30 or 90 days (the chart of'
        ' "My subscriptions")',
        example="agent-platform subscriptions history --range 7d",
        words="verlauf netto frei kurve diagramm zeitraum abos history course net free chart range subscriptions",
    )
    sub.add_argument("--range", default=DEFAULT_RANGE, help="1h, 5h, 24h (default), 7d, 30d or 90d")
    sub.add_argument("--fable", action="store_true", help="only what is left for Fable (the switch of the page)")
    sub.add_argument(
        "--preview",
        action="store_true",
        help="also the next 7 days without further use: the steps of each line, when it is 50, 75 and 100 %% free and"
        " which subscriptions do not recover without an action (held, by name)",
    )
