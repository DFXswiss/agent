"""The approval policy of agent.dfx.swiss as code (ADR-871 section 3).

`approval-policy.json` next to this module is the versioned policy: which repositories its rule applies to (inventory,
read by the approval gate `approval_gate` and the merge's review rule; never an access decision), and per base branch
which head branches may target it (the release rule `develop` -> `staging` -> `main`; a listed head must be a branch
of the repository itself, never a fork's branch of the same name),
which reviews it needs (`a38`: the A38 guard's Review 1 and Review 2 rule; `none`: a release pull request, whose commits
were reviewed in their own pull requests), optionally the model Review 2 must run with (`review2_model`, a model number;
only with `a38`; read by the review rule of every merge, `review_rule`) and who merges (`agent` or `human`); the checks
every head needs besides the ruleset's (`required_checks`, `{base}` stands for the base branch); the release of held CI
runs and the owner's Review 2 waiver line; the App whose check run `check_name` is the verdict (`check_app_id`, the
rulesets' `integration_id`, read by the auto-merge facts of a repository whose guard is removed). It also holds the
feature switch per environment (`environments`: `dev`, `stg`, `prd`, ADR-758); an environment whose switch is off runs
no gate at all.

**Access is the organization's decision, not this file's** (owner clarification of 2026-12-19, ADR-871 addendum):
`repositories` and the `a38` lists describe which repositories the rule covers (inventory), never who may reach them.
The gate reaches a repository only through a GitHub App record of an organization that the hub released to the device
and whose installation covers the repository's owner (`approval_gate.apps`, `app_for`), with a token GitHub narrows to
that one repository (`app.AppTokens`); without such a record it does nothing there (`no_app`). So an environment is
isolated by the organization configuration and identities its hub holds - DEV and STG never get a record of a real DFX
organization - and no owner, tenant or host name in code decides it. The switch of an environment only turns the gate
on (`Policy.enabled`).

A repository may only **narrow** its rule in its trusted default branch's `.github/agent-approval.json` (`override`):
fewer bases, fewer heads, reviews where none were asked, a person's merge where the agent merged, the same Review 2
model where the central rule names one, more required checks,
no release of held runs or more workflows it never releases, fewer waiver accounts. Anything wider is `PolicyInvalid`,
so a change merged by an agent can never relax the gate that let it in. A pull request never changes its own rule,
because only the default branch's file counts.

Every form error fails closed (`PolicyInvalid`): a policy that does not load approves nothing.

**The preferred Review 2 model** (ADR-1882): a base may name, beside `review2_model`, the model Review 2 prefers and
its agent program (`review2_model_preferred`). This module only reads both (`BaseRule.review2_model`,
`review2_preferred`, `review2_program`); which of them Review 2 must name now is the hub's decision, which the device
takes from its device state (`agent_runner.github.review2_decision`, rule E-76).
"""

from __future__ import annotations

import dataclasses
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
RULE_KEYS = frozenset({"bases", "required_checks", "release_held_runs", "review2_waiver"})
TOP_KEYS = frozenset({"schema", "check_name", "check_app_id", "environments", "repositories", "a38"}) | RULE_KEYS
A38_KEYS = frozenset({"inline", "guard_removed", "accounts"})
ATTRIBUTION_KEY = "attribution"
"""The optional key of `a38` that acknowledges an unreadable organization variable of attribution patterns
(`Policy.a38_org_covered`, ADR-871 addendum of 2026-12-19)."""
ATTRIBUTION_KEYS = frozenset({"org_variable", "verified_digest"})
COVERED = "covered"
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}(\[bot\])?$")
GUARD_CHECK = "A38 / report ({base})"
"""The guard's status in `required_checks`: not required of a repository whose guard is removed (`Policy.a38_for`)."""
OVERRIDE_KEYS = frozenset({"schema"}) | RULE_KEYS
BASE_KEYS = frozenset({"heads", "reviews", "merge"})
MODEL_KEY = "review2_model"
"""The optional key of a base that names the model Review 2 must run with (`BaseRule.review2_model`)."""
PREFERRED_KEY = "review2_model_preferred"
"""The optional key of a base that names the model Review 2 prefers once the hub decides it in effect - its agent
program accepted and every device the hub gives gate work taking the decision (ADR-1882, ADR-1932 section 2):
`{"model": <model number>, "program": <agent program>}`, only beside `review2_model`."""
PREFERRED_FIELDS = frozenset({"model", "program"})
PREFERRED_PROGRAMS = frozenset({"codex-app-server"})
"""The agent programs a preferred Review 2 model may name: the further program that runs review subagents (ADR-1027
section 13: the third program runs none)."""
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,63}$")
HELD_KEYS = frozenset({"enabled", "never"})
WAIVER_KEYS = frozenset({"prefix", "accounts"})
REVIEWS = frozenset({"a38", "none"})
MERGERS = frozenset({"agent", "human"})
FEATURE = "feature"
"""`heads` of a base that takes any head branch except a base branch of the policy (a feature branch)."""
BASE_TOKEN = "{base}"
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,255}$")
PATTERN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/([A-Za-z0-9._-]{1,100}|\*)$")
CHECK_RE = re.compile(r"^[A-Za-z0-9 ._/(){}:-]{1,100}$")
WORKFLOW_RE = re.compile(r"^\.github/workflows/[A-Za-z0-9._-]{1,200}\.ya?ml$")
MAX_ITEMS = 64


