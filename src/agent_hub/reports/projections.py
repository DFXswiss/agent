"""The rebuilder of the reports area for `agent-hub rebuild-projections` (ADR-027 section 4; ADR-906 section 7): the
projection of the audit rows computed anew from them (`agent_hub.reports.projection.rebuild`)."""

from __future__ import annotations

from agent_hub.reports import projection

REBUILDERS = {"reports": projection.rebuild}
