"""The mirror's tests share one more check (ADR-2032 S3a, `agent_hub.ghmirror.totals`): after every test that wrote
through a writer connection, each running total of `hub.gh_total` equals what its rows give - so every path a test
takes (deliveries of each outcome, ties over two hooks, refused and failed facts, a savepoint or a step rolled back,
the comparison's changes of cause, a rebuild's clearing, replay and repair, two processes) moves the totals with their
rows. A test that seeds the counted tables directly sets the totals from them (`support.retotal`)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.ghmirror import totals


@pytest.fixture(autouse=True)
def totals_hold(request: pytest.FixtureRequest) -> Iterator[None]:
    """Requested before the test, the writer connection is closed only after this check."""
    writer = request.getfixturevalue("writer") if "writer" in request.fixturenames else None
    yield
    if writer is None:
        return
    with writer.transaction():
        writer.execute(totals.SNAPSHOT)
        assert totals.check(writer, page=1_000) == []
