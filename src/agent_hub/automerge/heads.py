"""The heads the platform's writes published in the core repositories, for the merge owner's exemption (ADR-695,
addenda of 2026-12-29 and 2026-12-30; `agent_hub.automerge.owners.HEAD_OWN`, table `hub.core_head_write`, function
`hub.core_head_chain`).

The exemption holds only for a head whose content the hub can prove to be the merge owner's tasks' own work: every
commit reachable from the head and not contained in the repository's default branch was made by such a task. The
hub's own record of each push proves it, never the absence of a record of somebody else. A device ties every
succeeded push to its repository, branch, head and the head's boundary commits with the operation's `succeeded`
transition (`written`, `agent_runner.contexts.involvement.written`), and the hub keeps it here in the same transaction
as the operation's end (`published`):

- `{repo, branch, head_sha, before_sha, boundaries, base_sha}` of a push for a listed core repository of the
  operation's organization: a row with the boundaries (`agent_runner.github.push.boundaries`: walking all parents from
  the head down to the default branch as GitHub has it, the device passes over the task's own commits,
  `results.own_commits`, and names every commit where that stops, at most four);
- the same without `boundaries` (a device that cannot name them, a rebase, a creation of a branch): a row without
  proof;
- `{}` (the write named no listed core repository, or a rebase found the branch up to date), or no `written` at all (a
  runner from before this change): no row. A write into a fork names the fork, never the repository it belongs to (a
  rebase always rewrites a fork), so a branch of a fork that bears a branch's name of a core repository is no write
  there.

The branch counts characters in the model and in the table alike (`bodies.WrittenHead`), so every name the model takes
is kept and the row never fails the operation's end; the device cuts a longer name to 255 characters.

`hub.core_head_chain` proves a head when a row with boundaries names it and each boundary is itself proven, and answers
the tasks of all those rows. A commit of anybody else therefore stops the proof wherever it sits: pushed on top of the
owner's branch and built upon, brought by a branch created from another branch, or the second parent of a merge commit.
The heads the branch had in between play no part, so forcing a branch back or deleting and recreating it changes
nothing. A merge of the default branch by the owner's task keeps the proof (the base's commits are not walked).
A head that never got a row (a lost report, a runner from before this change, a push made directly on GitHub) stops the
proof only until the owner's task pushes again: its own commits are passed over then. A commit no task made stays a
boundary for good: a push or GitHub's "Update branch" merge made on GitHub, or the hub's write path for employees. The
hub's own merge of the base gets its row from the hub, once it proved the commit to be that and nothing else
(`agent_hub.automerge.takenin`, addendum of 2026-12-31).
A row is decided at once: after the commit the hub has auto-merge decide the pull requests of its repository again
(`decide_again`, `hubdecide.again`), without a person or a device.

**The default branch: GitHub answers the ancestry, the hub derives none** (addendum of 2026-12-30, hub migration
`20261230100000_core_default_ancestry`). A row's walk stopped at the commits of the default branch as it was at the
push, whose head it names (`base_sha`). The walk proves the row's part only while every commit of the default branch
then is still in it now, that is while `base_sha` is an ancestor of the default branch's tip. The hub asks GitHub
exactly that, in the request its reader makes anyway (`agent_hub.pulls.reader`, the first page of a reconciliation),
and keeps the answer per base (`hub.core_default_answer`, `answered`). Each read asks (`wanted`, `Ask`) the tip of the
default branch the newest kept read found (`hub.core_repo.ancestry_tip`) and at most `BASES_PER_READ` bases without a
valid answer whose time has come (`due_at`): first the base only a push named that waited longest, then the base of all
that waited longest (by the time it became due: `due_at`, or its first naming `named_at` while never asked),
then those of the lowest open pull request (`number`), never asked and asked longest ago first (`LANES`, `_OPEN`;
follow-up of #4526, point R1). A base is named by
a push of a merge owner's task (`published`) or by the walk of `PULLS_PER_READ` open pull requests after
`hub.core_repo.ancestry_cursor` (at most `DEPTH` + 1 probes of each one's way back). A valid answer is never asked
again.

So every open pull request gets its turn after a bounded number of reads, however many bases of lower or closed pull
requests wait or stay unanswered: its walk names its bases within one round, ceil(open pull requests /
`PULLS_PER_READ`) reads; each of them is then asked by the second turn of a read once every base that became due before
it was asked, and one is asked at every read, also where GitHub's REST compare answers only `REST_MAX` a read (the
moved tip first); a base that was due before it and stays unanswered waits longer each time (`BACKOFF_MAX_S`), so it
goes behind. The bases due before it are at most the rows of the repository (`ANSWERS_MAX`); a base a push names
is asked by the first turn of the next read unless a base another push named waited longer.

A base is contained when GitHub's `defaultBranchRef.compare` with it as the head is `BEHIND` or `IDENTICAL`, nothing
ahead, compared with exactly the base and exactly the tip the same answer names; what that leaves unanswered, the kept
tip first, the reader asks GitHub's REST compare `/repos/{repo}/compare/{tip}...{base}` in the same read, at most
`REST_MAX` (`agent_hub.pulls.reader`).

Git ancestry does not change: when a read found the base contained in its tip, and a later read finds that tip
contained in the tip it found, the base is contained in that one too, whatever happened in between. So an answer needs
no new question, only an unbroken chain of confirmed tips:

- a read confirms the chain when it began after the newest kept read, asked exactly its tip and found it contained in
  the tip it found (or the same tip): it becomes the newest kept read and keeps its answers;
- a read breaks it when the asked tip is outside the tip it found, or it names another GitHub ID or default branch
  than the hub kept, or no default branch: every answer kept before is void for good (`ancestry_void_at`, the latest
  of the hub's time, the break's start and the newest kept read's start, so a reader's clock ahead of the hub's
  keeps no answer alive; follow-up of #4558), the read becomes the newest kept read with what it found, keeps no
  answer and is a sign itself;
- a read that can tell neither (the comparison of the moved tip null, a first page asked again without comparisons,
  a REST compare that failed) keeps nothing and confirms nothing;
- a sign that the branch may have gone back only suspends the answers (`ancestry_doubt_at`, the time of the newest
  sign by the clock of the process that kept it): `hub.core_default_since` counts none until a read that began
  `WINDOW_S` seconds after the newest sign, by the reader's clock, confirmed the chain (`STALE_S` of GitHub and `SKEW_S`
  between the two clocks), and then all answers since the last break count again.

The signs: a delivery (`doubted`) of a push to the default branch that is not a plain forward push (forced, deleted,
created, without a head before) and of any delivery whose repository names another GitHub ID than the hub keeps (a
plain forward push only adds ancestors, so it is none), whatever its event - a `repository` delivery of a repository
created again too (`agent_hub.webhooks.relay._signs`) -, of every hook but an `app` hook while the relay hands such
deliveries to no reader (`relay.APP_HOOK_HANDOFF`, a trust boundary); a read that broke the chain; the old hub's row in
doubt during the rollout (trigger `core_default_head_doubt`); the reader's pass, every pass of the hub's decision and
the hub's Ready of a merge owner's pull request once the newest kept read began more than `MAX_AGE_S` seconds ago
(`expire`: the sign `WINDOW_S` seconds less a microsecond before that read's start, so any later read lifts it), so
reads that fail in a row or a reader that stands still hold the proofs after a bounded time, and the executor asks the
same age itself right before every send of a merge (`owners.holds`, `executor._proof`); and a push the hub never stored
(`hub.gh_delivery_gap`) of the repository's GitHub ID or of none, live by `listed_at`, the hub's time its ledger found
it, from `WINDOW_S` seconds before the newest kept read on, and once the ledger closed it as `stored` also by that
`closed_at`, whether the relay has handed the delivery on yet or not (follow-up of #4526, point S1). A gap of an ID no
repository of the hub has counts for none: anybody who can push to any repository of any installation could make one.
GitHub's time of a delivery decides nothing. Another default branch is answered by the next read, which names it.

The answers per repository are at most `ANSWERS_MAX`: a read removes the rows a walk named in neither of the last two
rounds over the open pull requests (`cycle`) first, then those of the highest pull request numbers, so the open pull
requests are completed one after the other, the lowest first, with all but the first two turns of each read; a pull
request whose bases do not fit beside those of the lower ones waits until a lower one is merged or closed. The bounds
only delay an exemption, never give one.

The window that remains: from the moment GitHub applies a step back (a forced push, a deletion, another default
branch, a repository created again) until the hub commits its first sign of it (the hand-off of a delivery it can
recognise, the ledger's gap or its closing as stored, the old hub's row in doubt) or a read that began `STALE_S` real
seconds after the step back answers, at the longest `STALE_S` + `MAX_AGE_S` = 660 seconds by the clock of the process
that decides (ADR-695 addendum of 2026-12-30): the newest kept read began less than `STALE_S` seconds after the step
back (a later one answers it), and the hub's decision, its Ready and the executor each see its age themselves, whether
the reader runs or not (Review 2 of #4457, point 5). Once a sign is committed no proof counts any more. A proof
measured against a head the step back took away may count in that window; the merge is written for exactly the decided
head, and the executor asks the authority again right before every send of it.

Assumptions: GitHub's answer reflects every ref update committed more than `STALE_S` seconds before the read began;
a push GitHub delivers with `forced` false and a head before moved the branch forward; the clocks of the hub's
processes do not go apart by more than `SKEW_S` seconds. A sign is compared with a read's start of another process
with that difference added (`WINDOW_S`), so no read lifts a sign before `STALE_S` real seconds passed; each second the
reader's clock is ahead of the deciding one's lengthens the window that remains by one, so it is at most `STALE_S` +
`SKEW_S` + `MAX_AGE_S` = 720 seconds. The times are the hub's (the jobs' clock), not PostgreSQL's, so the tests can
order the events in time.

The rows of `hub.core_default_head` (the line of migrations `20261229160000_core_default_head` and
`20261229214500_core_default_head_confirmed`) count for nothing any more, whenever they were written. While the hub of
before still writes them during the rollout, a row it adds in doubt sets the doubt as `doubted` would.

A member's modified runner can name any branch or boundaries in `written`: the row stays under that member's task,
so naming the owner's branch only adds a write of somebody else there, which fails closed.

The hub cannot compare `written` with the operation's own parameters: they reach it only sealed (ADR-003, ADR-014).
The device takes repository, branch and head from exactly those parameters and the executor's result in one function
(`agent_runner.contexts.involvement.written`), and the hub keeps a row only for a listed core repository of the
operation's own organization, under the operation's own task (both from the hub's row of the operation).

A repository the device names that is not such a repository of the organization (the hub unlisted it meanwhile) gets no
row: no merge owner's exemption is decided there. Only `github.push`, `github.rebase` and `github.create_branch` move a
branch of a session (`WRITES`); a merge preparation and a commit move none (`agent_runner.github.commit`: no ref
update), so the head they make reaches the hub with the push that publishes it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.automerge import asked

Connection = psycopg.Connection[Any]
WRITES = frozenset({"github.push", "github.rebase", "github.create_branch"})
"""The operation types that move a branch (`agent_runner.contexts.involvement.WRITTEN`)."""
_REPO = "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL"
"""The listed core repository of the name, by `core_repo_listed_name`: also one the hub reads only for the overview
(not `coordinated`), so a repository that is coordinated later still knows who wrote its branches
(`tests/platform/hub/pulls/test_coordinated_reads.py`, `READER`)."""
_HEAD = (
    "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, before_sha, created,"
    " boundaries, base_sha, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (operation_id) DO NOTHING"
)
STALE_S = 60
"""How much older than the read's start GitHub's answer may be (module docstring): longer than any stale answer of
GitHub."""
SKEW_S = 60
"""How far the clocks of the hub's processes may go apart (ADR-695, "The time source"): a sign is kept at the clock of
the process that sees it (the hand-off, the ledger, the reader, the decision), a read's start at the reader's."""
WINDOW_S = STALE_S + SKEW_S
"""How many seconds after a sign of a step back, by the clock of the process that kept the sign, a read must begin by
the reader's clock for its confirmation to give the answers back: `STALE_S` of GitHub and `SKEW_S` between the two
clocks, so a reader whose clock is ahead never lifts a sign after less than `STALE_S` real seconds (follow-up of #4526,
point S2). `hub.core_default_since` names the same two minutes (hub migration
`20261230180001_core_default_one_window`)."""
MAX_AGE_S = 600
"""The age of the newest kept read after which the reader's pass and the hub's decision set a sign (`expire`) and the
executor holds no exemption (`owners.holds`): reads that confirm nothing, fail or do not run hold the proofs from then
on, until a read confirms the chain; two reads of the slowest period of the reconciliation (300 seconds)."""
BASES_PER_READ = 16
"""The most bases a read asks GitHub about besides the tip (`wanted`): a valid answer is never asked again, so a read
asks only what has none; 16 compare fields keep the first page of a reconciliation, whose cost at GitHub is not
measured with them, close to the page without them. The lowest open pull request gets at least 14 of them (`LANES`:
the first two turns go to the bases that waited longest), so a proof of 200 heads with 200 bases has all its answers
after at most ceil(200 / 14) = 15 reads, 13 while no other base waits; where GitHub takes no commit as `headRef` only
the `REST_MAX` REST compares answer: with a tip that stays at least two of them for that pull request, so after at
most 100 confirming reads, 50 while no other base waits; with a tip that moves the kept tip takes one of them, so at
least one, after at most 200, 67 while no other base waits (ADR-695)."""
PULLS_PER_READ = 5
"""The open pull requests a read walks the way back of (`wanted`, after `hub.core_repo.ancestry_cursor`, then from the
start): every open pull request is walked again after at most ceil(open / 5) reads, a round (`cycle`); a base of a push
of the owner's task is asked without a walk (`published`), behind the bases an open pull request needs (`_OPEN`)."""
DEPTH = 200
"""The most rows of the way back of one open pull request `hub.core_head_chain` proves (a way of more rows proves
nothing); the walk takes `DEPTH` + 1 rows of each one, the row of a probe that finds none included, so no base a proof
could need is left out (a way with a head no row names proves nothing)."""
ANSWERS_MAX = 4000
"""The most answers `hub.core_default_answer` keeps per repository after every trim (`_TRIM`, every read and every
push): 20 times the bases of the longest proof; beyond it the rows of the highest pull request numbers go first (module
docstring). A trim sees no row of a transaction that has not committed, and no lock orders a push beside a read (Review
2 of #4457, point 6), so at a commit there are at most `ANSWERS_MAX` + `FOUND_MAX` (one read; two reads of a repository
wait for each other, `_LOCKED`) + one row per push transaction open beside it; the next trim removes them."""
FOUND_MAX = PULLS_PER_READ * (DEPTH + 1)
"""The most bases one walk names (`wanted`): every row of the slice, so the walk leaves none out."""
REST_MAX = 4
"""The most REST comparisons a read makes (`agent_hub.pulls.reader`): of what the first page left unanswered, the kept
tip when the tip moved first, then the bases. While a window of GitHub's `core` quota is low, each reader asks the bases
of a repository only in one read per slow period, 300 to 360 seconds after the last one GitHub answered, and a read
between asks a moved kept tip alone (`Reader._spared`): there the bounds of `BASES_PER_READ` for REST count the reads
that ask bases, and every read still confirms the chain."""
BACKOFF_MAX_S = 3600
"""The longest wait before a base without an answer or with one outside is asked again: each such answer doubles the
wait since it was asked before, from `STALE_S` seconds on (`_ANSWER`)."""
_KEPT = "SELECT ancestry_tip, ancestry_cursor, ancestry_void_at, ancestry_cycle FROM hub.core_repo WHERE id = %s"
"""The tip, the cursor and the round of the walk, and the newest break the newest kept read left (`wanted`), by the
primary key."""
_SLICE = (
    "SELECT p.number, p.head_sha FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.state = 'open'"
    " AND p.head_sha IS NOT NULL AND p.number > %(after)s AND p.number <= %(until)s ORDER BY p.number LIMIT %(n)s"
)
"""The next open pull requests by number (`core_pull_open_class`'s sibling `(repo_id, number) WHERE open`)."""
_DUE = (
    "SELECT '{lane}', a.base, a.number, a.due_at FROM hub.core_default_answer a WHERE a.repo_id = %(repo)s"
    " AND (a.contained_at IS NULL OR a.contained_at <= COALESCE(%(void)s::timestamptz, '-infinity'))"
    " AND (a.due_at IS NULL OR a.due_at <= COALESCE(%(now)s::timestamptz, now()))"
)
LANES = ("pushed", "waited", "lowest")
"""The three turns of a read (`wanted`, `_OPEN`): the base a push named that waited longest, the base of all that waited
longest, then the bases of the lowest open pull request."""
_OPEN = (
    "(" + _DUE.format(lane="pushed") + " AND a.number IS NULL"
    " ORDER BY COALESCE(a.due_at, a.named_at) NULLS FIRST, a.base LIMIT %(n)s)"
    " UNION ALL (" + _DUE.format(lane="waited") + " ORDER BY COALESCE(a.due_at, a.named_at) NULLS FIRST, a.base"
    " LIMIT %(n)s) UNION ALL (" + _DUE.format(lane="lowest") + " AND a.number IS NOT NULL"
    " ORDER BY a.number, a.due_at NULLS FIRST, a.base LIMIT %(n)s)"
)
"""The bases without a valid answer whose time has come (as before the follow-up of #4526; `_TRIM` bounds them), in the
three turns of `LANES`: those only a push named by the time each became due, as the second turn (measured as a
sequential scan of the repository's answers; Review 2 of #4558, point 2), all of them by the time
each became due - its `due_at`, or its first naming (`named_at`) while it was never asked (`core_default_answer_waited`,
hub migration `20261230180001_core_default_one_window`) - and those an open pull request needs by the lowest one, never
asked and asked longest ago first within each (`core_default_answer_due`). Three ranges (follow-up of #4526, point R1:
however many bases of lower or closed pull requests wait or stay unanswered, the base that waited longest is asked at
every read), each of which gives at most `BASES_PER_READ` + 1 rows but steps over every answer of its range that is
valid, or of a lower pull request and not due yet, before it finds them: up to every answer the repository keeps
(`ANSWERS_MAX`, and the ones a read or a push adds before the next trim), measured by
`test_merge_owners_timing.py::test_the_turns_of_a_read_step_over_the_kept_answers` (follow-up of #4558)."""
NO_JIT = "SELECT pg_catalog.set_config('jit', 'off', true)"
"""JIT off for the rest of the read's transaction (`wanted`), as `hubdecide.NO_JIT` for its probes, a guard only: the
measured plan of the walk (`_WALK`) costs about 16,500, below PostgreSQL's default `jit_above_cost` of 100,000, and
runs in about 5 ms with JIT on or off; so JIT does not explain the 124.8 ms of one run against 3.8 ms of the next
(follow-up of #4526, point R5). What does is not measured: a cold cache is a guess, no figure shows it (follow-up of
#4558)."""
_KNOWN = "SELECT a.base FROM hub.core_default_answer a WHERE a.repo_id = %(repo)s AND a.base = ANY (%(bases)s)"
"""Which of the bases a walk found have a row, by the primary key."""
_WRITE = (
    "SELECT x.base_sha, x.boundaries FROM hub.core_head_write x"
    " WHERE x.repo_id = %(repo)s AND x.boundaries IS NOT NULL"
    " AND EXISTS (SELECT 1 FROM hub.task tk JOIN hub.org_merge_owner mo ON mo.org_id = x.org_id"
    " AND mo.person_id = tk.owner_id AND mo.ended_at IS NULL WHERE tk.id = x.task_id) AND x.head_sha = "
)
_NEWEST = " ORDER BY x.at DESC, x.operation_id DESC LIMIT 1"
"""`_WRITE` and `_NEWEST` around a head: the newest row with boundaries of the head written by a task of a merge owner
of the row's organization, as `hub.core_head_chain` takes the newest row of a head; one probe of
`core_head_write_head`, the task and the setting by their keys."""
_WALK = (
    "SELECT w.base_sha, min(h.number) FROM unnest(%(heads)s::text[], %(numbers)s::integer[]) AS h (sha, number)"
    " CROSS JOIN LATERAL ("
    " WITH RECURSIVE proof (head_sha, base_sha, boundaries) AS ("
    " SELECT h.sha, x.base_sha, x.boundaries FROM (SELECT) s"
    f" LEFT JOIN LATERAL ({_WRITE}h.sha{_NEWEST}) x ON true"
    " UNION"
    " SELECT b.sha, x.base_sha, x.boundaries FROM proof CROSS JOIN LATERAL unnest(proof.boundaries) AS b (sha)"
    f" LEFT JOIN LATERAL ({_WRITE}b.sha{_NEWEST}) x ON true"
    ") SELECT proof.base_sha FROM proof LIMIT %(depth)s"
    ") w WHERE w.base_sha IS NOT NULL GROUP BY w.base_sha ORDER BY min(h.number), w.base_sha LIMIT %(n)s"
)
"""The heads of the default branch the proofs of a slice of open pull requests rest on, each with the lowest number of
a pull request of the slice that needs it (`wanted`): from each head of the slice over the newest owner's row of each
head and, recursively, of each of its boundaries; every probe gives one row, also one that finds none, `UNION` keeps
each row once, so a cycle ends, and each head's way stops after `DEPTH` + 1 rows. So the walk takes at most
`PULLS_PER_READ` x (`DEPTH` + 1) rows, however many pull requests are open and however long their ways are. The true
cost is more (Review 2 of #4457, point 7): `UNION` drops a row it found before only after its probe, so where rows share
boundaries each row probes each of its at most four boundaries, up to 4 x (`DEPTH` + 1) probes a head, about 4,000
a slice; and a probe of `core_head_write_head` reads every row of its head (the index has no `at`), as many as the head
was written. `test_merge_owners_timing.py` measures both: 1,000 writes of one head and a slice whose heads share three
boundaries each."""
_LOCKED = (
    "SELECT github_id, default_branch, ancestry_read_at, ancestry_github_id, ancestry_branch, ancestry_tip"
    " FROM hub.core_repo WHERE id = %s FOR NO KEY UPDATE"
)
"""The repository's row before a read keeps what it found (`answered`), first in the read's transaction, by the primary
key: two reads of one repository keep theirs one after the other."""
_KEEP = (
    "UPDATE hub.core_repo SET ancestry_cursor = %(cursor)s,"
    " ancestry_cycle = NULLIF(GREATEST(COALESCE(ancestry_cycle, 0), %(cycle)s), 0),"
    " ancestry_doubt_at = CASE WHEN %(broken)s THEN GREATEST(ancestry_doubt_at, %(now)s) ELSE ancestry_doubt_at END,"
    " ancestry_void_at = CASE WHEN %(broken)s"
    " THEN GREATEST(ancestry_void_at, %(now)s, %(began)s::timestamptz, ancestry_read_at) ELSE ancestry_void_at END,"
    " ancestry_read_at = CASE WHEN %(moved)s THEN %(began)s ELSE ancestry_read_at END,"
    " ancestry_github_id = CASE WHEN %(moved)s THEN %(github_id)s::bigint ELSE ancestry_github_id END,"
    " ancestry_branch = CASE WHEN %(moved)s THEN %(branch)s::text ELSE ancestry_branch END,"
    " ancestry_tip = CASE WHEN %(moved)s THEN %(tip)s::text ELSE ancestry_tip END"
    " WHERE id = %(repo)s"
)
"""Every read, by the primary key: where the next walk goes on and its round; a break at the hub's time the read keeps
it (a sign that voids the answers before); and a read that confirmed or broke the chain becomes the newest kept read.
The void of a break is the latest of the hub's time, the break's own start and the start of the newest kept read before
it (the right-hand `ancestry_read_at` is the old value): an answer counts only while its read's start (`contained_at`,
by the reader's clock) lies after the void, so no answer kept before survives the break even where the start of a read
lies after the hub's time of the break - two hub processes with different clocks, or a clock set back; in one process
both come from the same clock (follow-up of #4558). A read that confirms the new chain begins after the break and
keeps its answers."""
_ANSWER = (
    "UPDATE hub.core_default_answer a SET asked_at = %(began)s,"
    " contained_at = CASE WHEN u.state THEN %(began)s WHEN u.state IS NULL THEN a.contained_at END,"
    " due_at = CASE WHEN u.state THEN %(began)s ELSE %(began)s + LEAST(2 * GREATEST(%(began)s"
    " - COALESCE(a.asked_at, %(began)s), make_interval(secs => %(stale)s)), make_interval(secs => %(most)s)) END"
    " FROM unnest(%(bases)s::text[], %(states)s::boolean[]) AS u (base, state)"
    " WHERE a.repo_id = %(repo)s AND a.base = u.base"
)
"""The answers of a read that confirmed the chain, by the primary key: contained, outside (none that counts until a read
finds it contained again) or no answer (the one before stays); a base without an answer or outside waits twice as long
as since it was asked before (`BACKOFF_MAX_S`), so one GitHub cannot answer never holds the others. The asked tip
answers its own row only where a push or the walk named it as a base."""
_NAMED = (
    "INSERT INTO hub.core_default_answer AS a (org_id, repo_id, base, wanted_at, number, cycle, named_at)"
    " SELECT r.org_id, r.id, u.base, %(now)s, u.number, COALESCE(r.ancestry_cycle, 0), %(now)s FROM hub.core_repo r"
)
"""A base named for the first time keeps when (`named_at`, never changed after): the turn `waited` of `_OPEN` asks the
bases by the time each became due, so a base a walk names again keeps its place."""
_CONFLICT = (
    " ON CONFLICT (repo_id, base) DO UPDATE SET wanted_at = GREATEST(a.wanted_at, EXCLUDED.wanted_at),"
    " number = CASE WHEN EXCLUDED.number IS NULL THEN a.number WHEN a.number IS NULL OR a.cycle < EXCLUDED.cycle"
    " THEN EXCLUDED.number ELSE LEAST(a.number, EXCLUDED.number) END, cycle = GREATEST(a.cycle, EXCLUDED.cycle)"
)
_WANTED = (
    f"{_NAMED} CROSS JOIN unnest(%(bases)s::text[], %(pulls)s::integer[]) AS u (base, number) WHERE r.id = %(repo)s"
    f"{_CONFLICT}"
)
"""The bases a walk named, each with the lowest pull request of the round that needs it (`answered`): new ones wait for
their first answer."""
_PUSHED = (
    f"{_NAMED} CROSS JOIN LATERAL (SELECT %(base)s::text AS base, NULL::integer AS number) u WHERE r.id = %(repo)s"
    " AND EXISTS (SELECT 1 FROM hub.task tk JOIN hub.org_merge_owner mo ON mo.org_id = r.org_id"
    " AND mo.person_id = tk.owner_id AND mo.ended_at IS NULL WHERE tk.id = %(task)s)"
    f"{_CONFLICT}"
)
"""The base of a push of a merge owner's task (`published`), by the same check as the walk: asked at the next read; a
push of anybody else names none."""
_TRIM = (
    "DELETE FROM hub.core_default_answer d WHERE d.repo_id = %(repo)s AND d.base IN ("
    " SELECT a.base FROM hub.core_default_answer a"
    " CROSS JOIN (SELECT COALESCE(r.ancestry_cycle, 0) - 1 AS fresh FROM hub.core_repo r WHERE r.id = %(repo)s) c"
    " WHERE a.repo_id = %(repo)s ORDER BY a.cycle >= c.fresh DESC, a.number NULLS LAST, a.base OFFSET %(keep)s)"
)
"""Every answer beyond the `ANSWERS_MAX` that rank first (module docstring): those a walk named in the last two rounds,
then by the lowest pull request (a push's last); so a repository never keeps more."""
_DOUBTED = (
    "UPDATE hub.core_repo SET ancestry_doubt_at = GREATEST(ancestry_doubt_at, %(now)s)"
    " WHERE id = %(repo)s AND ((default_branch = %(branch)s AND NOT %(plain)s)"
    " OR github_id IS DISTINCT FROM %(github_id)s)"
)
"""A delivery that may mean the default branch went back (`doubted`), by the primary key: the newest such time by the
hub's clock."""
_EXPIRE = (
    "WITH due AS MATERIALIZED (SELECT r.id FROM hub.core_repo r"
    " WHERE r.ancestry_read_at < %(now)s - make_interval(secs => %(age)s)"
    " AND (r.ancestry_doubt_at IS NULL"
    " OR r.ancestry_doubt_at + make_interval(secs => %(window)s) <= r.ancestry_read_at)"
    " ORDER BY r.id FOR NO KEY UPDATE)"
    " UPDATE hub.core_repo r SET ancestry_doubt_at = r.ancestry_read_at - make_interval(secs => %(window)s)"
    " + interval '1 microsecond' FROM due WHERE r.id = due.id RETURNING r.id"
)
"""The repositories whose newest kept read began more than `MAX_AGE_S` seconds ago and are not suspended yet (`expire`):
the sign `WINDOW_S` seconds less a microsecond before that read began, by the reader's own clock, so that read counts no
more and any later read that confirms the chain gives the answers back, whatever the clock of the process that expires
it; written once per kept read, over the listed core repositories of the hub (a few dozen rows). The rows are locked in
the order of their id (`due`), the order in which the signs of one delivery take the repositories it names
(`agent_hub.pulls.handoff.listed_repos`, `doubted`), so this statement and those signs never lock two repositories in
opposite orders (follow-up of #4558). It orders only these rows: locks the caller's transaction or the relay's holds
besides them are not ordered by it."""


