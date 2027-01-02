"""Which session of this device opened a pull request found again (follow-up of #4875 and #5010).

`github.create_pull_request` of session A may lose GitHub's answer to its `POST` and find the pull request on a later
attempt. The GitHub account does not tell two sessions apart, so the device keeps what was sent: one row of
`runner.creation_post` per `POST` (runner migration `20270101094500_creation_post`), committed before the `POST`
leaves (`begin`) and ended once its answer is known (`end`):

| `outcome` | What it says |
|---|---|
| `sent` | on its way, or its answer was lost: it may have opened a pull request |
| `refused` | it opened none: GitHub refused it, or it never left the device |
| `opened` | it opened the pull request `pull_id` |
| `unknown` | an operation from before the table: its session claims nothing by it, another's find stays undecided |

A row is kept as it is when the operation goes on: an operation that finds or opens another pull request later says
nothing about what its earlier `POST` opened, and an operation without a row sent none. A row `sent` without an end
(`ended_at`: the daemon stopped, or the store did not take the end) says only that a `POST` left, not that its answer
was lost: for a find of another session it may have opened the pull request, for its own session it proves nothing.

`judge` answers for a pull request of the account: the session's own where a lost `POST` of its own covers GitHub's
`created_at` and no `POST` of another session may have opened it, whatever base that one named (the base of an open pull
request can be changed); undecided while one may, named by the IDs of its rows.
The result of such a find says `existing`, as for a pull request somebody else opened, and this device's plain `result`
column alone keeps `undecided_by`, those IDs (`records.DEVICE_ONLY`). The list is complete at the find: a `POST` sent
later cannot have opened a pull request that was open already.

`settle` decides it once each row named is `refused` or `opened`: the find becomes its session's creation when every one
of them opened nothing or another pull request, and an adoption for good when one of them opened it or the session has
its creation already (of several finds of one pull request by one session only the first becomes it). A find judged to
be the creation at once may be kept after `settle` made an earlier find of its session the creation: `keep_one` decides
that with its result, in the same transaction and under the lock `settle` decides under. Every reader then sees the
creation: `ci.area.Area.pull`, the link (`contexts.prlinks`) and the involvement (`contexts.involvement`); what these
two registered as adopted before is due again. It runs when an operation ends (`decided`), before each round of
the two and before each question of the CI controller, and whichever of them decided starts both rounds (`told`). Where
both sessions lost an answer nothing tells who opened it: nobody is its creator.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.crypto.ids import uuid7

UNDECIDED = "undecided_by"
"""The device-only key of an undecided find (module docstring)."""
OWN_SKEW_S = 30.0
"""How far GitHub's `created_at` of a pull request may lie outside the span of the `POST` that opened it: the clocks of
GitHub and of this device differ, and GitHub keeps whole seconds. Not `sync.hints.MAX_SKEW_S` (5 s): that is the skew at
which the runner logs `clock_skew` against the hub and goes on working, so a working device may well be further off; a
bound too tight here turns a creation into an adoption."""
SENT_SPAN_S = 180.0
"""How long a `POST` whose end was not kept and whose operation is gone counts for a find of another session: above the
client's timeouts of one request (30 s each for connecting, sending and reading, `github.client.TIMEOUT_S`). While its
operation is there it counts until that ended."""
_SKEW = f"make_interval(secs => {OWN_SKEW_S})"
_SPAN = f"p.sent_at + make_interval(secs => {SENT_SPAN_S})"
_OPENED = "%(opened_at)s::timestamptz"

CREATED = (
    "SELECT 1 FROM runner.operation WHERE type = 'github.create_pull_request' AND state = 'succeeded'"
    " AND session_id = %(session_id)s AND lower(params->>'repo') = %(repo)s AND result->>'number' = %(number)s::text"
    " AND (result->'existing') IS DISTINCT FROM 'true'::jsonb"
    " AND (jsonb_typeof(result->'id') IS DISTINCT FROM 'number' OR result->'id' = to_jsonb(%(pull_id)s::bigint))"
    " LIMIT 1"
)
"""The session has the creation of this pull request already (the index `operation_pull_created`)."""
POSTS = (
    "SELECT p.id::text, p.session_id = %(session_id)s::uuid AS own, p.outcome, p.pull_id,"
    f" COALESCE(p.base = %(base)s AND p.ended_at >= {_OPENED} - {_SKEW}, false) AS own_span,"
    " COALESCE(p.ended_at, CASE WHEN o.state = 'executing' THEN 'infinity'::timestamptz ELSE o.updated_at END,"
    f" {_SPAN}) >= {_OPENED} - {_SKEW} AS other_span"
    " FROM runner.creation_post p LEFT JOIN runner.operation o ON o.id = p.operation_id"
    " WHERE p.repo = %(repo)s AND p.head = %(head)s AND p.outcome <> 'refused'"
    f" AND p.sent_at <= {_OPENED} + {_SKEW} ORDER BY p.sent_at, p.id"
)
"""The rows that may have opened the pull request by its head and GitHub's time (the index `creation_post_branch`), and
whether the end of each reaches that time: for its own session (`own_span`, only an end that was kept and only with the
base the session asks for) and for another (`other_span`, also without a kept end and with whatever base: the base of
an open pull request can be changed)."""


def label(repo: str, head: str) -> str:
    """GitHub's label of the head of a pull request into `repo`, `<owner>:<branch>`, with the owner in lower case:
    `head` is a branch of `repo`, or names the owner of its fork already."""
    owner, colon, branch = head.partition(":")
    return f"{owner.lower()}:{branch}" if colon else f"{repo.split('/', 1)[0].lower()}:{head}"


async def begin(
    conn: AsyncConnection[Any], *, operation_id: str, session_id: str, repo: str, head: str, base: str
) -> str:
    """Keep that a `POST` is about to leave; its row's ID. The caller commits before it sends."""
    post = uuid7()
    await conn.execute(
        "INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, now())",
        (post, operation_id, session_id, repo.lower(), label(repo, head), base),
    )
    return post


