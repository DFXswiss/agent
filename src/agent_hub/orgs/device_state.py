"""The section `org_names` of `GET /v1/device/state` (03-api.md section 6.1, ADR-027 section 4; ADR-2813): the unique
names of the organizations whose content the device reads (`device:org`: assigned to a workgroup), so a link the device
writes carries the current name without a request of its own. Today that is the link of the CI controller to a task
(`agent_runner.ci.repos.CiConfig.link`).

Only an organization that has or had a name is listed, and the field is left out while there is none, as from an older
hub. The names have a field of their own because a runner of before refuses an unknown key in an entry of `orgs`. One
statement, none for a device without such an organization.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.orgs import unique_name

FIELD = "org_names"


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The names of the organizations the device reads (module docstring)."""
    found = unique_name.named(request.connection, [item.org.id for item in request.view.orgs if item.reads_org])
    return {FIELD: found or OMIT}


SECTION = Section(fields=(FIELD,), provide=provide)
