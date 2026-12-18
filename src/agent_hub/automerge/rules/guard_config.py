"""The trusted `.github/pr-guard.json` of a repository as the hub reads it (ADR-1316 P5, piece 1).

A copy of the loader of `agent_cli.pr_guard_config` (the guard's own schema `pr-guard/v1`: the A38 scope, the workflow
approval, the drain of held runs, the environment approval, the lifecycle with its required, ignored and conditional
workflows and required checks, the one-review and company accounts, `public_ci_on_github` and `auto_merge` with its
bases and protected paths), adapted to the hub: the hub may not import `agent_cli` (`tests/platform/
test_import_boundaries.py`), and it reads the file through the backbone's `read.GitHubRead` instead of the `gh` CLI.
`tests/platform/hub/automerge/rules/test_guard_config_parity.py` feeds the same texts to both loaders and requires the
same normalized object or the same refusal, so the copy cannot drift from the guard's schema.

`trusted` reads the file as the device's `automerge.trusted_config` did: at the tip of the default branch, `{}` when
the repository has none, `ValueError` (`PrGuardConfigError`) for a file the guard's schema refuses (the backbone then
has no facts, `config_invalid`); a failed read raises the backbone's `GitHubAppError` unchanged (`read.HOLDING` codes
included).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import Any

from agent_hub.automerge.rules.read import GitHubRead

SCHEMA_ID = "pr-guard/v1"
CONFIG_PATH = ".github/pr-guard.json"
TOP_KEYS = frozenset({"schema", "a38"})
WORKFLOW_APPROVAL_KEYS = frozenset({"enabled", "workflows"})
HELD_RUN_DRAIN_KEYS = frozenset({"enabled"})
ENVIRONMENT_APPROVAL_KEYS = frozenset({"enabled", "environment", "workflows"})
ONE_REVIEW_AUTHORS_KEY = "one_review_authors"
MAX_ONE_REVIEW_AUTHORS = 64
COMPANY_ACCOUNTS_KEY = "company_accounts"
PUBLIC_CI_KEY = "public_ci_on_github"
AUTO_MERGE_KEY = "auto_merge"
AUTO_MERGE_KEYS = frozenset({"bases", "protected_paths"})
MAX_PROTECTED_PATHS = 64
PROTECTED_PATH_RE = re.compile(r"^[ -~]{1,255}$")
_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
BOT_SUFFIX = "[bot]"
_BOT_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}" + re.escape(BOT_SUFFIX) + "$")
WORKFLOW_PATH_RE = re.compile(r"^\.github/workflows/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:yml|yaml)$")
A38_KEYS = frozenset({"enforce", "exclude", "default"})
SCOPE_MODES = frozenset({"enforce", "exclude"})
MAX_BRANCH_LIST = 256
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,74}$")
LIFECYCLE_KEYS = frozenset({"enabled", "auto_ready", "required_workflows", "ignored_workflows"})
LIFECYCLE_OPTIONAL = frozenset({"conditional_workflows", "required_checks", "light_workflows"})
MAX_LIGHT_WORKFLOWS = 16
OPTIONAL_TOP = frozenset(
    {
        "workflow_approval",
        "held_run_drain",
        "environment_approval",
        "lifecycle",
        ONE_REVIEW_AUTHORS_KEY,
        COMPANY_ACCOUNTS_KEY,
        PUBLIC_CI_KEY,
        AUTO_MERGE_KEY,
    }
)


class PrGuardConfigError(ValueError):
    """Invalid pr-guard configuration (schema, keys, overlap, or JSON)."""


async def trusted(read: GitHubRead, repo: str, default_branch: str) -> dict[str, Any]:
    """The normalized trusted `.github/pr-guard.json` at the tip of `default_branch`, `{}` without the file (module
    docstring)."""
    text = await read.file(repo, CONFIG_PATH, default_branch)
    return {} if text is None else load_pr_guard_config(text)


def _object_pairs_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise PrGuardConfigError(f"JSON contains duplicate key: {key}")
        out[key] = value
    return out


def _reject_nonfinite_constant(value: str) -> Any:
    raise PrGuardConfigError(f"JSON contains non-finite constant: {value}")


def _parse_finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise PrGuardConfigError(f"JSON contains non-finite number: {value}")
    return number


def _loads_json(text: str) -> Any:
    try:
        return json.loads(
            text,
            parse_constant=_reject_nonfinite_constant,
            parse_float=_parse_finite_float,
            object_pairs_hook=_object_pairs_no_duplicates,
        )
    except PrGuardConfigError:
        raise
    except json.JSONDecodeError as exc:
        raise PrGuardConfigError(f"JSON is invalid: {exc.msg}") from exc
    except (RecursionError, ValueError) as exc:
        raise PrGuardConfigError(f"JSON is invalid: {exc}") from exc


def _require_keys(obj: Mapping[str, Any], allowed: frozenset[str], label: str) -> None:
    keys = set(obj)
    extra = keys - allowed
    missing = allowed - keys
    if extra:
        raise PrGuardConfigError(f"{label} has unknown keys: {', '.join(sorted(extra))}")
    if missing:
        raise PrGuardConfigError(f"{label} missing keys: {', '.join(sorted(missing))}")


def validate_branch_name(value: Any, label: str) -> str:
    """Exact branch name: bounded ASCII, no globs, same limits as status contexts."""
    if not isinstance(value, str) or not value:
        raise PrGuardConfigError(f"{label} must be a non-empty string")
    if BRANCH_RE.fullmatch(value) is None:
        raise PrGuardConfigError(f"{label} must be a bounded branch name (1–75 characters)")  # noqa: RUF001 - the guard's text
    if ".." in value or "//" in value or value.endswith(("/", ".", ".lock")):
        raise PrGuardConfigError(f"{label} is an invalid branch name")
    # The guard's last check (no glob characters) is left out: `BRANCH_RE` admits none of them, so it never refuses.
    return value


def _parse_branch_list(raw: Any, label: str) -> list[str]:
    if not isinstance(raw, list):
        raise PrGuardConfigError(f"{label} must be an array")
    if len(raw) > MAX_BRANCH_LIST:
        raise PrGuardConfigError(f"{label} exceeds {MAX_BRANCH_LIST} entries")
    out: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        name = validate_branch_name(item, f"{label}[{index}]")
        if name in seen:
            raise PrGuardConfigError(f"{label} contains duplicate branch {name!r}")
        seen.add(name)
        out.append(name)
    return out


def _is_listed_login(item: Any, *, bots: bool) -> bool:
    if not isinstance(item, str):
        return False
    if _LOGIN_RE.fullmatch(item) is not None:
        return True
    return bots and _BOT_LOGIN_RE.fullmatch(item) is not None


def _parse_login_list(raw: Any, label: str, *, bots: bool = False) -> list[str]:
    """A bounded, duplicate-free list of GitHub logins, case-folded; `bots` also accepts `<slug>[bot]`."""
    if not isinstance(raw, list):
        raise PrGuardConfigError(f"{label} must be an array")
    if len(raw) > MAX_ONE_REVIEW_AUTHORS:
        raise PrGuardConfigError(f"{label} exceeds {MAX_ONE_REVIEW_AUTHORS} entries")
    out: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not _is_listed_login(item, bots=bots):
            raise PrGuardConfigError(
                f"{label}[{index}] must be a GitHub login "
                "(1–39 characters, letters, digits, single hyphens"  # noqa: RUF001 - the guard's text
                + (", optionally followed by [bot])" if bots else ")")
            )
        folded = item.casefold()
        if folded in seen:
            raise PrGuardConfigError(f"{label} contains duplicate login {item!r}")
        seen.add(folded)
        out.append(folded)
    return out


def one_review_for(config: Mapping[str, Any] | None, login: str) -> bool:
    """True only when the pull request's opener is listed in `one_review_authors` of the trusted file (case-folded)."""
    if not isinstance(config, Mapping) or not isinstance(login, str) or not login:
        return False
    authors = config.get(ONE_REVIEW_AUTHORS_KEY)
    if not isinstance(authors, list):
        return False
    folded = login.casefold()
    return any(isinstance(name, str) and name.casefold() == folded for name in authors)


