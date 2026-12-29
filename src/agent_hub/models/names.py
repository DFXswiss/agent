"""The names of the models (`model_label` of every answer that names a model), kept in `hub.model_name`.

The names are those of the model catalog (`ModelCatalog.labels`), of every provider alike and with the withheld and the
retired models. The job `models.names` writes them before the hub serves its first request (`fill`); a model that left
the catalog keeps its name, so a session that ran on it still names it. An answer reads the name with its row
(`label_sql`, one probe of the primary key), never from the memory of a process: what a page shows is what the database
holds (KONZEPT E-101). Null for a row without a model and for a model no catalog ever named.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import psycopg

from agent_hub.db.pool import transaction

FILL_SECONDS = 3600.0
"""The time between two passes after the one at the start: a restore leaves the table empty."""
FILL = (
    "INSERT INTO hub.model_name AS n (model_id, label)"
    " SELECT m.model_id, m.label FROM unnest(%s::text[], %s::text[]) AS m(model_id, label) ORDER BY m.model_id"
    " ON CONFLICT (model_id) DO UPDATE SET label = EXCLUDED.label WHERE n.label IS DISTINCT FROM EXCLUDED.label"
)


def label_sql(model: str) -> str:
    """SQL of the name of the model the expression `model` names."""
    return f"(SELECT n.label FROM hub.model_name n WHERE n.model_id = {model})"


def fill(connection: psycopg.Connection[Any], labels: Mapping[str, str]) -> None:
    """Keep the names of the catalog; a row that holds its name already is not written."""
    connection.execute(FILL, (list(labels), list(labels.values())))


def fill_pass(context: Any) -> None:
    """One pass of the job `models.names`."""
    with transaction(context.pool) as connection:
        fill(connection, context.config.model_catalog.labels())
