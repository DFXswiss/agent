"""The allowed combinations of agent program, provider family and access kind (ADR-1027): the one table.

A task runs one **agent program** (`claude-code`, `codex-app-server`, `antigravity-cli`) on one **provider family**
(ADR-791: `claude`, `openrouter`, `openai`, `google`) with one **access kind** (`subscription`, `api_key`,
`platform`). Only the rows of `ALLOWED` exist; every other code - the task's creation (`agent_hub.agents.pinning`),
the workgroup default (`agent_hub.agents.defaults`), the placement (`agent_hub.scheduler.load`), the access decision
(`agent_hub.models.access`) - asks this module, and `GET /v1/workgroups/{wg}` publishes the table as
`agent_combinations` so that no client keeps a copy of it (KONZEPT E-71).

- `RUNTIME_FEATURES`: the device feature a runner announces when its device can run the program (ADR-060 decision 6,
  `agent_hub.device.features`); the first program needs none - every runner runs it.
- `PROGRAM_FAMILIES`: the families of the further programs (`openai`, `google`): a task pinned to one is bound to it
  (its pin is the session's binding, never a Claude family) and takes a model of the family's table
  (`agent_hub.agents.programs.FAMILY_MODELS`).
- `RELAYED_FAMILIES`: the families whose keys and logins never reach a runner device (KONZEPT E-62, the owner's
  decision of 2026-12-12 on ADR-538): their sessions reach the model only through the central model relay of ADR-538
  section 3 (`agent_hub.agents.relay`). Since the owner decision of 2026-12-14 (recorded in ADR-1027 and ADR-538) only
  `google`: the second program (family `openai`) runs exactly like the first - its records are the organization's
  subscription under its credential key (ADR-1882 as amended on 2026-12-21) and the owner's records under `CK`
  (`agent_hub.credentials.records`), its access order takes the organization's first and walks `own` over the
  owner's after it (`agent_hub.models.access`), and the relay serves its sessions only while a central executor
  serves it online, like the first program's.
- `model_allowed`: the model of a combination. A family of the first program takes a model the catalog allows for the
  combination's access kind (`ModelCatalog.allowed`); a family of `PROGRAM_FAMILIES` a model of its table
  (`agent_hub.agents.programs.FAMILY_MODELS`); none always - the family's named default model
  (`agent_hub.agents.programs.session_model`), else the program's own.
- `UNAVAILABLE` with the details of `DETAILS`: the failure of a session whose combination cannot run - no device with
  the program's runtime, no credential of the combination, no relay, the feature switched off, or a session the
  third program cannot run yet (a subagent, a rights profile, a re-placement that would restore a checkpoint,
  ADR-1027 section 13; the first and the second program run them all, `FULL_PROGRAMS`). Nothing falls back to
  another combination (the owner's decision 6 of 2026-12-12): the session fails visibly.
- `OPEN`: the subscription combination of the relayed family, refused until the owner decides (`refuse_open`,
  `409 combination_unavailable` with the reason `owner_decision_open`, ADR-1027 section 12).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent_hub.agents import programs
from agent_hub.config import ModelCatalog
from agent_hub.device.features import AGENT_ANTIGRAVITY, AGENT_CODEX
from agent_hub.errors import HubError

CLAUDE_CODE, CODEX, ANTIGRAVITY = "claude-code", "codex-app-server", "antigravity-cli"
PROGRAMS = (CLAUDE_CODE, CODEX, ANTIGRAVITY)
CLAUDE, OPENROUTER, OPENAI, GOOGLE = "claude", "openrouter", "openai", "google"
FAMILIES = (CLAUDE, OPENROUTER, OPENAI, GOOGLE)
SUBSCRIPTION, API_KEY, PLATFORM = "subscription", "api_key", "platform"
ACCESS_KINDS = (SUBSCRIPTION, API_KEY, PLATFORM)
RUNTIME_FEATURES = {CODEX: AGENT_CODEX, ANTIGRAVITY: AGENT_ANTIGRAVITY}
"""The device feature of each program that not every runner runs (`agent_hub.scheduler.load.runtime_of`)."""
PROGRAM_FAMILIES = frozenset({OPENAI, GOOGLE})
"""The families of the further programs (module docstring): bound by the task's pin, with a model of their table."""
RELAYED_FAMILIES = frozenset({GOOGLE})
"""The families served only through the central model relay (module docstring): never a credential on a runner. The
family `openai` left it with the owner decision of 2026-12-14: its credentials are handled like the first program's."""