class PolicyInvalid(ValueError):
    """The policy (or a repository's override) is not in the form of `SCHEMA`, or an override widens the central
    rule; nothing is approved."""


@dataclass(frozen=True)
class BaseRule:
    heads: tuple[str, ...] | None
    """The head branches that may target the base; None for `feature` (any branch that is no base of the policy)."""
    reviews: str
    merge: str
    review2_model: str | None = None
    """The model number Review 2 must name on every pass lane (`review2_model`, owner decision of 2026-12-14); None:
    any model counts. Where the base also names a preferred model, the hub decides which one applies (ADR-1882,
    `review2_decision`)."""
    review2_preferred: str | None = None
    """The preferred model the base names (`review2_model_preferred.model`)."""
    review2_program: str | None = None
    """The agent program of the preferred model (`review2_model_preferred.program`)."""


@dataclass(frozen=True)
class Rule:
    """The rule of one repository: its bases, required checks, the release of held runs and the Review 2 waiver."""

    bases: Mapping[str, BaseRule]
    required_checks: tuple[str, ...]
    release_held_runs: bool
    never_release: frozenset[str]
    waiver_prefix: str
    waiver_accounts: frozenset[int]
    branches: frozenset[str] = frozenset()
    """The base branches of the central policy: never a feature head, also where an override left a base out."""

    def base(self, name: str) -> BaseRule | None:
        return self.bases.get(name)

    def head_allowed(self, base: str, head: str, *, same_repo: bool) -> bool:
        """Whether a pull request from `head` into `base` follows the release rule: a listed head only from the
        repository itself, a feature head never a base branch of the central policy."""
        found = self.bases.get(base)
        if found is None:
            return False
        if found.heads is None:
            return head not in self.bases and head not in self.branches
        return same_repo and head in found.heads

    def checks_for(self, base: str) -> tuple[str, ...]:
        """The required checks of a head into `base`, `{base}` replaced."""
        return tuple(name.replace(BASE_TOKEN, base) for name in self.required_checks)


@dataclass(frozen=True)
class Policy:
    check_name: str
    environments: Mapping[str, bool]
    repositories: tuple[str, ...]
    rule: Rule
    a38_inline: tuple[str, ...] = ()
    """Repositories (patterns) whose A38 assessment the gate makes itself (`a38.inline`, ADR-871 section 8)."""
    a38_guard_removed: tuple[str, ...] = ()
    """Repositories (patterns) whose guard workflows are removed: their guard status is not required any more; each is
    one of `a38_inline` (`parse` refuses another), so no repository is ever left without the A38 judgment."""
    a38_accounts: frozenset[str] = frozenset()
    """The accounts whose commit statuses count for `required_checks` (the guards' posters: `github-actions[bot]`, a
    repository's guard App); a status of that name from anybody else counts for nothing."""
    check_app_id: int = 0
    """The ID of the GitHub App whose check run `check_name` is the gate's verdict (`check_app_id`, the rulesets'
    `integration_id`, ADR-871 section 2): a check run of that name from any other App counts for nothing."""
    a38_org_covered: str | None = None
    """`a38.attribution.verified_digest` with `org_variable` `covered`: a person with access verified that the
    organization's variable `A38_ATTRIBUTION_PATTERNS`, which the gate cannot read, is covered by the trusted set of
    this digest. The gate honours it only while that is the current trusted set (`approval_gate.patterns_of`); None:
    no acknowledgement, an unreadable organization variable fails closed. Its evidence needs a central synchronization
    of the variable into the Agent DB by the hub, which does not exist yet (KONZEPT E-93), so the shipped policy sets
    none."""

    def a38_for(self, repo: str) -> tuple[bool, bool]:
        """`(inline, guard_removed)` of `owner/name`."""

        def named(patterns: tuple[str, ...]) -> bool:
            return any(fnmatch.fnmatchcase(repo.lower(), pattern.lower()) for pattern in patterns)

        return named(self.a38_inline), named(self.a38_guard_removed)

    def enabled(self, environment: str | None) -> bool:
        """The feature switch: on only for a known environment whose switch is true. Which repositories the gate
        reaches there is the organization's decision (module docstring), never this switch's."""
        return environment is not None and self.environments.get(environment) is True

    def serves(self, repo: str) -> bool:
        """Whether the rule covers `owner/name` (an exact name or `owner/*`, compared in lower case): inventory, not
        access (module docstring)."""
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


