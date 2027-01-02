"""The approval policy of agent.dfx.swiss as the hub's auto-merge facts read it (ADR-1316 P5, piece 2).

A copy of `agent_runner.github.approval_policy` and of the policy's parts that `agent_runner.github.automerge` and
`review_rule.central_model` read: the gate's check run (`check_name`, `check_app_id`), the repositories whose guard is
removed (`a38.guard_removed`), the accounts whose guard status counts (`a38.accounts`), the bases of the release rule
and the model of Review 2 of a base (`review2_model`). The hub may not import `agent_runner` and cannot read the
runner's `approval-policy.json` (`tests/platform/test_import_boundaries.py`), so the policy itself is copied as well:
`SHIPPED` is the content of `src/agent_runner/github/approval-policy.json` without `environments`.

`environments` is left out on purpose: it is the gate's feature switch per environment, which CONTRIBUTING.md
("Switching a feature on or off is a one-line change") lets change by exactly one line of that file; a copy here would
make a switch change a second line. Nothing of the hub's facts reads it.

`tests/platform/hub/automerge/rules/test_policy_parity.py` pins the copy: `SHIPPED` equals the runner's file without
`environments`, every form the original parses or refuses is parsed or refused the same way here, and `guard_of` and
`own_verdicts` give the device's answers for the same GitHub answers. A change of the runner's file outside
`environments` therefore fails that test until `SHIPPED` follows.

**The decision of the Review 2 model** (ADR-1882, rule E-76): the copy reads a base's preferred model and its program
(`review2_model_preferred`) as the device reads them, and the hub alone decides which model Review 2 must name now
(`decide`): the preferred model while the release's acceptance artifact names its program accepted
(`agent_hub.agents.acceptance.accepted`) and every device the hub gives gate work takes the decision (ADR-1932
section 2 as amended on 2026-12-22, `gates_take_decision`, `GATE_WORK_MINIMUM`), else the base's `review2_model`.
Every reader of the hub takes the decided model (`Policy.review2_model`), and the device takes it from the device
state (`decisions`, `agent_hub.sessions.review2`; `agent_runner.github.review2_decision`).
`decide` is the decision of a base. For a pull request one of whose tasks cannot start the decided preferred model at
all - neither the task's organization nor its owner holds a record of its family (ADR-1882 second amendment of
2026-12-23) - the hub's decision is the base's `review2_model` (`fallback_of`): every gate counts it
(`agent_hub.agents.review2_fallback.models_of_pulls`), and the device state, `github.get_pull_request` and the
coordinator's `review_2` job name it (`review2_fallback.task_models`, `unstartable_pulls`).

Failures of a read: `guard_of` turns a failed read into `failure` exactly where the device's `automerge.guard_of` did,
except the codes of `read.HOLDING`, which it re-raises (`read.is_holding`).
"""

from __future__ import annotations

import contextlib
import fnmatch
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from agent_hub.automerge.rules.checks import github_id
from agent_hub.automerge.rules.read import GitHubRead, is_holding
from agent_hub.pulls.github_app import GitHubAppError