def before(written: Any) -> tuple[str | None, bool]:
    """The head before of `written` (module docstring) and whether the write created the branch: `before_sha` absent
    names no head before and created nothing."""
    fields: set[str] = getattr(written, "model_fields_set", set())
    if "before_sha" not in fields:
        return None, False
    found: str | None = written.before_sha
    return found, found is None


def published(
    connection: Connection, *, operation: UUID, org: UUID, task: UUID, kind: str, written: Any, at: datetime
) -> UUID | None:
    """Keep what the `succeeded` transition of `operation` names of its head (module docstring): `written` its field,
    None when the device sent none. The repository of the row it wrote, so the caller has auto-merge decide its pull
    requests again after the commit (`decide_again`); None when it wrote none."""
    if kind not in WRITES:
        return None
    repo = getattr(written, "repo", None)
    if repo is None:
        return None  # no field, or `{}`: no listed core repository, or nothing moved
    found = connection.execute(_REPO, (org, str(repo).lower())).fetchone()
    if found is None:
        return None
    head_before, created = before(written)
    bounds = getattr(written, "boundaries", None) if kind == "github.push" else None
    base = getattr(written, "base_sha", None) if bounds is not None else None
    branch, head = written.branch, written.head_sha
    values = (operation, org, task, found[0], branch, head, head_before, created, bounds, base, at)
    stored = connection.execute(_HEAD, values)
    if stored.rowcount > 0 and base is not None:
        pushed(connection, found[0], base=str(base), task=task, now=at)
    return found[0] if stored.rowcount > 0 else None


