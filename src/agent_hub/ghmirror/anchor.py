"""The pull reader's reconciliation as the anchor of the mirror, in comparison only (ADR-2032 package S7, first slice;
`docs/platform/github-request-inventory.md` sections 5.4 and 8).

S7 makes the reconciliation of the pull reader (`agent_hub.pulls.reader.Reader.reconcile`, H-10) the anchor of plan
section 5.4: the one read on a timer that bounds every change GitHub never delivered. Before any read after a delivery
ends, the anchor must show that the mirror holds what GitHub answers. This module is that comparison: while the
switches `github_mirror_reader` and `github_mirror` are both on (`enabled`), the reader hands every page of a
reconciliation that GitHub answered to `run_page`, which compares each listed pull request with the mirror's row of the
same pull request and counts the differences. It sends no request of its own and reads nothing GitHub did not already
answer to the reconciliation; the reader reads and writes `hub.core_*` exactly as before, and nothing reads the
comparison to decide anything.

What is compared, per pull request GitHub lists open (`judge`), on the fields both sides hold:

- `state` (the mirror's row is open and not merged), `draft`, `head_sha`, `head`, `base` and `labels` (as sorted names);
- `comments`, the count of the pull request's issue comments, only when the mirror saw the pull request opened
  (an `opened` event in `hub.gh_pull_event`): then every comment came after the hook, while for an older pull request
  the mirror lacks the comments before it until the import of S3c;
- on the last page, every pull request the mirror holds open that GitHub no longer lists (`state`), and every one whose
  last result was a difference, so a difference GitHub's list no longer shows is compared once more and ends.

A field GitHub's answer lacks or holds in another form (`agent_hub.pulls.graphql.Listed`, None) is not compared.

The causes (`CAUSES`): `equal`; `repository_unknown` (the mirror holds no repository of that name), `not_projected` (no
delivery of the pull request since the hook) and `tie` (the mirror's row has an open reason `tie`) are explained;
a difference of the comment count, or of a field while the mirror's fact is older than GitHub's time of change, is
`delivery_missing`; at the same time `projection`; a mirror's fact newer than GitHub's answer that still differs is
`unexplained`. A pull request GitHub no longer lists open while the mirror holds it open is `delivery_missing`.

The settling time (`step`, `SETTLE_SECONDS`): a difference counts only once it has lasted `SETTLE_SECONDS`, measured
from the comparison that first saw it, so a delivery that arrives seconds after the anchor's read counts no difference.
A difference that ends before it is counted adds one `delivery_late` (for the explained causes nothing). A change of a
counted difference to another cause starts its settling time again, and so does a change between an explained cause
and one of `DEFECTS` before it is counted.

What is kept (migration `20261223172821_github_anchor`): `hub.gh_anchor`, the current result per pull request
(written only when it changes), and `hub.gh_anchor_count`, per UTC day and cause the counted differences and under
`compared` the pull requests compared that day. A clean day has `compared` above 0 and none of `DEFECTS`; seven clean
days in production are the condition before the reader stops reading after a delivery (plan section 8). The textfile
shows the same counts since the hub process started (`COUNTS`, `Counts.lines`), without a statement.

One page is one transaction of at most five statements, each by a primary key, a unique index or a partial index: the
state of a rebuild of the mirror (`POSITION`, share-locking the projector's row as `agent_hub.ghmirror.compare` does;
while a rebuild runs no page is compared), on the last page the pull requests to compare beside the listed ones
(`UNLISTED`, at most `UNLISTED_MAX`), the mirror's rows with the stored results (`MIRROR`), the changed results
(`WRITE`) and the day's counts (`COUNT`). A failure of the comparison is the reader's to log and count
(`Counts.failed`); it never ends the reader's pass.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_READER
from agent_hub.pulls.graphql import Listed

SETTLE_SECONDS = 180.0
"""How long a difference must last before it counts: three periods of the reconciliation (60 seconds), above the 60
seconds of the delivery lag of signal 3 (plan section 5.1) and the projector's bound of 10 seconds (signal 2)."""
NUMBER_MAX = 2**31 - 1
"""The largest number `hub.gh_anchor.number` keeps."""
UNLISTED_MAX = 500
"""The pull requests the last page compares beside the listed ones at most: the mirror's open ones GitHub no longer
lists and those whose last result was a difference, the lowest numbers first. It bounds the statements of one page; a
repository with more such pull requests than this has a defect the counted `delivery_missing` of the first ones already
shows."""
CAUSES = ("equal", "repository_unknown", "not_projected", "tie", "delivery_missing", "projection", "unexplained")
EXPLAINED = frozenset({"repository_unknown", "not_projected", "tie"})
DEFECTS = ("delivery_missing", "projection", "unexplained")
"""The causes a clean day has none of."""
COUNTED = ("compared", "delivery_late", *CAUSES[1:])
"""The causes of `hub.gh_anchor_count`, in the order the textfile names them."""
FIELDS = ("state", "draft", "head_sha", "head", "base", "labels", "comments")

