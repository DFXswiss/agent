"""A person's consent to the isolated review tasks of an organization (ADR-1882 as amended on 2026-12-23; the routes of
03-api.md section 4.15b, feature `review_isolated`).

A task that may not start the reviewer of its base's preferred Review 2 model itself gets that Review 2 from an
isolated review task of the hub, which runs on the organization's record of the family, else on the own record of a
member who consented here. Only the person gives and revokes the own consent:

- `review consent show --org <org>`: `GET /v1/orgs/{org}/review-consent` - the own consent per family, whether you hold
  a record of the family, and how many members consent.
- `review consent give --org <org> [--family openai]`: `PUT` with `given` true; the hub refuses it (`hub_refused`
  `conflict`, reason `no_record`) while you hold no record of the family (`agent-platform program login`).
- `review consent revoke --org <org> [--family openai]`: `PUT` with `given` false; a running isolated task goes on, no
  new one starts on your record.

The hosted orchestrator runs the same commands for its user (ADR-1528, ADR-1750); the hub decides everything.
"""

from __future__ import annotations

from typing import Any

from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment

FAMILIES = ("openai",)


def _path(org: str) -> str:
    return f"/v1/orgs/{segment(org)}/review-consent"


def show(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`review consent show` (module docstring)."""
    return dict(account.call("GET", _path(uuid_argument(args.org))))


def _put(account: Account, args: Any, *, given: bool) -> dict[str, Any]:
    body = {"family": args.family, "given": given}
    return dict(account.call("PUT", _path(uuid_argument(args.org)), body))


def give(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`review consent give` (module docstring)."""
    return _put(account, args, given=True)


def revoke(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    """`review consent revoke` (module docstring)."""
    return _put(account, args, given=False)


def register(tree: Tree) -> None:
    """The group `review consent` (module docstring)."""
    review = tree.group("review", "Review 2 of pull requests in isolated review tasks")
    group = tree.group("consent", "your consent that isolated review tasks run on your own record", review)
    sub = tree.command(
        group,
        "show",
        show,
        "your consent to the isolated review tasks of an organization, per family",
        example="agent-platform review consent show --org <org_id>",
        words="zustimmung einwilligung review 2 isoliert consent isolated review second review",
    )
    sub.add_argument("--org", required=True)
    for name, work, text, then in (
        (
            "give",
            give,
            "consent that the isolated review tasks of an organization run on your own record of the family",
            "agent-platform review consent show --org <org_id>",
        ),
        (
            "revoke",
            revoke,
            "revoke that consent: no new isolated review task starts on your record",
            "agent-platform review consent show --org <org_id>",
        ),
    ):
        sub = tree.command(
            group,
            name,
            work,
            text,
            writes=True,
            example=f"agent-platform review consent {name} --org <org_id>",
            words=f"zustimmung einwilligung review 2 isoliert {name} consent isolated review second review",
            then=then,
        )
        sub.add_argument("--org", required=True)
        sub.add_argument("--family", choices=FAMILIES, default=FAMILIES[0])