def pushed(connection: Connection, repo: UUID, *, base: str, task: UUID | str, now: datetime) -> bool:
    """The base of a push of `task` kept (`published`): when the task is a merge owner's, the next read asks GitHub
    about it at once, without waiting for the walk, and every answer beyond `ANSWERS_MAX` goes (`_PUSHED`, `_TRIM`).
    True when it named the base."""
    named = connection.execute(_PUSHED, {"repo": repo, "base": base, "now": now, "task": task})
    if named.rowcount > 0:
        connection.execute(_TRIM, {"repo": repo, "keep": ANSWERS_MAX})
    return named.rowcount > 0


@dataclass(frozen=True)
class Ask:
    """What a read asks GitHub about the default branch (`wanted`, module docstring)."""

    tip: str | None
    """The tip the newest kept read found (`hub.core_repo.ancestry_tip`), None before the first."""
    bases: tuple[str, ...] = ()
    """The bases without a valid answer, at most `BASES_PER_READ`, never the tip, in the order the REST compare asks
    them."""
    found: tuple[tuple[str, int], ...] = ()
    """The bases the walk of this read named, each with the lowest number of a pull request of the slice that needs it,
    kept as wanted whatever GitHub answers."""
    cursor: int | None = None
    """The number of the last open pull request the walk took, where the next one goes on; None without one."""
    cycle: int = 0
    """The round of the walk over the open pull requests this read belongs to (`hub.core_repo.ancestry_cycle`)."""

    @property
    def asked(self) -> tuple[str, ...]:
        """The commits the first page compares with the default branch: the tip first, then the bases."""
        return ((self.tip,) if self.tip is not None else ()) + self.bases


