"""The hub's compatibility window for older runners (`docs/platform/runbooks/platform-release.md` §0.2).

The hub of a release admits the runners of every release the devices of its environment still run, until every
device runs the hub's release. A check of the hub that needs what only a newer runner sends is gated on the feature
that runner announces (`agent_hub.device.features`); where letting an older runner's registration pass would be unsafe,
the hub refuses it with `CODE` and never with a bare `params_invalid` (the production incident of 2026-12-15: a hub
released before its runners refused every `github.comment` of the older runners with `params_invalid`).

`FACTS` is the register of every optional field of a registration
(`agent_hub.operations.register.RegistrationRequest`) with what the hub does when a registration lacks it, so a field
a newer runner names is never required by accident. `tests/platform/hub/operations/test_compat_window.py` fails on a
field that is not in the register; it registers, for every `OPTIONAL` and `GATED` field, an operation of a type that
carries the field without it from a device that announced no feature and fails when the hub rejects it; for a `GATED`
field it also fails when the hub accepts that registration from a device that announced the feature, and for an
`OUTDATED` field when the hub's refusal is not `CODE`:

- `OPTIONAL`: its absence is a registration every runner may send, and the hub decides without it as it did before the
  field existed (`mac_booking`: a `mac.request` without it books the default duration; the feature `mac.booking` only
  decides whether the answer names the booking order);
- `GATED`: the hub needs it only from a device that announced `feature`, the token of the runner that sends it; the
  registration of an older runner without it passes as before the field existed (`review_once` with `review.once`,
  the gate of #1293, on which this register depends);
- `OUTDATED`: the hub cannot judge the operation without it and letting it pass would be unsafe, so a registration
  without it is `rejected` with `CODE`;
- `WITH_TYPE`: the runner names it since the change that brought the operation types that carry it; an older runner
  does not know those types and refuses them itself (its contracts), so a registration without it is a defect of the
  runner (`params_invalid`);
- `DENIED`: `github_identity`, without which a `github.*` type is `denied` while the session or task names an identity
  (H2a, ADR-078): acting without it could act with another account than the chosen one.

The device's form of a code (`device_code`): `CODE` is new to the runners of the releases before it. A runner from
before 2026-12-14 refuses an answer with a code it does not know and registers again until the operation expires
(`hub_unreachable`), a newer one ends it as `upstream_error`; neither names the reason. So the hub answers `CODE` only
to a device that announced `KNOWS_CODE`, and `FALLBACK` to every other one: the code of the closed list every runner
knows, whose sentence names the missing facts (`agent_runner.operations.failures.hub_reason`). The hub's own record
(operation row, transition, audit, the browsers' frames) names `CODE`. The same holds for every list of operations a
device reads (`agent_hub.device.tasks.get_task`, `agent_hub.analysis.reads.operations`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import psycopg

from agent_hub.device.features import announced

Connection = psycopg.Connection[Any]

CODE = "runner_outdated"
"""The error code of a refusal of a registration that needs a newer runner (module docstring)."""
FALLBACK = "params_invalid"
"""`CODE` in the form a device that did not announce `KNOWS_CODE` reads (module docstring)."""
KNOWS_CODE = "code.runner_outdated"
"""The feature token of a runner that knows `CODE` and the answer field `NEEDS_FIELD` (`agent_runner.sync.ws`)."""
NEEDS_FIELD = "runner_outdated"
"""The field of a refusal with `CODE`, `{"needs": <the missing registration field>}`, answered only with `CODE`."""

When = Literal["optional", "gated", "outdated", "with_type", "denied"]
OPTIONAL: When = "optional"
GATED: When = "gated"
OUTDATED: When = "outdated"
WITH_TYPE: When = "with_type"
DENIED: When = "denied"


@dataclass(frozen=True)
class Fact:
    """One optional field of a registration (module docstring): what the hub does without it, since which change the
    runner names it, and for `GATED` the feature token of the runner that names it."""

    when_missing: When
    since: str
    feature: str | None = None


FACTS: dict[str, Fact] = {
    "error_code": Fact(OPTIONAL, "ADR-002"),
    "github_identity": Fact(DENIED, "ADR-078"),
    "triggered_by": Fact(OPTIONAL, "ADR-083"),
    "child_profile": Fact(OPTIONAL, "ADR-094"),
    "child_model": Fact(OPTIONAL, "ADR-818"),
    "person_request": Fact(WITH_TYPE, "ADR-351"),
    "milestone_query": Fact(WITH_TYPE, "ADR-1049"),
    "milestone_link": Fact(WITH_TYPE, "ADR-1049"),
    "label_ci": Fact(OUTDATED, "ADR-983"),
    "review_once": Fact(GATED, "ADR-1145", "review.once"),
    "mac_booking": Fact(OPTIONAL, "ADR-1106"),
    "dispatch_pull": Fact(WITH_TYPE, "ADR-1259"),
}
"""The register of the module docstring, by field name; `error_code` names the runner's own refusal and comes exactly
with `local_check: "rejected"` (the contract's `oneOf`)."""


def knows_code(connection: Connection, device: object) -> bool:
    """Whether the runner of `device` announced `KNOWS_CODE` on its last connection."""
    return announced(connection, device, KNOWS_CODE)


def device_code(code: str | None, *, knows: bool) -> str | None:
    """`code` in the form the device reads (module docstring): `CODE` becomes `FALLBACK` for a device that does not
    know it; every other value as it is."""
    return FALLBACK if code == CODE and not knows else code


def missing(request: object) -> str | None:
    """The first field of `FACTS` that is `OUTDATED` and that `request` does not name, None when it names all: the field
    a refusal with `CODE` names (`refusal_field`)."""
    for name, fact in FACTS.items():
        if fact.when_missing == OUTDATED and getattr(request, name, None) is None:
            return name
    return None


def refusal_field(code: str | None, request: object, *, knows: bool) -> dict[str, Any]:
    """The field `NEEDS_FIELD` of a refusal with `CODE` for a device that knows it (`{"runner_outdated": {"needs":
    <field>}}`, `missing`), so its runner names the missing field; empty otherwise - also on a repetition, where it
    follows from the request and the stored code alone."""
    needs = missing(request) if code == CODE and knows else None
    return {} if needs is None else {NEEDS_FIELD: {"needs": needs}}
