"""U-HUB-openpulls-review2-flip: when the gates become central (ADR-1932 amendment of 2026-12-22,
`policy.GATE_WORK_MINIMUM`), the hub's Review 2 decision for `develop` changes once from the base's model to the
preferred one, and every path that follows the decision sees the change (#1980, ADR-1882 decision 8): the decision of
the device state is decided anew (`agent_hub.sessions.review2`, its key holds `policy.gates_take_decision`), the reader
counts the runs under the new model (`agent_hub.pulls.store.review2_model`), and the guard of open pull requests names
the preferred model for a head whose counted Review 2 names the base's (`agent_hub.openpulls.store.review2_due`),
against a real PostgreSQL.

Unlike `test_review2_rerun.py`, `gates_take_decision` is not replaced here: the flip comes from the release constant
`GATE_WORK_MINIMUM` alone, with `MINIMUM` unchanged.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from agent_hub.agents import acceptance, review2_fallback
from agent_hub.automerge.rules import policy
from agent_hub.device import runner_version
from agent_hub.pulls import store as pulls_store
from agent_hub.sessions import review2
from tests.platform.hub.openpulls.test_openpulls import _now, _pull
from tests.platform.hub.openpulls.test_review2_rerun import DEVELOP, OTHER, PREFERRED, SERVED, _due, _review2
from tests.platform.hub.operations.support import Ops


def test_the_flip_of_the_gates_brings_a_review2_of_the_base_model_to_a_new_review2(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the flip (`GATE_WORK_MINIMUM` below `REVIEW2_MODELS_RUNNER`, `MINIMUM` 6) the hub decides the base's model
    and an open pull request whose counted Review 2 names it needs nothing; with the release constant of the amendment
    the decision is the preferred model, the device state's decision is keyed anew, and the same head is due for a new
    Review 2 with `gpt-6.3-astra`."""
    assert (OTHER, PREFERRED) == ("claude-fable-5-2", "gpt-6.3-astra")
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == DEVELOP.review2_program)
    monkeypatch.setattr(runner_version, "MINIMUM", policy.REVIEW2_MODELS_RUNNER - 1)
    # the task can start the preferred model, as if its owner held a record of the family: only the gates decide here
    # (the case of a task that cannot is in `test_review2_rerun.py`, whose fixture of the same stand-in is its own)
    monkeypatch.setattr(review2_fallback, "unstartable_pulls", lambda _connection, _pulls: {})
    now = _now(ops)
    task, _session = ops.session()
    repo = _pull(ops, task, name=SERVED)
    _review2(ops, repo, now, model=OTHER)

    monkeypatch.setattr(policy, "GATE_WORK_MINIMUM", policy.REVIEW2_MODELS_RUNNER - 1)
    assert not policy.gates_take_decision()
    assert review2.models() == {"develop": OTHER}
    [before] = review2._DECIDED
    assert pulls_store.review2_model(SERVED, "develop") == OTHER
    assert _due(ops, repo) is None

    monkeypatch.setattr(policy, "GATE_WORK_MINIMUM", policy.REVIEW2_MODELS_RUNNER)
    assert policy.gates_take_decision()
    assert review2.models() == {"develop": PREFERRED}
    [after] = review2._DECIDED
    assert before != after  # decided anew, and only the new decision is kept
    assert after[2] is True
    assert before[2] is False
    assert pulls_store.review2_model(SERVED, "develop") == PREFERRED
    assert _due(ops, repo) == PREFERRED
    _review2(ops, repo, now + timedelta(minutes=5), model=PREFERRED)
    assert _due(ops, repo) is None  # the new Review 2 of the decided model is counted: nothing is due any more