def _parse_next_model(raw: Any, name: str, fallback: str | None) -> tuple[str | None, str | None]:
    if raw is None:
        return None, None
    entry = _object(raw, PREFERRED_FIELDS, f"bases.{name}.{PREFERRED_KEY}")
    model, program = entry["model"], entry["program"]
    if not isinstance(model, str) or not MODEL_RE.fullmatch(model):
        raise PolicyInvalid(f"bases.{name}.{PREFERRED_KEY}.model must be a model number")
    if program not in PREFERRED_PROGRAMS:
        raise PolicyInvalid(
            f"bases.{name}.{PREFERRED_KEY}.program must be one of {', '.join(sorted(PREFERRED_PROGRAMS))}"
        )
    if fallback is None:
        raise PolicyInvalid(f"bases.{name}.{PREFERRED_KEY} needs {MODEL_KEY}, the model while its program is pending")
    if model == fallback:
        raise PolicyInvalid(f"bases.{name}.{PREFERRED_KEY} must name another model than {MODEL_KEY}")
    return model, program


def _bases(value: Any) -> dict[str, BaseRule]:
    if not isinstance(value, dict) or not value or len(value) > MAX_ITEMS:
        raise PolicyInvalid("bases must be a non-empty object")
    found: dict[str, BaseRule] = {}
    for name, raw in value.items():
        if not BRANCH_RE.fullmatch(name):
            raise PolicyInvalid(f"bases: {name!r} is no branch name")
        entry = _object(raw, BASE_KEYS | {MODEL_KEY, PREFERRED_KEY}, f"bases.{name}", required=BASE_KEYS)
        heads = entry["heads"]
        allowed = None if heads == FEATURE else _strings(heads, BRANCH_RE, f"bases.{name}.heads", empty=False)
        if entry["reviews"] not in REVIEWS:
            raise PolicyInvalid(f"bases.{name}.reviews must be one of {', '.join(sorted(REVIEWS))}")
        if entry["merge"] not in MERGERS:
            raise PolicyInvalid(f"bases.{name}.merge must be one of {', '.join(sorted(MERGERS))}")
        model = entry.get(MODEL_KEY)
        if model is not None and (not isinstance(model, str) or not MODEL_RE.fullmatch(model)):
            raise PolicyInvalid(f"bases.{name}.{MODEL_KEY} must be a model number")
        if model is not None and entry["reviews"] != "a38":
            raise PolicyInvalid(f"bases.{name}.{MODEL_KEY} needs the reviews a38")
        preferred, program = _parse_next_model(entry.get(PREFERRED_KEY), name, model)
        found[name] = BaseRule(allowed, entry["reviews"], entry["merge"], model, preferred, program)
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
    checks = _strings(data["required_checks"], CHECK_RE, "required_checks", empty=True)
    bases = _bases(data["bases"])
    return Rule(bases, checks, held, never, prefix, accounts, frozenset(bases))


def parse(data: Any) -> Policy:
    """The central policy of `data` (the loaded JSON); `PolicyInvalid` for anything out of form."""
    entry = _object(data, TOP_KEYS, "policy")
    if entry["schema"] != SCHEMA:
        raise PolicyInvalid(f"schema must be {SCHEMA}")
    check = entry["check_name"]
    if not isinstance(check, str) or not CHECK_RE.fullmatch(check) or BASE_TOKEN in check:
        raise PolicyInvalid("check_name is out of form")
    app_id = entry["check_app_id"]
    if type(app_id) is not int or app_id <= 0:
        raise PolicyInvalid("check_app_id must be a positive GitHub App ID")
    switches = _object(entry["environments"], frozenset(ENVIRONMENTS), "environments")
    environments = {name: _bool(switches[name], f"environments.{name}") for name in ENVIRONMENTS}
    repositories = _strings(entry["repositories"], PATTERN_RE, "repositories", empty=True)
    a38 = _object(entry["a38"], A38_KEYS | {ATTRIBUTION_KEY}, "a38", required=A38_KEYS)
    inline = _strings(a38["inline"], PATTERN_RE, "a38.inline", empty=True)
    removed = _strings(a38["guard_removed"], PATTERN_RE, "a38.guard_removed", empty=True)
    if not set(removed) <= set(inline):
        raise PolicyInvalid("a38.guard_removed names a repository a38.inline does not: it would be left unjudged")
    accounts = _strings(a38["accounts"], LOGIN_RE, "a38.accounts", empty=False)
    covered = _attribution(a38[ATTRIBUTION_KEY]) if ATTRIBUTION_KEY in a38 else None
    rule = _rule(entry)
    return Policy(check, environments, repositories, rule, inline, removed, frozenset(accounts), app_id, covered)


