"""The paths of the web client's pages of an organization, as the hub gives them out (ADR-2813).

Every address of an organization's page the hub builds comes from here, so one place decides what stands behind `/o/`:
the unique name of the organization, or its ID while it has none (or the receiver of the link is no member,
`agent_hub.orgs.unique_name.readable`). Both lead a member to the same page, and a link with the ID stays valid for
ever; anybody else gets "not found" with either, and support people use the pages below `/support/`.
"""

from __future__ import annotations

from uuid import UUID


def org_page(org_id: UUID, unique_name: str | None) -> str:
    """The path of the organization's page; every page of the organization is below it."""
    return f"/o/{org_id if unique_name is None else unique_name}"


def task_page(org_id: UUID, unique_name: str | None, task_id: UUID) -> str:
    """The path of a task of the organization."""
    return f"{org_page(org_id, unique_name)}/t/{task_id}"
