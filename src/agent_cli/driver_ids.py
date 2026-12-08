"""Driver ids in the texts agent_cli posts to GitHub (ADR-657).

The operator chooses the ids of ``drivers.json``, so one may name a vendor or a
model of AI, and a lane output, an evidence text or an error message may quote
one. Every text agent_cli posts to GitHub - the activities ``github_act``
executes and the comments of the conflicts worker - reads ``[driver]`` for each
of them, in whatever case the text writes the id. The placeholder is plain
text: GitHub drops an unknown HTML tag such as ``<driver>`` when it renders a
comment, and the word would be missing.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

from .ai_accounts import load_driver_configuration
from .drivers import DRIVERS_FILE
from .store import StoreError

PLACEHOLDER = "[driver]"


def driver_ids(home: Path) -> tuple[str, ...]:
    """The driver ids of ``drivers.json`` in ``home``.

    When the strict parse refuses the file, the keys of its raw ``drivers``
    object still count: an error about the file names them as well. A file that
    is absent or holds no such object names none.
    """
    try:
        return tuple(load_driver_configuration(home).drivers)
    except StoreError:
        pass
    try:
        raw = json.loads((home / DRIVERS_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return ()
    drivers = raw.get("drivers") if isinstance(raw, dict) else None
    if not isinstance(drivers, dict):
        return ()
    return tuple(key for key in drivers if isinstance(key, str))


def without_driver_ids(ids: Iterable[str], text: str) -> str:
    """``text`` with every id of ``ids`` that stands apart from letters and digits replaced.

    Case does not matter: a text may quote an id in another case than the file
    writes it. One pass with the longer ids first, so an id inside another one
    cannot split it, and a placeholder already written is never matched again.
    """
    names = sorted({name for name in ids if name}, key=len, reverse=True)
    if not names:
        return text
    pattern = re.compile(
        r"(?<![A-Za-z0-9])(?:"
        + "|".join(re.escape(name) for name in names)
        + r")(?![A-Za-z0-9])",
        re.IGNORECASE,
    )
    return pattern.sub(PLACEHOLDER, text)
