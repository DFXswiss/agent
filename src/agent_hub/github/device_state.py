"""The sections `github_defaults` and `github_enablement` of `GET /v1/device/state` (03-api.md section 6.1, ADR-027
section 4, ADR-078 section 3, ADR-113): the default GitHub identities of the organizations and workgroups the device is
assigned to (`{scope, scope_id, identity_id}`, sorted by scope and scope ID) and the workgroups among them each company
record is enabled for (`{identity_id, wg_id}`, sorted by record and workgroup). The runner keeps the last answer, so a
restart without the hub never falls back to another account."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.db.kept import Read
from agent_hub.device.state import Section, StateRequest
from agent_hub.github.identities import defaults_read, device_defaults, device_enablement, enablement_read


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The fields `github_defaults` and `github_enablement` for the device of `request`."""
    assigned = list(request.view.assigned())
    return {
        "github_defaults": device_defaults(request.connection, assigned),
        "github_enablement": device_enablement(request.connection, assigned),
    }


def lists(request: StateRequest) -> tuple[Read, Read]:
    """The reads of both fields."""
    assigned = list(request.view.assigned())
    return defaults_read(assigned), enablement_read(assigned)


SECTION = Section(fields=("github_defaults", "github_enablement"), provide=provide, lists=lists)
