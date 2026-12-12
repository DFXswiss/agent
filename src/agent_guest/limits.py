"""Bounds of the display events a guest writes (ADR-086 section 3, ADR-057; 05-runner.md sections 5.2, 6.4 and 7).

Every kind a busy session can produce in masses is bundled or summarised at the source; the content itself stays
complete (tools and outputs in the transcript, files in the workspace and git) and never enters a tool or file record
(``contentfree``). The bounds are settings with generous
defaults: each consumer takes its dataclass as a constructor argument (tests pass small values), the defaults below
are what a guest runs with. The guest records no screen or terminal content (E-46): there is no terminal kind.

* ``HookLimits`` (``hook_summary.py``): ``allow``/``none`` records of ``PreToolUse``/``PostToolUse`` are counted per
  session and written as one ``session.hook`` summary at most every ``summary_seconds`` (10 s), before any other
  hook or state record of the session; 0 turns the summaries off.
* ``FileLimits`` (``scanner.py``, HOT-06, ADR-057): more than ``bulk_files`` changes in one scan pass become one
  ``op: "summary"`` record; at most ``window_files`` records per ``window_seconds``. A record carries no patch and no
  content (``contentfree``), so there is no byte bound of patches any more.

``KIND_BOUNDS`` names the bound of every journal kind (``journal.KINDS``); the event-bounds test fails for a kind
without one.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

KIB = 1024


@dataclass(frozen=True)
class HookLimits:
    """Bounds of the ``session.hook`` records of one session (module docstring)."""

    summary_seconds: float = 10.0


@dataclass(frozen=True)
class FileLimits:
    """Bounds of the ``session.file`` records of one session (``scanner.py`` module docstring)."""

    bulk_files: int = 100
    window_seconds: float = 600.0
    window_files: int = 1000
    summary_paths: int = 20


HOOKS = HookLimits()
FILES = FileLimits()

KIND_BOUNDS: Mapping[str, str] = {
    "session.state": "one per state change of the session (bounded by its turns)",
    "session.output": "one per assistant message of the main transcript (bounded by the model); text <= 64 Ki chars",
    "session.tool": "one per completed tool call of the main transcript (bounded by the model); facts only",
    "session.hook": "allow/none of PreToolUse/PostToolUse: one summary per HookLimits.summary_seconds; others single",
    "session.tools_ready": "one per agent run (its first tools/list, toolsready.py): bounded by starts and resumes",
    "session.file": "FileLimits: bulk passes summarised, window of files per session; no patch (contentfree)",
    "session.pr_missing": "at most one per repository a task changes without a pull request (draftpr.py)",
    "usage": "one per model request (<= 32 in flight); the runner merges a session's deltas over 10 s",
    "operation.request": "one per request_operation call (MCP wait per call; hub limits per operation type)",
    "platform.query": "one per platform query (MCP read bucket: burst 120, 2/s per session)",
    "ping.delivered": "one per delivered ping batch (bounded by the pings the hub sends)",
    "platform.read": "one per MCP read (bucket: burst 120, 2/s per session)",
    "platform.refused": "first refusal of a stretch only (bucket: burst 120, 2/s per session)",
    "metrics": "one sample round per runner request (every 15 s)",
    "workvm.call": "one per work-VM MCP tool call (the guest waits for each call's answer, up to 33 s)",
    "hub.relay": "one per signed hub request of the main orchestrator session only (at most 16 open at a time)",
    "guest.error": "never an event: the runner writes a log line only (auth failures <= 10 per 60 s per UID)",
}