SCHEMA = "approval-policy/v1"
SWITCHES = "environments"
"""The key of the runner's file this copy leaves out (module docstring)."""
RULE_KEYS = frozenset({"bases", "required_checks", "release_held_runs", "review2_waiver"})
TOP_KEYS = frozenset({"schema", "check_name", "check_app_id", "repositories", "a38"}) | RULE_KEYS
A38_KEYS = frozenset({"inline", "guard_removed", "accounts"})
ATTRIBUTION_KEY = "attribution"
"""The optional key of `a38` that acknowledges an unreadable organization variable of attribution patterns
(`Policy.a38_org_covered`); parsed as the runner parses it, read by no fact of the hub."""
ATTRIBUTION_KEYS = frozenset({"org_variable", "verified_digest"})
COVERED = "covered"
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}(\[bot\])?$")
GUARD_CHECK = "A38 / report ({base})"
"""The guard's status in `required_checks`; its base is `BASE_TOKEN`."""
BASE_KEYS = frozenset({"heads", "reviews", "merge"})
MODEL_KEY = "review2_model"
PREFERRED_KEY = "review2_model_preferred"
PREFERRED_FIELDS = frozenset({"model", "program"})
PREFERRED_PROGRAMS = frozenset({"codex-app-server"})
ACCEPTANCE = "acceptance"
"""Why a preferred Review 2 model is pending (`decide`): the acceptance artifact does not name its program."""
GATES = "gates_on_device"
"""Why a preferred Review 2 model of an accepted program is pending (`decide`, ADR-1932 section 2): a device the hub
gives gate work (a runner below `GATE_WORK_MINIMUM`) may still run GitHub gates that ignore `review2_models` and take
the base's `review2_model` themselves."""
REVIEW2_MODELS_RUNNER = 7
"""The runner version from which a device's GitHub gates take the hub's `review2_models` (ADR-1882,
`agent_hub.device.runner_version.RAISES`)."""
GATE_WORK_MINIMUM = 7
"""The lowest runner version the hub gives gate work - a Ready or a merge whose reviews a device would judge (ADR-1932,
amendment of 2026-12-22 "The gates are central"). A release constant, the single source of the refusals of gate work;
unlike `agent_hub.device.runner_version.MINIMUM` it holds back no other work, so `MINIMUM` stays a VM-only minimum.
`github.merge` needs `merge_target` (check H3d, runner version 7) and the hub orders no device an auto-merge attempt
(WP-29a). It is 7, and the change that raised it also made check H3e refuse a session's `github.update_pull_request`
without `ready_target` from a runner below it or of an unknown version
(`agent_hub.operations.readying.refuses_below_gate_work`, `runner_outdated`) and auto-merge hand such a runner no
`ready` order (`agent_hub.automerge.store.orders_ready`), after the runner's Ready rule was gone (WP-29b, #1939). So a
runner of
version 6, whose own Ready rule would judge Review 2 with the base's `review2_model`, judges no Ready and no merge, and
a runner from 7 that still has its own Ready rule takes the hub's model (`review2_models`).
`tests/platform/hub/automerge/rules/test_review2_gates_central.py` pins the base's own `review2_model` while it is below
7 and holds the strict half in the change that raises it."""
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,63}$")
HELD_KEYS = frozenset({"enabled", "never"})
WAIVER_KEYS = frozenset({"prefix", "accounts"})
REVIEWS = frozenset({"a38", "none"})
MERGERS = frozenset({"agent", "human"})
FEATURE = "feature"
BASE_TOKEN = "{base}"
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,255}$")
PATTERN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/([A-Za-z0-9._-]{1,100}|\*)$")
CHECK_RE = re.compile(r"^[A-Za-z0-9 ._/(){}:-]{1,100}$")
WORKFLOW_RE = re.compile(r"^\.github/workflows/[A-Za-z0-9._-]{1,200}\.ya?ml$")
MAX_ITEMS = 64
APPROVAL_PAGES = 10
"""At most this many pages of a head's check runs named `check_name` (`approval_state`), as the device read them."""
STATUS_PAGES = 100
"""At most this many pages of a head's statuses (`trusted_states`), as the device's client read them."""

GUARD_REMOVED = (
    "DFXswiss/agent",
    "DFXswiss/app",
    "DFXswiss/backend",
    "DFXswiss/front-api",
    "DFXswiss/wallet-api",
    "DFXswiss/packages",
    "DFXswiss/docs",
    "DFXswiss/wdk-protocol-fiat-dfx",
    "DFXswiss/agent-core",
    "DFXswiss/tools",
    "21gifts/app",
    "21gifts/api",
    "DFXServer/server",
    "DFXServer/dfxcore",
    "DFXServer/dfxstuff",
    "DFXServer/cloudflare",
)
"""The repositories the runner's file names in `a38.inline` and `a38.guard_removed` (hub-only merge, 2026-12-18; the
three after the first seven since their guard workflows were retired, ADR-871 addendum of 2026-12-24; those of
21gifts since their guard workflow ends before its first job, ADR-871 addendum of 2026-12-26; those of DFXServer since
the review records decide there, which their guard does not read, ADR-871 addendum of 2027-01-02)."""

