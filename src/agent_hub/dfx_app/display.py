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


ACTIONS = (15368, "github-actions")
"""The App of GitHub Actions."""
ID_END = 2**63
"""The first number no ID reaches (a bigint)."""
SLUG_BYTES = 100
"""The longest slug of an App the hub reads, in UTF-8 bytes."""


@lru_cache(maxsize=1)
def app() -> tuple[int, str]:
    """The ID and the slug of the App (`dfx_app.json`)."""
    found = identity.load()
    return found.app_id, found.slug


def same_app(one: tuple[object, object], other: tuple[object, object]) -> bool | None:
    """Whether two pairs of an App's ID and slug, each part possibly missing, name the same App: True or False only
    where the parts both know say so, None where they contradict each other or none is known to both. Only None is a
    missing part; an ID 0, an empty slug or a value of another type is a part like any other and equals no App's. A
    caller takes None for whatever holds a head back, never for what lets it pass."""
    ids, slugs = (
        None if a is None or b is None else type(a) is type(b) and a == b for a, b in zip(one, other, strict=True)
    )
    if ids is None or slugs is None:
        return slugs if ids is None else ids
    return ids if ids == slugs else None


def shown(app_id: object, app_slug: object, name: object) -> bool:
    """Whether a check run is a display of the hub and so no check of the head (module docstring); one whose ID and slug
    contradict each other is none."""
    if same_app(app(), (app_id, app_slug)) is not True:
        return False
    text = str(name).strip().lower()
    return text == LIGHT_STATUS or not text.startswith(OWN_PREFIX)


def contested(run: Mapping[str, Any]) -> bool:
    """Whether what a check run of GitHub's REST API or of a delivery says about its App, on itself and on its check
    suite, cannot be true: a part is there and unreadable (an ID 0, an empty slug, another type), two parts differ, or
    an ID and a slug are not both of an App the hub knows. A part that is not there (absent or null) says nothing."""
    ids: set[int] = set()
    slugs: set[str] = set()
    suite = run.get("check_suite")
    for found in (run.get("app"), suite.get("app") if isinstance(suite, Mapping) else suite):
        if found is None:
            continue
        if not isinstance(found, Mapping):
            return True
        app_id, slug = found.get("id"), found.get("slug")
        if app_id is not None:
            if type(app_id) is not int or not 0 < app_id < ID_END:
                return True
            ids.add(app_id)
        if slug is not None:
            if not isinstance(slug, str) or not 0 < len(slug.encode("utf-8", "surrogatepass")) <= SLUG_BYTES:
                return True
            slugs.add(slug)
    if len(ids) > 1 or len(slugs) > 1:
        return True
    return bool(ids and slugs) and any((one in ids) is not (name in slugs) for one, name in (app(), ACTIONS))


def is_display(run: Mapping[str, Any]) -> bool:
    """`shown` of a check run as GitHub's REST API and its deliveries give it; one that is `contested` is none."""
    found = run.get("app")
    found = found if isinstance(found, Mapping) else {}
    return shown(found.get("id"), found.get("slug"), run.get("name")) and not contested(run)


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
    return str(body["details_url"]).startswith("https://")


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
    created = method == "POST"
    on_commit = "head_sha" in body
    if created != on_commit or (created and _SHA_RE.fullmatch(str(body["head_sha"])) is None):
        return "body_refused"
    return None if _state_holds(body) and _texts_hold(body) else "body_refused"
