"""Every hub statement over the budget fails the hub test that ran it (CONTRIBUTING.md, "Priority 1 owner rules" and
"Every hub call within 100 ms"; ADR-1191).

The hub writes one `hub.statement` warning on the logger `agent_hub.timing` for every statement over
`agent_hub.http.timing.BUDGET_SECONDS` (`statement_done`). A test never leaves such a line out, filters it or
tolerates it: the autouse fixture `every_statement_within_budget` of `tests/platform/hub/conftest.py` collects every
record of that logger that names a slow statement while the test runs - in its setup, its call and its teardown, from
any thread - and fails the test with each statement, owner and duration. A hub process a test starts writes the same
line to its stderr; `fail_on_slow_statements` fails the test on each such line of it, wherever it stands in the line.

Only a test of the timing machinery itself makes a statement slow on purpose (`pg_sleep` on the server) to prove that
the line is written. It takes exactly the records it caused with `SlowStatements.take`, which fails when they are
missing; every other record still fails the test.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable, Iterable

import pytest

from agent_hub.http import timing

MARK = "hub.statement "
"""The start of the message `statement_done` writes."""
LINE = re.compile(r"hub\.statement owner=.*$")
"""A `hub.statement` line anywhere in a line of a hub process's stderr, with or without a prefix of its handler."""


def slow(record: logging.LogRecord) -> bool:
    """`record` names a slow statement: a record of the timing logger whose message starts as `statement_done`'s,
    at any level."""
    return record.name == timing.LOGGER and record.getMessage().startswith(MARK)


class SlowStatements(logging.Filter):
    """The `hub.statement` records of the timing logger while a test runs (module docstring).

    A filter of the logger itself, not a handler: the logger runs it for every record it writes, whatever its handlers
    and `propagate` are, and a log configuration a test applies in its process (`logging.config.dictConfig`, as
    `uvicorn.Config` does with `agent_hub.cli.log_config` for a hub served in the test's process) replaces the logger's
    handlers but keeps its filters. It lets every record through."""

    def __init__(self) -> None:
        super().__init__()
        self._lock_records = threading.Lock()
        self._records: list[logging.LogRecord] = []

    def filter(self, record: logging.LogRecord) -> bool:
        if slow(record):
            with self._lock_records:
                self._records.append(record)
        return True

    @property
    def records(self) -> list[logging.LogRecord]:
        with self._lock_records:
            return list(self._records)

    def take(self, wanted: Callable[[str], bool], count: int = 1) -> list[str]:
        """The messages of the records `wanted` selects, removed from the collection: exactly `count` of them, else the
        test fails. Only for a statement the test made slow on purpose to test the timing machinery."""
        with self._lock_records:
            found = [record for record in self._records if wanted(record.getMessage())]
            for record in found:
                self._records.remove(record)
        messages = [record.getMessage() for record in found]
        assert len(messages) == count, f"expected {count} induced slow statement(s), found {messages}"
        return messages


def _always_warns(level: int) -> bool:
    """`isEnabledFor` of the timing logger while a test runs: WARNING and above always, whatever a level of the logger
    or of an ancestor (`caplog.at_level(logging.ERROR)` without a logger raises the root's) or `logging.disable` says,
    so `statement_done` always creates its `hub.statement` record and the collector sees it; below WARNING as before.
    Each handler still decides by its own level what it writes."""
    return level >= logging.WARNING or logging.Logger.isEnabledFor(timing.LOG, level)


_ATTACHED: list[SlowStatements] = []
"""The collectors attached now (the fixture's, and one a test of this module attaches beside it)."""


def attach() -> SlowStatements:
    """A collector as a filter of the timing logger (`SlowStatements`), whose WARNING records are always created while a
    collector is attached (`_always_warns`)."""
    collector = SlowStatements()
    timing.LOG.addFilter(collector)
    timing.LOG.isEnabledFor = _always_warns  # type: ignore[method-assign]
    _ATTACHED.append(collector)
    return collector


def detach(collector: SlowStatements) -> bool:
    """Remove the collector, and `_always_warns` with the last one; whether both were still in place (else a test
    removed one, and an overrun after that would have gone unseen)."""
    attached = collector in timing.LOG.filters and timing.LOG.__dict__.get("isEnabledFor") is _always_warns
    timing.LOG.removeFilter(collector)
    if collector in _ATTACHED:
        _ATTACHED.remove(collector)
    if _ATTACHED:
        timing.LOG.isEnabledFor = _always_warns  # type: ignore[method-assign]
    else:
        timing.LOG.__dict__.pop("isEnabledFor", None)
    return attached


def report(messages: Iterable[str]) -> str:
    """The failure text: one line per slow statement, with its statement, owner and milliseconds as the hub wrote
    them."""
    lines = list(messages)
    budget = f"{timing.BUDGET_SECONDS * 1000:.0f} ms"
    return (
        f"{len(lines)} hub statement(s) over the {budget} budget (priority 1, CONTRIBUTING.md"
        ' "Priority 1 owner rules"):\n' + "\n".join(f"  {line}" for line in lines)
    )


def fail_on(collector: SlowStatements, *, attached: bool = True) -> None:
    """Fail the running test when the collector holds a slow statement, when it was no longer attached at the test's
    end (`detach`), or when the timing logger is `disabled` (its records never reach a filter): each of the last two
    would hide every later overrun. A level or `logging.disable` cannot hide one (`_always_warns`)."""
    left = [record.getMessage() for record in collector.records]
    if left:
        pytest.fail(report(left), pytrace=False)
    if not attached:
        pytest.fail(f"the collector of slow statements was removed from {timing.LOGGER}: an overrun would be hidden")
    if timing.LOG.disabled:
        pytest.fail(f"the logger {timing.LOGGER} is disabled: an overrun would be hidden")


def slow_lines(stderr: str | bytes) -> list[str]:
    """The `hub.statement` lines in the stderr of a hub process, from `hub.statement` to the end of each line."""
    text = stderr.decode(errors="replace") if isinstance(stderr, bytes) else stderr
    return [found.group(0) for line in text.splitlines() if (found := LINE.search(line)) is not None]


def fail_on_slow_statements(stderr: str | bytes) -> None:
    """Fail the running test on every `hub.statement` line of a hub process's stderr."""
    found = slow_lines(stderr)
    if found:
        pytest.fail(report(found), pytrace=False)