POSITION = (
    "SELECT r.replay_until IS NOT NULL OR r.clearing OR r.rebuild_requested_at IS NOT NULL"
    " FROM hub.gh_position r WHERE r.name = 'projector' FOR SHARE"
)
"""Whether the mirror is rebuilt (`agent_hub.ghmirror.rebuild`), with a share lock on the projector's row until the
page's transaction ends, so a rebuild's start waits for the page in flight and no page reads tables being cleared."""
UNLISTED = (
    "(SELECT p.number FROM hub.gh_pull p WHERE p.repository_id = (SELECT m.id FROM hub.gh_repo m"
    " WHERE m.full_name = %(full_name)s ORDER BY m.as_of DESC LIMIT 1)"
    " AND p.state = 'open' AND p.number <> ALL(%(seen)s::integer[]))"
    " UNION (SELECT a.number FROM hub.gh_anchor a WHERE a.repo_id = %(repo_id)s AND a.cause <> 'equal'"
    " AND a.number <> ALL(%(seen)s::integer[]))"
    " ORDER BY 1 LIMIT %(limit)s"
)
"""The last page's further pull requests: the mirror's open ones GitHub did not list (the partial index `gh_pull_open`)
and those whose last result was a difference (the partial index `gh_anchor_differs`)."""
MIRROR = (
    "SELECT t.number, m.id IS NOT NULL, g.found IS NOT NULL, g.state, g.merged, g.draft, g.head_sha, g.head_ref,"
    " g.base_ref, g.labels, g.as_of, g.tie, g.opened, g.comments, a.cause, a.fields, a.since, a.counted"
    " FROM unnest(%(numbers)s::integer[]) AS t(number)"
    " LEFT JOIN LATERAL (SELECT m.id FROM hub.gh_repo m WHERE m.full_name = %(full_name)s"
    "   ORDER BY m.as_of DESC LIMIT 1) m ON true"
    " LEFT JOIN LATERAL (SELECT true AS found, p.state, p.merged, p.draft, p.head_sha, p.head_ref, p.base_ref,"
    "   p.labels, p.as_of,"
    "   EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = 'pull' AND s.object_id = p.id"
    "     AND s.closed_at IS NULL AND s.cause = 'tie') AS tie,"
    "   EXISTS (SELECT 1 FROM hub.gh_pull_event e WHERE e.pull_id = p.id AND e.action = 'opened') AS opened,"
    "   (SELECT count(*) FROM hub.gh_comment c WHERE c.repository_id = p.repository_id AND c.number = p.number"
    "     AND c.target = 'pull' AND NOT c.deleted) AS comments"
    "   FROM hub.gh_pull p WHERE p.repository_id = m.id AND p.number = t.number) g ON true"
    " LEFT JOIN hub.gh_anchor a ON a.repo_id = %(repo_id)s AND a.number = t.number"
)
"""Per pull request of the page: whether the mirror knows the repository and the pull request, its facts, whether it
has an open reason `tie`, whether the mirror saw it opened, its count of issue comments (the index `gh_comment_issue`),
and the stored result (the primary key of `gh_anchor`)."""
WRITE = (
    "INSERT INTO hub.gh_anchor (repo_id, number, cause, fields, since, counted, changed_at)"
    " SELECT %(repo_id)s, t.number, t.cause, string_to_array(t.fields, ','), t.since, t.counted, %(now)s"
    " FROM unnest(%(numbers)s::integer[], %(causes)s::text[], %(fields)s::text[], %(since)s::timestamptz[],"
    " %(counted)s::boolean[]) AS t(number, cause, fields, since, counted)"
    " ON CONFLICT (repo_id, number) DO UPDATE SET cause = EXCLUDED.cause, fields = EXCLUDED.fields,"
    " since = EXCLUDED.since, counted = EXCLUDED.counted, changed_at = EXCLUDED.changed_at"
)
COUNT = (
    "INSERT INTO hub.gh_anchor_count (day, cause, count)"
    " SELECT %(day)s, t.cause, t.count FROM unnest(%(causes)s::text[], %(counts)s::bigint[]) AS t(cause, count)"
    " ON CONFLICT (day, cause) DO UPDATE SET count = hub.gh_anchor_count.count + EXCLUDED.count"
)
STATEMENTS = (POSITION, UNLISTED, MIRROR, WRITE, COUNT)