SHIPPED: Mapping[str, Any] = {
    "schema": "approval-policy/v1",
    "check_name": "agent/approval",
    "check_app_id": 6080269,
    "repositories": [
        "DFXswiss/*",
        "21gifts/app",
        "21gifts/api",
        "DFXServer/server",
        "DFXServer/dfxcore",
        "DFXServer/dfxstuff",
        "DFXServer/cloudflare",
    ],
    "a38": {
        "inline": list(GUARD_REMOVED),
        "guard_removed": list(GUARD_REMOVED),
        "accounts": ["github-actions[bot]", "dfxswiss-pr-guard[bot]"],
    },
    "bases": {
        "develop": {
            "heads": "feature",
            "reviews": "a38",
            "merge": "agent",
            "review2_model": "claude-fable-5-2",
            "review2_model_preferred": {"model": "gpt-6.3-astra", "program": "codex-app-server"},
        },
        "staging": {"heads": ["develop"], "reviews": "none", "merge": "agent"},
        "main": {"heads": ["staging"], "reviews": "none", "merge": "human"},
    },
    "required_checks": ["A38 / report ({base})"],
    "release_held_runs": {"enabled": True, "never": []},
    "review2_waiver": {"prefix": "ohne review 2:", "accounts": []},
}
"""`src/agent_runner/github/approval-policy.json` without `environments` (module docstring)."""


class PolicyInvalid(ValueError):
    """The policy is not in the form of `SCHEMA`; nothing is approved."""


@dataclass(frozen=True)
class BaseRule:
    heads: tuple[str, ...] | None
    """The head branches that may target the base; None for `feature`."""
    reviews: str
    merge: str
    review2_model: str | None = None
    """The base's `review2_model` as the file names it: the model of Review 2 while its preferred model is pending."""
    review2_preferred: str | None = None
    review2_program: str | None = None


Accepted = Callable[[str], bool]


class Decidable(Protocol):
    """What `decide` reads of a base: a `BaseRule`, or the device's base the review rule's copy judges
    (`agent_hub.automerge.rules.review.Base`)."""

    @property
    def review2_model(self) -> str | None: ...

    @property
    def review2_preferred(self) -> str | None: ...

    @property
    def review2_program(self) -> str | None: ...


def gates_take_decision() -> bool:
    """Whether every device the hub gives gate work takes its Review 2 decision (ADR-1932 section 2 as amended on
    2026-12-22, "The gates are central"): a fact of this release, never of the database, so the decision changes only
    with a release and the paths that follow it (`agent_hub.sessions.review2`, `agent_hub.pulls.reader`,
    `agent_hub.openpulls.store.review2_due`) act once on the change. True when every runner the hub expects takes
    `review2_models` (`agent_hub.device.runner_version.MINIMUM` at least `REVIEW2_MODELS_RUNNER`), or when the hub gives
    gate work only to such runners (`GATE_WORK_MINIMUM` at least `REVIEW2_MODELS_RUNNER`): a runner from
    `REVIEW2_MODELS_RUNNER` takes the hub's model, one of this release decides no Ready and no merge at all (WP-29), and
    a runner below `GATE_WORK_MINIMUM` gets no Ready and no merge to judge. True with `GATE_WORK_MINIMUM` at 7 and
    `MINIMUM` still 6: check H3e refuses such a runner's `github.update_pull_request` without `ready_target`
    (`agent_hub.operations.readying.refuses_below_gate_work`) and auto-merge hands it no `ready` order
    (`agent_hub.automerge.store.orders_ready`); the strict half of
    `tests/platform/hub/automerge/rules/test_review2_gates_central.py` fails when a runner module of this release
    decides Ready or a gate-work path no longer refuses a runner below `GATE_WORK_MINIMUM`."""
    from agent_hub.device import runner_version  # noqa: PLC0415 - kept out of the module's import graph

    return runner_version.MINIMUM >= REVIEW2_MODELS_RUNNER or GATE_WORK_MINIMUM >= REVIEW2_MODELS_RUNNER


def in_effect(program: str) -> bool:
    """Whether the preferred Review 2 model of `program` applies now: its program is accepted
    (`agent_hub.agents.acceptance.accepted`) and every device the hub gives gate work takes the decision (ADR-1932
    section 2 as amended on 2026-12-22, `gates_take_decision`). The one condition of `decide` and of the review
    subagent of the accepted program (`agent_hub.agents.review_child`)."""
    return _pending(program, None) is None


