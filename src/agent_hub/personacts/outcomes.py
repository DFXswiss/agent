"""What came of an act of a person on GitHub (`agent_hub.personacts`): plain codes, no import of another area, so the
release and the merging area name them without a circle."""

from __future__ import annotations

DONE = "done"
FAILURES = (
    "act_not_connected",
    "act_no_access",
    "act_refused",
    "act_stale",
    "act_invalid",
    "act_unclear",
)
"""Why the central executor reports no act (`hub.person_act.outcome`); `act_unclear`: GitHub's answer was lost, so only
the hub's own facts tell what came of it."""
OUTCOMES = frozenset({DONE, *FAILURES})
WROTE_NOTHING = frozenset(FAILURES) - {"act_unclear"}
"""The failures whose answer says that nothing was written: they end the merge request at once, unless the request took
the place of one that may have merged (`merge_request.unconfirmed_at`, `agent_hub.personacts.settle`)."""
UNANSWERED = "act_unanswered"
"""The request ended without an outcome (`store.unanswered`)."""
UNCONFIRMED = "act_unconfirmed"
"""The executor reported the merge as done, and the hub's facts never showed it (`settle`)."""
REFUSALS = frozenset({*FAILURES, UNANSWERED, UNCONFIRMED})
"""Why a merge request of a person's act ends refused."""
