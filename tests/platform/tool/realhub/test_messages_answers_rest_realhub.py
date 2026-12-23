"""The direct message commands against the real hub (ADR-1050 C7), the second half of the cases of
`test_messages_answers_realhub.py` (`ANSWER_CHANGES[HALF:]`): an answer of the hub out of its contract is not taken. A
file of its own, so that neither file holds more measured seconds than one part of the job `realhub` may
(`REALHUB_SECONDS` of `scripts/affected_tests.py`); every case runs in exactly one of them."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from .support import RealHub
from .test_messages_answers_realhub import ANSWER_CHANGES, HALF, not_taken


@pytest.mark.parametrize(("argv", "method", "change"), ANSWER_CHANGES[HALF:])
def test_an_answer_out_of_contract_is_not_taken(
    real: RealHub,
    monkeypatch: pytest.MonkeyPatch,
    argv: tuple[str, ...],
    method: str,
    change: Callable[[dict[str, Any]], Any],
) -> None:
    not_taken(real, monkeypatch, argv, method, change)