def _pending(program: str, accepted: Accepted | None) -> str | None:
    from agent_hub.agents import acceptance  # noqa: PLC0415 - kept out of the module's import graph

    if not (acceptance.accepted if accepted is None else accepted)(program):
        return ACCEPTANCE
    return None if gates_take_decision() else GATES


def decide(base: Decidable, accepted: Accepted | None = None) -> tuple[str | None, str | None]:
    """`(model, pending)`: the model Review 2 into `base` must name now and why the preferred one does not apply
    (ADR-1882 section 1 as amended by ADR-1932 section 2, module docstring): the preferred model while it is in effect
    (`in_effect`), else the base's `review2_model` with the reason `ACCEPTANCE` (its program is not accepted) or
    `GATES` (a device the hub gives gate work does not take the decision); never both, so a Review 2 of the other
    model never counts at the same time."""
    if base.review2_preferred is None or base.review2_program is None:
        return base.review2_model, None
    pending = _pending(base.review2_program, accepted)
    if pending is None:
        return base.review2_preferred, None
    return base.review2_model, pending


def fallback_of(base: Decidable, accepted: Accepted | None = None) -> str | None:
    """The model a Review 2 into `base` may name beside the decided one for a pull request whose task fell back
    (ADR-1882 amendment of 2026-12-23, `agent_hub.agents.review2_fallback`): the base's `review2_model` while the
    preferred model is decided (`decide`), else None - a base without a preferred model, or one whose preferred model
    is pending, decides its `review2_model` anyway."""
    model, _pending_reason = decide(base, accepted)
    if base.review2_preferred is None or model != base.review2_preferred:
        return None
    return base.review2_model


@dataclass(frozen=True)
class Rule:
    """The central rule: its bases, required checks, the release of held runs and the Review 2 waiver."""

    bases: Mapping[str, BaseRule]
    required_checks: tuple[str, ...]
    release_held_runs: bool
    never_release: frozenset[str]
    waiver_prefix: str
    waiver_accounts: frozenset[int]
    branches: frozenset[str] = frozenset()

    def base(self, name: str) -> BaseRule | None:
        return self.bases.get(name)


