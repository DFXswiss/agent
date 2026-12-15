"""Rows of the core repositories' tables (ADR-1137, TASK-GLANCE) for the glance tests, written as the reader and the
stage job write them."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.orgs.support import new_id

SHA_A, SHA_B, SHA_C, SHA_D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


def minutes(n: int) -> datetime:
    return FIXED_NOW - timedelta(days=1) + timedelta(minutes=n)


@dataclass
class Core:
    """Writes the rows through `desk` (a connection of the database owner) for organization `org`."""

    desk: Any
    org: str

    def repo(self, full_name: str = "dfxswiss/agent", *, reader: str = "ok", read_error: str | None = None) -> str:
        repo_id = new_id()
        self.desk.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_error, reader, reconcile_seconds,"
            " reader_reset_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            repo_id,
            self.org,
            full_name,
            minutes(0),
            read_error,
            reader,
            60 if reader == "ok" else None,
            FIXED_NOW + timedelta(minutes=5) if reader == "throttled" else None,
        )
        return repo_id

    def branch(self, repo_id: str, name: str, head: str | None) -> None:
        self.desk.execute(
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            new_id(),
            self.org,
            repo_id,
            name,
            minutes(0),
            head,
        )

    def pull(self, repo_id: str, number: int, **fields: Any) -> None:
        values: dict[str, Any] = {
            "title": f"Pull {number}",
            "author": "someone",
            "draft": False,
            "state": "open",
            "base": "develop",
            "head": f"feature-{number}",
            "head_sha": SHA_A,
            "created_at": minutes(number),
            "updated_at": minutes(number),
            "merged_at": None,
            "closed_at": None,
            "mergeable": None,
            "mergeable_current": False,
            "ci": "none",
            "review1_count": 0,
            "review1_result": None,
            "review1_head_sha": None,
            "review1_on_head": False,
            "review2_count": 0,
            "review2_result": None,
            "review2_head_sha": None,
            "review2_on_head": False,
            "class": "waiting",
            "counted": True,
            "merge_ready": False,
            "release": False,
            "read_at": minutes(100),
            "written_by": "reconcile",
        }
        values.update(fields)
        if values["state"] == "merged" and values["merged_at"] is None:
            values["merged_at"] = values["closed_at"] = minutes(number + 1)
        names = ["id", "org_id", "repo_id", "number", *values]
        self.desk.execute(
            f"INSERT INTO hub.core_pull ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))})",
            new_id(),
            self.org,
            repo_id,
            number,
            *values.values(),
        )

    def link(self, repo_id: str, number: int, task: str, role: str | None = "created", at: int = 0) -> None:
        source = "title" if role is None else "operation"
        operation = None if role is None else new_id()
        self.desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            new_id(),
            self.org,
            repo_id,
            number,
            task,
            operation,
            role,
            source,
            minutes(at),
        )

    def stage(self, repo_id: str, number: int, branch: str, state: str, **fields: Any) -> None:
        """One row of `hub.core_pull_stage`; any column in `fields`, None included (`branch_sha=None`: a check that
        saw no head)."""
        values: dict[str, Any] = {
            "via": None,
            "reached_at": None,
            "reason": None,
            "release_number": None,
            "merge_sha": SHA_B,
            "carrier_sha": None,
            "branch_sha": SHA_C,
            "checked_at": minutes(200),
        }
        if state == "reached":
            values.update(via="ancestor", reached_at=minutes(150), carrier_sha=SHA_B)
        values.update(fields)
        names = ["id", "org_id", "repo_id", "number", "branch", "state", *values]
        self.desk.execute(
            f"INSERT INTO hub.core_pull_stage ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))})",
            new_id(),
            self.org,
            repo_id,
            number,
            branch,
            state,
            *values.values(),
        )

    def change(self, repo_id: str, number: int, kind: str, at: datetime) -> None:
        """One row of the change feed `hub.core_pull_change` as the hub writes it when it stores a change."""
        self.desk.execute(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, cause)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'reconcile')",
            new_id(),
            self.org,
            repo_id,
            number,
            at,
            kind,
        )

    def revert(self, repo_id: str, number: int, by_number: int) -> None:
        self.desk.execute(
            "INSERT INTO hub.core_pull_revert (id, org_id, repo_id, number, by_number, found_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            new_id(),
            self.org,
            repo_id,
            number,
            by_number,
            minutes(300),
        )