def company_accounts(config: Mapping[str, Any] | None) -> frozenset[str]:
    """The company account logins of the trusted file, case-folded; none without the file or the key."""
    if not isinstance(config, Mapping):
        return frozenset()
    logins = config.get(COMPANY_ACCOUNTS_KEY)
    if not isinstance(logins, list):
        return frozenset()
    return frozenset(name.casefold() for name in logins if isinstance(name, str))


def _workflow_paths(paths: Any) -> bool:
    """Whether `paths` is a list of exact workflow YAML paths of at most 255 characters each."""
    return all(isinstance(p, str) and len(p) <= 255 and WORKFLOW_PATH_RE.fullmatch(p) is not None for p in paths)


def _workflow_approval(approval: Any) -> dict[str, Any]:
    if not isinstance(approval, dict):
        raise PrGuardConfigError("workflow_approval must be an object")
    _require_keys(approval, WORKFLOW_APPROVAL_KEYS, "workflow_approval")
    enabled = approval["enabled"]
    paths = approval["workflows"]
    if type(enabled) is not bool:
        raise PrGuardConfigError("workflow_approval.enabled must be boolean")
    if not isinstance(paths, list) or len(paths) > 64:
        raise PrGuardConfigError("workflow_approval.workflows must be an array of at most 64 paths")
    if not _workflow_paths(paths):
        raise PrGuardConfigError("workflow_approval.workflows must contain exact workflow YAML paths")
    if len(set(paths)) != len(paths) or (enabled and not paths):
        raise PrGuardConfigError("workflow approval needs a nonempty, duplicate-free allowlist when enabled")
    return {"enabled": enabled, "workflows": list(paths)}


