"""Parse and verify the DFX local-CI report block in a pull-request comment.

A comment may contain exactly one pair of markers. Between them sits one
fenced JSON object. ``dfx-local-ci/v1`` is the measured block and stays valid.
``dfx-local-ci/v2`` is that block plus the outcome the human lines state:
base, policy, path count, markdown claim, and omission. The script never
trusts a ``verdict`` field in the payload; it computes pass/fail.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Mapping
from . import object_ids

SCHEMA_ID = "dfx-local-ci/v1"
SCHEMA_V2 = "dfx-local-ci/v2"
POLICY_PATH = ".github/a38.json"
BEGIN_MARK = "<!-- DFX-LOCAL-CI:v1 -->"
END_MARK = "<!-- /DFX-LOCAL-CI:v1 -->"
FENCE_RE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
HEAD_RE = object_ids.FULL_RE
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
RECORDED_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
RESULTS = frozenset({"pass", "fail", "error", "timeout", "not_applicable"})
PAYLOAD_KEYS = frozenset({"schema", "repo", "head", "private", "recorded_at", "required", "runs"})
PAYLOAD_OPTIONAL = frozenset({"readme_only", "markdown_only"})
PAYLOAD_V2 = frozenset({"base", "policy", "changed_paths", "omitted"})
POLICY_RECORD_KEYS = frozenset({"path", "sha"})
CHANGED_RECORD_KEYS = frozenset({"count", "all_markdown"})
OMITTED_REASONS = frozenset({
    "markdown-only change set",
    "README-only change set",
    "guard-docs change set",
})
RUN_KEYS = frozenset({"id", "name", "command", "result", "exit_code", "duration_s", "timeout_s"})


class LocalCiError(ValueError):
    """The comment is not a valid v1 local-CI report."""


def _reject_nonfinite_constant(name: str) -> None:
    raise LocalCiError(f"JSON contains non-finite number: {name}")


def _object_pairs_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise LocalCiError(f"JSON contains duplicate key: {key}")
        out[key] = value
    return out


def loads_strict(text: str) -> Any:
    """Parse JSON rejecting duplicate keys and NaN/Infinity constants."""
    try:
        return json.loads(
            text,
            parse_constant=_reject_nonfinite_constant,
            object_pairs_hook=_object_pairs_no_duplicates,
        )
    except LocalCiError:
        raise
    except json.JSONDecodeError as exc:
        raise LocalCiError(f"JSON is invalid: {exc.msg}") from exc


@dataclass(frozen=True)
class LocalCiRun:
    id: str
    name: str
    command: str
    result: str
    exit_code: int
    duration_s: float
    timeout_s: float


@dataclass(frozen=True)
class LocalCiReport:
    schema: str
    repo: str
    head: str
    private: bool
    recorded_at: str
    required: tuple[str, ...]
    runs: tuple[LocalCiRun, ...]
    readme_only: bool = False
    markdown_only: bool = False
    base: str | None = None
    policy_path: str | None = None
    policy_sha: str | None = None
    changed_count: int | None = None
    all_markdown: bool | None = None
    omitted: str | None = None


@dataclass(frozen=True)
class LocalCiVerdict:
    ok: bool
    status: str
    reasons: tuple[str, ...] = field(default_factory=tuple)
    report: LocalCiReport | None = None

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": self.ok,
            "status": self.status,
            "reasons": list(self.reasons),
        }
        if self.report is not None:
            out["repo"] = self.report.repo
            out["head"] = self.report.head
            out["private"] = self.report.private
            out["required"] = list(self.report.required)
        return out


def extract_json_text(comment: str) -> str:
    begins = list(re.finditer(re.escape(BEGIN_MARK), comment))
    ends = list(re.finditer(re.escape(END_MARK), comment))
    if len(begins) != 1 or len(ends) != 1:
        raise LocalCiError("comment must contain exactly one DFX-LOCAL-CI:v1 marker pair")
    start = begins[0].end()
    stop = ends[0].start()
    if stop < start:
        raise LocalCiError("DFX-LOCAL-CI:v1 end marker precedes begin marker")
    inner = comment[start:stop]
    match = FENCE_RE.search(inner)
    if match is None:
        raise LocalCiError("DFX-LOCAL-CI:v1 block must contain one fenced json object")
    if FENCE_RE.search(inner, match.end()) is not None:
        raise LocalCiError("DFX-LOCAL-CI:v1 block must contain exactly one fenced json object")
    leftover = (inner[: match.start()] + inner[match.end() :]).strip()
    if leftover:
        raise LocalCiError("DFX-LOCAL-CI:v1 block must contain only the fenced json object")
    return match.group(1)


def _require_keys(obj: Mapping[str, Any], allowed: frozenset[str], label: str) -> None:
    keys = set(obj)
    extra = keys - allowed
    missing = allowed - keys
    if extra:
        raise LocalCiError(f"{label} has unknown keys: {', '.join(sorted(extra))}")
    if missing:
        raise LocalCiError(f"{label} missing keys: {', '.join(sorted(missing))}")


def _as_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or value.strip() == "":
        raise LocalCiError(f"{label} must be a non-empty string")
    return value


def _as_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise LocalCiError(f"{label} must be a boolean")
    return value


def _as_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LocalCiError(f"{label} must be an integer")
    return value


def _as_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LocalCiError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise LocalCiError(f"{label} must be finite")
    return number



def _outcome_flags(omitted: str | None, *, readme_only: bool, markdown_only: bool) -> None:
    """The omission sentence and the authorization flags must describe one fact."""
    if omitted is None:
        if readme_only or markdown_only:
            raise LocalCiError("omitted does not match readme_only or markdown_only")
        return
    if omitted not in OMITTED_REASONS:
        raise LocalCiError("omitted is not a known reason")
    if omitted == "markdown-only change set":
        if not markdown_only:
            raise LocalCiError("omitted does not match markdown_only")
        return
    if omitted == "README-only change set":
        if not readme_only or markdown_only:
            raise LocalCiError("omitted does not match readme_only")
        return
    if readme_only or markdown_only:
        raise LocalCiError("omitted does not match readme_only or markdown_only")


def parse_payload(raw: Mapping[str, Any]) -> LocalCiReport:
    if "schema" not in raw:
        raise LocalCiError("payload missing keys: schema")
    schema = _as_str(raw["schema"], "schema")
    if schema == SCHEMA_ID:
        required = PAYLOAD_KEYS
    elif schema == SCHEMA_V2:
        required = PAYLOAD_KEYS | PAYLOAD_V2
    else:
        raise LocalCiError(f"schema must be {SCHEMA_ID} or {SCHEMA_V2}")
    extra = set(raw) - required - PAYLOAD_OPTIONAL
    missing = required - set(raw)
    if extra:
        raise LocalCiError(f"payload has unknown keys: {', '.join(sorted(extra))}")
    if missing:
        raise LocalCiError(f"payload missing keys: {', '.join(sorted(missing))}")
    repo = _as_str(raw["repo"], "repo")
    if REPO_RE.match(repo) is None:
        raise LocalCiError("repo must be owner/name")
    head = _as_str(raw["head"], "head").lower()
    if HEAD_RE.match(head) is None:
        raise LocalCiError("head must be a 40- or 64-character lowercase hex SHA")
    private = _as_bool(raw["private"], "private")
    recorded_at = _as_str(raw["recorded_at"], "recorded_at")
    if RECORDED_RE.match(recorded_at) is None:
        raise LocalCiError("recorded_at must be UTC ISO-8601 YYYY-MM-DDTHH:MM:SSZ")
    required_raw = raw["required"]
    if not isinstance(required_raw, list):
        raise LocalCiError("required must be an array of ids")
    required: list[str] = []
    seen: set[str] = set()
    for item in required_raw:
        ident = _as_str(item, "required id")
        if ID_RE.match(ident) is None:
            raise LocalCiError(f"required id {ident!r} is not kebab-case")
        if ident in seen:
            raise LocalCiError(f"required id {ident!r} is duplicated")
        seen.add(ident)
        required.append(ident)
    runs_raw = raw["runs"]
    if not isinstance(runs_raw, list):
        raise LocalCiError("runs must be an array")
    if bool(required_raw) != bool(runs_raw):
        raise LocalCiError("required and runs must both be empty or both be non-empty")
    runs: list[LocalCiRun] = []
    run_ids: set[str] = set()
    for index, item in enumerate(runs_raw):
        if not isinstance(item, dict):
            raise LocalCiError(f"runs[{index}] must be an object")
        _require_keys(item, RUN_KEYS, f"runs[{index}]")
        ident = _as_str(item["id"], f"runs[{index}].id")
        if ID_RE.match(ident) is None:
            raise LocalCiError(f"runs[{index}].id {ident!r} is not kebab-case")
        if ident not in seen:
            raise LocalCiError(f"runs[{index}].id {ident!r} is not in required")
        if ident in run_ids:
            raise LocalCiError(f"runs id {ident!r} is duplicated")
        run_ids.add(ident)
        result = _as_str(item["result"], f"runs[{index}].result")
        if result not in RESULTS:
            raise LocalCiError(f"runs[{index}].result must be pass|fail|error|timeout|not_applicable")
        duration_s = _as_number(item["duration_s"], f"runs[{index}].duration_s")
        timeout_s = _as_number(item["timeout_s"], f"runs[{index}].timeout_s")
        if duration_s < 0:
            raise LocalCiError(f"runs[{index}].duration_s must be >= 0")
        if timeout_s <= 0:
            raise LocalCiError(f"runs[{index}].timeout_s must be > 0")
        runs.append(
            LocalCiRun(
                id=ident,
                name=_as_str(item["name"], f"runs[{index}].name"),
                command=_as_str(item["command"], f"runs[{index}].command"),
                result=result,
                exit_code=_as_int(item["exit_code"], f"runs[{index}].exit_code"),
                duration_s=duration_s,
                timeout_s=timeout_s,
            )
        )
    missing_runs = sorted(seen - run_ids)
    if missing_runs:
        raise LocalCiError("runs missing required ids: " + ",".join(missing_runs))
    readme_only = False
    if "readme_only" in raw:
        readme_only = _as_bool(raw["readme_only"], "readme_only")
    markdown_only = False
    if "markdown_only" in raw:
        markdown_only = _as_bool(raw["markdown_only"], "markdown_only")
    base: str | None = None
    policy_path: str | None = None
    policy_sha: str | None = None
    changed_count: int | None = None
    all_markdown: bool | None = None
    omitted: str | None = None
    if schema == SCHEMA_V2:
        base = _as_str(raw["base"], "base").lower()
        if HEAD_RE.match(base) is None:
            raise LocalCiError("base must be a 40- or 64-character lowercase hex SHA")
        policy = raw["policy"]
        if not isinstance(policy, dict):
            raise LocalCiError("policy must be an object")
        _require_keys(policy, POLICY_RECORD_KEYS, "policy")
        policy_path = _as_str(policy["path"], "policy.path")
        if policy_path != POLICY_PATH:
            raise LocalCiError(f"policy.path must be {POLICY_PATH}")
        policy_sha = _as_str(policy["sha"], "policy.sha").lower()
        if policy_sha != base:
            raise LocalCiError("policy.sha must equal base")
        changed = raw["changed_paths"]
        if changed is not None:
            if not isinstance(changed, dict):
                raise LocalCiError("changed_paths must be an object or null")
            _require_keys(changed, CHANGED_RECORD_KEYS, "changed_paths")
            changed_count = _as_int(changed["count"], "changed_paths.count")
            if changed_count < 0:
                raise LocalCiError("changed_paths.count must be >= 0")
            all_markdown = _as_bool(changed["all_markdown"], "changed_paths.all_markdown")
            if all_markdown and changed_count < 1:
                raise LocalCiError("changed_paths.all_markdown requires a positive count")
        if raw["omitted"] is not None:
            omitted = _as_str(raw["omitted"], "omitted")
        _outcome_flags(omitted, readme_only=readme_only, markdown_only=markdown_only)
    return LocalCiReport(
        schema=schema,
        repo=repo,
        head=head,
        private=private,
        recorded_at=recorded_at,
        required=tuple(required),
        runs=tuple(runs),
        readme_only=readme_only,
        markdown_only=markdown_only,
        base=base,
        policy_path=policy_path,
        policy_sha=policy_sha,
        changed_count=changed_count,
        all_markdown=all_markdown,
        omitted=omitted,
    )


def parse_comment(comment: str) -> LocalCiReport:
    text = extract_json_text(comment)
    payload = loads_strict(text)
    if not isinstance(payload, dict):
        raise LocalCiError("payload must be a JSON object")
    return parse_payload(payload)


def evaluate(
    report: LocalCiReport,
    *,
    require_ids: frozenset[str] | None = None,
    expect_head: str | None = None,
    expect_private: bool | None = None,
) -> LocalCiVerdict:
    reasons: list[str] = []
    if expect_private is True and report.private is not True:
        reasons.append("private must be true")
    if expect_head is not None:
        wanted = expect_head.lower()
        if HEAD_RE.match(wanted) is None:
            return LocalCiVerdict(ok=False, status="fail", reasons=("expect_head is not a 40- or 64-character hex SHA",), report=report)
        if report.head != wanted:
            reasons.append("head does not match expect_head")
    if not report.private and expect_private is not True:
        if reasons:
            return LocalCiVerdict(ok=False, status="fail", reasons=tuple(reasons), report=report)
        return LocalCiVerdict(ok=True, status="not_applicable", reasons=("private is false",), report=report)
    required = set(report.required)
    if require_ids is not None:
        if required != set(require_ids):
            missing = sorted(set(require_ids) - required)
            extra = sorted(required - set(require_ids))
            if missing:
                reasons.append("required missing ids: " + ",".join(missing))
            if extra:
                reasons.append("required extra ids: " + ",".join(extra))
    by_id = {run.id: run for run in report.runs}
    for ident in report.required:
        run = by_id.get(ident)
        if run is None:
            reasons.append(f"{ident}: missing run")
            continue
        if run.result == "not_applicable":
            omit_authorized = report.readme_only or report.markdown_only
            if not omit_authorized or run.exit_code != 0:
                if not omit_authorized:
                    reasons.append(f"{ident}: not_applicable is not authorized")
                else:
                    reasons.append(f"{ident}: exit_code is {run.exit_code}")
            continue
        if run.result != "pass":
            reasons.append(f"{ident}: result is {run.result}")
        if run.exit_code != 0:
            reasons.append(f"{ident}: exit_code is {run.exit_code}")
        if run.duration_s > run.timeout_s:
            reasons.append(f"{ident}: duration_s {run.duration_s} exceeds timeout_s {run.timeout_s}")
    if reasons:
        return LocalCiVerdict(ok=False, status="fail", reasons=tuple(reasons), report=report)
    return LocalCiVerdict(ok=True, status="pass", report=report)


def verify_comment(
    comment: str,
    *,
    require_ids: frozenset[str] | None = None,
    expect_head: str | None = None,
    expect_private: bool | None = None,
) -> LocalCiVerdict:
    report = parse_comment(comment)
    return evaluate(
        report,
        require_ids=require_ids,
        expect_head=expect_head,
        expect_private=expect_private,
    )


def render_block(report: LocalCiReport) -> str:
    payload: dict[str, Any] = {
        "schema": report.schema,
        "repo": report.repo,
        "head": report.head,
        "private": report.private,
        "recorded_at": report.recorded_at,
        "required": list(report.required),
        "runs": [
            {
                "id": run.id,
                "name": run.name,
                "command": run.command,
                "result": run.result,
                "exit_code": run.exit_code,
                "duration_s": run.duration_s,
                "timeout_s": run.timeout_s,
            }
            for run in report.runs
        ],
    }
    if report.readme_only:
        payload["readme_only"] = True
    if report.markdown_only:
        payload["markdown_only"] = True
    if report.schema == SCHEMA_V2:
        payload["base"] = report.base
        payload["policy"] = {"path": report.policy_path, "sha": report.policy_sha}
        if report.changed_count is None:
            payload["changed_paths"] = None
        else:
            payload["changed_paths"] = {
                "count": report.changed_count,
                "all_markdown": report.all_markdown,
            }
        payload["omitted"] = report.omitted
    body = json.dumps(payload, indent=2, sort_keys=True)
    return f"{BEGIN_MARK}\n```json\n{body}\n```\n{END_MARK}\n"
