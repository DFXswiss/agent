"""The one rule of which named pull request the hub's reader holds current (ADR-1316 D-2), shared by the job
`agent_hub.pulls.linked`, which leaves exactly those to the reader, and the open list of `agent_hub.contexts.watch`,
which then shows no older failed read of the job as a cause. A module of its own without imports: `pulls.linked`
imports `pulls.tasks`, which imports `contexts.watch`, so `watch` cannot import `linked` when it loads."""

from __future__ import annotations

READER_HOLDS = (
    "EXISTS (SELECT 1 FROM hub.core_repo r JOIN hub.core_pull c ON c.repo_id = r.id AND c.number = p.number"
    " WHERE r.org_id = p.org_id AND r.full_name = p.repo AND r.unlisted_at IS NULL AND r.read_error IS NULL"
    " AND r.read_failure IS NULL AND r.reader = 'ok')"
)
"""The hub's reader holds the named pull request `p` (`hub.pr_link_pull`) current: a `hub.core_pull` row of its number
in a listed repository whose reader is `ok` without a read error or failure. Every listed repository counts, an
overview-only one (`coordinated` false) too: the reader keeps its pull requests as well (ADR-1516 section 2), so its
state is the reader's and the job does not read it."""
