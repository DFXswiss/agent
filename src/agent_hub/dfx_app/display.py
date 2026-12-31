"""The check runs of the App that only show something on the page of a pull request (ADR-3794).

GitHub lists no check run of a `workflow_dispatch` run in a pull request's checks (ADR-2111), and a commit status knows
no state "running": its `pending` is the yellow dot of something that waits. So the hub shows a dispatched run, and the
state of the light checks (`agent/light-checks`, ADR-2915), as a check run of the one App `dfx-agent`: `in_progress` is
the one state GitHub draws with the turning symbol.

**A display is never a verdict.** `shown` tells one from the App's check runs that are verdicts: the runner's gate
writes `agent/approval` and agent CI `agent/<name>` and `agent/ci` with the same App (ADR-871), so every check run of
the App whose name begins with `agent/` is a verdict but `agent/light-checks`, and every other one is a display. Each
reader of the checks of a head leaves the displays out by this rule, so a display neither turns a head green nor holds
it; the workflow run it stands for is judged by its own check runs, as before.

**No verdict can be written as a display.** The provider's operation `run.display` sends only what `refusal` lets
through: a check run whose name no gate and no rule of the hub reads as a verdict (`reserved`), in exactly the form
below. An update names the check run again, so an update of the approval's check run could only rename it, never turn it
green under its own name.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any

from agent_hub.dfx_app import identity
from agent_hub.pulls.derive import LIGHT_STATUS

OWN_PREFIX = "agent/"
"""The names of the verdicts the App's own check runs carry (ADR-871), but `LIGHT_STATUS`."""
VERDICTS = frozenset(
    {
        "release gate",
        "release record",
        "release source branch",
        "heavy test rows",
        "heavy results check",
        "response times check",
        "light checks of develop",
        "a38",
    }
)
"""The names, in lower case, that a gate or a rule of the hub reads as a verdict whoever posted it: the release gate and
the two records it reads (`agent_hub.mergepolicy.inputs`, `provider.RELEASE_CONTEXTS`), the required check of a release
pull request, the checks of the lists (ADR-2559, ADR-3478), the light result of a head of develop (ADR-957) and the
report of the A38 guard (`rules.policy.GUARD_CHECK`). `<name> / <part>` belongs to the name."""
DISPATCHED = " (workflow_dispatch)"
"""The end of the contexts in which a dispatched run posts its result itself (ADR-2111)."""
NAME_MAX = 200
"""The longest name of a display in characters."""
TEXT_MAX = 1024
"""The longest text of a display in characters."""
RENAMED = "run of "
"""What stands before a workflow's name that is reserved (`name_of`)."""
STATUSES = frozenset({"queued", "in_progress", "completed"})
CONCLUSIONS = frozenset({"success", "failure", "neutral", "cancelled", "skipped", "timed_out", "action_required"})
"""What an App may conclude a check run with; GitHub itself sets `stale` and `startup_failure`."""
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_KEYS = frozenset({"name", "status", "details_url", "output"})
_OPTIONAL = frozenset({"head_sha", "started_at", "completed_at", "conclusion", "external_id"})


@lru_cache(maxsize=1)
def app() -> tuple[int, str]:
    """The ID and the slug of the App (`dfx_app.json`)."""
    found = identity.load()
    return found.app_id, found.slug


def own(app_id: object, app_slug: object) -> bool:
    """Whether the ID and the slug name the hub's App: one of them alone is enough, and neither may name another."""
    own_id, own_slug = app()
    return (app_id, app_slug) != (None, None) and app_id in (None, own_id) and app_slug in (None, own_slug)


def foreign(named: object) -> bool:
    """Whether the App a check run or its suite names, as GitHub gives it, is not wholly the hub's own; one that names
    neither an ID nor a slug says nothing."""
    found = named if isinstance(named, Mapping) else {}
    ident = found.get("id"), found.get("slug")
    return ident != (None, None) and not own(*ident)


def unproven(app_id: object, app_slug: object) -> bool:
    """Whether a stored check run's App proves nothing about who posted it: it names no ID, or the hub's ID or slug
    beside another one. Such a run is a check that replaces no other run of its name and is replaced by none
    (`pulls.derive.apart`)."""
    own_id, own_slug = app()
    return not own(app_id, app_slug) and (app_id in (None, own_id) or app_slug == own_slug)


def apart(run: Mapping[str, Any]) -> bool:
    """`unproven` of a check run as GitHub's REST API and its deliveries give it: it or its suite names the hub's ID or
    slug and one of them another App, or neither names an ID. One that names no App at all says nothing."""
    suite = run.get("check_suite")
    suite = suite if isinstance(suite, Mapping) else {}
    named = [part for part in (run.get("app"), suite.get("app")) if isinstance(part, Mapping) and part]
    own_id, own_slug = app()
    if any(part.get("id") == own_id or part.get("slug") == own_slug for part in named):
        return any(foreign(part) for part in named)
    return bool(named) and all(part.get("id") is None for part in named)