LOG_PROVIDERS = frozenset({CLAUDE, OPENAI})
"""The one closed list of the provider families whose sessions may run once their task has read production logs, and
whose sessions may read them (ADR-775 section 3 as amended on 2026-12-23; the first and the second agent
program's provider families are treated alike): the
first program's family `claude` and the second program's family `openai`, with their own access kinds
`subscription` and `api_key` (`logs_permitted`). Every other family - DFX access over OpenRouter (`openrouter`,
`platform`), the relayed family `google` and any unknown one - stays outside, fail closed. The hub's every check reads
it (`agent_hub.models.access`, `agent_hub.loki.service`); the runner keeps its twin
(`agent_runner.model.provision.LOG_PROVIDERS`: the import boundaries let hub and runner share no module), and a test
keeps both equal."""
LOG_KINDS = frozenset({SUBSCRIPTION, API_KEY})
"""The access kinds of a family of `LOG_PROVIDERS` that run on that family's own provider: an owner's own record or an
organization's subscription of it - never DFX access (`platform`), whose family is `openrouter`."""
UNAVAILABLE = "combination_unavailable"
"""The session failure reason and the scheduling reason of a combination that cannot run (module docstring)."""
DEVICE_RUNTIME, CREDENTIAL, RELAY, FEATURE_OFF = "device_runtime", "credential", "relay", "feature_off"
SUBAGENTS, PROFILE, RESTORE = "subagents", "profile", "restore"
DETAILS = (DEVICE_RUNTIME, CREDENTIAL, RELAY, FEATURE_OFF, SUBAGENTS, PROFILE, RESTORE)
"""Why a combination cannot run: no device announces the program's runtime (`device_runtime`), the owner has no
record of the access kind (`credential`), no relay is configured for a relayed family (`relay`), the feature
`multi_agent` is off while the task's program is not the first one (`feature_off`), or the session is one the third
program does not run yet (ADR-1027 section 13): a subagent (`subagents`), a session with a rights profile (`profile`),
a re-placement that continues another session from its checkpoint (`restore`)."""
LIMITED = (SUBAGENTS, PROFILE, RESTORE)
"""The details of a session the third program cannot run yet (`limit`)."""
FULL_PROGRAMS = frozenset({CLAUDE_CODE, CODEX})
"""The programs that run every session kind - subagents, rights profiles, analyses, captured tasks, checkpoint restore
and the failover successor, the hosted and the main orchestrator: the first one, and the second one by the owner's
decision of 2026-12-14 (ADR-1027, "the second agent program runs exactly like the first"). A subagent of a task pinned
to the second program is a new session of that program at depth + 1 (the task keeps its combination)."""


def limit(program: str, *, depth: int, profile: bool, continues: bool) -> str | None:
    """The detail of a session of `program` that the third program cannot run yet (ADR-1027 section 13), None for
    `FULL_PROGRAMS` and every other session: a subagent first, then a rights profile, then a re-placement that
    continues another session (a successor after a device failure or a move, which restores that session's
    checkpoint). The hub refuses such a session before any device is asked (`agent_hub.models.access._fixed`,
    `agent_hub.operations.register`)."""
    if program in FULL_PROGRAMS:
        return None
    if depth > 0:
        return SUBAGENTS
    if profile:
        return PROFILE
    return RESTORE if continues else None


