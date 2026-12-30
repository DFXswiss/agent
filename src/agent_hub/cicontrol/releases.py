"""The release pull requests of the repositories whose checks the platform runs (spec 16 section 18.2): when none is
open for a pair of the release path (`pull_text.RELEASE_PAIRS`) and its head branch has commits the base lacks, the hub
opens it with the App of DFX Agent. It never merges, pushes or touches a fork.

What is open and where the branches stand comes from the hub's own records; GitHub is asked only for the number of
commits, once per pair of commits and `AGAIN`. GitHub keeps one open pull request per head and base, so two hub
processes open no second one."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from agent_hub.automerge.rules.pull_text import RELEASE_PAIRS
from agent_hub.cicontrol import store
from agent_hub.coordinator import light
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import release_pull
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.features import RECORDS_DECIDE
from agent_hub.measuring.writer import Access, NotWritten

LOG = logging.getLogger("agent_hub.cicontrol")
ROLE, OPERATION = "coordinator", "pull.release"
AGAIN = timedelta(minutes=10)
"""How long an answer stands for the same two commits: the hub's record of a new pull request may come after it."""
BRANCHES = (
    "SELECT r.org_id::text, r.id, r.full_name, b.name, b.head_sha FROM hub.core_repo r"
    " JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = ANY(%s::text[]) AND b.unlisted_at IS NULL"
    " WHERE r.full_name = ANY(%s::text[]) AND r.unlisted_at IS NULL AND r.coordinated AND b.head_sha IS NOT NULL"
)


class Opener(Access):
    def ahead(self, org: str, repo: str, head: str, base: str) -> int:
        """The commits of `head` that `base` lacks; `NotWritten` or `DfxAppError` when GitHub does not say."""
        client = self.client(org, repo, ROLE, OPERATION)
        answer = client.request("GET", f"/repos/{repo}/compare/{base}...{head}", params={"per_page": 1})
        count = answer.data.get("ahead_by") if isinstance(answer.data, dict) else None
        if answer.status != 200 or type(count) is not int:
            raise NotWritten(f"release_compare_http_{answer.status}")
        return count

    def open(self, org: str, repo: str, head: str, base: str, commits: int) -> None:
        client = self.client(org, repo, ROLE, OPERATION)
        sent = {
            "title": release_pull.title(head, base),
            "head": head,
            "base": base,
            "body": release_pull.body(head, base, commits),
        }
        answer = client.request("POST", f"/repos/{repo}/pulls", json=sent)
        if answer.status != 201:
            raise NotWritten(f"release_open_http_{answer.status}")


OPENER: list[Any] = [Opener()]
"""The job's writer (tests set a double)."""
_answered: dict[tuple[str, str, str], tuple[str, str, datetime]] = {}
"""The commits of head and base the last answer of a pair was for, and when."""


def run(context: Any) -> int:
    """One pass; the number of pull requests opened."""
    now = context.clock()
    names = sorted({name for pair in RELEASE_PAIRS for name in pair})
    with transaction(context.pool) as connection:
        found = store.pulls(connection, context.config.features.enabled(RECORDS_DECIDE))
        rows = connection.execute(BRANCHES, (names, list(light.PLATFORM))).fetchall()
    standing = {(pull.repo_id, pull.head, pull.base) for pull in found if pull.release}
    commits = {(repo_id, name): sha for _org, repo_id, _repo, name, sha in rows}
    count = 0
    for org, repo_id, repo in sorted({(row[0], row[1], row[2]) for row in rows}, key=lambda row: str(row[1])):
        for head, base in sorted(RELEASE_PAIRS):
            at, on = commits.get((repo_id, head)), commits.get((repo_id, base))
            if at is None or on is None or at == on or (repo_id, head, base) in standing:
                continue
            key = (repo, head, base)
            before = _answered.get(key)
            if before is not None and before[:2] == (at, on) and before[2] > now - AGAIN:
                continue
            _answered[key] = (at, on, now)
            try:
                ahead = OPENER[0].ahead(org, repo, head, base)
                if ahead > 0:
                    OPENER[0].open(org, repo, head, base, ahead)
                    count += 1
                    LOG.info("cicontrol.releases repo=%s base=%s commits=%s opened", repo, base, ahead)
            except (NotWritten, DfxAppError) as error:
                LOG.warning("cicontrol.releases repo=%s base=%s failed=%s", repo, base, error.code)
    return count
