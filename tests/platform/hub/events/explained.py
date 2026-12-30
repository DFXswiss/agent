"""What the statement of a page with a search or a filter (`agent_hub.events.views`) really reads."""

from __future__ import annotations

from typing import Any

import psycopg


class Explained:
    """The connection of a page, which also explains and executes its statement: the one the hub sends, with its values
    and under the settings the hub makes for it."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.plans: list[str] = []

    def transaction(self) -> Any:
        return self.connection.transaction()

    def execute(self, statement: Any, values: Any = None, **options: Any) -> Any:
        if statement.startswith("WITH scanned"):
            told = self.connection.execute(f"EXPLAIN (ANALYZE, TIMING OFF) {statement}", values, **options).fetchall()
            self.plans.append("\n".join(line for (line,) in told))
        return self.connection.execute(statement, values, **options)