@dataclass(frozen=True)
class Stored:
    """The kept result of one pull request (`hub.gh_anchor`)."""

    cause: str
    fields: tuple[str, ...]
    since: datetime
    counted: bool


def enabled(context: Any) -> bool:
    """Whether the anchor compares: the switches `github_mirror_reader` and `github_mirror` are both on in the hub's
    configuration; a context without switches (a test's) compares nothing."""
    switches = getattr(getattr(context, "config", None), "features", None)
    return switches is not None and switches.enabled(GITHUB_MIRROR_READER) and switches.enabled(GITHUB_MIRROR)


def judge(listed: Listed | None, row: Sequence[Any]) -> tuple[str, tuple[str, ...]]:
    """The cause and the differing fields of one row of `MIRROR` against GitHub's listed pull request, None for one
    GitHub no longer lists open (module docstring)."""
    found, state, merged, tie = bool(row[2]), row[3], row[4], bool(row[11])
    if listed is None:
        if not found or state != "open" or merged:
            return "equal", ()
        return ("tie" if tie else "delivery_missing"), ("state",)
    if not row[1]:
        return "repository_unknown", ()
    if not found:
        return "not_projected", ()
    ours = {
        "state": "merged" if merged else state,
        "draft": row[5],
        "head_sha": row[6],
        "head": row[7],
        "base": row[8],
        "labels": tuple(sorted(row[9])),
    }
    theirs = {
        "state": "open",
        "draft": listed.draft,
        "head_sha": listed.head_sha.lower(),
        "head": listed.head,
        "base": listed.base,
        "labels": listed.labels,
    }
    differ = [name for name in ours if theirs[name] is not None and ours[name] != theirs[name]]
    if row[12] and int(row[13]) != listed.comments:
        differ.append("comments")
    if not differ:
        return "equal", ()
    if tie:
        return "tie", tuple(differ)
    mirror_at: datetime = row[10]
    if differ == ["comments"] or mirror_at < listed.updated_at:
        return "delivery_missing", tuple(differ)
    if mirror_at == listed.updated_at:
        return "projection", tuple(differ)
    return "unexplained", tuple(differ)


def step(
    stored: Stored | None, cause: str, fields: tuple[str, ...], now: datetime, settle: float = SETTLE_SECONDS
) -> tuple[Stored | None, tuple[str, ...]]:
    """The result to keep for a pull request whose comparison gave `cause` and `fields` at `now` (None: the kept one
    stays) and the causes to count (module docstring, "The settling time")."""
    if cause == "equal":
        if stored is not None and stored.cause == "equal":
            return None, ()
        late: tuple[str, ...] = (
            () if stored is None or stored.counted or stored.cause in EXPLAINED else ("delivery_late",)
        )
        return Stored("equal", (), now, False), late
    if stored is None or stored.cause == "equal":
        return Stored(cause, fields, now, False), ()
    if stored.counted:
        if cause != stored.cause:
            return Stored(cause, fields, now, False), ()
        return (None if fields == stored.fields else Stored(cause, fields, stored.since, True)), ()
    since = now if (stored.cause in EXPLAINED) != (cause in EXPLAINED) else stored.since
    if (now - since).total_seconds() >= settle:
        return Stored(cause, fields, since, True), (cause,)
    if (cause, fields, since) == (stored.cause, stored.fields, stored.since):
        return None, ()
    return Stored(cause, fields, since, False), ()


@dataclass(frozen=True)
class Result:
    """What one page compared: the pull requests and the causes it counted."""

    compared: int
    counted: tuple[str, ...]


def _stored(row: Sequence[Any]) -> Stored | None:
    if row[14] is None:
        return None
    return Stored(str(row[14]), tuple(row[15]), row[16], bool(row[17]))


