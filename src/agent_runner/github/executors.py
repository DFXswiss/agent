"""Executors of the GitHub area, parts I and II (`<area>/executors.py:EXECUTORS`, ADR-027 section 4; 05-runner.md
section 12.1): REST, Git data over the Git protocol (ADR-370) and one GraphQL mutation for a draft (HOT-30), with the
GitHub identity each operation's pre-check resolved for its task owner (`ops.executor`, `github.identity`, KOR-47; the
owner is `credentials.acting.identity_user`'s, ADR-636); checkout, commit and push (RUN-10) in their own modules; the
issue types, the pull-request list and the connection request (KOR-25) in `issues`, `pull_list` and `connection`; the
identity list (KOR-47) in `listing`; the merge of a pull request's base into the workspace (KOR-48) in `merge_base`;
reviews and checks (KOR-51) in `merge`; the merge of a pull request as the hub's merge request, never a merge of the
device (ADR-1905), in `merge_answer`; the change of a pull request's title, text, draft state and labels (HOT-30) in
`pull_update`; the commits of a repository as a Git bundle (HOT-58) in `bundle`; the commits of a pull request with
GitHub's verification (FIX-03) in `push`; the logs of failed GitHub Actions jobs and the re-run of a run (ADR-552) in
`actions`; the start of an allowed workflow (ADR-1259) in `dispatch`.
"""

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
    dispatch,
    issues,
    listing,
    merge,
    merge_answer,
    merge_base,
    ops,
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
    "github.delete_branch": branches.execute_delete,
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
    "github.list_pull_requests": pull_list.execute,
    "github.request_connection": connection.execute,
    "github.list_identities": listing.execute,
    "github.merge_base": merge_base.execute,
    "github.list_reviews": ops.executor(merge.list_reviews),
    "github.get_checks": ops.executor(merge.get_checks),
    "github.merge": merge_answer.execute,  # ADR-1905: the hub's merge request; the device merges nothing
    "github.rebase": rebase.execute,
    "github.bundle": bundle.execute,
    "github.list_commits": push.execute_list_commits,
    "github.get_job_logs": actions.execute_get_job_logs,
    "github.rerun": actions.execute_rerun,
    "github.workflow_dispatch": dispatch.execute,
}