async def end(conn: AsyncConnection[Any], post: str, outcome: str, pull_id: int | None = None) -> None:
    """Keep how the `POST` ended (module docstring); `sent`: its answer was lost."""
    await conn.execute(
        "UPDATE runner.creation_post SET outcome = %s, pull_id = %s, ended_at = now() WHERE id = %s",
        (outcome, pull_id, post),
    )


async def judge(conn: AsyncConnection[Any], found: dict[str, Any]) -> bool | list[str]:
    """Whether the session opened the pull request `found` (`session_id`, `repo`, `head`, `base`, `opened_at`, `number`
    and `pull_id`), one of the account it acts as; undecided: the IDs of the rows of other sessions that may have
    (module docstring). False as well where the session has its creation already."""
    asked = {**found, "repo": str(found["repo"]).lower(), "head": label(str(found["repo"]), str(found["head"]))}
    if await (await conn.execute(CREATED, asked)).fetchone() is not None:
        return False
    rows = await (await conn.execute(POSTS, asked)).fetchall()
    opened = [own for _id, own, outcome, pull_id, *_ in rows if outcome == "opened" and pull_id == found["pull_id"]]
    if opened:
        return all(opened)
    if not any(own and outcome == "sent" and own_span for _id, own, outcome, _pull, own_span, _other in rows):
        return False
    others = [str(row[0]) for row in rows if not row[1] and row[2] != "opened" and row[5]]
    return others or True


