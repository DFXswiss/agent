"""The operation types the hub knows and their duplicate windows (03-api.md section 9, `contracts/ops/`).

`OPERATION_TYPES` is check H3 of the registration (03-api.md section 8.3): a type outside it is `rejected` with
`unknown_type`. Every known type is enabled, except the types of a feature that is off in the hub's environment
(`FEATURE_TYPES`, ADR-906 section 11): they are unknown there. `WINDOWS` holds the duplicate
window of every type with a dedupe field set (`contracts/ops/dedupe-fields.json`); a type without one has duplicate
protection only through an idempotency key, whose window is `IDEMPOTENCY_WINDOW` (the hub only sees the tag and cannot
tell the two cases apart, 04-crypto.md section 4.10). Tests compare both with the contracts.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from types import MappingProxyType

OPERATION_TYPES = frozenset(
    {
        "github.list_repositories",
        "github.checkout",
        "github.get_pull_request",
        "github.create_branch",
        "github.commit",
        "github.push",
        "github.create_pull_request",
        "github.comment",
        "subagent.request",
        "subagent.instruct",
        "subagent.stop",
        "task.set_title",
        "task.complete",
        "workvm.request",
        "workvm.release",
        "test.run",
        "browser.open",
        "browser.close",
        "github.list_issues",
        "github.get_issue",
        "github.create_issue",
        "github.update_issue",
        "github.update_pull_request",
        "github.list_pull_requests",
        "github.request_connection",
        "human.question",
        "human.approval",
        "person.request",
        "github.list_identities",
        "github.merge_base",
        "github.list_reviews",
        "github.get_checks",
        "review.verdict",
        "security.report",
        "github.merge",
        "mail.find",
        "mail.draft",
        "mail.send",
        "mail.label",
        "mac.request",
        "mac.release",
        "dfx.debug",
        "task.mode",
        "github.rebase",
        "github.bundle",
        "github.list_commits",
        "github.get_job_logs",
        "github.rerun",
        "github.workflow_dispatch",
        "cloudflare.pages_deploy",
        "cloudflare.pages_rollback",
        "loki.query",
        "web.request",
        "monitor.set_check",
        "monitor.result",
        "monitor.mute",
        "monitor.configure",
        "host.exec",
        "host.file",
        "host.applescript",
        "host.browser.navigate",
        "host.browser.snapshot",
        "host.browser.click",
        "host.browser.type",
        "host.browser.evaluate",
        "host.browser.screenshot",
        "telegram.find",
        "telegram.send",
        # ADR-1049 section 8: only while the feature `milestones` is on (`agent_hub.operations.register`, H3)
        "milestone.list",
        "milestone.show",
        "milestone.link_pr",
        "milestone.link_task",
        # pull-request-records.md, "The to-do list of a task": only while the feature `task_todos` is on
        # (`agent_hub.records.operations`)
        "task.todo_list",
        "task.todo_add",
        "task.todo_done",
        "task.todo_drop",
        "task.capture",
        "pull.note",
        "pull.note_list",
        # ADR-889, addendum of 2026-12-29: only while `ci_start_action` is on (`agent_hub.cistart.operations`)
        "ci.rerun",
        # ADR-4767: only from the main session of a hosted orchestrator (`agent_hub.personacts.rulesops`)
        "github.release_rules",
        # a session deletes a branch at the head it names (`agent_runner.github.branches.delete_branch`)
        "github.delete_branch",
    }
)
FEATURE_TYPES: Mapping[str, str] = MappingProxyType(
    {
        **dict.fromkeys(("milestone.list", "milestone.show", "milestone.link_pr", "milestone.link_task"), "milestones"),
        **dict.fromkeys(("task.todo_list", "task.todo_add", "task.todo_done", "task.todo_drop"), "task_todos"),
        "ci.rerun": "ci_start_action",
    }
)
"""The types of a feature (`agent_hub.features`): unknown while the feature is off (ADR-1049 section 10)."""
SUBAGENT_REQUEST = "subagent.request"
PERSON_REQUEST = "person.request"
"""The retired open step of a person (ADR-351, ADR-2911): the hub refuses it like a question; the tasks captured before
stay (`agent_hub.attention.steps`)."""
QUESTIONS = frozenset({"human.question", "human.approval"})
"""The retired questions (ADR-2911)."""
QUESTION_REFUSED = "question_needs_reason"
"""The code of a refused request to a person, one every published runner and client knows (ADR-2194)."""
TASK_CAPTURE = "task.capture"
"""A session captures the task that repairs an ignored entry of a repository's lists (ADR-2778)."""
PULL_NOTE, PULL_NOTE_LIST = "pull.note", "pull.note_list"
"""A session writes a note about a pull request, or reads the notes of one (ADR-2925, `agent_hub.records.notes`)."""
HUMAN_TYPES = QUESTIONS | {PERSON_REQUEST}
"""Operations that turn to a person (KOR-39, ADR-351), all retired (ADR-2911 as amended by #3282): the hub knows the
types, so an older runner gets an answer it understands. A subagent's are denied (check H4), a main session's rejected
(check H4a, `QUESTION_REFUSED`): a session does the work."""
TASK_COMPLETE = "task.complete"
MAIN_ONLY = HUMAN_TYPES | {TASK_COMPLETE}
"""Operations denied to a subagent (check H4): the retired requests to a person, and booking the task as done
(HOT-53)."""
WINDOWS: Mapping[str, int] = MappingProxyType(
    {
        "github.checkout": 600,
        "github.create_branch": 86400,
        "github.commit": 86400,
        "github.push": 86400,
        "github.create_pull_request": 604800,
        "github.comment": 86400,
        "github.create_issue": 86400,
        "subagent.request": 600,
        "review.verdict": 2592000,
        "github.merge": 86400,
        "github.rerun": 86400,
        "github.workflow_dispatch": 600,
    }
)
IDEMPOTENCY_WINDOW = 86400


def window(op_type: str) -> timedelta:
    """How long an accepted operation of the type holds its dedupe slot."""
    return timedelta(seconds=WINDOWS.get(op_type, IDEMPOTENCY_WINDOW))
