"""The slow-statement line of the hub's timing logger, the one line a test of a hub process or of its log may leave out.

Every hub statement over the budget (`agent_hub.http.timing.statement_done`: logger `agent_hub.timing`, 100 ms) writes
one `hub.statement` warning. On a slow runner disk any statement of a test may pass the budget, by a length that depends
on the runner's load, so that line can stand beside a test's own output: on the stderr of an `agent-hub` process, where
logging's last resort writes it, and in the records `caplog` takes. A test that checks its output leaves out exactly
that line, in exactly the form the timing logger writes it, and keeps every other line and record as a failure.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable

from agent_hub.http import timing

_JSON_TEXT = r'("(?:[^"\\]|\\.)*")'
SLOW_STATEMENT = re.compile(rf"hub\.statement owner={_JSON_TEXT} ms=\d+\.\d statement=[0-9a-f]{{12}} sql={_JSON_TEXT}")
"""The line of a statement over the budget (`statement_done`): its `owner` (`(unattributed)` for a statement outside a
request, the setup of a pool connection `thread pool`) and its `sql` each one JSON text."""


def slow_statement(line: str) -> bool:
    """`line` is exactly one `SLOW_STATEMENT` line: its `owner` and `sql` each one JSON text."""
    found = SLOW_STATEMENT.fullmatch(line)
    if found is None:
        return False
    try:
        return all(isinstance(json.loads(text), str) for text in found.groups())
    except ValueError:
        return False


def own_lines(stderr: bytes) -> list[str]:
    """The lines of a hub process's stderr but the `hub.statement` lines of its slow statements."""
    return [line for line in stderr.decode().splitlines() if not slow_statement(line)]


def slow_statement_record(record: logging.LogRecord) -> bool:
    """`record` is the warning `statement_done` writes: on the timing logger, at `WARNING`, with a `SLOW_STATEMENT`
    message. The same text on another logger or level is no such record."""
    return record.name == timing.LOGGER and record.levelno == logging.WARNING and slow_statement(record.getMessage())


def own_records(records: Iterable[logging.LogRecord]) -> list[logging.LogRecord]:
    """The log records a test took (`caplog.records`) but the warnings of slow statements."""
    return [record for record in records if not slow_statement_record(record)]


def own_messages(records: Iterable[logging.LogRecord]) -> list[str]:
    """The messages of `own_records`, in their order (in place of `caplog.messages`)."""
    return [record.getMessage() for record in own_records(records)]