_WAITS = (
    " FROM runner.operation WHERE type = 'github.create_pull_request' AND state = 'succeeded'"
    " AND result ? 'undecided_by'"
    " AND (%(repo)s::text IS NULL OR lower(params->>'repo') = lower(%(repo)s::text))"
)
LOCK = f"SELECT id{_WAITS} ORDER BY id FOR UPDATE"
"""The undecided finds, locked before `SETTLE` reads them: what another caller decided meanwhile is then seen."""
SETTLE = (
    "WITH undecided AS (SELECT id, session_id, lower(params->>'repo') AS repo, result->>'number' AS number,"
    f" result->'undecided_by' AS posts, result->'id' AS pull_id{_WAITS} AND id = ANY(%(ids)s::uuid[])),"
    " judged AS (SELECT u.id, COALESCE(bool_or(p.outcome = 'opened' AND to_jsonb(p.pull_id) = u.pull_id), false) AS"
    " taken, bool_and(COALESCE(p.outcome IN ('refused', 'opened'), false)) AS final FROM undecided u"
    " CROSS JOIN LATERAL jsonb_array_elements_text(u.posts) AS b(id)"
    " LEFT JOIN LATERAL (SELECT c.operation_id, c.outcome, c.pull_id FROM runner.creation_post c"
    " WHERE c.id = b.id::uuid LIMIT 1) p ON true GROUP BY u.id),"
    " ready AS (SELECT u.*, j.taken, row_number() OVER (PARTITION BY u.session_id, u.repo, u.number, u.pull_id"
    " ORDER BY u.id) AS place FROM judged j JOIN undecided u ON u.id = j.id WHERE j.taken OR j.final),"
    " decided AS (SELECT r.id, r.taken OR r.place > 1 OR EXISTS (SELECT 1 FROM runner.operation c"
    " WHERE c.type = 'github.create_pull_request' AND c.state = 'succeeded' AND lower(c.params->>'repo') = r.repo"
    " AND c.result->>'number' = r.number AND c.session_id = r.session_id"
    " AND (c.result->'existing') IS DISTINCT FROM 'true'::jsonb"
    " AND (jsonb_typeof(c.result->'id') IS DISTINCT FROM 'number' OR c.result->'id' = r.pull_id)) AS adopted"
    " FROM ready r)"
    " UPDATE runner.operation t SET result = CASE WHEN d.adopted THEN t.result - 'undecided_by'"
    " ELSE t.result - 'existing' - 'undecided_by' END FROM decided d WHERE t.id = d.id"
    " RETURNING t.id::text, d.adopted"
)
"""The undecided finds whose every named row is decided (module docstring), of those `LOCK` locked (`ids`): one stored
while the caller waited for `ARBITER` is left to the end of its own operation (`decided`), for it may be held by another
caller that waits for these. A row that is gone, or whose answer was lost, decides nothing. Each row is read by its key
(the `LIMIT` keeps the planner from joining the whole table). Of several finds of one pull request by one session the
first alone becomes its creation, and none where the session has it already, as `judge` answers for a later find
(`CREATED`)."""
AGAIN = tuple(
    f"UPDATE runner.{table} SET state = 'pending', next_at = NULL, updated_at = now()"
    " WHERE operation_id = ANY(%s::uuid[]) AND state IN ('pending', 'done', 'refused')"
    for table in ("context_pr_involvement", "context_pr_link")
)
"""What was registered as adopted while the find was undecided is registered again as the creation it is, also where the
hub refused the adoption: that answer was not about the creation. A find is decided once, so this asks once more."""
ARBITER = "SELECT pg_advisory_xact_lock(hashtext('runner.operations.creations'))"
"""Held to the commit by whoever makes an operation its session's creation (`settle`, `keep_one`), and taken before the
look for another one: of two at once the later sees the earlier. Taken after the rows of the operations it changes."""
KEEP_ONE = (
    "UPDATE runner.operation o SET result = o.result || '{\"existing\": true}'::jsonb WHERE o.id = %s"
    " AND o.type = 'github.create_pull_request' AND o.state = 'succeeded'"
    " AND (o.result->'existing') IS DISTINCT FROM 'true'::jsonb AND jsonb_typeof(o.result->'id') = 'number'"
    " AND EXISTS (SELECT 1 FROM runner.operation c WHERE c.type = 'github.create_pull_request'"
    " AND c.state = 'succeeded' AND c.id <> o.id AND c.session_id = o.session_id"
    " AND lower(c.params->>'repo') = lower(o.params->>'repo') AND c.result->>'number' = o.result->>'number'"
    " AND c.result->'id' = o.result->'id' AND (c.result->'existing') IS DISTINCT FROM 'true'::jsonb)"
)
"""The operation finds the creation its session has of the same pull request (GitHub's ID) already, by the index
`operation_pull_created`. Without an ID on both sides nothing is taken back: a `POST` that opened one names it."""


async def keep_one(conn: AsyncConnection[Any], operation_id: str) -> None:
    """Of several operations of one session that count as the creation of one pull request the first stays: the one
    whose result the caller's transaction just stored becomes a find of it (module docstring). Like `settle` it
    changes this device's plain `result` column alone; the session's answer stays as it was given."""
    await conn.execute(ARBITER)
    await conn.execute(KEEP_ONE, (operation_id,))


async def settle(conn: AsyncConnection[Any], repo: str | None = None) -> int:
    """Decide the undecided finds, of `repo` alone where given (module docstring), in one transaction; how many became
    their session's creation. `updated_at` stays: it is the end of the operation. The rows are locked in the order of
    their IDs, and no other row is changed, so two callers never wait for each other."""
    async with conn.transaction():
        held = [row[0] for row in await (await conn.execute(LOCK, {"repo": repo})).fetchall()]
        if not held:
            return 0
        await conn.execute(ARBITER)
        rows = await (await conn.execute(SETTLE, {"repo": repo, "ids": held})).fetchall()
        created = [str(row[0]) for row in rows if not row[1]]
        if created:
            for statement in AGAIN:
                await conn.execute(statement, (created,))
    return len(created)


async def decided(context: Any, repo: str) -> None:
    """An operation or a `POST` of `repo` ended: decide what waited for it and start the rounds that tell the hub at
    once (`told`), never at their next poll. A failure is logged: the rounds decide it again, and the operation's own
    end stands."""
    from agent_runner.orgs.db import session  # noqa: PLC0415 - the area's rounds import this module

    try:
        async with session(context.pool) as conn:
            created = await settle(conn, repo)
    except Exception as error:
        context.log.write(f"runner.operations creations_settle_failed error={type(error).__name__}\n")
        return
    told(context, links=created > 0)


def told(context: Any, *, links: bool = True) -> None:
    """Start the rounds of the involvement and, with `links`, of the links at once
    (`contexts.env.ContextEnv.involved` and `wake`). Whoever settled a find calls it after the commit: another caller of
    `settle` then finds nothing to decide and wakes nobody."""
    from agent_runner.contexts import env as contexts  # noqa: PLC0415 - the area's rounds import this module

    env = contexts.existing(context)
    if env is not None:
        env.involved.set()
        if links:
            env.wake.set()
