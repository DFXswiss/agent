"""Formal checks of every operation type on plaintext (03-api.md section 9; 05-runner.md section 12 step 3; ADR-012).

`check(request)` repeats the parameter schema of `contracts/ops/<type>.params.json` (closed objects, integers never
booleans; the guest's `local_check:"passed"` is only a hint) and adds the rules a schema cannot express, in this order
(the first failing step gives the code):

0. the size of a VM `workvm.request` and `test.run` start (`SIZED`, `_size_check`): a size name `size` or `cpus`
   that is no size of a class table (1, 2, 4, 8, 12 on M6; 1, 2, 4, 8, 16 on M5) is `vm_size_invalid` with the fixed
   sentence of `agent_runner.vm_size` and the reason; then a `test.run` whose `timeout_seconds` is above the work
   time of its VM (`_timeout_check`) is `params_invalid` with the fixed sentence of `agent_guest.run_timeout`, which
   names the limit (ADR-1849);
1. type known (`unknown_type`), parameters (`params_invalid` with every JSON pointer, at most 32): required and
   unknown keys, types, lengths in code points, `repo`, branch rules (`refs/heads/` removed first), `ref` (branch or
   tag name or 7-64 hex SHA), full SHAs, PR numbers, single-line title, model ID syntax, label names, pages, the
   question of `human.question` / `human.approval` (1-4000 characters); `github_identity`, `author`, `committer` and
   `co_authors` are identity and user IDs (canonical UUIDs, never free text); `github.commit`: a message without a
   trailer-like line `co-authored-by:`, `signed-off-by:` or `committed-by:` (any case, leading spaces allowed) and
   every co-author once (`params_invalid`, KOR-47); `merge` (only `true`) without `paths`, `decisions` only with
   `merge`, each decided path once (`params_invalid`) and valid (`path_invalid`, KOR-48); `github.update_issue`
   names at least one of `state`, `title`, `body`, `labels`, and `state_reason` only together with a fitting
   `state` (`reopened` with `open`, `completed`/`not_planned` with `closed`; `params_invalid`; the contract leaves
   this to the runner, KOR-25); `github.update_pull_request` names at least one of `title`, `body`, `draft`,
   `labels` (`params_invalid`, HOT-30; it has no field that merges, closes or approves); `github.get_job_logs` names
   exactly one of `run_id`, `ref` and `number` (`params_invalid`, ADR-552); `task.capture` names a new task by `title`
   and `text`, or `task_id`, or `number` (`params_invalid`, ADR-2778); a type whose contract holds rules that
   admit or refuse (`github.workflow_dispatch`: its allowlist, its hard deny and its ref rules, ADR-1259) is validated
   with that contract part itself (`contract.check`, a byte copy of `contracts/workflow-dispatch.json`,
   `params_invalid` with pointers; rule E-76: no rule of the runner admits a workflow); `loki.query`: the rules
   between the fields of its time range (`loki.window.check`, `params_invalid` with pointers, ADR-775 section 4);
   `web.request`: the address and the rules between its fields (`vaultuse.web.check`, `params_invalid` with
   pointers, ADR-904 S1b);
   `mail.draft`, `mail.send`: at most 50 recipients together; `mail.label`: at least one of `add`, `remove`, `move`
   (`mail.rules`, `params_invalid` with pointers, ADR-904 S2a);
   `telegram.find`: `query` and `before_id` only with `chat`, no control character in `query`; `telegram.send`: a
   text of at most 4096 UTF-16 code units without a lone surrogate (`vaultuse.telegramform.find_check`, `send_check`,
   `params_invalid` with pointers, ADR-904 S2b);
2. commit paths (`path_invalid`, with pointers): relative, no empty, `.`, `..` or `.git` segment;
3. repository allow-list of the workgroup settings when it is set (`repo_not_allowed`; every repository a request
   names: `repo` of every type with it, so not `github.list_repositories` and `github.request_connection`, and the
   `upstream` of `github.rebase`, whose default - the fork's parent - its pre-check checks; without a list every
   repository passes, KOR-30);
4. protected branches (`branch_protected`): the branch of `create_branch`, `delete_branch`, `commit`, `push`, the
   head of a pull request and the `ref` of `workflow_dispatch`;
5. a GitHub identity may be available for the task (`github_not_connected`, every `github.*` type but
   `github.list_identities`; `credentials.acting`: the task owner's records, ADR-636; which identity, and whether the
   task may use it, the pre-check decides, KOR-47);
6. `github.push`: the commit was created by an earlier `github.commit` of this task (`not_found`); `github.rebase`:
   an `expected_sha` was created by this task (`not_found`; its pre-check proves the branch head is such a commit);
7. `subagent.request`: no rule of the device judges `model_id` beyond its syntax (step 1; rule E-76, ADR-820, ADR-1882
   amendment of 2026-12-22). Whether the model may run the hub decides alone, in its check H4b
   (`agent_hub.operations.register._combination_refusal`): a model outside the task's pin is `params_invalid`, one of
   a task without a pin that no access kind of the hub's catalog offers is `model_not_allowed`, and only the reviewer
   the hub decided (ADR-1882 decision 4) leaves either. Which access serves the child the hub orders with the
   registration's answer (`child_access`, ADR-818 section 5). Whether the `session_id` of `subagent.instruct` /
   `subagent.stop` names a running child of the session is the subagent area's pre-check
   (`subagents/target_checks.py`).
8. `human.question` / `human.approval` / `person.request`: the optional `reason` has the form of a reason name (step
   1, `agent_guest.questions.REASON_RE`); whatever it names, the rules area's pre-check
   (`agent_runner.rules.questions`) and the hub refuse the operation of a session (ADR-2911).

The result is the **effective** parameter set: branch names without `refs/heads/`, and `draft` of a pull request
taken from the settings' `pr_draft_default` when the session left it out. Checks that need GitHub or the workspace
(`repo_not_accessible`, commit snapshot, sizes, secret scan) are pre-checks of the executor packages
(`extensions.PRECHECKS`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agent_guest import questions as question_rule
from agent_guest import run_timeout
from agent_runner import vm_size
from agent_runner.dfxdebug import dto
from agent_runner.loki import window
from agent_runner.mail import rules as mail_rules
from agent_runner.operations import contract, notice_record, rules
from agent_runner.operations.extensions import CheckFailed
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.profiles.model import NAME_RE as PROFILE_NAME_RE
from agent_runner.vaultuse import telegramform, web
from agent_runner.workvm import sync

MAX_POINTERS = 32
NOT_CONNECTED = "The task owner has not connected GitHub, and no company account acts for this workgroup."
NOT_ALLOWED = "The repository is not allowed for this workgroup."
REPO_FIELDS = ("repo", "upstream")
"""The parameters that name a repository; each one must be on the workgroup's list when it is set (step 3)."""
MAX_NUMBER = 2_147_483_647
MAX_GITHUB_ID = 9_007_199_254_740_991
"""`contracts/ops/objects.json#/$defs/github_id` (a run or job ID of GitHub Actions, ADR-552)."""
JOB_FILTER_MAX = 100
JOB_SOURCES = ("run_id", "ref", "number")
"""`github.get_job_logs` names exactly one of them (ADR-552)."""
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
"""`contracts/common.json#/$defs/uuid` (UUIDv7, lower case)."""
TRAILER_RE = re.compile(r"^[ \t]*(co-authored-by|signed-off-by|committed-by):", re.IGNORECASE | re.MULTILINE)
"""A trailer-like line that would name an author (KOR-47, ADR-078 section 4)."""
MAX_CO_AUTHORS = 10
MODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
"""`contracts/common.json#/$defs/mode_name` (ADR-098 section 1)."""
LABEL_RE = re.compile(r"^[^,\x00-\x1f\x7f]{1,100}$")
"""A label name of the issue types: no comma (GitHub joins label filters with commas), no control character."""
MAX_LABELS = 20
MAX_PER_PAGE = 100
MAX_PAGE = 1000
MAX_COMMENT_DEPTH = 100000
"""How deep `github.get_issue` pages into an issue's comments: `comments_page` times `comments_per_page` at most this
(`_issue_read_check`), so a page of one reaches every comment a note names (`pages.MAX_COMMENT_DEPTH`, the same)."""
MAX_BODY_OFFSET = 262144
"""The highest `body_offset` of `github.get_issue` and `github.get_pull_request`: the longest body they read
(`pulls.MAX_TEXT`), so the next offset an answer names is always one the session may send."""
MAX_DECISIONS = 1000
EVIDENCE_ITEMS = 50
"""Items of `review.verdict` `evidence` (one message, ADR-094 section 4)."""
EVIDENCE_REF_LENGTH = 1000
CHOICES = ("head", "base", "deleted", "edited")
ISSUE_TITLE_MAX = 256
WORKFLOW_FILE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,94}\.ya?ml")
"""`contracts/ops/objects.json#/$defs/workflow_file`: a workflow's file name below `.github/workflows/` (ADR-1259)."""
INPUT_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
MAX_INPUTS = 10
MAX_INPUT_LENGTH = 1000
"""`inputs` of `github.workflow_dispatch`: at most `MAX_INPUTS` names, each with a text of at most `MAX_INPUT_LENGTH`
characters (`contracts/ops/objects.json#/$defs/params_github_workflow_dispatch`)."""
UPDATE_FIELDS = ("state", "title", "body", "labels")
PULL_UPDATE_FIELDS = ("title", "body", "draft", "labels")