def wanted(connection: Connection, repo: UUID, *, now: datetime | None = None) -> Ask:
    """What the reader asks GitHub about the default branch (module docstring), before it asks: the kept tip and the
    bases without a valid answer whose time has come at `now` (PostgreSQL's time when None), by the lowest pull request
    that needs it, a push's alone last (`_OPEN`, and the ones the walk of the next `PULLS_PER_READ` open pull requests
    found that have no row yet). Read only, in a transaction (or a savepoint of the caller's) whose plans are never
    compiled (`NO_JIT`)."""
    with connection.transaction():
        connection.execute(NO_JIT)  # the walk's plan must never be compiled (follow-up of #4526, point R5)
        return _wanted(connection, repo, now)


def _wanted(connection: Connection, repo: UUID, now: datetime | None) -> Ask:
    """`wanted` in its transaction."""
    kept = connection.execute(_KEPT, (repo,)).fetchone()
    if kept is None:
        return Ask(None)
    tip = None if kept[0] is None else str(kept[0])
    after, void, cycle = int(kept[1] or 0), kept[2], int(kept[3] or 0)
    slice_ = {"repo": repo, "after": after, "until": 2**31 - 1, "n": PULLS_PER_READ}
    pulls = connection.execute(_SLICE, slice_).fetchall()
    wrapped = after == 0
    if len(pulls) < PULLS_PER_READ and after > 0:  # from the start again, up to where this one began
        slice_ |= {"after": 0, "until": after, "n": PULLS_PER_READ - len(pulls)}
        pulls += connection.execute(_SLICE, slice_).fetchall()
        wrapped = True
    cycle += 1 if wrapped else 0  # a new round over the open pull requests begins
    pairs = sorted({(str(row[1]), int(row[0])) for row in pulls}, key=lambda pair: (pair[1], pair[0]))
    found: list[tuple[str, int]] = []
    if pairs:
        walk = {"repo": repo, "heads": [head for head, _ in pairs], "numbers": [number for _, number in pairs]}
        walk |= {"depth": DEPTH + 1, "n": FOUND_MAX}
        found = [(str(base), int(number)) for base, number in connection.execute(_WALK, walk).fetchall()]
    values = {"repo": repo, "void": void, "now": now, "n": BASES_PER_READ + 1}
    rows = connection.execute(_OPEN, values).fetchall()
    have: set[str] = set()
    if found:
        have = {str(row[0]) for row in connection.execute(_KNOWN, {"repo": repo, "bases": [b for b, _ in found]})}
    turns: dict[str, list[tuple[str, int | None, datetime | None]]] = {lane: [] for lane in LANES}
    for lane, base, pull, due in rows:
        turns[str(lane)].append((str(base), pull, due))
    # never asked: they wait from now
    new: list[tuple[str, int | None, datetime | None]] = [
        (base, pull, None) for base, pull in found if base not in have
    ]

    def rank(item: tuple[str, int | None, datetime | None]) -> tuple[int, bool, float, str]:
        base, pull, due = item
        return (pull or 0, due is not None, 0.0 if due is None else due.timestamp(), base)

    lowest = sorted(turns["lowest"] + new, key=rank)
    order = [*turns["pushed"][:1], *turns["waited"][:1], *lowest, *turns["pushed"][1:], *turns["waited"][1:], *new]
    bases: list[str] = []
    for base, _pull, _due in order:
        if base != tip and base not in bases and len(bases) < BASES_PER_READ:
            bases.append(base)
    cursor = int(pulls[-1][0]) if pulls else None
    return Ask(tip, tuple(bases), tuple(found), cursor, cycle)


