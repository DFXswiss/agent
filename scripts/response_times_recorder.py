"""A pytest plugin that writes the hub's own request lines of the tests to a file (`scripts/measure_response_time.py`).

The hub times every request itself and logs one line `hub.request` for it (`agent_hub.http.timing`), also in a test.
The plugin writes each such line of a successful answer with the time in front, the form `scripts/response_times.py`
reads. A refused or failed request is no measurement of the endpoint: it ends before the endpoint's work. It writes as
well each line `hub.measured` that a test writes on the same logger for a piece of the hub's work that is no route
(`tests/platform/hub/measured.py`).
"""

from __future__ import annotations

import logging
import os
import re
from datetime import UTC, datetime

LOGGER = "agent_hub.timing"
TARGET = "AGENT_RESPONSE_TIMES_LOG"
"""The variable that names the file."""
SUCCESS = re.compile(r"^hub\.(?:request .*\bstatus=(?:101|[23]\d\d) |measured )")


class Recorder(logging.Handler):
    """Appends each successful `hub.request` line and each `hub.measured` line to the file `path`."""

    def __init__(self, path: str) -> None:
        super().__init__(logging.INFO)
        self.path = path

    def emit(self, record: logging.LogRecord) -> None:
        line = record.getMessage()
        if SUCCESS.match(line):
            at = datetime.fromtimestamp(record.created, UTC).isoformat()
            with open(self.path, "a", encoding="utf-8") as file:
                file.write(f"{at} {line}\n")


def pytest_configure() -> None:
    logger = logging.getLogger(LOGGER)
    logger.setLevel(logging.INFO)
    logger.addHandler(Recorder(os.environ[TARGET]))