Rule = Callable[[object], bool]


def _text(low: int, high: int) -> Rule:
    return lambda value: isinstance(value, str) and low <= len(value) <= high


def _number(value: object) -> bool:
    return type(value) is int and 1 <= value <= MAX_NUMBER


def _github_id(value: object) -> bool:
    return type(value) is int and 1 <= value <= MAX_GITHUB_ID


def _paths(value: object) -> bool:
    # the item rules beyond "a string" are step 2 (`path_invalid`)
    return (
        isinstance(value, list)
        and 1 <= len(value) <= rules.COMMIT_LIMITS["files"]
        and all(isinstance(item, str) for item in value)
    )


def _range(low: int, high: int) -> Rule:
    return lambda value: type(value) is int and low <= value <= high


def _one_of(*values: str) -> Rule:
    return lambda value: isinstance(value, str) and value in values


_cpus = _range(vm_size.MIN_CPUS, vm_size.MAX_CPUS)
"""The cores of a VM (`agent_runner.vm_size`); `_size_check` refuses other values as `vm_size_invalid` first."""


def _co_authors(value: object) -> bool:
    # duplicates are a rule of their own (`_commit_check`)
    return (
        isinstance(value, list)
        and 1 <= len(value) <= MAX_CO_AUTHORS
        and all(isinstance(item, str) and _UUID_RE.fullmatch(item) is not None for item in value)
    )


def _decisions(value: object) -> bool:
    # paths beyond "a string" and duplicates are rules of their own (`_merge_check`)
    return (
        isinstance(value, list)
        and 1 <= len(value) <= MAX_DECISIONS
        and all(
            isinstance(item, dict)
            and set(item) == {"path", "choice"}
            and isinstance(item["path"], str)
            and item["choice"] in CHOICES
            for item in value
        )
    )


def _labels(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= MAX_LABELS
        and all(isinstance(item, str) and LABEL_RE.fullmatch(item) is not None for item in value)
    )


def _workflow_file(value: object) -> bool:
    return isinstance(value, str) and WORKFLOW_FILE_RE.fullmatch(value) is not None


def _inputs(value: object) -> bool:
    """`inputs` of `github.workflow_dispatch` (`MAX_INPUTS`, `INPUT_NAME_RE`, `MAX_INPUT_LENGTH`)."""
    return (
        isinstance(value, dict)
        and len(value) <= MAX_INPUTS
        and all(
            isinstance(name, str)
            and INPUT_NAME_RE.fullmatch(name) is not None
            and isinstance(text, str)
            and len(text) <= MAX_INPUT_LENGTH
            for name, text in value.items()
        )
    )


REPO: Rule = rules.repo_valid
BRANCH: Rule = rules.branch_valid
REF: Rule = rules.ref_valid
SHA: Rule = lambda value: isinstance(value, str) and rules.FULL_SHA_RE.fullmatch(value) is not None  # noqa: E731
BOOL: Rule = lambda value: isinstance(value, bool)  # noqa: E731
QUESTION: Rule = _text(1, rules.QUESTION_LIMITS["question_max_length"])
MODEL: Rule = lambda value: isinstance(value, str) and _MODEL_ID_RE.fullmatch(value) is not None  # noqa: E731
PROFILE: Rule = lambda value: isinstance(value, str) and PROFILE_NAME_RE.fullmatch(value) is not None  # noqa: E731
DIRECTION: Rule = _one_of("desc", "asc")
EVIDENCE_KINDS = frozenset({"operation", "test_run", "security_report", "url", "note"})
FINDING_LEVELS = frozenset({"critical", "high", "medium", "low", "info"})
_TOOL_RE = re.compile(r"[A-Za-z0-9._+-]{1,64}")
_RUN_ID_RE = re.compile(r"tr-[0-9a-f]{12}")


def _pull_request(value: object) -> bool:
    """`subagent.request` `pull_request`: the pull request a Review 1 is for (ADR-4487). It names a fact for the hub and
    lets nobody read or write the repository, so the workgroup's list (step 3) does not judge it."""
    return (
        isinstance(value, dict)
        and set(value) == {"repo", "number"}
        and REPO(value["repo"])
        and _number(value["number"])
    )


def _evidence(value: object) -> bool:
    """`review.verdict` `evidence`: at most 50 `{kind, ref}` (one message, ADR-094 section 4)."""
    return (
        isinstance(value, list)
        and len(value) <= EVIDENCE_ITEMS
        and all(
            isinstance(item, dict)
            and set(item) == {"kind", "ref"}
            and item["kind"] in EVIDENCE_KINDS
            and isinstance(item["ref"], str)
            and 1 <= len(item["ref"]) <= EVIDENCE_REF_LENGTH
            for item in value
        )
    )


def _findings(value: object) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == FINDING_LEVELS
        and all(type(count) is int and count >= 0 for count in value.values())
    )


FINDING_CLASSES = frozenset({"merge_blocker", "task_todo", "hint"})
FINDING_HARMS = frozenset({"build", "regression", "security", "data", "money", "rule", "false_rule"})
FINDING_TEXT: Rule = _text(1, 300)
"""The words of a finding, those of the to-do it becomes; they stay sealed in the parameters (`review_record.field`)."""
RECORD_FINDINGS = 100
"""`contracts/ops/objects.json#/$defs/review_record` (pull request records): the form of the findings; the hub refuses
more than 50 with its own reason (`findings_limit`), as every other rule of a record (check H3f)."""


def _id(value: object) -> bool:
    """`value` is the text of an ID; anything else is False, never an exception (a malformed `reopens` fails the form
    check like every other field)."""
    return isinstance(value, str) and _UUID_RE.fullmatch(value) is not None


def _finding(item: object) -> bool:
    return (
        isinstance(item, dict)
        and "class" in item
        and set(item) <= {"class", "harm", "reopens", "text"}
        and isinstance(item["class"], str)
        and item["class"] in FINDING_CLASSES
        and ("harm" not in item or (isinstance(item["harm"], str) and item["harm"] in FINDING_HARMS))
        and ("reopens" not in item or _id(item["reopens"]))
        and ("text" not in item or FINDING_TEXT(item["text"]))
    )


AUTOMERGE_CLASSES = frozenset({"bugfix", "feature_off", "tests"})
"""`automerge_class` of `contracts/ops/objects.json#/$defs/review_record`: the auto-merge class a review confirms, the
closed list of the hub (`agent_hub.records.lists.AUTOMERGE_CLASSES`)."""


