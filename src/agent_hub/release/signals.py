"""After-commit work of the release area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `release.review_closing` (no IDs): a committed start replaced an unfinished review; the notification worker closes
  that review's task right after the answer (`agent_hub.release.review_close`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agent_hub import signals
from agent_hub.release import review_close

SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {review_close.SIGNAL: [review_close.on_closing]}
