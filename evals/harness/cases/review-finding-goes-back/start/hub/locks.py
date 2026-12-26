"""The two locks of the hub and what is written below them."""

from __future__ import annotations

import threading

PAIRING = threading.Lock()
AUDIT = threading.Lock()


def pair(rows: list[str], device: str) -> None:
    with PAIRING, AUDIT:
        rows.append(f"paired {device}")


def unpair(rows: list[str], device: str) -> None:
    with AUDIT, PAIRING:
        rows.append(f"unpaired {device}")