def _record(value: object) -> bool:
    """`review.verdict` `record` (`contracts/ops/objects.json#/$defs/review_record`): run, complete passes, the model
    number of each lane, the findings in their order and, optionally, the auto-merge class the review confirms."""
    return (
        isinstance(value, dict)
        and set(value) - {"automerge_class"} == {"run", "passes", "models", "findings"}
        and (
            "automerge_class" not in value
            or (isinstance(value["automerge_class"], str) and value["automerge_class"] in AUTOMERGE_CLASSES)
        )
        and type(value["run"]) is int
        and value["run"] in (1, 2)
        and type(value["passes"]) is int
        and 1 <= value["passes"] <= 5
        and isinstance(value["models"], list)
        and 1 <= len(value["models"]) <= 8
        and all(MODEL(model) for model in value["models"])
        and isinstance(value["findings"], list)
        and len(value["findings"]) <= RECORD_FINDINGS
        and all(_finding(item) for item in value["findings"])
    )


RELEASE_TYPES = frozenset({"release_review", "security_review"})
RELEASE_OUTCOMES = frozenset({"pass", "fail"})
RELEASE_FINDINGS = 1000
"""`contracts/ops/objects.json#/$defs/release_record` (pull request records, kind `release`): the form of the facts;
the hub refuses a pass that names findings with its own reason (`release_facts`, check H3f)."""


def _release_record(value: object) -> bool:
    """`github.comment` `release_record` (`contracts/ops/objects.json#/$defs/release_record`): the head, the type, the
    outcome and the count of findings of the release review or security review the comment gives."""
    return (
        isinstance(value, dict)
        and set(value) == {"head_sha", "type", "outcome", "findings"}
        and SHA(value["head_sha"])
        and isinstance(value["type"], str)
        and value["type"] in RELEASE_TYPES
        and isinstance(value["outcome"], str)
        and value["outcome"] in RELEASE_OUTCOMES
        and type(value["findings"]) is int
        and 0 <= value["findings"] <= RELEASE_FINDINGS
    )


VISUAL_STATUSES = frozenset({"added", "modified", "removed", "renamed"})
VISUAL_DEFECTS = 50
VISUAL_FILES = 100
"""`contracts/ops/objects.json#/$defs/visual_review` (pull request records, ADR-1525): the defects and the changed
baselines of a visual review, the limits of `agent_hub.records.lists`."""
_BLOB_RE = re.compile(r"[0-9a-f]{40}")
_VISUAL_PATH_MAX = 1024


def _visual_file(item: object) -> bool:
    """One changed baseline: its status a str of `VISUAL_STATUSES` (its type first: a list or an object is no member
    and never raises), the path, the previous path of a rename and the blob SHA."""
    if not isinstance(item, dict):
        return False
    status = item.get("status")
    if not isinstance(status, str) or status not in VISUAL_STATUSES:
        return False
    keys = {"status", "path", "sha"} | ({"previous"} if status == "renamed" else set())
    return (
        set(item) == keys
        and all(
            isinstance(item[name], str) and 1 <= len(item[name]) <= _VISUAL_PATH_MAX
            for name in ("path", "previous")
            if name in item
        )
        and isinstance(item["sha"], str)
        and _BLOB_RE.fullmatch(item["sha"]) is not None
    )


def _visual(value: object) -> bool:
    """`review.verdict` `visual` (`contracts/ops/objects.json#/$defs/visual_review`): the reviewed head, the defects and
    the changed baselines, each path once."""
    if not isinstance(value, dict) or set(value) != {"base_sha", "defects", "files"}:
        return False
    files = value["files"]
    if not SHA(value["base_sha"]) or type(value["defects"]) is not int or not 0 <= value["defects"] <= VISUAL_DEFECTS:
        return False
    if not isinstance(files, list) or not 1 <= len(files) <= VISUAL_FILES or not all(map(_visual_file, files)):
        return False
    paths = [item["path"] for item in files] + [item["previous"] for item in files if "previous" in item]
    return len(set(paths)) == len(paths)


EVIDENCE: Rule = _evidence
FINDINGS: Rule = _findings
RECORD: Rule = _record
RELEASE_RECORD: Rule = _release_record
VISUAL: Rule = _visual
TOOL: Rule = lambda value: isinstance(value, str) and _TOOL_RE.fullmatch(value) is not None  # noqa: E731
RUN_ID: Rule = lambda value: isinstance(value, str) and _RUN_ID_RE.fullmatch(value) is not None  # noqa: E731
UUID: Rule = lambda value: isinstance(value, str) and _UUID_RE.fullmatch(value) is not None  # noqa: E731
_CWD_RE = re.compile(r"/[^\x00]{0,4095}", re.DOTALL)
_BROWSER_URL_RE = re.compile(r"https?://[^\x00-\x20\x7f]{1,4088}")
_TIME_RE = re.compile(
    r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z"
)
_MAILBOX_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_MAIL_TEXT_RE = re.compile(r"[ !#-\[\]-~]{1,200}")
_ENTRY_RE = re.compile(r"[!-~]([ -~]{0,198}[!-~])?")
_CHECK_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_MAIL_ID_RE = re.compile(r"(inbox|spam):[1-9][0-9]{0,9}")
# ADR-904 stage S2a (`contracts/ops/objects.json` `mail_address`, `mail_subject`, `mail_flag`)
# an address of at most 254 characters (the contract's `maxLength`, RFC 5321); a subject without a character that ends
# a line for Python's `str.splitlines` (C0 controls, DEL, NEL, LINE and PARAGRAPH SEPARATOR), which `EmailMessage`
# refuses in a header; a subject and a body only of text UTF-8 can encode (no lone surrogate, which JSON can carry but a
# mail cannot); the addresses, the mailbox, the id and the flags are ASCII by their patterns; an address's local part
# is an RFC 5322 dot-atom (no leading, trailing or double dot, which a header refuses) and never holds `=?`, the start
# of an RFC 2047 encoded word, which a header parser would decode into other addresses (Review 2 of #967)
_MAIL_ADDRESS_RE = re.compile(
    r"(?=.{3,254}\Z)(?=[^@]{1,64}@)(?!.*=\?)[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}",
    re.DOTALL,
)
_MAIL_SUBJECT_RE = re.compile(r"[^\x00-\x1f\x7f\x85\u2028\u2029\ud800-\udfff]{0,998}")
_MAIL_BODY_RE = re.compile(r"[^\ud800-\udfff]{0,65536}", re.DOTALL)
_MAIL_FLAG_RE = re.compile(r"\$?[A-Za-z0-9_-]{1,63}")
_LOGQL_RE = re.compile(r"[ -~]{1,2048}")
_HOST_PATH_RE = re.compile(r"(/|~/)[^\x00-\x1f]{0,1022}")
"""`contracts/ops/objects.json#/$defs/params_host_exec/properties/cwd` (and the `path` of `host.file`)."""
_HOST_COMMAND_RE = re.compile(r"[^\x00]{1,8192}")
"""Also the `script` of `host.applescript` and the `expression` of `host.browser.evaluate` (ADR-904 stage S4b)."""
_HOST_URL_RE = re.compile(r"https?://[^\x00-\x20\x7f]{1,4088}")
_HOST_TARGET_RE = re.compile(r"[^\x00-\x1f]{1,256}")
_HOST_TEXT_RE = re.compile(r"[^\x00]{1,2000}")


def _matches(pattern: re.Pattern[str]) -> Rule:
    return lambda value: isinstance(value, str) and pattern.fullmatch(value) is not None


def _distinct(low: int, high: int, pattern: re.Pattern[str]) -> Rule:
    """A list of `low` to `high` distinct texts of `pattern` (ADR-904 stage S2a: recipients and flags)."""
    return lambda value: (
        isinstance(value, list)
        and low <= len(value) <= high
        and len(set(map(str, value))) == len(value)
        and all(isinstance(item, str) and pattern.fullmatch(item) is not None for item in value)
    )


MAIL_RECIPIENTS: Rule = _distinct(0, mail_rules.MAX_RECIPIENTS, _MAIL_ADDRESS_RE)
MAIL_FLAGS: Rule = _distinct(0, 10, _MAIL_FLAG_RE)
MAIL_MESSAGE: Mapping[str, Rule] = {
    "mailbox": _matches(_MAILBOX_RE),
    "to": MAIL_RECIPIENTS,
    "cc": MAIL_RECIPIENTS,
    "bcc": MAIL_RECIPIENTS,
    "subject": _matches(_MAIL_SUBJECT_RE),
    "body": _matches(_MAIL_BODY_RE),
}


