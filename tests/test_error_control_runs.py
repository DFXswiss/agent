"""The redaction of an error text crosses a control run of any length after a secret key.

`test_errors.py` measures the time of the same scene in a test marked `timing`, which every test run skips (ADR-3753).
"""

from __future__ import annotations

import pytest

from agent_cli.errors import redact


@pytest.mark.no_pg
def test_error_redaction_covers_a_long_control_run_after_a_secret_key() -> None:
    # Both runs are longer than the 64 controls the raw patterns cross (`_MAX_REGEX_TERMINAL_INTERLEAVES`).
    for size in (65, 1_000):
        raw = "ERROR password" + "\x01" * size + "x=hunter2 visible"

        assert redact(raw) == "ERROR [redacted] visible", size
