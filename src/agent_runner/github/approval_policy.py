"""The approval policy of agent.dfx.swiss as code (ADR-871 section 3).

`approval-policy.json` next to this module is the versioned policy: which repositories the approval gate
(`approval_gate`) serves, and per base branch which head branches may target it (the release rule `develop` ->
`staging` -> `main`), which reviews it needs (`a38`: the A38 guard's Review 1 and Review 2 rule; `none`: a release pull
request, whose commits were reviewed in their own pull requests) and who merges (`agent` or `human`); the release of
held CI runs and the owner's Review 2 waiver line. It also holds the feature switch per environment (`environments`:
`dev`, `stg`, `prd`, ADR-758); an environment whose switch is off runs no gate at all.

A repository may narrow its rule in its trusted default branch's `.github/agent-approval.json` (`override`): the
same keys `bases`, `release_held_runs` and `review2_waiver`, each replacing the central value as a whole. A pull
request can never change its own rule, because only the default branch's file counts.

Every form error fails closed (`PolicyInvalid`): a policy that does not load approves nothing.
"""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SCHEMA = "approval-policy/v1"
PATH = Path(__file__).with_name("approval-policy.json")
OVERRIDE_PATH = ".github/agent-approval.json"
ENVIRONMENTS = ("dev", "stg", "prd")
TOP_KEYS = frozenset(
    {"schema", "check_name", "environments", "repositories", "bases", "release_held_runs", "review2_waiver"}
)
OVERRIDE_KEYS = frozenset({"schema", "bases", "release_held_runs", "review2_waiver"})
BASE_KEYS = frozenset({"heads", "reviews", "merge"})
HELD_KEYS = frozenset({"enabled", "never"})
WAIVER_KEYS = frozenset({"prefix", "accounts"})
REVIEWS = frozenset({"a38", "none"})
MERGERS = frozenset({"agent", "human"})
FEATURE = "feature"
"""`heads` of a base that takes any head branch except a base branch of the policy (a feature branch)."""
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,255}$")
PATTERN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/([A-Za-z0-9._-]{1,100}|\*)$")
CHECK_RE = re.compile(r"^[A-Za-z0-9 ._/()-]{1,100}$")
WORKFLOW_RE = re.compile(r"^\.github/workflows/[A-Za-z0-9._-]{1,200}\.ya?ml$")
MAX_ITEMS = 64


class PolicyInvalid(ValueError):
    """The policy (or a repository's override) is not in the form of `SCHEMA`; nothing is approved."""


@dataclass(frozen=True)
class BaseRule:
    heads: tuple[str, ...] | None
    """The head branches that may target the base; None for `feature` (any branch that is no base of the policy)."""
    reviews: str
    merge: str


@dataclass(frozen=True)
class Rule:
    """The rule of one repository: its bases, the release of held runs and the Review 2 waiver."""

    bases: Mapping[str, BaseRule]
    release_held_runs: bool
    never_release: frozenset[str]
    waiver_prefix: str
    waiver_accounts: frozenset[int]

    def base(self, name: str) -> BaseRule | None:
        return self.bases.get(name)

    def head_allowed(self, base: str, head: str) -> bool:
        """Whether a pull request from `head` into `base` follows the release rule."""
        found = self.bases.get(base)
        if found is None:
            return False
        if found.heads is None:
            return head not in self.bases
        return head in found.heads


@dataclass(frozen=True)
class Policy:
    check_name: str
    environments: Mapping[str, bool]
    repositories: tuple[str, ...]
    rule: Rule

    def enabled(self, environment: str | None) -> bool:
        """The feature switch: on only for a known environment whose switch is true."""
        return environment is not None and self.environments.get(environment) is True

    def serves(self, repo: str) -> bool:
        """Whether the gate serves `owner/name` (an exact name or `owner/*`, compared in lower case)."""
        name = repo.lower()
        return any(fnmatch.fnmatchcase(name, pattern.lower()) for pattern in self.repositories)