_PAGES_PROJECT_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,57}")
_PAGES_BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}")
_COMMIT_HASH_RE = re.compile(r"[0-9a-f]{40}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_DEPLOYMENT_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _vm_dir(value: object) -> bool:
    """A relative path (ADR-524: `dir` and `functions` below `/workspace` of the work VM, `smoke_path` a file of `dir`,
    relative to it): no empty, `.` or `..` segment, no control character or backslash, no `.git` segment, at most
    1024 characters."""
    return isinstance(value, str) and len(value) <= 1024 and sync.valid_path(value) and not sync.is_git(value)


VAULT_ITEMS_MAX = 16
"""`contracts/common.json#/$defs/vault_vm_items` `maxItems` (ADR-904 stage S1c)."""
_VAULT_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
VAULT_FORMS = ("env", "file")


def _vault_items(value: object) -> bool:
    """`test.run` `vault` (`contracts/common.json#/$defs/vault_vm_items`, ADR-904 stage S1c): 1 to 16 `{item, name,
    as?}`, `item` a UUIDv7, `name` a variable name, `as` `env` (the default) or `file`. Distinct names are a rule of the
    run's precheck (`vaultuse.vm.check`); the hub decides the use."""
    return (
        isinstance(value, list)
        and 1 <= len(value) <= VAULT_ITEMS_MAX
        and all(
            isinstance(entry, dict)
            and {"item", "name"} <= set(entry) <= {"item", "name", "as"}
            and UUID(entry["item"])
            and isinstance(entry["name"], str)
            and _VAULT_NAME_RE.fullmatch(entry["name"]) is not None
            and entry.get("as", "env") in VAULT_FORMS
            for entry in value
        )
    )


RESULT_FILES_MAX = 50
RESULT_RUNS_MAX = 32
"""`files` and `files_from` of `contracts/ops/objects.json#/$defs/params_test_run`: their `maxItems` (ADR-2488)."""
_RESULT_FILE_RE = re.compile(r"[^/\x00-\x1f][^\x00-\x1f]{0,1023}")
RUN_MODELS_MAX = 4
RUN_TOKENS_MAX = 20_000_000


def _run_model(value: object) -> bool:
    """`test.run` `model` (`contracts/common.json#/$defs/run_model`, ADR-2970): the model access of the run, 1 to 4
    distinct model IDs and its token limit. Whether the session's access covers them the hub decides at the ticket."""
    if not isinstance(value, dict) or set(value) != {"models", "max_tokens"}:
        return False
    models = value["models"]
    return (
        isinstance(models, list)
        and 1 <= len(models) <= RUN_MODELS_MAX
        and all(MODEL(model) for model in models)
        and len(set(models)) == len(models)
        and _range(1, RUN_TOKENS_MAX)(value["max_tokens"])
    )


@dataclass(frozen=True)
class TypeRules:
    fields: Mapping[str, Rule]
    required: tuple[str, ...]


TYPES: Mapping[str, TypeRules] = {
    "github.list_repositories": TypeRules({"github_identity": UUID}, ()),
    "github.checkout": TypeRules({"repo": REPO, "ref": REF, "github_identity": UUID}, ("repo",)),
    # HOT-58: head and base commit as a Git bundle for the work VM
    "github.bundle": TypeRules({"repo": REPO, "ref": REF, "base": REF, "github_identity": UUID}, ("repo",)),
    "github.get_pull_request": TypeRules(
        {
            "repo": REPO,
            "number": _number,
            "brief": BOOL,
            "body_offset": _range(0, MAX_BODY_OFFSET),
            "github_identity": UUID,
        },
        ("repo", "number"),
    ),
    "github.create_branch": TypeRules(
        {"repo": REPO, "branch": BRANCH, "from": REF, "github_identity": UUID}, ("repo", "branch", "from")
    ),
    "github.commit": TypeRules(
        {
            "repo": REPO,
            "branch": BRANCH,
            "message": _text(1, rules.COMMIT_LIMITS["message_max_length"]),
            "paths": _paths,
            "github_identity": UUID,
            "author": UUID,
            "committer": UUID,
            "co_authors": _co_authors,
            "signing": _one_of("none", "key"),
            "merge": lambda value: value is True,
            "decisions": _decisions,
            "allow_empty": lambda value: value is True,
        },
        ("repo", "branch", "message"),
    ),
    "github.merge_base": TypeRules(
        {"repo": REPO, "number": _number, "discard": BOOL, "github_identity": UUID}, ("repo", "number")
    ),
    # ADR-094 section 4 (KOR-51)
    "github.list_reviews": TypeRules({"repo": REPO, "number": _number, "github_identity": UUID}, ("repo", "number")),
    "github.get_checks": TypeRules(
        {"repo": REPO, "ref": REF, "github_identity": UUID, "wait_seconds": _range(0, 1800)}, ("repo", "ref")
    ),
    # FIX-03: the commits of a pull request with GitHub's verification
    "github.list_commits": TypeRules({"repo": REPO, "number": _number, "github_identity": UUID}, ("repo", "number")),
    # ADR-552: the logs of the failed jobs of GitHub Actions runs (exactly one of run_id, ref, number), and a re-run
    "github.get_job_logs": TypeRules(
        {
            "repo": REPO,
            "run_id": _github_id,
            "ref": REF,
            "number": _number,
            "job": _text(1, JOB_FILTER_MAX),
            "github_identity": UUID,
        },
        ("repo",),
    ),
    "github.rerun": TypeRules(
        {"repo": REPO, "run_id": _github_id, "failed_only": BOOL, "github_identity": UUID}, ("repo", "run_id")
    ),
    # ADR-1259: the form; its allowlist, hard deny and ref rules are its contract's (`contract.check`)
    "github.workflow_dispatch": TypeRules(
        {
            "repo": REPO,
            "workflow": _workflow_file,
            "ref": BRANCH,
            "inputs": _inputs,
            "github_identity": UUID,
        },
        ("repo", "workflow", "ref"),
    ),
    "github.merge": TypeRules(
        {
            "repo": REPO,
            "number": _number,
            "head_sha": SHA,
            "method": _one_of("merge", "squash", "rebase"),
            "github_identity": UUID,
        },
        ("repo", "number", "head_sha"),
    ),
    "review.verdict": TypeRules(
        {
            "repo": REPO,
            "number": _number,
            "head_sha": SHA,
            "outcome": _one_of("passed", "rejected"),
            "summary": _text(1, 4000),
            "evidence": EVIDENCE,
            "record": RECORD,
            "visual": VISUAL,
        },
        ("repo", "number", "head_sha", "outcome", "summary"),
    ),
    "security.report": TypeRules(
        {
            "repo": REPO,
            "ref": REF,
            "tool": TOOL,
            "passed": BOOL,
            "findings": FINDINGS,
            "run_id": RUN_ID,
            "summary": _text(1, 4000),
        },
        ("repo", "ref", "tool", "passed", "findings"),
    ),
    "github.push": TypeRules(
        {"repo": REPO, "branch": BRANCH, "commit_sha": SHA, "github_identity": UUID}, ("repo", "branch", "commit_sha")
    ),
    # FIX-02: the task's own branch of a fork replayed onto a branch of its upstream, moved with a lease
    "github.rebase": TypeRules(
        {
            "repo": REPO,
            "branch": BRANCH,
            "onto": BRANCH,
            "upstream": REPO,
            "expected_sha": SHA,
            "github_identity": UUID,
        },
        ("repo", "branch", "onto"),
    ),
    "github.create_pull_request": TypeRules(
        {
            "repo": REPO,
            "head": BRANCH,
            "base": BRANCH,
            "title": _text(1, rules.PULL_REQUEST_LIMITS["title_max_length"]),
            "body": _text(0, rules.PULL_REQUEST_LIMITS["body_max_length"]),
            "draft": BOOL,
            "github_identity": UUID,
        },
        ("repo", "head", "base", "title"),
    ),
    "github.comment": TypeRules(
        {
            "repo": REPO,
            "number": _number,
            "body": _text(1, rules.COMMENT_LIMITS["body_max_length"]),
            "a38_review": BOOL,  # FIX-02: posted only when the A38 guard would count it
            "github_identity": UUID,
            "release_record": RELEASE_RECORD,  # pull request records, kind release (`operations.release_record`)
        },
        ("repo", "number", "body"),
    ),
    "github.list_issues": TypeRules(
        {
            "repo": REPO,
            "state": _one_of("open", "closed", "all"),
            "labels": _labels,
            "sort": _one_of("created", "updated", "comments"),
            "direction": DIRECTION,
            "per_page": _range(1, MAX_PER_PAGE),
            "page": _range(1, MAX_PAGE),
            "github_identity": UUID,
        },
        ("repo",),
    ),
    "github.get_issue": TypeRules(
        {
            "repo": REPO,
            "number": _number,
            "comments_page": _range(1, MAX_COMMENT_DEPTH),
            "comments_per_page": _range(1, MAX_PER_PAGE),
            "body_offset": _range(0, MAX_BODY_OFFSET),
            "comment_offset": _range(0, MAX_BODY_OFFSET),
            "github_identity": UUID,
        },
        ("repo", "number"),
    ),
    "github.create_issue": TypeRules(
        {
            "repo": REPO,
            "title": _text(1, ISSUE_TITLE_MAX),
            "body": _text(0, rules.COMMENT_LIMITS["body_max_length"]),
            "labels": _labels,
            "github_identity": UUID,
        },
        ("repo", "title"),
    ),
    "github.update_issue": TypeRules(
        {
            "repo": REPO,
            "number": _number,
            "state": _one_of("open", "closed"),
            "state_reason": _one_of("completed", "not_planned", "reopened"),
            "title": _text(1, ISSUE_TITLE_MAX),
            "body": _text(0, rules.COMMENT_LIMITS["body_max_length"]),
            "labels": _labels,
            "notice": notice_record.notice,
            "github_identity": UUID,
        },
        ("repo", "number"),
    ),
    # HOT-30: a pull request's title, text, draft state and labels; no state, merge or review field
    "github.update_pull_request": TypeRules(
        {
            "repo": REPO,
            "number": _number,
            "title": _text(1, rules.PULL_REQUEST_LIMITS["title_max_length"]),
            "body": _text(0, rules.PULL_REQUEST_LIMITS["body_max_length"]),
            "draft": BOOL,
            "labels": _labels,
            "notice": notice_record.notice,
            "github_identity": UUID,
        },
        ("repo", "number"),
    ),
    "github.list_pull_requests": TypeRules(
        {
            "repo": REPO,
            "state": _one_of("open", "closed", "all"),
            "base": BRANCH,
            "sort": _one_of("created", "updated"),
            "direction": DIRECTION,
            "per_page": _range(1, MAX_PER_PAGE),
            "page": _range(1, MAX_PAGE),
            "github_identity": UUID,
        },
        ("repo",),
    ),
    "github.request_connection": TypeRules({}, ()),
    "github.list_identities": TypeRules({}, ()),
    "subagent.request": TypeRules(
        {
            "purpose": _text(1, rules.SUBAGENT_LIMITS["purpose_max_length"]),
            "prompt": _text(1, rules.SUBAGENT_LIMITS["prompt_max_length"]),
            "model_id": MODEL,
            "github_identity": UUID,
            "profile": PROFILE,
            "pull_request": _pull_request,
        },
        ("purpose", "prompt"),
    ),
    # ADR-088 section 1: whether `session_id` names a running child of the session is the area's pre-check
    "subagent.instruct": TypeRules(
        {"session_id": UUID, "prompt": _text(1, rules.SUBAGENT_LIMITS["prompt_max_length"])}, ("session_id", "prompt")
    ),
    "subagent.stop": TypeRules({"session_id": UUID}, ("session_id",)),
    "task.set_title": TypeRules({"title": rules.title_valid}, ("title",)),
    "task.complete": TypeRules({"result": rules.result_valid}, ("result",)),
    # ADR-098 section 3 (KOR-75): whether the quote is the person's is the modes area's pre-check
    "task.mode": TypeRules(
        {
            "mode": lambda value: isinstance(value, str) and MODE_RE.fullmatch(value) is not None,
            "on": BOOL,
            "quote": _text(3, 1000),
        },
        ("mode", "on"),
    ),
    # docs/platform/spec/13-work-vm.md section 2 (ADR-059)
    "workvm.request": TypeRules(
        {
            # the cores of the VM, a size of the device class's table (1, 2, 4, 8, 12 on M6; 1, 2, 4, 8, 16 on M5);
            # RAM and disk from that row (`_size_check`, `agent_runner.vm_size`)
            "cpus": _cpus,
            "scope": _one_of("task", "session"),
            # the command the VM is for: its script's resource declaration may name the cores (ADR-390)
            "command": _text(1, 65536),
            "cwd": lambda value: isinstance(value, str) and _CWD_RE.fullmatch(value) is not None,
        },
        (),
    ),
    "workvm.release": TypeRules({"scope": _one_of("task", "session")}, ()),
    # docs/platform/spec/13-work-vm.md section 12 (ADR-080)
    "test.run": TypeRules(
        {
            "kind": _one_of("lint", "format", "unit", "integration", "security", "custom"),
            "command": _text(1, 65536),
            "cwd": lambda value: isinstance(value, str) and _CWD_RE.fullmatch(value) is not None,
            # at most the work time of the run's VM (`_timeout_check` refuses more with the sentence first, ADR-1849)
            "timeout_seconds": _range(1, run_timeout.MAX_SECONDS),
            "cpus": _cpus,
            # vault items of the run (ADR-904 stage S1c, `vaultuse.vm`)
            "vault": _vault_items,
            # result files of the run and earlier runs of the task (ADR-2488); `workvm.testrun` checks the paths further
            # and refuses both while the hub names no limits for them
            "files": _distinct(1, RESULT_FILES_MAX, _RESULT_FILE_RE),
            "files_from": _distinct(1, RESULT_RUNS_MAX, _RUN_ID_RE),
            "model": _run_model,
        },
        ("kind", "command"),
    ),
    # docs/platform/spec/13-work-vm.md section 13.1 (ADR-085)
    "browser.open": TypeRules(
        {
            "url": lambda value: isinstance(value, str) and _BROWSER_URL_RE.fullmatch(value) is not None,
            "idle_seconds": _range(60, 3600),
        },
        (),
    ),
    "browser.close": TypeRules({}, ()),
    # docs/platform/spec/17-dedicated-mac.md section 2 (ADR-325)
    "mac.request": TypeRules(
        {"purpose": _text(1, 500), "duration_minutes": _range(15, 10080), "scope": _one_of("task", "session")},
        ("purpose",),
    ),
    "mac.release": TypeRules({"scope": _one_of("task", "session")}, ()),
    # ADR-2194: `reason` has the form of a reason name here; whether it counts is the hub's question rule, applied by
    # the rules area's pre-check (`agent_runner.rules.questions`), also for `person.request`
    "human.question": TypeRules({"question": QUESTION, "reason": _matches(question_rule.REASON_RE)}, ("question",)),
    "human.approval": TypeRules({"question": QUESTION, "reason": _matches(question_rule.REASON_RE)}, ("question",)),
    # ADR-351: another person of the organization, reached through a task the hub captures for that person
    "person.request": TypeRules(
        {
            "person": UUID,
            "title": rules.title_valid,
            "text": QUESTION,
            "urgency": _one_of("low", "normal", "high", "urgent"),
            "reason": _matches(question_rule.REASON_RE),
        },
        ("person", "title", "text"),
    ),
    # ADR-099 section 4
    "mail.find": TypeRules(
        {
            "mailbox": _matches(_MAILBOX_RE),
            "from": _matches(_MAIL_TEXT_RE),
            "subject": _matches(_MAIL_TEXT_RE),
            "since": _matches(_TIME_RE),
            "until": _matches(_TIME_RE),
            "folder": _one_of("inbox", "spam", "all"),
            "limit": _range(1, 20),
            "body": BOOL,
            "id": _matches(_MAIL_ID_RE),
            "wait_seconds": _range(0, 300),
        },
        ("mailbox",),
    ),
    # ADR-904 stage S2a (the rules between the fields: `mail.rules`, step 1)
    "mail.draft": TypeRules(MAIL_MESSAGE, ("mailbox",)),
    "mail.send": TypeRules(
        {**MAIL_MESSAGE, "to": _distinct(1, mail_rules.MAX_RECIPIENTS, _MAIL_ADDRESS_RE)},
        ("mailbox", "to", "subject", "body"),
    ),
    "mail.label": TypeRules(
        {
            "mailbox": _matches(_MAILBOX_RE),
            "id": _matches(_MAIL_ID_RE),
            "add": MAIL_FLAGS,
            "remove": MAIL_FLAGS,
            "move": _one_of("inbox", "spam", "archive", "trash"),
        },
        ("mailbox", "id"),
    ),
    # ADR-110 section 4 (the WHERE tree's bounds and the value of a leaf by its operator: `dfxdebug.dto`)
    "dfx.debug": TypeRules(
        {
            "table": dto.table,
            "select": dto.select,
            "where": dto.where,
            "groupBy": dto.group_by,
            "orderBy": dto.order_by,
            "limit": _range(1, 10000),
            "offset": _range(0, 1000000),
        },
        ("table", "select", "limit"),
    ),
    # ADR-524 section 4 (whether the token is released and the project listed is the area's pre-check)
    "cloudflare.pages_deploy": TypeRules(
        {
            "project": _matches(_PAGES_PROJECT_RE),
            "branch": _matches(_PAGES_BRANCH_RE),
            "commit_hash": _matches(_COMMIT_HASH_RE),
            "commit_message": lambda value: isinstance(value, str) and 1 <= len(value) <= 2000 and "\x00" not in value,
            "dir": _vm_dir,
            "functions": _vm_dir,
            "digest": _matches(_SHA256_RE),
            "smoke_path": _vm_dir,
        },
        ("project", "branch", "commit_hash", "commit_message", "dir"),
    ),
    "cloudflare.pages_rollback": TypeRules(
        {"project": _matches(_PAGES_PROJECT_RE), "deployment_id": _matches(_DEPLOYMENT_ID_RE)},
        ("project", "deployment_id"),
    ),
    # ADR-775 section 4 (the rules between the fields of the time range: `loki.window.check`, step 1)
    "loki.query": TypeRules(
        {
            "query": _matches(_LOGQL_RE),
            "since_minutes": _range(1, 1440),
            "start": _matches(_TIME_RE),
            "end": _matches(_TIME_RE),
            "limit": _range(1, 1000),
            "direction": _one_of("backward", "forward"),
            "step": _range(1, 3600),
        },
        ("query",),
    ),
    # ADR-904 stage S1b (the rules between the fields: `vaultuse.web.check`, step 1)
    "web.request": TypeRules(
        {
            "item": UUID,
            "url": _text(1, web.MAX_URL),
            "method": _one_of(*web.METHODS),
            "place": _one_of(*web.PLACES),
            "headers": web.headers_valid,
            "body": _text(0, web.MAX_REQUEST_BODY),
            "timeout_seconds": _range(1, web.MAX_TIMEOUT),
        },
        ("item", "url"),
    ),
    # ADR-940 section 8 (P2): the operations of a monitor's session; the file of `monitor.set_check` is read by the
    # guest in the session's workspace (`agent_runner.monitor.executors`)
    "monitor.set_check": TypeRules(
        {"path": _vm_dir, "interpreter": _one_of("python3", "node", "bash")},
        ("path",),
    ),
    "monitor.result": TypeRules({"run_id": UUID}, ("run_id",)),
    "monitor.mute": TypeRules({"key": _text(1, 200), "hours": _range(1, 8760), "ack": BOOL}, ("key",)),
    "monitor.configure": TypeRules({"interval_s": _range(60, 86400)}, ("interval_s",)),
    # ADR-904 stage S4a (the laptop bridge checks the paths again on the laptop; the hub decides the use)
    "host.exec": TypeRules(
        {
            "command": _matches(_HOST_COMMAND_RE),
            "cwd": _matches(_HOST_PATH_RE),
            "timeout_seconds": _range(1, 600),
            "stdin": _text(0, 65536),
            "wait_seconds": _range(0, 300),
        },
        ("command",),
    ),
    "host.file": TypeRules(
        {
            "action": _one_of("read", "write"),
            "path": _matches(_HOST_PATH_RE),
            "content": _text(0, 174764),
            "encoding": _one_of("utf8", "base64"),
            "wait_seconds": _range(0, 300),
        },
        ("action", "path"),
    ),
    # ADR-904 stage S4b (the laptop checks every field again; the keychain refusal is the laptop's)
    "host.applescript": TypeRules(
        {
            "script": _matches(_HOST_COMMAND_RE),
            "timeout_seconds": _range(1, 600),
            "wait_seconds": _range(0, 300),
        },
        ("script",),
    ),
    "host.browser.navigate": TypeRules(
        {
            "url": _matches(_HOST_URL_RE),
            "wait_until": _one_of("load", "domcontentloaded"),
            "snapshot": BOOL,
            "wait_seconds": _range(0, 300),
        },
        ("url",),
    ),
    "host.browser.snapshot": TypeRules({"wait_seconds": _range(0, 300)}, ()),
    "host.browser.click": TypeRules(
        {"target": _matches(_HOST_TARGET_RE), "snapshot": BOOL, "wait_seconds": _range(0, 300)},
        ("target",),
    ),
    "host.browser.type": TypeRules(
        {
            "target": _matches(_HOST_TARGET_RE),
            "text": _matches(_HOST_TEXT_RE),
            "clear": BOOL,
            "submit": BOOL,
            "snapshot": BOOL,
            "wait_seconds": _range(0, 300),
        },
        ("target", "text"),
    ),
    "host.browser.evaluate": TypeRules(
        {"expression": _matches(_HOST_COMMAND_RE), "snapshot": BOOL, "wait_seconds": _range(0, 300)},
        ("expression",),
    ),
    "host.browser.screenshot": TypeRules(
        {"full_page": BOOL, "snapshot": BOOL, "wait_seconds": _range(0, 300)},
        (),
    ),
    # ADR-904 stage S2b (the rules between the fields: `vaultuse.telegramform.find_check` and `send_check`, step 1)
    "telegram.find": TypeRules(
        {
            "item": UUID,
            "chat": _matches(telegramform.CHAT_RE),
            "query": _text(1, telegramform.MAX_QUERY),
            "before_id": _range(1, 2**31 - 1),
            "limit": _range(1, telegramform.MAX_LIMIT),
        },
        ("item",),
    ),
    "telegram.send": TypeRules(
        {
            "item": UUID,
            "chat": _matches(telegramform.CHAT_RE),
            "text": _text(1, telegramform.MAX_TEXT),
            "reply_to": _range(1, 2**31 - 1),
        },
        ("item", "chat", "text"),
    ),
    # ADR-1049 section 8: the hub does the work when it accepts the registration
    "milestone.list": TypeRules({"state": _one_of("open", "ended")}, ()),
    "milestone.show": TypeRules({"milestone_id": UUID}, ("milestone_id",)),
    "milestone.link_pr": TypeRules(
        {"milestone_id": UUID, "repo": REPO, "number": _number}, ("milestone_id", "repo", "number")
    ),
    "milestone.link_task": TypeRules({"milestone_id": UUID}, ("milestone_id",)),
    # pull-request-records.md, "The to-do list of a task": the hub does the work when it accepts the registration
    "task.todo_list": TypeRules({"after": _range(0, MAX_NUMBER)}, ()),
    "task.todo_add": TypeRules({"text": _text(1, 300)}, ("text",)),
    "task.todo_done": TypeRules(
        {"todo_id": UUID, "repo": REPO, "number": _number, "head_sha": SHA}, ("todo_id", "repo", "number", "head_sha")
    ),
    "task.todo_drop": TypeRules({"todo_id": UUID}, ("todo_id",)),
    # ADR-2778: who repairs an ignored entry of a repository's lists, kept by the hub: a new task (title and text), an
    # existing task or an existing pull request of the repository (`_capture_check`)
    "task.capture": TypeRules(
        {
            "repo": REPO,
            "list": _one_of("test-results", "response-times"),
            "entry": _matches(_ENTRY_RE),
            "title": rules.title_valid,
            "text": QUESTION,
            "task_id": UUID,
            "number": _number,
        },
        ("repo", "list", "entry"),
    ),
    # ADR-2925: the notes of tasks about a pull request, kept by the hub, the text sealed
    "pull.note": TypeRules(
        {
            "repo": REPO,
            "number": _number,
            "class": _one_of("merge_blocker", "task_todo", "hint", "measurement"),
            "text": QUESTION,
            "head_sha": SHA,
        },
        ("repo", "number", "class", "text"),
    ),
    "pull.note_list": TypeRules({"repo": REPO, "number": _number, "before": UUID}, ("repo", "number")),
    # ADR-889: ended CI checks of the platform run again on the same head; the hub decides
    "ci.rerun": TypeRules(
        {"repo": REPO, "number": _number, "head_sha": SHA, "checks": _distinct(1, 20, _CHECK_NAME_RE)},
        ("repo", "number", "head_sha", "checks"),
    ),
    # ADR-4767: the release of a pull request that changes rules documents, at one head; the hub decides
    "github.release_rules": TypeRules(
        {"repo": REPO, "number": _number, "head_sha": SHA}, ("repo", "number", "head_sha")
    ),
    # a branch is deleted only while its head is the commit the session names (`github.branches.delete_branch`)
    "github.delete_branch": TypeRules(
        {"repo": REPO, "branch": BRANCH, "expected_sha": SHA, "github_identity": UUID},
        ("repo", "branch", "expected_sha"),
    ),
}
"""Parameter rules per type (`contracts/ops/<type>.params.json`; a test compares the key sets with the contracts)."""

CONNECTION_FREE = frozenset({"github.list_identities", "github.release_rules"})
"""`github.*` types that need no GitHub identity (step 5)."""

BRANCH_FIELDS: Mapping[str, tuple[str, ...]] = {
    "github.create_branch": ("branch",),
    "github.delete_branch": ("branch",),
    "github.commit": ("branch",),
    "github.push": ("branch",),
    "github.rebase": ("branch", "onto"),
    "github.create_pull_request": ("head", "base"),
    "github.list_pull_requests": ("base",),
    "github.workflow_dispatch": ("ref",),
}
PROTECTED_FIELD: Mapping[str, str] = {
    "github.create_branch": "branch",
    "github.delete_branch": "branch",
    "github.commit": "branch",
    "github.push": "branch",
    "github.rebase": "branch",
    "github.create_pull_request": "head",
    "github.workflow_dispatch": "ref",
}


@dataclass(frozen=True)
class CheckRequest:
    op_type: str
    params: Mapping[str, Any]
    settings: WorkgroupSettings
    connected: bool
    """A GitHub identity may be available for the task on this device (`github.identity.available`); the
    pre-check's resolution decides which one (KOR-47)."""
    task_commits: frozenset[str]
    """Commit SHAs the task created: its succeeded `github.commit` operations and the heads its `github.rebase`
    operations wrote, also on another device of the workgroup (`results.own_commits`)."""


def _pointer(name: str) -> str:
    return "/params/" + name.replace("~", "~0").replace("/", "~1")


def _schema(op_type: str, params: Mapping[str, Any]) -> None:
    found = TYPES.get(op_type)
    if found is None:
        raise CheckFailed("unknown_type", message="The operation type is not known.")
    bad = {name for name in params if name not in found.fields}
    bad |= {name for name in found.required if name not in params}
    bad |= {name for name, rule in found.fields.items() if name in params and not rule(params[name])}
    if bad:
        pointers = sorted(_pointer(name) for name in bad)[:MAX_POINTERS]
        raise CheckFailed(
            "params_invalid", pointers=pointers, message="The parameters do not match the operation type."
        )


SIZED = frozenset({"workvm.request", "test.run"})
"""The operation types that start a VM of the size they name (`cpus`, `agent_runner.vm_size`)."""


def _size_check(kind: str, params: Mapping[str, Any]) -> None:
    """A size name (`size`) or cores (`cpus`) that are no size of a class table (1, 2, 4, 8, 12 on M6; 1, 2, 4, 8, 16
    on M5) are `vm_size_invalid` with the fixed sentence of `vm_size` and the reason, before every other check (the
    device's class decides when the VM is sized). A request that names no `cpus` passes here: its command's
    resource declaration may name them, and without both the executor takes the default the hub names (`default_cpus`,
    1 core, KONZEPT E-84 point 2). The sentence of a `test.run` names the sizes, the one of a work VM only its 1 core
    (ADR-2054)."""
    try:
        vm_size.requested(params)
    except vm_size.VmSizeInvalid as error:
        name = "size" if "size" in params else "cpus"
        message = error.message if kind == "test.run" else error.work_message
        raise CheckFailed(error.code, pointers=[_pointer(name)], message=message) from None


def _timeout_check(params: Mapping[str, Any]) -> None:
    """`test.run`: a `timeout_seconds` above the work time of the run's VM is `params_invalid` with the fixed sentence
    that names the limit (`agent_guest.run_timeout`, ADR-1849), before the schema's general message; never cut."""
    if run_timeout.too_long(params):
        raise CheckFailed(run_timeout.CODE, pointers=[run_timeout.POINTER], message=run_timeout.SENTENCE)


def _paths_check(params: Mapping[str, Any]) -> None:
    paths = params.get("paths", [])
    bad = [f"/params/paths/{index}" for index, path in enumerate(paths) if not rules.path_valid(path)]
    if bad:
        raise CheckFailed("path_invalid", pointers=bad[:MAX_POINTERS], message="A path is not a valid relative path.")


def _commit_check(params: Mapping[str, Any]) -> None:
    """`github.commit`: no trailer-like line in the message, every co-author once (KOR-47, ADR-078 section 4)."""
    if TRAILER_RE.search(params["message"]):
        raise CheckFailed(
            "params_invalid",
            pointers=[_pointer("message")],
            message="The message must not contain Co-authored-by, Signed-off-by or Committed-by lines.",
        )
    co_authors = params.get("co_authors", [])
    if len(set(co_authors)) != len(co_authors):
        raise CheckFailed("params_invalid", pointers=[_pointer("co_authors")], message="A co-author is named twice.")


def _merge_check(params: Mapping[str, Any]) -> None:
    """`github.commit` with `merge`: no `paths` (a partial snapshot would revert the base outside them), `decisions`
    only with `merge`, every decision path valid and once (ADR-084 section 4)."""
    decisions = params.get("decisions", [])
    if "merge" in params and "paths" in params:
        raise CheckFailed("params_invalid", pointers=[_pointer("paths")], message="paths cannot be used with merge.")
    if decisions and "merge" not in params:
        raise CheckFailed("params_invalid", pointers=[_pointer("decisions")], message="decisions need merge: true.")
    paths = [item["path"] for item in decisions]
    bad = [f"/params/decisions/{index}/path" for index, path in enumerate(paths) if not rules.path_valid(path)]
    if bad:
        raise CheckFailed("path_invalid", pointers=bad[:MAX_POINTERS], message="A path is not a valid relative path.")
    if len(set(paths)) != len(paths):
        raise CheckFailed("params_invalid", pointers=[_pointer("decisions")], message="A path is decided twice.")


def _update_check(params: Mapping[str, Any]) -> None:
    """`github.update_issue` changes something (one of `UPDATE_FIELDS`), and `state_reason` comes with `state`."""
    if not any(name in params for name in UPDATE_FIELDS):
        raise CheckFailed(
            "params_invalid",
            pointers=sorted(_pointer(name) for name in UPDATE_FIELDS),
            message="The update names none of state, title, body and labels.",
        )
    if "state_reason" in params and "state" not in params:
        raise CheckFailed("params_invalid", pointers=[_pointer("state_reason")], message="state_reason needs state.")
    if "state_reason" in params and (params["state_reason"] == "reopened") != (params["state"] == "open"):
        raise CheckFailed(
            "params_invalid",
            pointers=[_pointer("state_reason")],
            message="state_reason reopened goes with state open, completed and not_planned with state closed.",
        )
    _notice_check("github.update_issue", params)


def _pull_update_check(params: Mapping[str, Any]) -> None:
    """`github.update_pull_request` changes something (one of `PULL_UPDATE_FIELDS`, HOT-30)."""
    if not any(name in params for name in PULL_UPDATE_FIELDS):
        raise CheckFailed(
            "params_invalid",
            pointers=sorted(_pointer(name) for name in PULL_UPDATE_FIELDS),
            message="The update names none of title, body, draft and labels.",
        )
    _notice_check("github.update_pull_request", params)


def _notice_check(op_type: str, params: Mapping[str, Any]) -> None:
    """A `notice` records what the update does (`notice_record.fits`): the close of the pull request."""
    if notice_record.PARAM in params and not notice_record.fits(op_type, params):
        raise CheckFailed(
            "params_invalid",
            pointers=[_pointer(notice_record.PARAM)],
            message="A notice goes only with github.update_issue of state closed alone.",
        )


def _job_logs_check(params: Mapping[str, Any]) -> None:
    """`github.get_job_logs` names exactly one of `JOB_SOURCES`: a run, or the commit whose newest runs are read
    (ADR-552)."""
    if sum(name in params for name in JOB_SOURCES) != 1:
        raise CheckFailed(
            "params_invalid",
            pointers=sorted(_pointer(name) for name in JOB_SOURCES),
            message="Name exactly one of run_id, ref and number.",
        )


def _capture_check(params: Mapping[str, Any]) -> None:
    """`task.capture` names who repairs the entry: a new task by `title` and `text`, or exactly one of `task_id` and
    `number` (ADR-2778). The text and the line that names the entry make the description of the new task
    (`rules.entry_line`), so a long name of the entry leaves less than 4000 characters for the text."""
    named = {name for name in ("title", "text", "task_id", "number") if name in params}
    if named not in ({"title", "text"}, {"task_id"}, {"number"}):
        raise CheckFailed(
            "params_invalid",
            pointers=sorted(_pointer(name) for name in ("title", "text", "task_id", "number")),
            message="Name title and text for a new task, or only task_id, or only number for an existing target.",
        )
    allowed = rules.DESCRIPTION_MAX - len(rules.entry_line(params))
    if len(str(params.get("text", ""))) > allowed:
        raise CheckFailed(
            "params_invalid",
            pointers=[_pointer("text")],
            message=f"The text for this entry has at most {allowed} characters: the description names the entry too.",
        )


def _host_file_check(params: Mapping[str, Any]) -> None:
    """`host.file` writes with `content` and reads without it (ADR-904 stage S4a)."""
    if ("content" in params) != (params["action"] == "write"):
        raise CheckFailed(
            "params_invalid",
            pointers=[_pointer("content")],
            message="A write names the content; a read names none.",
        )


def _pull_read_check(params: Mapping[str, Any]) -> None:
    """`github.get_pull_request` with `body_offset` reads the full answer: `brief` true asks for no body at all."""
    if "body_offset" in params and params.get("brief") is True:
        raise CheckFailed(
            "params_invalid",
            pointers=[_pointer("body_offset")],
            message="body_offset continues the body of the full answer: leave brief out or set it to false.",
        )


def _issue_read_check(params: Mapping[str, Any]) -> None:
    """`github.get_issue` pages at most `MAX_COMMENT_DEPTH` comments deep (`comments_page` times `comments_per_page`,
    default 100); `comment_offset` continues the one comment of a page of one (`comments_per_page` 1), and a
    continuation of the body reads no comments, so it takes no `comment_offset` above 0."""
    if params.get("comments_page", 1) * params.get("comments_per_page", 100) > MAX_COMMENT_DEPTH:
        raise CheckFailed(
            "params_invalid",
            pointers=[_pointer("comments_page")],
            message=f"comments_page times comments_per_page is at most {MAX_COMMENT_DEPTH}.",
        )
    if "comment_offset" not in params:
        return
    if params.get("comments_per_page") != 1 or (params["comment_offset"] > 0 and params.get("body_offset", 0) > 0):
        raise CheckFailed(
            "params_invalid",
            pointers=[_pointer("comment_offset")],
            message="comment_offset continues the comment of a page of one: set comments_per_page to 1, without a "
            "body_offset above 0.",
        )


def _verdict_check(params: Mapping[str, Any]) -> None:
    """`review.verdict` names a code review (`record`) or a visual review (`visual`), never both; a visual review
    carries the reviews of another head, and its outcome is its result: `passed` without a defect, `rejected` with at
    least one (`contracts/ops/objects.json#/$defs/visual_review`)."""
    visual = params.get("visual")
    if visual is None:
        return
    if "record" in params:
        raise CheckFailed(
            "params_invalid", pointers=[_pointer("visual")], message="A verdict names record or visual, not both."
        )
    if str(visual["base_sha"]).lower() == str(params["head_sha"]).lower():
        raise CheckFailed(
            "params_invalid",
            pointers=[_pointer("visual")],
            message="visual.base_sha names the reviewed head, never head_sha itself.",
        )
    if (params["outcome"] == "passed") != (visual["defects"] == 0):
        raise CheckFailed(
            "params_invalid",
            pointers=[_pointer("visual")],
            message="A passed visual review names no defect, a rejected one at least one.",
        )


BETWEEN: Mapping[str, Callable[[Mapping[str, Any]], None]] = {
    "review.verdict": _verdict_check,
    "github.get_pull_request": _pull_read_check,
    "github.get_issue": _issue_read_check,
    "github.update_issue": _update_check,
    "github.update_pull_request": _pull_update_check,
    "github.get_job_logs": _job_logs_check,
    "task.capture": _capture_check,
    "web.request": web.check,
    "mail.draft": mail_rules.recipients_check,
    "mail.send": mail_rules.recipients_check,
    "mail.label": mail_rules.label_check,
    "host.file": _host_file_check,
    "telegram.find": telegramform.find_check,
    "telegram.send": telegramform.send_check,
}
"""The rules between the fields of a type that its schema cannot express (step 1)."""


def effective(op_type: str, params: Mapping[str, Any], settings: WorkgroupSettings) -> dict[str, Any]:
    """Branch names without `refs/heads/`; a pull request's missing `draft` from the settings."""
    out = dict(params)
    for name in BRANCH_FIELDS.get(op_type, ()):
        if name in out:
            out[name] = rules.branch_name(out[name])
    if op_type == "github.create_pull_request" and "draft" not in out:
        out["draft"] = settings.pr_draft_default
    return out


def check(request: CheckRequest) -> dict[str, Any]:
    """The effective parameters of a request that passes every formal check; `CheckFailed` otherwise."""
    op_type, params, settings = request.op_type, request.params, request.settings
    if op_type in SIZED:
        _size_check(op_type, params)
    if op_type == "test.run":
        _timeout_check(params)
    _schema(op_type, params)
    contract.check(op_type, params)
    if op_type == "github.commit":
        _commit_check(params)
        _paths_check(params)
        _merge_check(params)
    between = BETWEEN.get(op_type)
    if between is not None:
        between(params)
    if op_type == "loki.query":
        window.check(params, datetime.now(UTC))
    out = effective(op_type, params, settings)
    github = op_type.startswith("github.")
    if any(name in out and not settings.allows(out[name]) for name in REPO_FIELDS):
        raise CheckFailed("repo_not_allowed", message=NOT_ALLOWED)
    field = PROTECTED_FIELD.get(op_type)
    if field is not None and rules.protected(out[field], settings.protected_branches):
        raise CheckFailed("branch_protected", message="The branch is protected.")
    if github and op_type not in CONNECTION_FREE and not request.connected:
        raise CheckFailed("github_not_connected", message=NOT_CONNECTED)
    if op_type == "github.push" and out["commit_sha"] not in request.task_commits:
        raise CheckFailed("not_found", message="The commit was not created by a commit operation of this task.")
    if op_type == "github.rebase" and "expected_sha" in out and out["expected_sha"] not in request.task_commits:
        raise CheckFailed("not_found", message="The expected head was not created by this task.")
    return out
