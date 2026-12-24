"""The event kinds a device pull returns per scope kind: the one definition for the pull and for the device hint.

`GET /v1/device/pull` (`agent_hub.device.pull`) returns of a scope only the kinds below, and the hub sends the device
hint `events {scope_id, scope_seq}` (`agent_hub.events.notify`) only for an event of such a kind
(`agent_hub.events.store`, the receivers of the hint): a hint for an event the pull never returns costs every reading
device one pull that finds nothing new (ADR-1191). Both read this module, so the two can never differ.

- workgroup scope (`WG_KINDS`): every workgroup kind but the watched ones (`agent_hub.events.watched`: the browser
  record is read only by browsers, ADR-085), `support.info` (names for support persons only, ADR-096), `ci.check` (the
  CI page of the web reads it; no device needs it, and a device of an older version knows no such kind, ADR-691),
  `task.fields` (custom field values of captured tasks: sessions never need them, ADR-455) and `milestone.profile` and
  `milestone.item` (the web and the hub read them, they are not delivered to devices, ADR-1049);
- org scope (`ORG_KINDS`): `org.profile`, `wg.profile`, `member.profile`, `device.profile`, the org-level whiteboard
  kinds and `settings.skills` (the skill sources the runner keeps for every session start, ADR-433 section 1).
"""

from __future__ import annotations

from agent_hub.events import watched
from agent_hub.log.events import KIND_RULES
from agent_hub.log.state import ORG

WG_KINDS = (
    frozenset(rule.kind for rule in KIND_RULES if rule.scope != ORG)
    - watched.KINDS
    - {"support.info", "ci.check", "task.fields", "milestone.profile", "milestone.item"}
)
"""The kinds a workgroup scope returns to a device (module docstring)."""
ORG_KINDS = frozenset(
    {
        "org.profile",
        "wg.profile",
        "member.profile",
        "device.profile",
        "whiteboard.entry",
        "whiteboard.edit",
        "whiteboard.delete",
        "settings.skills",
    }
)
"""The kinds an org scope returns to a device (module docstring)."""


def scope_kinds(scope: str) -> frozenset[str]:
    """The kinds a scope of this scope kind (`org` or `wg`) returns to a device's pull without `kinds`."""
    return ORG_KINDS if scope == ORG else WG_KINDS


def pulled(scope: str, kind: str) -> bool:
    """A device's pull in the runner's form (cursors, no `kinds`) can return an event of `kind` of such a scope."""
    return kind in scope_kinds(scope)