@dataclass(frozen=True)
class Policy:
    check_name: str
    repositories: tuple[str, ...]
    rule: Rule
    a38_inline: tuple[str, ...] = ()
    a38_guard_removed: tuple[str, ...] = ()
    a38_accounts: frozenset[str] = frozenset()
    check_app_id: int = 0
    a38_org_covered: str | None = None
    """`a38.attribution.verified_digest` (the runner's `Policy.a38_org_covered`)."""

    def a38_for(self, repo: str) -> tuple[bool, bool]:
        """`(inline, guard_removed)` of `owner/name`."""

        def named(patterns: tuple[str, ...]) -> bool:
            return any(fnmatch.fnmatchcase(repo.lower(), pattern.lower()) for pattern in patterns)

        return named(self.a38_inline), named(self.a38_guard_removed)

    def guard_removed(self, repo: str) -> bool:
        """Whether the guard workflows of `owner/name` are removed (the gate's check run is its verdict)."""
        return self.a38_for(repo)[1]

    def serves(self, repo: str) -> bool:
        """Whether the gate serves `owner/name` (an exact name or `owner/*`, compared in lower case)."""
        name = repo.lower()
        return any(fnmatch.fnmatchcase(name, pattern.lower()) for pattern in self.repositories)

    def release_rule_bases(self) -> frozenset[str]:
        """The bases of the release rule: the bases that take only named heads (`automerge.release_rule_bases`)."""
        return frozenset(name for name, base in self.rule.bases.items() if base.heads is not None)

    def review2_model(self, repo: str, base_ref: str) -> str | None:
        """The model of Review 2 the policy names for `base_ref` of `repo` (`review_rule.central_model`); None where it
        names none or does not serve the repository."""
        base = self.rule.base(base_ref) if self.serves(repo) else None
        return None if base is None else decide(base)[0]

    def review2_fallback(self, repo: str, base_ref: str) -> str | None:
        """The model a Review 2 into `base_ref` of `repo` may name beside `review2_model` for a pull request whose task
        fell back (`fallback_of`); None where there is none."""
        base = self.rule.base(base_ref) if self.serves(repo) else None
        return None if base is None else fallback_of(base)

    def decisions(self) -> dict[str, str]:
        """`review2_models` of the device state (ADR-1882): the decided Review 2 model of every base that names a
        preferred one; the device takes the base's `review2_model` for every other base itself."""
        found: dict[str, str] = {}
        for name, base in self.rule.bases.items():
            model = decide(base)[0]
            if base.review2_preferred is not None and model is not None:
                found[name] = model
        return found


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
    """The policy of `data` (the runner's file without `environments`); `PolicyInvalid` for anything out of form."""
    entry = _object(data, TOP_KEYS, "policy")
    if entry["schema"] != SCHEMA:
        raise PolicyInvalid(f"schema must be {SCHEMA}")
    check = entry["check_name"]
    if not isinstance(check, str) or not CHECK_RE.fullmatch(check) or BASE_TOKEN in check:
        raise PolicyInvalid("check_name is out of form")
    app_id = entry["check_app_id"]
    if type(app_id) is not int or app_id <= 0:
        raise PolicyInvalid("check_app_id must be a positive GitHub App ID")
    repositories = _strings(entry["repositories"], PATTERN_RE, "repositories", empty=True)
    a38 = _object(entry["a38"], A38_KEYS | {ATTRIBUTION_KEY}, "a38", required=A38_KEYS)
    inline = _strings(a38["inline"], PATTERN_RE, "a38.inline", empty=True)
    removed = _strings(a38["guard_removed"], PATTERN_RE, "a38.guard_removed", empty=True)
    if not set(removed) <= set(inline):
        raise PolicyInvalid("a38.guard_removed names a repository a38.inline does not: it would be left unjudged")
    accounts = _strings(a38["accounts"], LOGIN_RE, "a38.accounts", empty=False)
    covered = _attribution(a38[ATTRIBUTION_KEY]) if ATTRIBUTION_KEY in a38 else None
    return Policy(check, repositories, _rule(entry), inline, removed, frozenset(accounts), app_id, covered)


def _attribution(value: Any) -> str:
    """The digest of `a38.attribution` (`Policy.a38_org_covered`), as the runner's parser reads it."""
    entry = _object(value, ATTRIBUTION_KEYS, "a38.attribution")
    if entry["org_variable"] != COVERED:
        raise PolicyInvalid(f"a38.attribution.org_variable must be {COVERED}")
    digest = entry["verified_digest"]
    if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        raise PolicyInvalid("a38.attribution.verified_digest must be a SHA-256 in lower-case hex")
    return digest


def load(data: Any = None) -> Policy:
    """The shipped policy (`SHIPPED`, or `data` in its place); `PolicyInvalid` (a `ValueError`) when it does not
    parse."""
    return parse(SHIPPED if data is None else data)


def own_verdicts(base_ref: str) -> frozenset[str]:
    """The names of the verdicts on A38 themselves (`automerge.own_verdicts`): the guard's status of `base_ref` and the
    gate's check run `check_name`; only the guard's when the policy does not load."""
    names = {GUARD_CHECK.replace(BASE_TOKEN, base_ref)}
    with contextlib.suppress(PolicyInvalid):
        names.add(load().check_name)
    return frozenset(names)


def _obj(value: object) -> Mapping[str, Any]:
    """An item of GitHub's list as an object; any other answer is `invalid_answer`, as the device's `ops.obj` refused
    it (`invalid_response`)."""
    if not isinstance(value, dict):
        raise GitHubAppError("invalid_answer")
    return value


REFUSED = "guard"
"""What `guard_of` adds to `proven`: the gate refuses the head for a reason of its own (`refuses_itself`)."""
OWN_REFUSAL_RE = re.compile(
    r"- (?:another open pull request has the same head commit"
    r"|GitHub reports a merge conflict"
    r"|the pull request changes CI workflows; a person decides \(the A38 guard's policy migration\)"
    r"|the base \S+ is no base of the approval policy"
    r"|the release rule does not allow \S+(?: from a fork)? -> \S+)"
)
"""The lines in which the gate's verdict names a reason that is none of the checks, the reviews or a failed read, word
for word as `agent_runner.github.approval_gate.evaluate` and `summary` write them (compared in the parity test)."""