def answered(
    connection: Connection,
    repo: UUID,
    *,
    ask: Ask,
    github_id: int | None,
    branch: str | None,
    tip: str | None,
    answers: Mapping[str, bool | None],
    began: datetime,
    now: datetime,
    confirm: bool = True,
    default: bool = True,
) -> bool:
    """Keep what the hub's read of the repository found (`agent_hub.pulls.reader`, first in the transaction that writes
    the read, before the rows of the repository and its branches; module docstring): GitHub's ID of the repository,
    the default branch and its tip, and per commit of `ask.asked` GitHub answered: True contained, False outside, None
    or absent no answer (`answers`). `began` is the hub's time before the read asked GitHub, `now` the one it keeps it.

    Every read keeps the bases its walk found, where the next walk goes on, and removes the answers beyond
    `ANSWERS_MAX`. A read that broke the chain (the asked tip outside the tip found, another GitHub ID or default
    branch than the hub kept, no default branch) voids every answer before - from the latest of `now`, its own start and
    the start of the newest kept read before it (`_KEEP`) - and is a sign; a read that confirmed
    it keeps its answers; either becomes the newest kept read when it began after the one before. True when it
    confirmed the chain (whether a proof counts is `hub.core_head_chain`'s to say): the caller has auto-merge decide the
    repository's pull requests again after the commit (`decide_again`). Without `confirm` (a partial answer whose rest
    GitHub failed, `agent_hub.pulls.reader`) it keeps a break and never a confirmation (follow-up of #4526, S5).
    Without `default` (GitHub failed on the default branch or its tip, `graphql.Chain.default_read`,
    `graphql.Page.default_read`) `tip` and `answers` say nothing and `branch` is the name GitHub still gave or None:
    another GitHub ID or another name than the hub kept breaks the chain, keeps that name (else the kept one) and no
    tip, so the next read starts the chain again after the doubt; the same ID and name tell nothing and confirm nothing
    (follow-up of #4558; Review 2 of #4558, point 3; Review 1 of #4589)."""
    row = connection.execute(_LOCKED, (repo,)).fetchone()
    if row is None:
        return False
    kept_id, kept_branch, read_at, answer_id, answer_branch, kept = row
    kept_tip = None if kept is None else str(kept)
    named = github_id if github_id is not None and github_id > 0 else None
    states = dict(answers)
    if tip is not None and tip in ask.asked:
        states[tip] = True  # the tip GitHub names is contained in itself
    other_id = (kept_id is not None and named != kept_id) or (answer_id is not None and named != answer_id)
    other = other_id or branch != kept_branch
    other = other or (answer_branch is not None and branch != answer_branch)
    # the asked tip in the tip found: True links every answer kept before to it, False breaks the chain, None tells
    # nothing; the first read of all starts the chain
    link = (True if kept_tip is None else None) if ask.tip is None else states.get(ask.tip)
    broken = other or tip is None or branch is None or link is False
    if not default:  # GitHub failed on the default branch or its tip: never a confirmation; another ID or another
        # branch name breaks the chain, keeps the name (the one named, else the kept one) and no tip, which the next
        # read starts the chain from again; the same ID and name tell nothing (Review 1 of #4589)
        renamed = branch is not None and branch != kept_branch
        renamed = renamed or (branch is not None and answer_branch is not None and branch != answer_branch)
        broken, link, branch, tip = other_id or renamed, None, branch or answer_branch, None
    newer = read_at is None or read_at < began
    confirmed = confirm and default and not broken and link is True and newer and kept_tip == ask.tip
    values = {"repo": repo, "cursor": ask.cursor, "cycle": ask.cycle, "broken": broken, "now": now, "began": began}
    values |= {"moved": newer and (broken or confirmed), "github_id": named, "branch": branch, "tip": tip}
    connection.execute(_KEEP, values)
    if ask.found:
        bases, pulls = [base for base, _ in ask.found], [pull for _, pull in ask.found]
        connection.execute(_WANTED, {"repo": repo, "bases": bases, "pulls": pulls, "now": now})
    if confirmed:
        bases = [commit for commit in ask.asked if commit in states]
        answer = {"repo": repo, "began": began, "bases": bases, "states": [states[commit] for commit in bases]}
        connection.execute(_ANSWER, answer | {"stale": STALE_S, "most": BACKOFF_MAX_S})
    connection.execute(_TRIM, {"repo": repo, "keep": ANSWERS_MAX})
    return confirmed


