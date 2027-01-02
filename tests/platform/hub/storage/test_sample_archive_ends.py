"""U-HUB-storage (ADR-3022, migration `20270101210200_metric_sample_archive_ends`): a removed raw sample leaves no copy,
the archive is emptied once and stays an append-only table, and no other table is touched."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.storage.history import SAMPLES_ENDED_BY
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import insert_sample
from tests.platform.hub.storage import test_emptied_archives as emptied
from tests.platform.hub.storage.support import DEVICE, Store


def test_a_removed_sample_leaves_no_copy(store: Store) -> None:
    """A stopped work VM's sample has no rollup: it was the kind of row the archive took."""
    insert_sample(
        store.hub,
        "workvm",
        "wvm-0a1b2c3d",
        store.now() - timedelta(hours=8),
        str(DEVICE),
        session_id=str(store.session()),
        state="stopped",
    )
    store.execute("DELETE FROM hub.metric_sample")
    assert store.count("metric_sample") == store.count("metric_sample_removed") == 0


@pytest.mark.parametrize("filled", [True, False])
def test_the_archive_is_emptied_once_and_nothing_else(hub_db: HubDatabase, tmp_path: Path, *, filled: bool) -> None:
    assert run_migrate(hub_db.migrate_env(), directory=emptied.chain(tmp_path))[1] == 0
    if filled:
        emptied.fill(hub_db, emptied.ARCHIVES)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        before, catalog = emptied.every_table(owner), emptied.tables(owner, hub_db)
        copies = emptied.live(owner, hub_db)
    assert before["metric_sample_removed"][0] == int(filled)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        after = emptied.every_table(owner)
        assert after["metric_sample_removed"][0] == 0
        assert (after["metric_sample_removed"] == before["metric_sample_removed"]) is not filled  # a new file or none
        passed_over = {"metric_sample_removed", "schema_version"}
        assert {name: after[name] for name in before if name not in passed_over} == {
            name: value for name, value in before.items() if name not in passed_over
        }
        assert emptied.tables(owner, hub_db) == catalog
        ended = {name: [row for row in rows if "metric_sample_removed" not in row] for name, rows in copies.items()}
        assert emptied.live(owner, hub_db) == ended
        emptied.assert_guarded(owner)
        [found] = [item for item in load_migrations() if item.stem == SAMPLES_ENDED_BY]
        assert owner.execute(
            "SELECT count(*) FROM hub.schema_version WHERE version = %s", (found.version,)
        ).fetchone() == (1,)
