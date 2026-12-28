"""U-HUB-models (ADR-538 as amended on 2026-12-27, 02-data-model.md): an order of before 2026-12-27 that names a token
file is still outstanding when its runner answers it. A token file is no access any more, so nothing the runner reports
of one makes a limit: an observation has the effect `none`, also within the grace of the order, and a refusal only makes
the hub decide again."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.models.access import SHARED
from agent_hub.scheduler import settings
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _settings
from tests.platform.hub.models.test_limits import _effects, _observe, _on_file
from tests.platform.hub.models.test_orders import _measured, _refuse


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the decisions of the outbox handlers need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.mark.parametrize("status", ["429", "402"])
def test_an_observation_within_the_grace_of_a_file_order_has_no_effect(keys: Keys, status: str) -> None:
    """Red before: within 60 s of the order the observation was kept as `grace`, the effect of an access."""
    _settings(keys, "subscription")
    session = _on_file(keys)
    assert _observe(keys, session, status) == ("ok", None)
    assert _effects(keys, session) == ["none"]
    assert keys.rows("SELECT count(*) FROM hub.access_limit") == [(0,)]


def test_a_refused_file_order_makes_no_limit_and_is_decided_again(keys: Keys) -> None:
    """Red before: the refusal kept a limit `runner_refused` for the key of the token file."""
    _settings(keys, "subscription")
    record = _measured(keys, keys.bill.scene.writer.id, 10)
    session = _on_file(keys)
    assert _refuse(keys, session, "missing") == ("ok", None)
    assert keys.rows("SELECT count(*) FROM hub.access_limit") == [(0,)]
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, record)
    # an order the hub never made is refused as before
    assert _refuse(keys, session, "missing", seq=9) == ("rejected", "not_found")