def doubted(
    connection: Connection,
    repo: UUID,
    *,
    branch: str | None,
    plain: bool,
    github_id: int | None,
    now: datetime,
) -> bool:
    """Keep the hub's time of a delivery that may mean the default branch went back (module docstring;
    `agent_hub.pulls.handoff`, in the delivery's transaction): a push to `branch`, the repository's default branch, that
    is not `plain` (`forced` exactly false, a head before and a head left), or a push whose repository names another
    GitHub ID than the hub keeps (`github_id` of the payload; none named counts as another). Whether it was such a
    delivery: after the commit the stored answers of the repository are asked for (`agent_hub.automerge.asked`)."""
    values = {"repo": repo, "branch": branch, "plain": plain, "github_id": github_id, "now": now}
    return connection.execute(_DOUBTED, values).rowcount > 0


def expire(connection: Connection, now: datetime) -> list[UUID]:
    """The reader's pass (`agent_hub.pulls.reader`, every second, also while GitHub or the guard holds the reads),
    every pass of the hub's decision (`hubdecide.decide_finished`, before it reads), the merge executor
    (`owners.holds`) and the hub's Ready (`prflow.ready`), each at its own clock: a sign on
    every repository whose newest kept read began more than `MAX_AGE_S` seconds before `now` (`_EXPIRE`); the
    repositories it marked, whose stored answers every caller asks for after its commit
    (`agent_hub.automerge.asked`)."""
    rows = connection.execute(_EXPIRE, {"now": now, "window": WINDOW_S, "age": MAX_AGE_S}).fetchall()
    return [row[0] for row in rows]


_RELAY: list[Callable[[UUID], object] | None] = [None]


def relay(to: Callable[[UUID], object] | None) -> None:
    """In a process that decides nothing - the mirror process (`agent_hub.mirror.link`, ADR-4716) - `decide_again` tells
    the hub instead; None: this process decides."""
    _RELAY[0] = to


def decide_again(repo: UUID) -> None:
    """After the commit of a new row or answer: the pull requests of `repo` that waited for the proof of their head are
    decided again at once (`hubdecide.again`), and what their pages show is stored anew (`asked.repos`); memory only, no
    statement, by the hub (`relay`)."""
    to = _RELAY[0]
    if to is not None:
        to(repo)
        return
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - auto-merge imports the outbox's neighbours

    asked.repos([repo])
    hubdecide.again(repo=repo)
