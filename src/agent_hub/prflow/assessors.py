"""The assessor the shadow job asks for exactly one head (ADR-1661 steps 2 and 3).

`Assessor.assess` answers `plan.Assessment` of exactly the view's head, or None when it has none. The job drops an
assessment of another head and treats an exception as no assessment, so an assessor can only make the plan smaller,
never act on a guess.

`Unassessed` is the assessor of step 2: it knows nothing and answers None for every head, so the planner records only
the cancellation of a head the pull request left or of a closed one and the explaining status (`assessment_pending`, or
the route's explanation for a pull request off its chain; none for a closed one). Step 3 replaces it with the
adapter of the decision engine of ADR-1658 (`agent_hub.mergepolicy`, already on `develop`) in a pull request of its
own, once the hub can build the engine's input of a head from its own tables.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from .plan import Assessment

if TYPE_CHECKING:
    from .store import Pull


class Assessor(Protocol):
    def assess(self, connection: Any, pull: Pull) -> Assessment | None:
        """The assessment of exactly `pull.view.head_sha`, None without one."""


class Unassessed:
    """No assessment of any head (module docstring)."""

    def assess(self, connection: Any, pull: Pull) -> Assessment | None:
        return None
