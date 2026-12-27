"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the reviewer and the model picker of an admin's private
organization that is served for the organization (ADR-1907) answer within 100 ms for every single call, at the most
candidates the volume bound lets through (`shared.ADMIN_PRIVATE_LIMIT`) and above it, on the organization's records and
the volume of `test_org_program_records_timing` (its fixture `alone`). Split from that file so each file stays within
one part of the job `timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`). Every statement the hub runs over the
bound fails the test by itself (`tests/platform/hub/statement_budget.py`). Marked `timing`: CI runs it without
coverage tracing."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import review_child
from agent_hub.agents.review2_fallback import Fallback
from agent_hub.device.features import PROGRAM_RECORDS
from agent_hub.subscriptions import shared
from agent_hub.subscriptions.shared import ADMIN_PRIVATE_LIMIT
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_admin_private_access import _program_offered, _scene
from tests.platform.hub.models.test_org_program_records_timing import RECORDS, _report, alone, free
from tests.platform.hub.models.test_pinned import _desk, _obeying
from tests.platform.hub.models.test_review_child import ASTRA, _accepted
from tests.platform.hub.models.test_review_child_timing import RUNTIME, TRIES, _slowest, bound, estate

__all__ = ["alone", "bound", "estate", "free"]

pytestmark = [pytest.mark.timing, pytest.mark.usefixtures("estate")]


def test_the_reviewer_and_the_model_picker_of_a_private_organization_answer_within_100_ms(
    keys: Keys, alone: str, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1907: the private organization of an admin holds no record of its own, so its reviewer and its model picker
    read the organization's (`shared.ADMIN_FURTHER`, `choice._further_record`) - without a primary one, with 180
    candidates (the most the volume bound serves) and with every record, which the bound withholds after counting."""
    _accepted(monkeypatch, accepted=True)
    _obeying(keys, RUNTIME, PROGRAM_RECORDS)
    org, writer = _desk(keys).org, keys.bill.scene.writer.id
    private, _record, session = _scene(keys)
    [(task,)] = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    found: list[Any] = []

    def decide() -> None:
        with keys.hub.pool.connection() as connection:
            found.append(
                review_child.decide(
                    connection,
                    task_id=UUID(task),
                    owner=UUID(writer),
                    held=None,
                    profile=review_child.PROFILE,
                    model=ASTRA,
                    features=keys.hub.config.features,
                    org=UUID(private),
                    now=keys.hub.clock(),
                )
            )

    def picker(organization: str) -> bool:
        return _program_offered(keys, organization)

    figures = {
        "GET /v1/orgs/{org}/models (200 further records, no primary one)": _slowest(lambda: found.append(picker(org))),
        "review_child.decide (private organization, withheld)": _slowest(decide),
        "GET /v1/orgs/{org}/models (private organization, withheld)": _slowest(lambda: found.append(picker(private))),
    }
    assert found[:TRIES] == [True] * TRIES
    assert all(isinstance(item, Fallback) for item in found[TRIES : 2 * TRIES])
    assert found[2 * TRIES :] == [False] * TRIES
    # no release of the first program and 180 records: exactly the bound
    with migrated_db.admin() as admin:
        admin.execute(
            "DELETE FROM hub.subscription_use u USING hub.credential c WHERE c.id = u.credential_id AND u.orgs ? %s"
            " AND c.kind = 'claude_subscription'",
            (org,),
        )
        admin.execute(
            "DELETE FROM hub.credential WHERE id IN (SELECT id FROM hub.credential WHERE owner_id = %s"
            " AND kind = 'openai_subscription' AND id <> %s LIMIT %s)",
            (org, alone, RECORDS - ADMIN_PRIVATE_LIMIT),
        )
    with keys.hub.pool.connection() as connection:
        served = {private: shared.admin_orgs(connection, private, writer, on=True, devices=False)}
        assert shared.candidates_of(connection, served) == {private: ADMIN_PRIVATE_LIMIT}
    found.clear()
    figures["review_child.decide (private organization, 180 candidates)"] = _slowest(decide)
    figures["GET /v1/orgs/{org}/models (private organization, 180 candidates)"] = _slowest(
        lambda: found.append(picker(private))
    )
    assert [getattr(item, "needs", None) for item in found[:TRIES]] == [PROGRAM_RECORDS] * TRIES
    assert found[TRIES:] == [True] * TRIES
    _report(figures)
