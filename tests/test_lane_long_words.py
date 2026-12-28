"""What redaction returns for very long words.

The measurements of the same functions in test_lane.py carry the mark
``timing`` and are skipped in every test run; these tests read no clock.
"""

from __future__ import annotations

import pytest

from agent_cli.coordinator_common import (
    REDACTION_BOUND_MARGIN,
    redact as redact_shared,
)
from agent_cli.errors import redact as redact_error
from agent_cli.lane import DIAGNOSTIC_LIMIT, redact_diagnostic, redact_lane_text
from agent_cli.text_sanitize import redact_terminal_interleaved_secret

pytestmark = pytest.mark.no_pg


def test_redaction_covers_a_secret_key_with_a_long_unicode_suffix() -> None:
    raw = "token" + "\u00e9" * 1_000 + "=hunter2 visible"

    assert redact_shared(raw, limit=None) == "[redacted] visible"
    assert redact_lane_text(raw, limit=None) == "[redacted] visible"
    assert redact_error(raw) == "[redacted] visible"


def test_redaction_hides_a_secret_word_longer_than_the_diagnostic_cut() -> None:
    raw = "api_key=model-secret-" + "m" * 5_000
    # redact_diagnostic cuts its input here, inside the secret word.
    assert len(raw) > DIAGNOSTIC_LIMIT + REDACTION_BOUND_MARGIN

    for cleaned in (
        redact_shared(raw, limit=None),
        redact_lane_text(raw, limit=None),
        redact_diagnostic(raw),
    ):
        assert "model-secret" not in cleaned
        assert "[redacted]" in cleaned


def test_known_secret_scanner_keeps_a_plain_repeated_prefix_without_a_match() -> None:
    raw = "/opt/" * 1_000
    secret = "/opt/" * 250 + "X"

    assert redact_terminal_interleaved_secret(raw, secret) == raw
