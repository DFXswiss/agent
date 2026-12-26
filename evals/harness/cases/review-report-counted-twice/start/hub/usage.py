"""The hub's side: one row per key and hour, which the invoice reads."""

from __future__ import annotations


class Usage:
    def __init__(self) -> None:
        self.tokens: dict[tuple[str, int], int] = {}

    def add(self, key: str, report: dict[str, int]) -> None:
        """Add a report to its hour. A report names its hour and its tokens and nothing else."""
        row = (key, report["hour"])
        self.tokens[row] = self.tokens.get(row, 0) + report["tokens"]
