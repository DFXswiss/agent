"""U-HUB-contexts (timing, rule E-87, ADR-1191 sections 1, 2 and 6, ML-05): `POST /v1/device/pr-watch` that reports a
conflict of a pull request whose task's main session failed, so the watch starts a new main session, over the volume of
the route's own measurements (V17) and the scheduler's candidate population, with the switch `central_images` off (the
figure before), every single call within the maximum (`tests/platform/hub/contexts/occupancy_pr_watch.py`; the run with
the switch on is `test_occupancy_pr_watch_on_timing.py`). The estate is the fixture `watch_estate`, set up before the
test's call. V17 is no exemption: a call over the bound fails with the switch off as well, a finding about the existing
call."""

from __future__ import annotations

import pytest

from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.occupancy_pr_watch import conflict_started, watch_estate
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.credentials.occupancy_logins import OFF
from tests.platform.hub.images.occupancy_switch import Switched

__all__ = ["watch_estate"]


@pytest.mark.timing
@pytest.mark.timeout(1200)
@OFF
@without_auto_fix  # the conflict watch as ADR-608 specifies it (`tests/platform/hub/contexts/test_pr_watch.py`)
def test_a_conflict_that_starts_a_session_of_a_failed_task_answers_within_the_maximum(
    checkpoints: Checkpoints,
    *,
    watch_estate: list[tuple[str, str]],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    conflict_started(
        checkpoints,
        estate=watch_estate,
        migrated_db=migrated_db,
        monkeypatch=monkeypatch,
        central_images=central_images,
    )
