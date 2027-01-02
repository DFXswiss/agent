"""The hub's compatibility window for older runners (`docs/platform/runbooks/platform-release.md` §0.2).

The rule for a check of the hub that needs what only a newer runner sends: it is gated on the feature that runner
announces (`agent_hub.device.features`), so the registration of an older runner passes as before; where letting an
older runner's registration pass would be unsafe, the hub refuses it with `CODE` and never with a bare
`params_invalid` (the production incident of 2026-12-15: a hub released before its runners refused every
`github.comment` of the older runners with `params_invalid`).

`FACTS` is the register of every optional field of a registration
(`agent_hub.operations.register.RegistrationRequest`) with what the hub does when a registration lacks it, so a field
a newer runner names is never required by accident. `tests/platform/hub/operations/test_compat_window.py` fails on a
field that is not in the register; it registers, for every `OPTIONAL` and `GATED` field, an operation of a type that
carries the field without it from a device that announced no feature and fails when the hub rejects it; for a `GATED`
field it also fails when the hub accepts that registration from a device that announced the feature, and for an
`OUTDATED` field, for each of its `types`, when the hub's refusal is not `CODE`:

- `OPTIONAL`: its absence is a registration every runner may send, and the hub decides without it as it did before the
  field existed (`mac_booking`: a `mac.request` without it books the default duration; the feature `mac.booking` only
  decides whether the answer names the booking order; `handover`, `boot_key` and `boot_sig`: without a hand-over the
  session's device executes the operation, ADR-538 section 4b point 1);
- `GATED`: the hub needs it only from a device that announced `feature`, the token of the runner that sends it; the
  registration of an older runner without it passes as before the field existed (`review_once` with `review.once`, check
  H3b, ADR-1145 as amended 2026-12-15; `ready_target` with `ready.hub`, check H3e, ADR-1939, where a runner below
  `policy.GATE_WORK_MINIMUM` is refused `CODE` by its version, ADR-1932). A device that announced
  the feature and still leaves the field out runs a broken runner of the hub's release, not an outdated one: its refusal
  keeps the check's own code (H3b: `params_invalid`), never `CODE`;
- `OUTDATED`: the hub cannot judge an operation of `types` without it and letting it pass would be unsafe, so such a
  registration without it is `rejected` with `CODE` (`label_ci`, ADR-983; `merge_release`, the release merge of the
  ADR-695 addendum of 2026-12-14); so is a `label_ci` without its `person` (ADR-1517 section 8), whose refusal names
  no missing field, since the registration names `label_ci` itself (`missing`);
- `WITH_TYPE`: the runner names it since the change that brought the operation types that carry it; an older runner
  does not know those types and refuses them itself (its contracts), so a registration without it is a defect of the
  runner (`params_invalid`);
- `DENIED`: `github_identity`, without which a `github.*` type is `denied` while the session or task names an identity
  (H2a, ADR-078): acting without it could act with another account than the chosen one.

The device's form of a code (`device_code`): `CODE` is new to the runners of the releases before it. A runner from
before 2026-12-14 refuses an answer with a code it does not know and registers again until the operation expires
(`hub_unreachable`), a newer one ends it as `upstream_error`; neither names the reason. So the hub answers `CODE` only
to a device that announced `KNOWS_CODE`, and to every other one the code that device read for the same refusal before
`CODE` existed, by the operation's type (`fallback_for`: the `fallback` of the `OUTDATED` field the type needs -
`rights_denied` for `github.merge`, `merge_release` - else `FALLBACK`, `params_invalid`, whose sentence names the
missing facts, `agent_runner.operations.failures.hub_reason`). The hub's own record (operation row, transition,
audit, the browsers' frames) names `CODE`. The registration answer and every list of operations a device reads
(`agent_hub.device.tasks.get_task`, `agent_hub.analysis.reads.operations`) use the same `fallback_for`; a guest
without the change RUNNER-OUTDATED gets the same mapping by type from its runner
(`agent_runner.subagents.guest_features.OUTDATED_FALLBACKS`, a test compares them).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

CODE = "runner_outdated"
"""The error code of a refusal of a registration that needs a newer runner (module docstring)."""
FALLBACK = "params_invalid"
"""`CODE` in the form a device that did not announce `KNOWS_CODE` reads (module docstring)."""
KNOWS_CODE = "code.runner_outdated"
"""The feature token of a runner that knows `CODE` and the answer field `NEEDS_FIELD` (`agent_runner.sync.ws`)."""
NEEDS_FIELD = "runner_outdated"
"""The field of a refusal with `CODE`, `{"needs": <the missing registration field>}`, answered only with `CODE`."""
KNOWS_COLUMN = "coalesce((SELECT %s = ANY(reader.features) FROM hub.device AS reader WHERE reader.id = %s), false)"
"""A column whether the reading device announced `KNOWS_CODE`, for a statement a route runs anyway (parameters
`knows_params`): an uncorrelated scalar subquery, evaluated once per statement as a probe of `hub.device`'s primary
key, so no route gains a statement for it (ADR-1191); the registration reads it with the device's other features
(`agent_hub.device.features.features_and_version`)."""


def knows_params(device: object) -> tuple[str, object]:
    """The parameters of `KNOWS_COLUMN` for the reading `device`."""
    return (KNOWS_CODE, device)


When = Literal["optional", "gated", "outdated", "with_type", "denied"]
OPTIONAL: When = "optional"
GATED: When = "gated"
OUTDATED: When = "outdated"
WITH_TYPE: When = "with_type"
DENIED: When = "denied"


@dataclass(frozen=True)
class Fact:
    """One optional field of a registration (module docstring): what the hub does without it, since which change the
    runner names it, for `GATED` the feature token of the runner that names it, and for `OUTDATED` the operation types
    that need it and the code a device that does not know `CODE` reads for the refusal."""

    when_missing: When
    since: str
    feature: str | None = None
    types: frozenset[str] = frozenset()
    fallback: str = FALLBACK


FACTS: dict[str, Fact] = {
    "error_code": Fact(OPTIONAL, "ADR-002"),
    "github_identity": Fact(DENIED, "ADR-078"),
    "triggered_by": Fact(OPTIONAL, "ADR-083"),
    "child_profile": Fact(OPTIONAL, "ADR-094"),
    "child_model": Fact(OPTIONAL, "ADR-818"),
    "person_request": Fact(WITH_TYPE, "ADR-351"),
    "task_capture": Fact(WITH_TYPE, "ADR-2778"),
    "milestone_query": Fact(WITH_TYPE, "ADR-1049"),
    "milestone_link": Fact(WITH_TYPE, "ADR-1049"),
    # pull-request-records.md: the to-do types carry it; a `task.complete` of a runner before hub API 10 leaves it out
    # and is answered as before (the hub's own booking holds such a task while a to-do is open)
    "task_todo": Fact(WITH_TYPE, "pull-request-records"),
    "label_ci": Fact(
        OUTDATED,
        "ADR-983",
        types=frozenset({"github.create_issue", "github.update_issue", "github.update_pull_request", "web.request"}),
    ),
    "review_once": Fact(GATED, "ADR-1145", "review.once"),
    "mac_booking": Fact(OPTIONAL, "ADR-1106"),
    "dispatch_pull": Fact(WITH_TYPE, "ADR-1259"),
    "merge_release": Fact(OUTDATED, "ADR-695", types=frozenset({"github.merge"}), fallback="rights_denied"),
    # ADR-1905: without it the runner would merge on the device itself; the hub asks its own merge request instead
    "merge_target": Fact(OUTDATED, "ADR-1905", types=frozenset({"github.merge"}), fallback="rights_denied"),
    # WP-29b (ADR-1939): only a runner that announced `ready.hub` must name it (check H3e); an older runner's update of
    # a pull request passes as before from version 7 - it still decides Ready itself with the hub's Review 2 model -
    # and is refused `CODE` below 7 or of an unknown version by its version, not by this field (ADR-1932, amendment of
    # 2026-12-22 point 3, `readying.refuses_below_gate_work`)
    "ready_target": Fact(GATED, "ADR-1939", "ready.hub"),
    # PR-2279: without it the hub answers no page address and the device writes the text as before
    "pull_page": Fact(OPTIONAL, "PR-2279"),
    # ADR-2032 S9: without it the hub's mirror answers the operation nothing and the device reads GitHub as before
    "mirror_target": Fact(OPTIONAL, "ADR-2032"),
    # ADR-4717: without it the hub answers no ticket for the Git mirror and the device reads GitHub as before
    "git_mirror": Fact(OPTIONAL, "ADR-4717"),
    # ADR-5951: without it the hub answers no ticket for the session's own git data and the mirror gets none of it
    "git_session": Fact(OPTIONAL, "ADR-5951"),
    # ADR-3800: a runner without it refuses every run but those of the task's own pull requests itself
    "rerun_target": Fact(OPTIONAL, "ADR-3800"),
    # ADR-4487: without it the program of a Review 1 is the one of the session of the task that pushed last
    "review_pull": Fact(OPTIONAL, "ADR-4487"),
    # ADR-538 section 4b point 1: without a hand-over the session's device executes the operation, as before
    "handover": Fact(OPTIONAL, "ADR-538"),
    "boot_key": Fact(OPTIONAL, "ADR-538"),
    "boot_sig": Fact(OPTIONAL, "ADR-538"),
    # pull-request-records.md: the clear facts of a record; without them the hub stores no record of the operation and
    # the comment, update or verdict is carried out as before; the switch of a kind is turned on only once the runners
    # of the release that names it run (the raise files of its pull requests count the runner version and raise no
    # `MINIMUM`, `agent_hub.device.runner_version`)
    "review_record": Fact(OPTIONAL, "pull-request-records"),
    "local_ci_record": Fact(OPTIONAL, "pull-request-records"),
    "notice_record": Fact(OPTIONAL, "pull-request-records"),
    "release_record": Fact(OPTIONAL, "pull-request-records"),
    "visual_record": Fact(OPTIONAL, "pull-request-records"),
    "visual_comment": Fact(OPTIONAL, "pull-request-records"),
    # ADR-2925: the note types carry it; without `plain_comment` a comment is posted as before
    "pull_note": Fact(WITH_TYPE, "ADR-2925"),
    "plain_comment": Fact(OPTIONAL, "ADR-2925"),
    # ADR-889, addendum of 2026-12-29: `ci.rerun` carries it
    "ci_rerun": Fact(WITH_TYPE, "ADR-889"),
    # ADR-4767: `github.release_rules` carries it
    "rules_release": Fact(WITH_TYPE, "ADR-4767"),
}
"""The register of the module docstring, by field name; `error_code` names the runner's own refusal and comes exactly
with `local_check: "rejected"` (the contract's `oneOf`). The `types` equal the modules' own (`labels.LABEL_TYPES`,
`reviews.REVIEW_TYPES`, `releases.MERGE_TYPE`; a test compares them)."""


def missing(request: object) -> str | None:
    """The first `OUTDATED` field of `FACTS` that the type of `request` needs and that `request` does not name, None
    when there is none: the field a refusal with `CODE` names (`refusal_field`)."""
    op_type = getattr(request, "type", None)
    for name, fact in FACTS.items():
        if fact.when_missing == OUTDATED and op_type in fact.types and getattr(request, name, None) is None:
            return name
    return None


def fallback_for(op_type: str | None) -> str:
    """The code a device that does not know `CODE` reads for a refusal of an operation of `op_type`: the `fallback` of
    the `OUTDATED` field whose `types` contain it, else `FALLBACK` (module docstring)."""
    for fact in FACTS.values():
        if fact.when_missing == OUTDATED and op_type in fact.types:
            return fact.fallback
    return FALLBACK


def other_fallbacks() -> dict[str, str]:
    """The operation types whose `fallback_for` is another code than `FALLBACK`, for a statement that maps `CODE`
    itself (`agent_hub.device.tasks.get_task`)."""
    types = {name for fact in FACTS.values() for name in fact.types}
    return {name: code for name in sorted(types) if (code := fallback_for(name)) != FALLBACK}


def device_code(code: str | None, *, knows: bool, op_type: str | None) -> str | None:
    """`code` in the form the device reads (module docstring): `CODE` becomes `fallback_for(op_type)` for a device that
    does not know it; every other value as it is."""
    return fallback_for(op_type) if code == CODE and not knows else code


def refusal_field(code: str | None, request: object, *, knows: bool) -> dict[str, Any]:
    """The field `NEEDS_FIELD` of a refusal with `CODE` for a device that knows it (`{"runner_outdated": {"needs":
    <field>}}`, `missing`), so its runner names the missing field; empty otherwise - also on a repetition, where it
    follows from the request and the stored code alone."""
    needs = missing(request) if code == CODE and knows else None
    return {} if needs is None else {NEEDS_FIELD: {"needs": needs}}
