"""Executors of the GitHub area, parts I and II (`<area>/executors.py:EXECUTORS`, ADR-027 section 4; 05-runner.md
section 12.1): REST only (one GraphQL mutation for a pull request's draft state, HOT-30), with the GitHub identity each
operation's pre-check resolved for the task owner (`ops.executor`, `github.identity`, KOR-47, ADR-628; the identity
person is `credentials.acting.identity_user`'s); checkout, commit and push (RUN-10) in their own modules; the issue
types, the pull-request list and the connection request (KOR-25) in `issues`, `pull_list` and `connection`; the
identity list (KOR-47) in `listing`; the merge of a pull request's base into the workspace (KOR-48) in
`merge_base`; reviews, checks and the merge of a pull request (KOR-51) in `merge`; the change of a pull request's
title, text, draft state and labels (HOT-30) in `pull_update`; the close of a replaced pull request (ADR-841) in
`pull_close`; the commits of a repository as a Git bundle (HOT-58)
in `bundle`; the commits of a pull request with GitHub's verification (FIX-03) in `push`; the logs of failed GitHub
Actions jobs and the re-run of a run (ADR-552) in `actions`."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github import (
    actions,
    branches,
    bundle,
    checkout,
    comments,
    commit,
    connection,
    issues,
    listing,
    merge,
    merge_base,
    ops,
    pull_close,
    pull_list,
    pull_update,
    pulls,
    push,
    rebase,
    repos,
)

EXECUTORS: dict[str, Callable[..., Any]] = {
    "github.list_repositories": repos.execute,
    "github.get_pull_request": pulls.execute_get,
    "github.create_branch": branches.execute,
    "github.create_pull_request": pulls.execute_create,
    "github.comment": comments.execute,
    "github.checkout": checkout.execute,
    "github.commit": commit.execute,
    "github.push": push.execute,
    "github.list_issues": issues.execute_list,
    "github.get_issue": issues.execute_get,
    "github.create_issue": issues.execute_create,
    "github.update_issue": issues.execute_update,
    "github.update_pull_request": pull_update.execute,
    "github.close_pull_request": pull_close.execute,
    "github.list_pull_requests": pull_list.execute,
    "github.request_connection": connection.execute,
    "github.list_identities": listing.execute,
    "github.merge_base": merge_base.execute,
    "github.list_reviews": ops.executor(merge.list_reviews),
    "github.get_checks": ops.executor(merge.get_checks),
    "github.merge": ops.executor(merge.merge),
    "github.rebase": rebase.execute,
    "github.bundle": bundle.execute,
    "github.list_commits": push.execute_list_commits,
    "github.get_job_logs": actions.execute_get_job_logs,
    "github.rerun": actions.execute_rerun,
}