def compare_page(
    connection: Any,
    repo_id: UUID,
    full_name: str,
    listed: Sequence[Listed],
    seen: Collection[int],
    last: bool,
    now: datetime,
) -> Result:
    """Compare one answered page of a reconciliation of the repository `repo_id` (`hub.core_repo`, named `full_name`)
    in the caller's transaction; on the `last` page also the pull requests the mirror holds open or the anchor holds
    differing that GitHub did not list among `seen` (module docstring)."""
    rebuilding = connection.execute(POSITION).fetchone()
    if rebuilding is None or rebuilding[0]:
        return Result(0, ())  # the mirror is rebuilt: nothing is compared until its replay ends
    by_number = {pull.number: pull for pull in listed if 0 < pull.number <= NUMBER_MAX}
    numbers = sorted(by_number)
    name = full_name.lower()
    if last:
        known = sorted({number for number in seen if 0 < number <= NUMBER_MAX} | set(numbers))
        further = connection.execute(
            UNLISTED, {"full_name": name, "seen": known, "repo_id": repo_id, "limit": UNLISTED_MAX}
        ).fetchall()
        numbers += sorted({int(row[0]) for row in further} - set(by_number))
    if not numbers:
        return Result(0, ())
    rows = connection.execute(MIRROR, {"numbers": numbers, "full_name": name, "repo_id": repo_id}).fetchall()
    changed: list[tuple[int, Stored]] = []
    counts = Counter[str]()
    for row in rows:
        number = int(row[0])
        cause, fields = judge(by_number.get(number), row)
        kept, settled = step(_stored(row), cause, fields, now)
        if kept is not None:
            changed.append((number, kept))
        counts.update(settled)
    if changed:
        connection.execute(
            WRITE,
            {
                "repo_id": repo_id,
                "now": now,
                "numbers": [number for number, _ in changed],
                "causes": [kept.cause for _, kept in changed],
                "fields": [",".join(kept.fields) for _, kept in changed],
                "since": [kept.since for _, kept in changed],
                "counted": [kept.counted for _, kept in changed],
            },
        )
    counts["compared"] = len(rows)
    found = sorted(counts.items())
    connection.execute(
        COUNT,
        {
            "day": now.astimezone(UTC).date(),
            "causes": [cause for cause, _ in found],
            "counts": [count for _, count in found],
        },
    )
    return Result(len(rows), tuple(cause for cause, count in found if cause != "compared" for _ in range(count)))


class Counts:
    """The anchor's counts since the hub process started, for the textfile (module docstring); thread-safe, since the
    reader runs in a worker thread and the textfile in another."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._found: Counter[str] = Counter()
        self._failures = 0
        self._active = False

    def add(self, result: Result) -> None:
        """Count one compared page, after its transaction committed."""
        with self._lock:
            self._active = True
            self._found["compared"] += result.compared
            self._found.update(result.counted)

    def failed(self) -> None:
        """Count a page whose comparison failed (the reader logs it and goes on)."""
        with self._lock:
            self._active = True
            self._failures += 1

    def lines(self) -> list[str]:
        """The textfile's lines: none before this process compared a page, then every cause of `COUNTED` from zero."""
        with self._lock:
            if not self._active:
                return []
            found, failures = dict(self._found), self._failures
        return [
            "# HELP agent_hub_github_anchor_total Pull requests the anchor compared with the mirror, and its counted"
            " differences by cause.",
            "# TYPE agent_hub_github_anchor_total counter",
            *(f'agent_hub_github_anchor_total{{cause="{cause}"}} {found.get(cause, 0)}' for cause in COUNTED),
            "# HELP agent_hub_github_anchor_failures_total Pages of the reconciliation whose comparison failed.",
            "# TYPE agent_hub_github_anchor_failures_total counter",
            f"agent_hub_github_anchor_failures_total {failures}",
        ]


COUNTS = Counts()


def run_page(
    context: Any, repo_id: UUID, full_name: str, listed: Sequence[Listed], seen: Collection[int], last: bool
) -> Result:
    """Compare one answered page in a transaction of its own and count it once committed (module docstring)."""
    with transaction(context.pool) as connection:
        result = compare_page(connection, repo_id, full_name, listed, seen, last, context.clock())
    COUNTS.add(result)
    return result
