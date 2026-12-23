"""What the tests of the mirror share (ADR-2032 S3a): the GitHub double's repository and pull request, the deliveries
of both kinds of hook stored as the webhook route stores them, the projector run to its end, and the mirror's rows
without what depends on the order of arrival (`seq`, `text_seq`, `written_at`, the IDs the hub draws).

Every payload is what the GitHub double sends (`agent_doubles.github.webhooks`), written in GitHub's documented shape;
the repository, the accounts and the texts are invented."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Pull, Repo
from agent_hub.ghmirror import projector, totals
from agent_hub.webhooks import deliveries, store

Connection = psycopg.Connection[Any]
ORG_HOOK = UUID("01a2a000-0000-7000-8000-00000000000a")
"""The organization's webhook of the invented owner (ADR-1937 section 3)."""
APP_HOOK = UUID("01a2a000-0000-7000-8000-00000000000b")
"""The webhook of the GitHub App installed on it: its deliveries name the installation."""
INSTALLATION = 4242
HEAD = "a" * 40
NEXT_HEAD = "c" * 40
BASE = "d" * 40
REVIEWS = Path(__file__).parents[2] / "fixtures" / "a38_review_comments"
"""The shared review comments of the hub's parser (`agent_hub.pulls.a38_reviews`)."""
MARKER = "invented-text-marker-7d1f"
"""A word every text of the fixtures holds, which no row of the mirror may hold (texts are no columns)."""
RETOTAL = (
    "INSERT INTO hub.gh_total (figure, label, name, count) SELECT * FROM unnest(%s::text[], %s::text[], %s::text[],"
    " %s::bigint[]) ON CONFLICT (figure, label, name) DO UPDATE SET count = EXCLUDED.count"
)


def retotal(connection: Connection) -> None:
    """Set the running totals to what their rows give (`agent_hub.ghmirror.totals.expected`), for a test that seeds the
    counted tables directly instead of through the statements that move the totals: an outcome holds the names it held
    and, in their order, further ones up to `totals.NAMES_MAX`, as the projector's `COUNT` would have taken them."""
    stored = {(str(f), str(a), str(b)): int(n) for f, a, b, n in connection.execute(totals.STORED).fetchall()}
    held = dict(stored)
    for outcome, name in sorted({(row[0], row[1]) for row in totals._counts(connection, totals.PAGE)}):
        names = sum(1 for key in held if key[:2] == ("count", outcome) and key[2] != totals.OTHER)
        if ("count", outcome, name) not in held and names < totals.NAMES_MAX:
            held["count", outcome, name] = 0
    found = totals.expected(connection, held)
    keys = sorted(set(stored) | {key for key, count in found.items() if count})
    if keys:
        figures, labels, names_of = ([key[index] for key in keys] for index in range(3))
        connection.execute(RETOTAL, (figures, labels, names_of, [found[key] for key in keys]))


def double() -> Repo:
    found = Repo("Invented-Org", "Mirror", 7, 70, "Organization", False, "main", None, 0)
    found.refs["refs/heads/feature"] = HEAD
    found.refs["refs/heads/develop"] = BASE
    return found


def pull(number: int = 12, **change: Any) -> Pull:
    values: dict[str, Any] = {
        "number": number,
        "id": 1200 + number,
        "title": f"Add a thing {MARKER}",
        "body": f"What it does. {MARKER}",
        "head": "feature",
        "base": "develop",
        "draft": False,
        "state": "open",
        "user": "dev-one",
        "created": 1000,
        "labels": ["ci"],
    }
    return Pull(**{**values, **change})


def review_text(name: str) -> str:
    return (REVIEWS / name).read_text(encoding="utf-8")


@dataclass(frozen=True)
class Sent:
    """One delivery as GitHub sends it: its event and payload, and the hook it came through."""

    event: str
    payload: Mapping[str, Any]
    hook: UUID = ORG_HOOK


def both(event: str, payload: Mapping[str, Any]) -> list[Sent]:
    """The same change over both kinds of hook: the organization's webhook and the App's, which names its
    installation (each delivery has an ID of its own, plan section 5.2)."""
    return [Sent(event, payload), Sent(event, gh.through_app(payload, INSTALLATION), APP_HOOK)]


