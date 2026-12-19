"""The assessor the shadow job and the live job ask for exactly one head (ADR-1661 steps 2, 3 and 5).

`Assessor.assess` answers `plan.Assessment` of exactly the view's head, or None when it has none. The jobs drop an
assessment of another head and treat an exception as no assessment, so an assessor can only make the plan smaller and
keep a write from being made, never act on a guess.

The shipped assessor is `facts.FactsAssessor` (step 3, `jobs.ASSESSOR`): the hub's own facts of the head, decided as
auto-merge decides. `Unassessed` is the assessor of step 2: it knows nothing and answers None for every head, so the
planner records only the cancellation of a head the pull request left and the status `assessment_pending`; the tests
use it where they plan without facts.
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