def refuses_itself(run: Mapping[str, Any]) -> bool:
    """Whether the gate's own verdict `run` is a refusal that no check explains (the hub's own, no copy): it failed and
    its text names a reason of `OWN_REFUSAL_RE`. GitHub's answer carries that text, the hub's mirror of the check runs
    does not (`agent_hub.automerge.heldchecks`): without it nobody knows why the verdict is red, so this is false."""
    output = run.get("output")
    text = output.get("summary") if isinstance(output, Mapping) else None
    if run.get("conclusion") != "failure" or not isinstance(text, str):
        return False
    return any(OWN_REFUSAL_RE.fullmatch(line) is not None for line in text.splitlines())


async def approval_state(
    read: GitHubRead, repo: str, head: str, policy: Policy, *, proven: set[str] | None = None
) -> str:
    """The gate's verdict on the head (`automerge.approval_state`): the newest check run `check_name` that the App
    `check_app_id` created; a run of that name from any other App counts for nothing. `proven` gets `REFUSED` for a
    verdict that is red for a reason of its own (`refuses_itself`)."""
    runs = await read.items(
        f"/repos/{repo}/commits/{head}/check-runs",
        key="check_runs",
        max_pages=APPROVAL_PAGES,
        params={"check_name": policy.check_name, "filter": "all"},
    )
    newest: Mapping[str, Any] | None = None
    for raw in runs:
        run = _obj(raw)
        app_data = run.get("app")
        app_id = app_data.get("id") if isinstance(app_data, dict) else None
        ident = run.get("id")
        if run.get("name") != policy.check_name or type(app_id) is not int or app_id != policy.check_app_id:
            continue
        if github_id(ident) is None:  # the hub's one rule for an ID: one too large would stand as the newest
            return "failure"
        if newest is None or ident > newest["id"]:
            newest = run
    if newest is None:
        return "missing"
    if newest.get("status") != "completed":
        return "pending"
    if proven is not None and refuses_itself(newest):
        proven.add(REFUSED)
    return "success" if newest.get("conclusion") == "success" else "failure"


async def trusted_states(
    read: GitHubRead, repo: str, sha: str, names: tuple[str, ...], accounts: frozenset[str]
) -> dict[str, str]:
    """The state of the newest status of each of `names` on `sha` that one of `accounts` posted
    (`approval_gate.trusted_states` over `merge.statuses_of`); a name none of them posted is absent. `guard_of` always
    asks one name, so the original's shortcut for no name is left out."""
    found: dict[str, str] = {}
    for item in await read.items(f"/repos/{repo}/commits/{sha}/statuses", max_pages=STATUS_PAGES):
        data = _obj(item)
        creator = data.get("creator")
        login = creator.get("login") if isinstance(creator, dict) else None
        context, state = str(data.get("context")), str(data.get("state"))
        if isinstance(login, str) and login in accounts and context in names:
            found.setdefault(context, state)
    return found


async def guard_of(
    read: GitHubRead, repo: str, head: str, base_ref: str, *, proven: set[str] | None = None
) -> tuple[str, str]:
    """`(guard, guard_source)` (`automerge.guard_of`): the gate's verdict (`approval`) where the policy removed the
    repository's guard, else the guard's commit status (`status`, also when the policy does not load); a failed read
    is `failure`, except a `read.HOLDING` code, which is re-raised. `proven`: see `approval_state`, for the notice to
    the task alone."""
    name = GUARD_CHECK.replace(BASE_TOKEN, base_ref)
    try:
        policy = load()
    except PolicyInvalid:
        return "failure", "status"
    try:
        if policy.guard_removed(repo):
            return await approval_state(read, repo, head, policy, proven=proven), "approval"
        found = await trusted_states(read, repo, head, (name,), policy.a38_accounts)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return "failure", "approval" if policy.guard_removed(repo) else "status"
    state = found.get(name)
    if state is None:
        return "missing", "status"
    return {"success": "success", "pending": "pending"}.get(state, "failure"), "status"
