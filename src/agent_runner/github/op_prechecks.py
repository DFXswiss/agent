"""Pre-checks of this area's operation types (`<area>/op_prechecks.py:PRECHECKS`, RUN-07 / ADR-041).

Every `github.*` type resolves the GitHub identity it acts with first (`identity.resolved`, KOR-47, ADR-078 section
3), except `github.request_connection` (the task owner's own connection) and `github.list_identities` (no
connection needed; its pre-check only notes the task owner and the identity the resolution picks now; ADR-636). The
types that write a comment or a pull request text pass the comment gate after the repository check (`text_gate.checked`,
ADR-382); `github.comment` then reads the facts of the pull request's review comments for the hub
(`review_once.checked`, ADR-1145).
Every type that writes a text - comments, pull requests, issues, commit messages - refuses a vendor or model
name of AI in it first (`text_gate.vendor_free`, ADR-657). `github.rerun` reads the facts of the run for the hub,
among them whether it belongs to a pull request of the task (`actions.rerun_check`), and the hub decides whether the
session may re-run it (ADR-3800 section 3, rule E-76); only towards a hub before `limits.api` 20 does the device refuse
every run but the task's own. `github.workflow_dispatch` reads the open pull requests of its branch for the hub, which
decides whether one is the task's (ADR-1259 section 3, rule E-76), and that the workflow declares `workflow_dispatch`
there (`dispatch.check`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github import (
    actions,
    bundle,
    checkout,
    commit,
    dispatch,
    identity,
    listing,
    merge,
    merge_base,
    precheck,
    rebase,
    review_once,
    text_gate,
)

PRECHECKS: dict[str, Callable[..., Any]] = {
    "github.list_repositories": identity.resolved(precheck.list_repositories),
    "github.get_pull_request": identity.resolved(precheck.repo_access),
    "github.create_branch": identity.resolved(precheck.repo_access),
    "github.delete_branch": identity.resolved(precheck.repo_access),
    "github.create_pull_request": identity.resolved(text_gate.checked),
    "github.comment": identity.resolved(review_once.checked),
    "github.checkout": identity.resolved(checkout.check),
    "github.commit": identity.resolved(commit.check),
    "github.push": identity.resolved(merge.guarded_push),
    "github.list_issues": identity.resolved(precheck.repo_access),
    "github.get_issue": identity.resolved(precheck.repo_access),
    "github.create_issue": identity.resolved(text_gate.issue_checked),
    "github.update_issue": identity.resolved(text_gate.issue_checked),
    "github.update_pull_request": identity.resolved(text_gate.checked),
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
    "github.get_job_logs": identity.resolved(precheck.repo_access),
    "github.rerun": identity.resolved(actions.rerun_check),
    "github.workflow_dispatch": identity.resolved(dispatch.check),
}