@dataclass(frozen=True, order=True)
class Combination:
    """One row of `ALLOWED`: the agent program, the provider family and the access kind."""

    program: str
    family: str
    kind: str
    needs: str | None = field(default=None, compare=False)
    """A device feature the session needs besides the program's runtime (`runtime_feature`), None as a rule: a reviewer
    whose only usable subscription is a further record of its organization (`agent_hub.agents.review_child`, ADR-1882).
    No part of the row: two combinations are equal whatever they need."""
    devices: frozenset[str] | None = field(default=None, compare=False)
    """The devices a new child may go to, None where any device of the program will do, an empty set where none does:
    for a reviewer those that open one of its subscriptions (`agent_hub.subscriptions.opening`), for a subagent the
    hub chose another program for (`agent_hub.agents.choice.for_child`) those a session on the access that won can run
    on - they run the program, open the record and their runners did not refuse it. No part of the row either."""
    by_hub: bool = field(default=False, compare=False)
    """The hub chose the program among those the task may run (`agent_hub.agents.choice`), nobody named it: the task's
    subagents that name no model take part in the same choice (ADR-1027 section 5). No part of the row either."""
    access: str | None = field(default=None, compare=False)
    """The key of the access the hub chose the program for, which counts there until the task is placed
    (`agent_hub.agents.choice`); None when nothing was compared. No part of the row either."""
    gated: bool = field(default=False, compare=False)
    """The hub chose it while a subscription of the second program an organization has waits for a new login, which bars
    DFX access and an own API key whatever the crossing says: the pin keeps the task from both
    (`agent_hub.agents.choice`, `hosted_choice`). An own one its owner logged out of needs no pin: the access walk bars
    DFX access itself (`agent_hub.models.access.Reader.ended`). No part of the row either."""
    defaulted: bool | None = field(default=None, compare=False)
    """The task's model came from its workgroup's admin-set default, not from the request; None for a task stored before
    the hub kept it (`agent_hub.tasks.service`). No part of the row either."""

    def as_json(self, model_id: str | None) -> dict[str, Any]:
        """`combination` of a task answer and `agent_default` of a workgroup answer, with the model (null: the
        program's default)."""
        return {
            "agent_program": self.program,
            "provider_family": self.family,
            "access_kind": self.kind,
            "model_id": model_id,
        }

    @property
    def runtime_feature(self) -> str | None:
        """The device feature a device needs to run the program (`RUNTIME_FEATURES`), None for the first program."""
        return RUNTIME_FEATURES.get(self.program)

    @property
    def relayed(self) -> bool:
        """The family reaches its model only through the central relay (`RELAYED_FAMILIES`)."""
        return self.family in RELAYED_FAMILIES

    @property
    def further(self) -> bool:
        """The family is one of a further program (`PROGRAM_FAMILIES`): the pin binds the session, and the task's
        model is one of the family's table."""
        return self.family in PROGRAM_FAMILIES

    @property
    def credential_kind(self) -> str:
        """The kind of the owner's own record of a further program's combination: `<family>_<kind>`
        (`openai_api_key`, `openai_subscription`, `google_api_key`, `google_subscription`)."""
        assert self.further  # the first program's records are the kinds of `agent_hub.models.access.CREDENTIAL`
        return f"{self.family}_{self.kind}"


ALLOWED = (
    Combination(CLAUDE_CODE, CLAUDE, SUBSCRIPTION),
    Combination(CLAUDE_CODE, CLAUDE, API_KEY),
    Combination(CLAUDE_CODE, OPENROUTER, PLATFORM),
    Combination(CODEX, OPENAI, SUBSCRIPTION),
    Combination(CODEX, OPENAI, API_KEY),
    Combination(ANTIGRAVITY, GOOGLE, SUBSCRIPTION),
    Combination(ANTIGRAVITY, GOOGLE, API_KEY),
)
"""Every allowed combination (ADR-1027, the owner's decisions 2 to 5 of 2026-12-12), in the order clients list them."""
OPEN = frozenset(item for item in ALLOWED if item.relayed and item.kind == SUBSCRIPTION)
"""The combinations whose use waits for the owner (ADR-1027 section 12 b and c: a subscription login of a relayed
family cannot reach its model through the relay without its token reaching the VM): a task pin, a workgroup default,
a record and a login of them are refused with `UNAVAILABLE` and the reason `OWNER_DECISION_OPEN` (`refuse_open`).
Only the subscription of `google`: the owner decision of 2026-12-14 lifted the hold of `openai`'s, whose login is the
owner's record under `CK` like the first program's subscription."""
OWNER_DECISION_OPEN = "owner_decision_open"
REASON = "reason"
"""The one key of the detail of an error `409 combination_unavailable` of the hub's API (03-api.md section 4.6.8):
`{"reason": "feature_off" | "owner_decision_open"}`; a session names its detail in `combination_detail`."""
FIELDS = ("agent_program", "provider_family", "access_kind")
"""The request fields of a combination, in the order of `Combination`."""


