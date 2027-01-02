"""The hub's writer of the check runs that only show something on the page of a pull request (ADR-3794).

`CheckWriter` is the coordination executor (`coordinator.writes.Coordination`: DFX Agent's App, role `coordinator`)
with the one operation `run.display`, which sends nothing but a display (`agent_hub.dfx_app.display`).
`prflow.runchecks` shows the dispatched runs with it and `prflow.cistatus` the state of the light checks.

`send` creates a check run (`POST`) or changes one that has not ended (`PATCH`) and answers the outcome of the write
with GitHub's ID of the check run (`checks.github_id`, out of form none): `done`; `held:<code>` for nothing sent;
`unclear:<code>` for a request sent without a usable answer; `refused:http_<status>`; or `rate_limited`, which holds for
every write now. An unclear creation may have made a check run whose ID the hub does not know: `ORPHAN` finds it in the
mirror of GitHub's deliveries, so it is changed and never left behind; one whose delivery comes later still is closed by
`prflow.runchecks` (`_STRAY`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from agent_hub.automerge.rules import checks
from agent_hub.coordinator.writes import RATE_LIMITED, SENT, Coordination
from agent_hub.dfx_app.provider import DfxAppError

ROLE, OPERATION = "coordinator", "run.display"
"""The provider's role and operation of the write (`dfx_app.json`, ADR-3794)."""
LIMITED = frozenset({RATE_LIMITED, "throttled", "provider_busy"})
"""The provider's failures that hold for every write now: GitHub's rate limit and the provider's own guard of it."""
DONE = "done"
UNCLEAR = "unclear:"
SENDING = "unclear:sending"
"""The failure stored with a creation right before it is sent, so one a stopped hub had sent is found like any unclear
one (ADR-3794)."""
GONE = frozenset({"refused:http_404", "refused:http_422"})
"""The answers to a change of a check run GitHub changes no more: it has none of that ID, or ended it itself, as it does
after 14 days. The next write creates a new one."""
_CODE = re.compile(r"[^a-z0-9_]")
_EXTERNAL = (
    " LEFT JOIN LATERAL (SELECT regexp_match(encode(substring(b.body"
    "   FROM position('\"external_id\"'::bytea IN b.body) FOR 80), 'escape'),"
    '   \'^"external_id"[[:space:]]*:[[:space:]]*"([0-9]{1,18}):([0-9]{1,9})"\') AS part'
    "   FROM hub.github_delivery_raw b WHERE b.seq = c.seq"
)
EXTERNAL = _EXTERNAL + ") e ON true"
"""The run and the attempt a check run `c` was sent for, `e.part`, from its `external_id` in the stored delivery that
wrote it, by the primary key. In JSON a quote inside a text is escaped, so the first `"external_id"` is the key."""
EXTERNAL_OF_RUNS = _EXTERNAL + " AND c.name <> %(light)s) e ON true"
"""`EXTERNAL` for a read of many check runs: an entry of the light checks (`light`) was sent for no run, so its stored
delivery is not read."""
ORPHAN = (
    "SELECT c.id, c.status = 'completed' FROM hub.gh_check_run c" + EXTERNAL + ""
    " WHERE c.repository_id = %(repository)s AND c.head_sha = %(sha)s"
    " AND c.owner = %(owner)s AND c.app_id = %(app)s AND c.name = %(name)s"
    " AND (c.status <> 'completed' OR (%(ended)s AND e.part[2]::bigint = %(attempt)s"
    "   AND c.conclusion = %(conclusion)s))"
    " AND (%(run)s::bigint IS NULL OR e.part[1]::bigint = %(run)s) AND NOT EXISTS (SELECT 1"
    " FROM hub.core_run_check d WHERE d.repo_id = %(repo)s AND d.head_sha = c.head_sha AND d.check_run_id = c.id)"
    " ORDER BY c.status = 'completed' DESC, c.id DESC LIMIT 1"
)
"""The check run of the App with this name on the commit that no shown run names and that was sent for the run `run`
(None for the entry of the light checks), by `gh_check_run_head`, and whether it ended. One that ended counts only for a
creation that sent an end (`ended`), and only when it says the same of the same attempt."""


def code(kind: str, found: str) -> str:
    """`<kind><found>` in the form the hub stores."""
    return kind + _CODE.sub("_", found.lower())[:40]


def stamp(at: datetime) -> str:
    """A time as GitHub takes it."""
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


class CheckWriter(Coordination):
    """The coordination executor's writer (`Coordination`) of the displays (module docstring)."""

    operation = OPERATION
    """The hub's CI controller sends its check runs the same way with an operation of its own
    (`agent_hub.cicontrol.checkruns`)."""

    def send(self, org: str, repo: str, ident: int | None, body: Mapping[str, Any]) -> tuple[str, int | None]:
        """Create the check run `body`, or change the one of `ident` to it (`head_sha` left out): the outcome and
        GitHub's ID, None where a creation gave none."""
        outcome, made, _ = self.sent(org, repo, ident, body)
        return outcome, made

    def sent(
        self, org: str, repo: str, ident: int | None, body: Mapping[str, Any]
    ) -> tuple[str, int | None, Mapping[str, Any]]:
        """`send` with the check run as GitHub's answer shows it, empty for every outcome but `done`."""
        provider = self._source()
        if provider is None:
            return "held:no_provider", ident, {}
        path = f"/repos/{repo}/check-runs"
        said = dict(body)
        if ident is not None:
            said.pop("head_sha", None)  # a caller may leave it out itself (`cicontrol.checkruns`)
        try:
            client = provider.role(ROLE).client(self.operation, repo, tenant=org)
            if ident is None:
                answer = client.request("POST", path, json=said)
            else:
                answer = client.request("PATCH", f"{path}/{ident}", json=said)
        except DfxAppError as error:
            if error.code in LIMITED:
                return RATE_LIMITED, ident, {}
            unclear = error.code in SENT and not error.unsent
            return code(UNCLEAR if unclear else "held:", error.code), ident, {}
        if answer.status in (200, 201):
            shown = answer.data if isinstance(answer.data, dict) else {}
            made = checks.github_id(shown.get("id"))
            if ident is None and made is None:
                return f"{UNCLEAR}no_id", None, {}
            return DONE, ident if made is None else made, shown
        return f"{UNCLEAR if answer.status >= 500 else 'refused:'}http_{answer.status}", ident, {}