def shown(app_id: object, app_slug: object, name: object) -> bool:
    """Whether a check run is a display of the hub and so no check of the head (module docstring)."""
    text = str(name).strip().lower()
    return own(app_id, app_slug) and (text == LIGHT_STATUS or not text.startswith(OWN_PREFIX))


def is_display(run: Mapping[str, Any]) -> bool:
    """`shown` of a check run as GitHub's REST API and its deliveries give it; no display where its suite names another
    App."""
    found, suite = (item if isinstance(item, Mapping) else {} for item in (run.get("app"), run.get("check_suite")))
    return shown(found.get("id"), found.get("slug"), run.get("name")) and not foreign(suite.get("app"))


def is_verdict(run: Mapping[str, Any]) -> bool:
    """Whether a check run in the form of `is_display` is one of the App's own verdicts: a check run that names another
    App, itself or by its suite, and one that names no App, is none, whatever its name."""
    found, suite = (item if isinstance(item, Mapping) else {} for item in (run.get("app"), run.get("check_suite")))
    return own(found.get("id"), found.get("slug")) and not foreign(suite.get("app")) and not is_display(run)


def _belongs(text: str, names: Iterable[str]) -> bool:
    return any(text == name or text.startswith(name + " / ") for name in names)


def reserved(name: str, required: Iterable[str] = ()) -> bool:
    """Whether `name` is one a display must not carry: a verdict's (`VERDICTS`, `OWN_PREFIX`), the context of a
    dispatched run's own result, or a check the repository requires (`required`); case and outer spaces do not count."""
    text = name.strip().lower()
    if text.startswith(OWN_PREFIX):
        return text != LIGHT_STATUS
    return text.endswith(DISPATCHED) or _belongs(text, VERDICTS) or _belongs(text, (one.lower() for one in required))


def name_of(workflow: str, required: Iterable[str] = ()) -> str:
    """The name under which a run of the workflow `workflow` shows: the workflow's own name, as GitHub shows it, without
    the end `DISPATCHED` and with `RENAMED` before it where that name is `reserved`."""
    text = " ".join("".join(char if char.isprintable() else " " for char in workflow).split())[:NAME_MAX].strip()
    while text.lower().endswith(DISPATCHED):
        text = text[: -len(DISPATCHED)].strip()
    text = text or "workflow"
    if text.lower() == LIGHT_STATUS or reserved(text, required):
        return (RENAMED + text)[:NAME_MAX].strip()
    return text


def _state_holds(body: Mapping[str, Any]) -> bool:
    """A known status, and a conclusion an App may set exactly where the check run ended."""
    status, conclusion = body["status"], body.get("conclusion")
    if not isinstance(status, str) or status not in STATUSES or (status == "completed") != ("conclusion" in body):
        return False
    return status != "completed" or (isinstance(conclusion, str) and conclusion in CONCLUSIONS)


def _texts_hold(body: Mapping[str, Any]) -> bool:
    """Every text is one of at most `TEXT_MAX` characters, and the link leads to a page."""
    output = body["output"]
    if not isinstance(output, Mapping) or set(output) != {"title", "summary"}:
        return False
    texts = [body[key] for key in ("details_url", "started_at", "completed_at", "external_id") if key in body]
    texts += output.values()
    if not all(isinstance(text, str) and 0 < len(text) <= TEXT_MAX for text in texts):
        return False
    return "details_url" not in body or str(body["details_url"]).startswith("https://")


def form_holds(created: bool, body: Mapping[str, Any]) -> bool:
    """Whether the state, the texts and the commit of a check run the hub writes hold: a creation (`created`) names a
    commit, a change none. The caller checked which keys `body` has."""
    if created != ("head_sha" in body) or (created and _SHA_RE.fullmatch(str(body["head_sha"])) is None):
        return False
    return _state_holds(body) and _texts_hold(body)


def refusal(method: str, body: Any, approval_names: Iterable[str]) -> str | None:
    """Why the provider does not send `body` as a display (`provider.ScopedClient._check_write`), None for a display:
    `approval_forgery` for the name of the approval, `display_forgery` for every other reserved name, `body_refused` for
    another form."""
    if not isinstance(body, Mapping) or not _KEYS <= set(body) <= _KEYS | _OPTIONAL:
        return "body_refused"
    name = body["name"]
    if not isinstance(name, str) or not name or name != name.strip() or not name.isprintable() or len(name) > NAME_MAX:
        return "body_refused"
    if name.lower() in approval_names:
        return "approval_forgery"
    if reserved(name):
        return "display_forgery"
    return None if form_holds(method == "POST", body) else "body_refused"