def stored(connection: Connection, sent: Sent, now: datetime) -> int:
    """Store `sent` as the webhook route does (`agent_hub.webhooks.store.store_raw`); its `seq`."""
    body = json.dumps(sent.payload, separators=(",", ":")).encode("utf-8")
    raw = store.Raw(
        str(uuid.uuid4()),
        sent.hook,
        sent.event,
        deliveries.action_of(sent.payload),
        deliveries.owner_of(sent.payload),
        deliveries.repo_of(sent.payload),
        {"x-github-event": sent.event},
        body,
        store.body_digest(body),
    )
    seq = store.store_raw(connection, raw, now)
    assert seq is not None
    return seq


def stored_body(connection: Connection, event: str, body: bytes, now: datetime) -> int:
    """Store a body as it is (a body no reader can parse is stored all the same by another writer)."""
    raw = store.Raw(str(uuid.uuid4()), ORG_HOOK, event, None, None, None, {}, body, store.body_digest(body))
    seq = store.store_raw(connection, raw, now)
    assert seq is not None
    return seq


def project_all(connection: Connection, now: datetime) -> list[projector.Step]:
    """Project every stored delivery in the caller's transaction (one step each, as the job's pass does)."""
    steps: list[projector.Step] = []
    while (step := projector.project_one(connection, now)) is not None:
        steps.append(step)
    return steps


def deliver(connection: Connection, sent: list[Sent], now: datetime) -> list[projector.Step]:
    """Store `sent` in this order and project them."""
    for item in sent:
        stored(connection, item, now)
    return project_all(connection, now)


MIRROR = {
    "gh_repo": "SELECT id, owner_id, owner_login, full_name, private, fork, archived, default_ref, deleted,"
    " fact_digest, as_of, source FROM hub.gh_repo ORDER BY id",
    "gh_pull": "SELECT id, repository_id, number, state, merged, draft, author_id, author_login, head_ref, head_sha,"
    " head_repository_id, base_ref, base_sha, label_ids, labels, created_at, closed_at, merged_at, merged_by,"
    " merge_sha, auto_merge, declared_class, declared_switches, text_digest, fact_digest, as_of, source"
    " FROM hub.gh_pull ORDER BY id",
    "gh_pull_event": "SELECT pull_id, repository_id, number, action, at, actor_id, actor_login, detail, source"
    " FROM hub.gh_pull_event ORDER BY pull_id, at, action, detail",
    "gh_label": "SELECT id, repository_id, name, color, deleted, fact_digest, source FROM hub.gh_label ORDER BY id",
    "gh_comment": "SELECT id, repository_id, number, target, author_id, author_login, created_at, deleted,"
    " text_digest, fact_digest, as_of, source FROM hub.gh_comment ORDER BY id",
    "gh_a38_review": "SELECT id, repository_id, number, run, head_sha, outcome, defects, model, blocks_merge,"
    " author_login, at, as_of, source FROM hub.gh_a38_review WHERE NOT ended ORDER BY id",
    "open_reasons": "SELECT kind, object_id, repository_id, cause, detail FROM hub.gh_sync_reason"
    " WHERE closed_at IS NULL ORDER BY kind, object_id, cause",
}
"""The mirror's current facts without what depends on the order of arrival: the delivery that wrote a row (`seq`,
`text_seq`), when (`written_at`) and the IDs the hub draws; an ended A38 record is history, not a current record."""


def mirror(connection: Connection) -> dict[str, list[tuple[Any, ...]]]:
    return {name: [tuple(row) for row in connection.execute(query).fetchall()] for name, query in MIRROR.items()}


def one(connection: Connection, query: str, *params: Any) -> tuple[Any, ...]:
    found = connection.execute(query, params).fetchone()
    assert found is not None
    return tuple(found)


def counts(connection: Connection) -> dict[tuple[str, str], int]:
    rows = connection.execute("SELECT outcome, name, sum(count) FROM hub.gh_count GROUP BY outcome, name").fetchall()
    return {(str(outcome), str(name)): int(total) for outcome, name, total in rows}


def every_text(connection: Connection) -> str:
    """Every row of every table of the mirror as text."""
    tables = ("gh_repo", "gh_pull", "gh_pull_event", "gh_label", "gh_comment", "gh_a38_review", "gh_sync_reason")
    return "\n".join(
        str(row[0]) for table in tables for row in connection.execute(f"SELECT t::text FROM hub.{table} t").fetchall()
    )