def _attribution(value: Any) -> str:
    """The digest of `a38.attribution` (`Policy.a38_org_covered`)."""
    entry = _object(value, ATTRIBUTION_KEYS, "a38.attribution")
    if entry["org_variable"] != COVERED:
        raise PolicyInvalid(f"a38.attribution.org_variable must be {COVERED}")
    digest = entry["verified_digest"]
    if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        raise PolicyInvalid("a38.attribution.verified_digest must be a SHA-256 in lower-case hex")
    return digest


def load(path: Path | None = None) -> Policy:
    """The central policy file (`path`, else `PATH` as it is at the call); `PolicyInvalid` when it is missing, no JSON
    or out of form."""
    try:
        text = (PATH if path is None else path).read_text(encoding="utf-8")
    except OSError as error:
        raise PolicyInvalid(f"policy unreadable: {type(error).__name__}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise PolicyInvalid("policy is no JSON") from None
    return parse(data)


def _narrower_base(name: str, central: BaseRule, found: BaseRule, branches: frozenset[str]) -> None:
    if central.heads is not None and (found.heads is None or not set(found.heads) <= set(central.heads)):
        raise PolicyInvalid(f"override widens the heads of {name}")
    if central.heads is None and found.heads is not None and set(found.heads) & branches:
        raise PolicyInvalid(f"override lets a base branch into {name}")
    if central.reviews == "a38" and found.reviews != "a38":
        raise PolicyInvalid(f"override drops the reviews of {name}")
    if central.merge == "human" and found.merge != "human":
        raise PolicyInvalid(f"override gives the merge into {name} to the agent")
    if central.review2_model is not None and found.review2_model != central.review2_model:
        raise PolicyInvalid(f"override changes the Review 2 model of {name}")
    named = (found.review2_preferred, found.review2_program)
    if named not in ((None, None), (central.review2_preferred, central.review2_program)):
        # leaving the key out keeps the central one (the base takes the central decision, `override`)
        raise PolicyInvalid(f"override changes the preferred Review 2 model of {name}")


def override(rule: Rule, data: Any) -> Rule:
    """`rule` with a repository's override (`OVERRIDE_PATH` of its trusted default branch, loaded JSON) applied:
    every key it names replaces the central value, which it may only narrow (module docstring); `PolicyInvalid` for
    anything out of form or wider."""
    entry = _object(data, OVERRIDE_KEYS, "override", required=frozenset({"schema"}))
    if entry["schema"] != SCHEMA:
        raise PolicyInvalid(f"override schema must be {SCHEMA}")
    bases = rule.bases
    if "bases" in entry:
        named = _bases(entry["bases"])
        bases = {}
        for name, found in named.items():
            central = rule.bases.get(name)
            if central is None:
                raise PolicyInvalid(f"override adds the base {name}")
            _narrower_base(name, central, found, rule.branches)
            # leaving the preferred model out keeps the central one (ADR-1882): the base names the same two models
            bases[name] = (
                found
                if central.review2_preferred is None
                else dataclasses.replace(
                    found, review2_preferred=central.review2_preferred, review2_program=central.review2_program
                )
            )
    checks = rule.required_checks
    if "required_checks" in entry:
        checks = _strings(entry["required_checks"], CHECK_RE, "required_checks", empty=True)
        if not set(rule.required_checks) <= set(checks):
            raise PolicyInvalid("override drops a required check")
    held, never = rule.release_held_runs, rule.never_release
    if "release_held_runs" in entry:
        held, never = _held(entry["release_held_runs"])
        if (held and not rule.release_held_runs) or not rule.never_release <= never:
            raise PolicyInvalid("override widens the release of held runs")
    prefix, accounts = rule.waiver_prefix, rule.waiver_accounts
    if "review2_waiver" in entry:
        prefix, accounts = _waiver(entry["review2_waiver"])
        if prefix != rule.waiver_prefix or not accounts <= rule.waiver_accounts:
            raise PolicyInvalid("override widens the Review 2 waiver")
    return Rule(bases, checks, held, never, prefix, accounts, rule.branches)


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