def _object(value: Any, keys: frozenset[str], where: str, required: frozenset[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PolicyInvalid(f"{where} must be an object")
    unknown = set(value) - keys
    if unknown:
        raise PolicyInvalid(f"{where} has unknown keys: {', '.join(sorted(unknown))}")
    missing = (keys if required is None else required) - set(value)
    if missing:
        raise PolicyInvalid(f"{where} misses keys: {', '.join(sorted(missing))}")
    return value


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise PolicyInvalid(f"{where} must be true or false")
    return value


def _strings(value: Any, pattern: re.Pattern[str], where: str, *, empty: bool) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > MAX_ITEMS or (not value and not empty):
        raise PolicyInvalid(f"{where} must be a list of at most {MAX_ITEMS} entries")
    if not all(isinstance(item, str) and pattern.fullmatch(item) for item in value):
        raise PolicyInvalid(f"{where} has an entry out of form")
    if len(set(value)) != len(value):
        raise PolicyInvalid(f"{where} names an entry twice")
    return tuple(value)


def _bases(value: Any) -> dict[str, BaseRule]:
    if not isinstance(value, dict) or not value or len(value) > MAX_ITEMS:
        raise PolicyInvalid("bases must be a non-empty object")
    found: dict[str, BaseRule] = {}
    for name, raw in value.items():
        if not BRANCH_RE.fullmatch(name):
            raise PolicyInvalid(f"bases: {name!r} is no branch name")
        entry = _object(raw, BASE_KEYS, f"bases.{name}")
        heads = entry["heads"]
        allowed = None if heads == FEATURE else _strings(heads, BRANCH_RE, f"bases.{name}.heads", empty=False)
        if entry["reviews"] not in REVIEWS:
            raise PolicyInvalid(f"bases.{name}.reviews must be one of {', '.join(sorted(REVIEWS))}")
        if entry["merge"] not in MERGERS:
            raise PolicyInvalid(f"bases.{name}.merge must be one of {', '.join(sorted(MERGERS))}")
        found[name] = BaseRule(allowed, entry["reviews"], entry["merge"])
    return found


def _held(value: Any) -> tuple[bool, frozenset[str]]:
    entry = _object(value, HELD_KEYS, "release_held_runs")
    return _bool(entry["enabled"], "release_held_runs.enabled"), frozenset(
        _strings(entry["never"], WORKFLOW_RE, "release_held_runs.never", empty=True)
    )


def _waiver(value: Any) -> tuple[str, frozenset[int]]:
    entry = _object(value, WAIVER_KEYS, "review2_waiver")
    prefix, accounts = entry["prefix"], entry["accounts"]
    if not isinstance(prefix, str) or not 1 <= len(prefix.strip()) <= 100 or prefix != prefix.strip():
        raise PolicyInvalid("review2_waiver.prefix must be a trimmed text of 1 to 100 characters")
    if not isinstance(accounts, list) or len(accounts) > MAX_ITEMS:
        raise PolicyInvalid(f"review2_waiver.accounts must be a list of at most {MAX_ITEMS} account IDs")
    if not all(type(item) is int and item > 0 for item in accounts) or len(set(accounts)) != len(accounts):
        raise PolicyInvalid("review2_waiver.accounts must name positive GitHub account IDs, each once")
    return prefix.lower(), frozenset(accounts)


def _rule(data: Mapping[str, Any]) -> Rule:
    held, never = _held(data["release_held_runs"])
    prefix, accounts = _waiver(data["review2_waiver"])
    return Rule(_bases(data["bases"]), held, never, prefix, accounts)


def parse(data: Any) -> Policy:
    """The central policy of `data` (the loaded JSON); `PolicyInvalid` for anything out of form."""
    entry = _object(data, TOP_KEYS, "policy")
    if entry["schema"] != SCHEMA:
        raise PolicyInvalid(f"schema must be {SCHEMA}")
    check = entry["check_name"]
    if not isinstance(check, str) or not CHECK_RE.fullmatch(check):
        raise PolicyInvalid("check_name is out of form")
    switches = _object(entry["environments"], frozenset(ENVIRONMENTS), "environments")
    environments = {name: _bool(switches[name], f"environments.{name}") for name in ENVIRONMENTS}
    repositories = _strings(entry["repositories"], PATTERN_RE, "repositories", empty=True)
    return Policy(check, environments, repositories, _rule(entry))


def load(path: Path = PATH) -> Policy:
    """The central policy file (`PATH`); `PolicyInvalid` when it is missing, no JSON or out of form."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise PolicyInvalid(f"policy unreadable: {type(error).__name__}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise PolicyInvalid("policy is no JSON") from None
    return parse(data)


def override(rule: Rule, data: Any) -> Rule:
    """`rule` with a repository's override (`OVERRIDE_PATH` of its trusted default branch, loaded JSON) applied:
    every key it names replaces the central value as a whole; `PolicyInvalid` for anything out of form."""
    entry = _object(data, OVERRIDE_KEYS, "override", required=frozenset({"schema"}))
    if entry["schema"] != SCHEMA:
        raise PolicyInvalid(f"override schema must be {SCHEMA}")
    bases = _bases(entry["bases"]) if "bases" in entry else rule.bases
    held, never = (
        _held(entry["release_held_runs"])
        if "release_held_runs" in entry
        else (
            rule.release_held_runs,
            rule.never_release,
        )
    )
    prefix, accounts = (
        _waiver(entry["review2_waiver"])
        if "review2_waiver" in entry
        else (
            rule.waiver_prefix,
            rule.waiver_accounts,
        )
    )
    return Rule(bases, held, never, prefix, accounts)


def environment_of(hub_url: str | None) -> str | None:
    """The environment of a hub (ADR-758 section 1: `dev-<service>.<zone>`, `stg-<service>.<zone>`, production without
    a prefix); None without a hub URL or for a host that is no DNS name (a test hub on an address or `localhost`), so
    a device outside the three environments never runs the gate."""
    if not hub_url:
        return None
    host = (urlsplit(hub_url).hostname or "").lower()
    if "." not in host or host.replace(".", "").isdigit():
        return None
    label = host.split(".", 1)[0]
    if label.startswith("dev-"):
        return "dev"
    if label.startswith("stg-"):
        return "stg"
    return "prd"
