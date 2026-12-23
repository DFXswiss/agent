"""U-HUB-credentials (timing, rule E-87, ADR-1191 sections 1, 2 and 6, ML-05):
`PUT /v1/device/credentials/{owner}/{kind}` that starts the next attempt of a task that failed for want of model
access, on the estate of M54's own measurement (the fixture `device_estate`), with the switch `central_images` on (the
figure after; one live image build per device and 200,000 ended ones, one `occupancy.IMAGE_BUILDS` per call of
`occupancy.counts`), every single call within 100 ms (`tests/platform/hub/credentials/occupancy_logins.py`; the run
with the switch off is `test_occupancy_device_login_timing.py`)."""

from __future__ import annotations

import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.occupancy_logins import ON, device_login
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.images.occupancy_switch import Switched, central_images  # noqa: F401 - its fixture
from tests.platform.hub.scheduler.occupancy_calls import Estate


@pytest.mark.timing
@pytest.mark.timeout(900)
@ON
def test_a_device_login_that_continues_a_failed_task_answers_within_100_ms_with_image_builds(
    desk: Desk,
    *,
    device_estate: Estate,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,  # noqa: F811 - the fixture of `occupancy_switch`
) -> None:
    device_login(
        desk, estate=device_estate, migrated_db=migrated_db, monkeypatch=monkeypatch, central_images=central_images
    )