def _held_run_drain(drain: Any) -> dict[str, Any]:
    if not isinstance(drain, dict):
        raise PrGuardConfigError("held_run_drain must be an object")
    _require_keys(drain, HELD_RUN_DRAIN_KEYS, "held_run_drain")
    enabled = drain["enabled"]
    if type(enabled) is not bool:
        raise PrGuardConfigError("held_run_drain.enabled must be boolean")
    return {"enabled": enabled}


def _environment_approval(approval: Any) -> dict[str, Any]:
    if not isinstance(approval, dict):
        raise PrGuardConfigError("environment_approval must be an object")
    _require_keys(approval, ENVIRONMENT_APPROVAL_KEYS, "environment_approval")
    enabled = approval["enabled"]
    environment = approval["environment"]
    paths = approval["workflows"]
    if type(enabled) is not bool:
        raise PrGuardConfigError("environment_approval.enabled must be boolean")
    if not isinstance(environment, str) or not environment or len(environment) > 255:
        raise PrGuardConfigError(
            "environment_approval.environment must be a non-empty string of at most 255 characters"
        )
    if not isinstance(paths, list) or len(paths) > 64:
        raise PrGuardConfigError("environment_approval.workflows must be an array of at most 64 paths")
    if not _workflow_paths(paths):
        raise PrGuardConfigError("environment_approval.workflows must contain exact workflow YAML paths")
    if len(set(paths)) != len(paths) or (enabled and not paths):
        raise PrGuardConfigError("environment approval needs a nonempty, duplicate-free allowlist when enabled")
    return {"enabled": enabled, "environment": environment, "workflows": list(paths)}


def _label_list(labels: Any) -> bool:
    """Whether `labels` is a bounded list of distinct labels of 1-100 characters without control characters."""
    return (
        isinstance(labels, list)
        and len(labels) <= 64
        and all(
            isinstance(label, str) and label and len(label) <= 100 and not any(ord(c) < 32 for c in label)
            for label in labels
        )
        and len(set(labels)) == len(labels)
    )