def logs_permitted(family: object, kind: object = SUBSCRIPTION) -> bool:
    """A session of the provider family `family` on the access kind `kind` may run once its task has read production
    logs, and may read them (`LOG_PROVIDERS`): a family of the list on one of its own kinds (`LOG_KINDS`). Any other
    family, an unknown one, None and DFX access are not - fail closed."""
    return family in LOG_PROVIDERS and kind in LOG_KINDS


def find(program: object, family: object, kind: object) -> Combination | None:
    """The allowed combination of the three values, None for any other."""
    return next((item for item in ALLOWED if (item.program, item.family, item.kind) == (program, family, kind)), None)


def unavailable(reason: str) -> HubError:
    """The error `409 combination_unavailable` with its detail (`REASON`)."""
    return HubError(UNAVAILABLE, detail={REASON: reason})


def refuse_open(combination: Combination) -> None:
    """`409 combination_unavailable` with the reason `owner_decision_open` for a combination of `OPEN`."""
    if combination in OPEN:
        raise unavailable(OWNER_DECISION_OPEN)


def pointers(program: object, family: object, kind: object, prefix: str = "") -> list[str]:
    """The pointers of a combination that is not allowed (`400 request_invalid`): each value that is no known one,
    else - three known values that are no row - the family and the kind, which follow from the program."""
    named = zip(FIELDS, (program, family, kind), (PROGRAMS, FAMILIES, ACCESS_KINDS), strict=True)
    unknown = [f"{prefix}/{name}" for name, value, known in named if value not in known]
    if unknown:
        return unknown
    if find(program, family, kind) is not None:
        return []
    if not any(item.program == program and item.family == family for item in ALLOWED):
        return [f"{prefix}/provider_family", f"{prefix}/access_kind"]
    return [f"{prefix}/access_kind"]


def model_allowed(catalog: ModelCatalog, combination: Combination, model: str | None) -> bool:
    """`model` may be the model of `combination` (module docstring): none always; a family of the first program a
    model its catalog allows for the access kind; a family of a further program a model of its table that the access
    kind runs (`programs.allows` with the kind) - the same rule per access kind for both."""
    if model is None:
        return True
    if combination.further:
        return programs.allows(combination.family, model, combination.kind)
    return model in catalog.allowed.get(combination.kind, ())


def models_of(catalog: ModelCatalog, combination: Combination) -> tuple[str, ...]:
    """Every model `model_allowed` allows for `combination`, in the order of its list."""
    if combination.further:
        table = programs.FAMILY_MODELS.get(combination.family, ())
        return tuple(item.model_id for item in table if item.runs(combination.kind))
    return tuple(catalog.allowed.get(combination.kind, ()))


def published() -> list[dict[str, Any]]:
    """`agent_combinations` of `GET /v1/workgroups/{wg}`: every allowed combination with the device feature it needs,
    whether it runs through the relay, `held` - why it cannot be chosen now (`owner_decision_open` for a
    combination of `OPEN`, else null) - and `early_compaction`, whether its program has a setting to compact a
    conversation early (ADR-5798, `agent_hub.sessions.compaction.setting_of`): the client shows what the hub holds
    and keeps no list of its own."""
    from agent_hub.sessions import compaction  # noqa: PLC0415 - its rule reads the handling, which reads this module

    return [
        {
            "agent_program": item.program,
            "provider_family": item.family,
            "access_kind": item.kind,
            "runtime_feature": item.runtime_feature,
            "relayed": item.relayed,
            "held": OWNER_DECISION_OPEN if item in OPEN else None,
            "early_compaction": compaction.setting_of(item.program) is not None,
        }
        for item in ALLOWED
    ]
