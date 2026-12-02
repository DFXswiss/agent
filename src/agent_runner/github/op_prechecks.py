"""Pre-checks of this area's operation types (`<area>/op_prechecks.py:PRECHECKS`, RUN-07 / ADR-041).

Every `github.*` type resolves the GitHub identity it acts with first (`identity.resolved`, KOR-47, ADR-078 section
3), except `github.request_connection` (the acting human's own connection) and `github.list_identities` (no
connection needed; its pre-check only notes the acting human and the identity the resolution picks now)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github import bundle, checkout, commit, identity, listing, merge, merge_base, precheck, rebase

PRECHECKS: dict[str, Callable[..., Any]] = {
    "github.list_repositories": identity.resolved(precheck.list_repositories),
    "github.get_pull_request": identity.resolved(precheck.repo_access),
    "github.create_branch": identity.resolved(precheck.repo_access),
    "github.create_pull_request": identity.resolved(precheck.repo_access),
    "github.comment": identity.resolved(precheck.repo_access),
    "github.checkout": identity.resolved(checkout.check),
    "github.commit": identity.resolved(commit.check),
    "github.push": identity.resolved(merge.guarded_push),
    "github.list_issues": identity.resolved(precheck.repo_access),
    "github.get_issue": identity.resolved(precheck.repo_access),
    "github.create_issue": identity.resolved(precheck.repo_access),
    "github.update_issue": identity.resolved(precheck.repo_access),
    "github.update_pull_request": identity.resolved(precheck.repo_access),
    "github.list_pull_requests": identity.resolved(precheck.repo_access),
    "github.request_connection": precheck.verified_connection,
    "github.list_identities": listing.check,
    "github.merge_base": identity.resolved(merge_base.check),
    "github.list_reviews": identity.resolved(precheck.repo_access),
    "github.get_checks": identity.resolved(precheck.repo_access),
    "github.merge": identity.resolved(merge.merge_check),
    "github.rebase": identity.resolved(rebase.check),
    "github.bundle": identity.resolved(bundle.check),
    "github.list_commits": identity.resolved(precheck.repo_access),
}