def _lifecycle(lifecycle: Any, normalized: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(lifecycle, dict):
        raise PrGuardConfigError("lifecycle must be an object")
    _require_keys({k: v for k, v in lifecycle.items() if k not in LIFECYCLE_OPTIONAL}, LIFECYCLE_KEYS, "lifecycle")
    if type(lifecycle["enabled"]) is not bool or type(lifecycle["auto_ready"]) is not bool:
        raise PrGuardConfigError("lifecycle enabled/auto_ready must be boolean")
    for key in ("required_workflows", "ignored_workflows"):
        paths = lifecycle[key]
        if (
            not isinstance(paths, list)
            or len(paths) > 64
            or not _workflow_paths(paths)
            or len(set(paths)) != len(paths)
        ):
            raise PrGuardConfigError(f"lifecycle.{key} must be a bounded list of unique workflow YAML paths")
    if set(lifecycle["required_workflows"]) & set(lifecycle["ignored_workflows"]):
        raise PrGuardConfigError("required and ignored lifecycle workflows overlap")
    conditions = _conditions(lifecycle)
    approval = normalized.get("workflow_approval", {})
    if lifecycle["auto_ready"] and (
        not lifecycle["enabled"] or not lifecycle["required_workflows"] or not approval.get("enabled")
    ):
        raise PrGuardConfigError("auto_ready requires enabled lifecycle, workflow approval and required workflows")
    _required_checks(lifecycle, conditions)
    _light_workflows(lifecycle)
    return dict(lifecycle)


def _light_workflows(lifecycle: Mapping[str, Any]) -> None:
    """Check the optional `light_workflows`: the workflows the CI controller dispatches itself after Review 1 in a
    repository without the gate (ADR-902 addendum of 2026-12-18) - 1 to 16 unique workflow YAML paths, none of them
    ignored."""
    if "light_workflows" not in lifecycle:
        return
    paths = lifecycle["light_workflows"]
    if (
        not isinstance(paths, list)
        or not 1 <= len(paths) <= MAX_LIGHT_WORKFLOWS
        or not _workflow_paths(paths)
        or len(set(paths)) != len(paths)
    ):
        raise PrGuardConfigError("lifecycle.light_workflows must be a bounded list of unique workflow YAML paths")
    if set(paths) & set(lifecycle["ignored_workflows"]):
        raise PrGuardConfigError("light and ignored lifecycle workflows overlap")


def _conditions(lifecycle: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The checked `conditional_workflows` of a lifecycle whose required and ignored workflows are checked."""
    conditions = lifecycle.get("conditional_workflows", [])
    if not isinstance(conditions, list) or len(conditions) > 64:
        raise PrGuardConfigError("conditional_workflows must be a bounded list")
    condition_paths = set(lifecycle["required_workflows"] + lifecycle["ignored_workflows"])
    for condition in conditions:
        if not isinstance(condition, dict):
            raise PrGuardConfigError("conditional workflow must be an object")
        _require_keys(condition, frozenset({"workflow", "base_branches", "labels_any"}), "conditional workflow")
        path = condition["workflow"]
        if not _workflow_paths([path]) or path in condition_paths:
            raise PrGuardConfigError("conditional workflow path invalid or duplicated")
        condition_paths.add(path)
        branches = _parse_branch_list(condition["base_branches"], "conditional workflow base_branches")
        labels = condition["labels_any"]
        if not _label_list(labels) or (not branches and not labels):
            raise PrGuardConfigError("conditional workflow needs exact branches or labels")
    return conditions


def _required_checks(lifecycle: Mapping[str, Any], conditions: list[dict[str, Any]]) -> None:
    """Check `required_checks`: required or conditional workflow paths to bounded unique check names."""
    checks = lifecycle.get("required_checks", {})
    eligible_paths = set(lifecycle["required_workflows"]) | {c["workflow"] for c in conditions}
    if not isinstance(checks, dict) or set(checks) - eligible_paths:
        raise PrGuardConfigError("required_checks must map required workflow paths to check names")
    for names in checks.values():
        if (
            not isinstance(names, list)
            or not 1 <= len(names) <= 64
            or any(not isinstance(n, str) or not n or len(n) > 255 for n in names)
            or len(set(names)) != len(names)
        ):
            raise PrGuardConfigError("required_checks needs bounded unique exact check names")


def load_pr_guard_config(text: str) -> dict[str, Any]:
    """Validate pr-guard/v1 JSON and return a normalized object (the guard's `load_pr_guard_config`)."""
    payload = _loads_json(text)
    if not isinstance(payload, dict):
        raise PrGuardConfigError("pr-guard config must be a JSON object")
    _require_keys({k: v for k, v in payload.items() if k not in OPTIONAL_TOP}, TOP_KEYS, "pr-guard config")
    schema = payload["schema"]
    if not isinstance(schema, str) or schema != SCHEMA_ID:
        raise PrGuardConfigError(f"schema must be {SCHEMA_ID}")
    a38 = payload["a38"]
    if not isinstance(a38, dict):
        raise PrGuardConfigError("a38 must be an object")
    _require_keys(a38, A38_KEYS, "a38")
    enforce = _parse_branch_list(a38["enforce"], "a38.enforce")
    exclude = _parse_branch_list(a38["exclude"], "a38.exclude")
    default = a38["default"]
    if not isinstance(default, str) or default not in SCOPE_MODES:
        raise PrGuardConfigError("a38.default must be enforce|exclude")
    overlap = sorted(set(enforce) & set(exclude))
    if overlap:
        raise PrGuardConfigError("a38.enforce and a38.exclude overlap: " + ", ".join(repr(name) for name in overlap))
    normalized: dict[str, Any] = {
        "schema": SCHEMA_ID,
        "a38": {"enforce": enforce, "exclude": exclude, "default": default},
    }
    if "workflow_approval" in payload:
        normalized["workflow_approval"] = _workflow_approval(payload["workflow_approval"])
    if "held_run_drain" in payload:
        normalized["held_run_drain"] = _held_run_drain(payload["held_run_drain"])
    if "environment_approval" in payload:
        normalized["environment_approval"] = _environment_approval(payload["environment_approval"])
    if "lifecycle" in payload:
        normalized["lifecycle"] = _lifecycle(payload["lifecycle"], normalized)
    _accounts_and_switches(payload, normalized)
    return normalized


def _accounts_and_switches(payload: Mapping[str, Any], normalized: dict[str, Any]) -> None:
    """The optional login lists, `public_ci_on_github` and `auto_merge` into `normalized`, in the guard's order."""
    if ONE_REVIEW_AUTHORS_KEY in payload:
        normalized[ONE_REVIEW_AUTHORS_KEY] = _parse_login_list(payload[ONE_REVIEW_AUTHORS_KEY], ONE_REVIEW_AUTHORS_KEY)
    if COMPANY_ACCOUNTS_KEY in payload:
        normalized[COMPANY_ACCOUNTS_KEY] = _parse_login_list(
            payload[COMPANY_ACCOUNTS_KEY], COMPANY_ACCOUNTS_KEY, bots=True
        )
    if PUBLIC_CI_KEY in payload:
        if type(payload[PUBLIC_CI_KEY]) is not bool:
            raise PrGuardConfigError(f"{PUBLIC_CI_KEY} must be boolean")
        normalized[PUBLIC_CI_KEY] = payload[PUBLIC_CI_KEY]
    if AUTO_MERGE_KEY in payload:
        normalized[AUTO_MERGE_KEY] = _parse_auto_merge(payload[AUTO_MERGE_KEY])


def _parse_auto_merge(raw: Any) -> dict[str, Any]:
    """The optional `auto_merge` object (ADR-695): exact `bases` and the glob patterns of `protected_paths`."""
    if not isinstance(raw, dict):
        raise PrGuardConfigError(f"{AUTO_MERGE_KEY} must be an object")
    extra = set(raw) - AUTO_MERGE_KEYS
    if extra:
        raise PrGuardConfigError(f"{AUTO_MERGE_KEY} has unknown keys: {', '.join(sorted(extra))}")
    found: dict[str, Any] = {}
    if "bases" in raw:
        found["bases"] = _parse_branch_list(raw["bases"], f"{AUTO_MERGE_KEY}.bases")
    if "protected_paths" in raw:
        paths = raw["protected_paths"]
        label = f"{AUTO_MERGE_KEY}.protected_paths"
        if not isinstance(paths, list) or len(paths) > MAX_PROTECTED_PATHS:
            raise PrGuardConfigError(f"{label} must be an array of at most {MAX_PROTECTED_PATHS} patterns")
        if any(not isinstance(path, str) or PROTECTED_PATH_RE.fullmatch(path) is None for path in paths):
            raise PrGuardConfigError(f"{label} must contain glob patterns of 1-255 printable characters")
        if len(set(paths)) != len(paths):
            raise PrGuardConfigError(f"{label} contains a duplicate pattern")
        found["protected_paths"] = list(paths)
    return found


def public_ci_on_github(config: Mapping[str, Any] | None) -> bool:
    """True when the trusted file sets `public_ci_on_github` together with an enabled lifecycle that names required
    workflows (ADR-552)."""
    if not isinstance(config, Mapping) or config.get(PUBLIC_CI_KEY) is not True:
        return False
    lifecycle = config.get("lifecycle")
    return (
        isinstance(lifecycle, Mapping)
        and lifecycle.get("enabled") is True
        and bool(lifecycle.get("required_workflows"))
    )


def evaluate_a38_scope(config: Mapping[str, Any] | None, base_ref: str, default_branch: str = "") -> tuple[str, str]:
    """(decision, reason) for a pull request's target branch (the guard's `evaluate_a38_scope`): exact `main` is out
    of scope unless it is the default branch; without the file every target is enforced; else `a38.enforce`,
    `a38.exclude` and `a38.default` decide."""
    branch = validate_branch_name(base_ref, "base_ref")
    if branch == "main" and default_branch != "main":
        return ("exclude", "target branch 'main' has nothing for A38 to check")
    if config is None:
        return ("enforce", f"{CONFIG_PATH} missing on trusted default-branch revision; legacy enforce-all applies")
    a38 = config.get("a38")
    if not isinstance(a38, Mapping):
        raise PrGuardConfigError("a38 must be an object")
    enforce = a38.get("enforce")
    exclude = a38.get("exclude")
    default = a38.get("default")
    if not isinstance(enforce, list) or not isinstance(exclude, list):
        raise PrGuardConfigError("a38.enforce and a38.exclude must be arrays")
    if default not in SCOPE_MODES:
        raise PrGuardConfigError("a38.default must be enforce|exclude")
    if branch in enforce:
        return ("enforce", f"target branch {branch!r} is listed in {CONFIG_PATH} a38.enforce")
    if branch in exclude:
        return ("exclude", f"target branch {branch!r} is listed in {CONFIG_PATH} a38.exclude")
    return (str(default), f"target branch {branch!r} is unlisted; {CONFIG_PATH} a38.default={default!r} applies")
