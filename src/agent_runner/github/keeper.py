"""The platform tells open task branches of a conflict with their base and fixes the migration numbers the base took
and, in series that take IDs, the branch's numbered migrations and IDs that are not unique (HOT-43, ADR-497, ADR-504;
daemon task `github_branch_keeper`). Until ADR-497 it also merged every clean move of the base into
the branch itself; a moved base alone now changes nothing and tells nobody (step 4a).

Before this, a task found out that its pull request conflicted only when somebody looked, and every round of
`github.merge_base`, merge commit, push and suite took long enough for the base to move again (#320 on 2026-12-01: five
pull requests landed on `develop` between its push at 11:59 and the next look).

**Which pull requests** (`candidates`): every pull request a task opened on this device (`github.create_pull_request`
succeeded) whose task still has a live main session - the newest one, which gets the notice and whose workspace is
kept. A pull request from the identity's fork (`fork` in its result, HOT-33) is only watched for a conflict (step 7).
Since ADR-608 also every pull request the hub assigns to this device (`github.watch`, which runs before the keeper in
each tick): any link of an open task whose newest main session is here - opened by another task, linked by a person, or
of a task whose session moved here (`watch.extra`). The watch also tells a conflict to a session in a turn and sends
the notice of a session that failed or stopped to the hub; the keeper's own rounds stay with `idle` and `suspended`.

**One round** (`run_once`, once per tick of the daemon's loop, `TICK_S` after the previous tick ended) acts only while
that session is `idle` or `suspended` - never during a turn, and never while a credit or model pause holds it (the
notice could not be handed over). An instruction of a person always comes first (review of HOT-43): GitHub reads, the
export and the merge run without the deliverer's lock of the session; the lock is taken only for the short switch - the
ref update, the workspace import and the notice - and only when nobody waits for it, and the keeper gives way at every
safe point to a prompt that arrived (`Deliverer.wanted`, an open delivery, any prompt since the export: `_marker`);
then the round does nothing for the candidate (`skipped reason=prompt_waiting`) and the next round tries again:

1. the identity: the ADR-078 resolution of an operation of the task (`github.identity.resolve`) for the task owner
   (`Stand.owner_id`, ADR-628), whose acting user is the person of the session's last turn
   (`credentials.acting.turn_actor`, as for the continuations of HOT-28) while that person still writes in the
   session's workgroup (`credentials.acting.still_acting`; else `actor_gone`) and the task owner does too (else
   `owner_gone`); none, or no usable identity, is a round without action; the workgroup's repository list and
   protected branches
   apply (`operations.settings`);
2. a base tip seen before for the pull request (`Seen`, in memory) is checked with one `GET /git/ref` only (after a
   quiet round, step 4a, also the branch head: two): unchanged means nothing to do. Otherwise `GET /pulls/{n}`:
   open, not merged, head in the same repository; the base tip from its ref and the merge base (`merge_base._tip`,
   `merge_base._merge_base`); the merge base equal to the tip is up to date. A base tip the keeper already acted on
   for this session and pull request (`runner.branch_keeper`) is not acted on again - only its notice is handed over
   if that failed before, also once the keeper's own merge made the branch up to date with it (a conflict or behind
   notice the branch caught up with by itself, or one of an older base tip, is dropped). The notes of merges of the
   keeper on older tips whose notices were never handed over come with the next notice;
3. the merge as `github.merge_base` computes it (`merge3.merge_entries` on the three trees, the line merge of every
   file both sides changed), reading only the contents of those files (`GET /git/blobs`, at most
   `merge_base.MAX_BLOB_READS`);
4. **conflicts**: the row `conflict` with the conflicting paths and the notice naming up to `NAMED_MAX` of them, at
   once;
4a. **clean and nothing to fix** (no conflict and no finding of the branch's migration numbers, ADR-497): no merge,
   no row and no notice - a moved base alone never asks a session to do anything, never wakes it and never gives its
   branch a new head that would void the tests, reports and reviews it finished. The workspace is not even exported.
   The base tip and the branch head are remembered (`Seen`, `quiet_heads`), so the next round costs two ref reads
   until one of them moves - the branch's own later commits may conflict with this base tip, and that conflict is
   told (log `quiet`). A merge of the keeper on an older tip whose notice was never handed over is still handed over
   (`_untold_merge`). Steps 5 and 6 below act only for a branch whose migrations the keeper renames - numbers the base
   took, or in an ID series a numbered migration to convert or an ID to restamp: that branch must change anyway;
4b. **clean, with findings the keeper renames nothing for** (a changed base migration, a name that is not
   `NNNN_<name>.sql` in a numbered series, a requirement on a missing or newer migration, a rename held back): the row
   and notice `findings` without a merge - the session makes the change itself; the same findings on a later base tip
   are not told again once their notice reached the session (`findings_told`: the note is stored with the row by
   `_hand_over`, so also not after a restart of the daemon) and that round is quiet; a round whose note differs from
   them (no findings, or other ones) forgets them, and so does a late round that finds them fixed, so findings that
   come back are told again. A `findings` notice that could not be handed over is told late unless the branch fixed
   its findings meanwhile;
5. **clean** and the session's workspace equals the branch head (the session is `idle`, no merge of the repository is
   prepared or committed and unpushed, and a fresh export has exactly the head's files - and, where the directory holds
   git's modes (`checkout.modes_kept`, HOT-62), their modes - the workspace protection of `github.merge_base`): the
   keeper merges itself - `POST /git/trees` on the head's tree with the new texts inline and every other new content as
   a blob first (`commit.upload_tree`, ADR-809 section 2: a merge of text files is one write for the tree whatever their
   number; GitHub's tree must equal the computed one), `POST /git/commits` with the parents `[head, base tip]`, the
   message `MESSAGE` and the SSH signature of the resolved identity's key over exactly that commit object (`signer_of`,
   `signing.commit_text`, as `github.commit` signs; CONTRIBUTING: commits are signed) - for a company account's GitHub
   App (ADR-681 section 4) without author, committer and signature, so GitHub signs it as the bot; the round's client is
   opened for the candidate's repository (`Stand.on`), the scope of the App's token. In the switch the row is written
   `merging` with the merge commit's SHA first, then `PATCH /git/refs/heads/<branch> {force: false}` (a branch that
   moved meanwhile refuses it: the row goes, the next round tries again; after a failure the branch is read again -
   holding the merge it goes on as moved, and when GitHub cannot say the row stays for `_open`), then the workspace gets
   the merged files (one import as `github.merge_base` does, the head's contents from the export, the tar written before
   the switch) and the runner remembers it as clean at the merge commit (`merge_prep.remember`): row and notice
   `merged`. An import that fails is `stale`: the notice asks to check out the branch before the next commit. A
   `merging` row a stopped daemon left behind is finished by the next round (`_open`): a branch that holds the merge
   commit (its head or an ancestor) is `stale` (the notice asks for a checkout), else the row goes;
6. **clean**, but the workspace holds work that is not on the branch, the session is suspended, the identity holds
   no signing key, or a company account's App would move the branch with a change below `.github/workflows/` that its
   installation lacks `workflows` for (ADR-681 section 2; no blob, tree or commit is written): row and notice `behind`
   - the session merges with `github.merge_base` once its work is pushed. The row of the App's case names
   `.github/workflows/` as its path, and its notice gives that reason (`NO_WORKFLOWS`): an admin grants the App
   Workflows read and write, or the task merges the base itself with an identity that may.
7. **a pull request from a fork** (`watch`, ADR-497): the keeper never merges into a fork; every
   round reads the pull request (`GitHub` answers `304` while it is unchanged) and, when GitHub reports that it no
   longer merges (`mergeable` false; null with an older `mergeable_state` `dirty` is no conflict yet), confirms it as
   the central watch does (`watch._paths`, c92f3ca0): the merge of the current base tip into the head, read in the
   repository, which holds the head commit of every pull request (`read` with `forks`) - GitHub keeps `mergeable` of
   an older base tip until it recomputed, which told conflicts git and GitHub did not find on the current base. The
   keeper's round tells only what that merge finds: a disagreement with GitHub is counted by the central watch alone,
   once per tick (`watch._paths`), so a stale answer read by both in one tick is never taken for
   GitHub's second report; and a base tip whose row is told already, or that the watch wrote a row for, costs no merge
   (review 1 of c92f3ca0). A confirmed conflict gets the row `conflict` for the base tip with its files and the notice
   (`FORKED`), which names the way the rules allow: the pull request moved into the repository with a new branch
   name, then a signed merge commit - never a rebase or a forced push. Once the task moved it so (`moved`: a branch
   of the task in the repository at the head commit), the old pull request's conflict is told no more, by the keeper or
   the watch. The keeper's own round tells it once per base tip, again
   for a new tip that conflicts again, and retries in the next round while it could not be handed over; a suspended
   session is resumed for it, and a session a credit or model pause holds is told in the first round after the pause.
   Since ADR-608 the central watch (`github.watch`) also tells a fork's conflict to a session in a turn and for a
   session that failed or stopped, and writes the same `conflict` row, so it is told once by whichever comes first.

**Migration numbers** (HOT-54, ADR-386 sections 1 and 3, `keeper_migrations`): every round that acts also checks the
branch's own migrations against the new base tip of a base that declares `.agent/migrations.json`. When the keeper
merges itself (step 5) and a new migration of the branch has a number the base took (or that is doubled or leaves a
gap), the branch's new migrations of that series are renumbered from the free number in their order in the merge
commit, and the references to their old names are updated in the branch's own lines; the merge commit message and the
notice say what was renamed. In every other case the notice names each collision with the number to take. A change of
a migration that is on the base, a name that is not `NNNN_<name>.sql` and a name that also names another migration are
only named. In a series the base names in `.agent/migration-ids.json` (ADR-504 section 6) the keeper instead converts
the branch's new numbered migrations to IDs and restamps a new ID that is not unique - against the base, the branch or
an open pull request with a lower number, whose files it reads for that (`keeper_migrations.rivals`) - from the time of
the round (`SessionEnv.wall`), in the same merge commit; a requirement on a migration that is missing or not older is
only named. On a branch that repairs a duplicate of the base (ADR-504 section 7) it renames nothing in that series
and the note gives the repair text, with `released.txt` of the base read for it. When the reads of
`keeper_migrations.rivals` (its docstring lists them) fail, the round fails and is tried again - but a conflict is
still told, with a migration note that does without them (no tie-break and no requirement findings; nothing is
renamed in that round). A notice handed over in a later round (step
2) names the collisions again from the trees (without those reads when they fail, except for a `findings` notice,
which then waits), or the renames from the merge commit message of a merge the keeper made (it carries the note
whenever there is one).

**The notice** (`notify`) is a platform prompt with the sender line `speaker.PLATFORM_BRANCH` (with the imitation note
when its text holds a look-alike of a sender line, `speaker.register`); each of its paragraphs - the outcome text with
the branch names and conflicting paths, and every migration note (`keeper_migrations.note`, `merge_note`) - is one line
escaped as `speaker.inline` says (`notice_text`; ADR-083 section 1), whatever the paths hold; the
rows and merge commit messages keep the notes as they are. It is stored with the person of
the session's last turn (`credentials.acting.continuation`, cause `branch`), so a turn that resolves conflicts acts for
that person. A suspended session is resumed for it, as for the continuations of `model.retry` - but never while a
prompt of a person waits for the session (`_interrupted`, also a prompt stored for the task whose routing is still on
its way): the delivery resumes the session for that prompt and hands it over first, the notice follows in a later
round. The turn the notice starts is reported as the platform's (`working` with the reason `platform_prompt`,
`sessions.journal`), so the hub never takes it for the delivery of an instruction. While a credit or model pause holds
the session it waits for a later round. Its prompt ID is stable per row (`prompt_id`).

**The account's quota** (HOT-52): the keeper is background work. While the GitHub account's `core` budget is below
its reserve (`quota.Budget.low`, 30 % since ADR-798) a round does nothing for the candidate (`skipped reason=quota_low`;
a read the budget scheduler holds mid-round fails `rate_limited`, logged `reason=rate_limited`), so the
steps a person waits for keep the rest; while operations of the pipeline wait for GitHub (its quota, or GitHub that did
not answer) it does nothing either (`skipped reason=github_waiting`), so after a reset those steps ask first. Its
requests are counted as `keeper` (`quota.CALLER`); a base tip it already
acted on and told the session about costs one ref read per round, which GitHub answers with `304` and does not count
while the ref is unchanged (`quota.ResponseCache`); the contents of a merge come from the base's kept archive when more
than a few are missing (`merge_base.fill`). Since ADR-809 a round reads its pull requests and the tips of their
branches with one GraphQL query per repository and key, on GitHub's separate `graphql` budget (`pullbatch`, set by
`run_once`); every read the query could not answer goes to REST as before. The round's read of a pull request does not
wait for GitHub to compute `mergeable`, which it does not use (`pulls.read_pull` with `settled` False).

A failing candidate is logged and the others go on; no repository, branch or path is logged (a GitHub refusal names
its kind: `skipped reason=rate_limited` or `github_<kind>`).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

from psycopg import AsyncConnection

from agent_runner import bulkio, sealfile
from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.github import (
    app,
    checkout,
    commit,
    gitobj,
    identity,
    keeper_migrations,
    merge3,
    merge_base,
    merge_prep,
    ops,
    people,
    pull_status,
    pullbatch,
    pulls,
    push,
    quota,
    signing,
    snapshot,
    tarsafe,
    vendor_names,
)
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.guestlink.errors import GuestError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import CheckFailed, OperationFailed, PrecheckRequest
from agent_runner.operations.rules import branch_valid, protected
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.deliver import HOLD_S
from agent_runner.prompts.resume import RESUMED, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.http import HubTransportError

TICK_S = 120.0
NAMED_MAX = 50
ACTIVE = frozenset({"idle", "suspended"})
STAND_IN_TYPE = "github.push"
"""The operation type of the stand-in operation of the identity resolution: a write to a branch."""
MERGE_TYPE = "github.keeper_merge"
"""The scope of a round's client of a company account's App (`Stand.on`, `app.WANTED`): the round lists the open pull
requests and reads a pull request's files for the migration check (`pull_requests: read`) and writes git objects and
the ref (`contents: write`, ADR-681 section 2)."""
LINE = speaker.check(speaker.PLATFORM_BRANCH)
CAUSE = "branch"
MERGED, STALE, CONFLICT, BEHIND, MERGING = "merged", "stale", "conflict", "behind", "merging"
FINDINGS = "findings"
"""A clean base with a finding of the branch's migrations the keeper renames nothing for (step 4b): told, never merged
(runner migration `0061_keeper_findings`)."""
FORKED = "forked"
"""The key of the notice of a conflict GitHub reports for a pull request from a fork (step 7): its row is `conflict`."""
NO_WORKFLOWS = "no_workflows"
"""The key of the notice of a `behind` row whose merge a company account's App could not write because its
installation lacks `workflows` (step 6, ADR-681 section 2): the row names `app.WORKFLOWS` as its only path
(`WORKFLOWS_BLOCKED`)."""
WORKFLOWS_BLOCKED = [app.WORKFLOWS]
"""The paths of such a `behind` row: the directory the App may not write."""
QUIET = "quiet"
"""The outcome of a clean base without a finding of the branch's migration numbers (step 4a): never a row, never a
notice."""
SEEN_ATTRIBUTE = "github_keeper_seen"
MESSAGE = (
    "Merge {base} into pull request #{number}\n\nKept current by the platform: migrations of the branch were renamed"
    " against the base."
)
"""The message of the keeper's merge commit. It names the pull request by its number, not by its branch: a branch name
is chosen freely and may hold a word the rule of ADR-657 refuses in every text the platform writes to GitHub."""
NEW_HEAD = (
    " The branch has a new head: run the checks your repository's rules require for a new head of your change (its"
    " tests, and the reports and reviews those rules bind to the head) now, as part of your work. A moved target"
    " branch is never a reason to wait: never wait for it to stop moving, and never merge it again without a conflict."
)
"""Every notice of a merge says exactly what the new head needs and that nothing else is to be done (ADR-497)."""
TEXTS = {
    MERGED: (
        "The platform merged {base} into the branch {branch} of pull request #{number} ({repo}) because the"
        " migrations of the branch had to be renamed against {base} (below): merge commit {sha}. Your workspace {dir}"
        " holds the merged state." + NEW_HEAD
    ),
    STALE: (
        "The platform merged {base} into the branch {branch} of pull request #{number} ({repo}) because the"
        " migrations of the branch had to be renamed against {base} (below): merge commit {sha}. Your workspace {dir}"
        " could not be updated: check out the branch again (github.checkout with ref {branch}) before your next"
        " commit, or that commit would undo the merge." + NEW_HEAD
    ),
    CONFLICT: (
        "{base} no longer merges into the branch {branch} of pull request #{number} ({repo}) without conflicts."
        " Conflicting files ({count}): {paths}. If this task still works on the pull request, fix them now, as part of"
        " your work, with a signed merge commit, never with a rebase or a forced push: github.merge_base, resolve,"
        " github.commit with merge: true, github.push. Then run the checks your"
        " repository's rules require for the new head, and go on with your work; never wait for {base} to stop moving."
    ),
    FINDINGS: (
        "The migrations of the branch {branch} of pull request #{number} ({repo}) need a change against {base} that the"
        " platform does not make itself (below); {base} merges without conflicts, so no merge of it is needed. Make the"
        " change in a commit of your own as part of your work, then run the checks your repository's rules require for"
        " the new head, and go on with your work; never wait for {base} to stop moving."
    ),
    FORKED: (
        "Pull request #{number} ({repo}) from the fork {fork} no longer merges into the current head of {base} without"
        " conflicts. Conflicting files ({count}): {paths}. If this task moved it into {repo} already, nothing is to do"
        " for #{number}. If this task still works on the pull request, fix it now, as"
        " part of your work, with a signed merge commit of {base} into the branch, never with a rebase or a forced"
        " push. The platform writes no merge commit into a fork, so first move the pull request into {repo}:"
        " github.create_branch in {repo} with a new branch name (not {branch}, which the fork's pull request holds)"
        " from the head commit of pull request #{number} (github.get_pull_request names it),"
        " github.create_pull_request from that new branch as a draft whose text names #{number}, and a github.comment"
        " on #{number} that it moved (a person closes it). If the result of github.create_branch names a fork, the"
        " GitHub account of this task may not write to {repo}: ask the person with human.question to give it write"
        " access, then create the branch again with another new name. Then"
        " github.merge_base on the new pull request, resolve, github.commit with merge: true, github.push. Then run the"
        " checks your repository's rules require for the new head, and go on with your work; never wait for {base} to"
        " stop moving."
    ),
    BEHIND: (
        "The migrations of the branch {branch} of pull request #{number} ({repo}) have to be renamed against {base}"
        " (below); it merges"
        " without conflicts, but your workspace holds work that is not on the branch, so the platform did not merge."
        " Push your work, then github.merge_base, github.commit with merge: true and github.push, with the migrations"
        " renamed as named below. Then run the checks your repository's rules require for the new head, and go on"
        " with your work; never wait for {base} to stop moving."
    ),
    NO_WORKFLOWS: (
        "The migrations of the branch {branch} of pull request #{number} ({repo}) have to be renamed against {base}"
        " (below); it merges without conflicts, but {base} changed files below {paths}, and the company's GitHub App"
        " may not write workflow files in this repository, so the platform did not merge. An admin of the organization"
        " grants the App Workflows read and write (ask with human.question), or the task merges {base} itself with an"
        " identity that may: github.merge_base, github.commit with merge: true and github.push, with the migrations"
        " renamed as named below. Then run the checks your repository's rules require for the new head, and go on"
        " with your work; never wait for {base} to stop moving."
    ),
}
CANDIDATES = (
    "SELECT DISTINCT ON (m.id, lower(o.params->>'repo'), (o.result->>'number')::int) m.id::text, o.params->>'repo',"
    " (o.result->>'number')::int FROM runner.operation o JOIN LATERAL (SELECT s.id FROM runner.session s"
    " WHERE s.task_id = o.task_id AND s.depth = 0 AND s.ended_at IS NULL ORDER BY s.created_at DESC, s.id DESC"
    " LIMIT 1) m ON true WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded'"
    " AND jsonb_typeof(o.result->'number') = 'number' AND NOT o.result ? 'fork'"
    " ORDER BY m.id, lower(o.params->>'repo'), (o.result->>'number')::int, o.created_at DESC"
)
Files = dict[str, tuple[str, str]]


FORK_CANDIDATES = (
    "SELECT DISTINCT ON (m.id, lower(o.params->>'repo'), (o.result->>'number')::int) m.id::text, o.params->>'repo',"
    " (o.result->>'number')::int, o.result->>'fork' FROM runner.operation o JOIN LATERAL (SELECT s.id FROM"
    " runner.session s WHERE s.task_id = o.task_id AND s.depth = 0 AND s.ended_at IS NULL ORDER BY s.created_at DESC,"
    " s.id DESC LIMIT 1) m ON true WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded'"
    " AND jsonb_typeof(o.result->'number') = 'number' AND jsonb_typeof(o.result->'fork') = 'string'"
    " ORDER BY m.id, lower(o.params->>'repo'), (o.result->>'number')::int, o.created_at DESC"
)
"""The pull requests a task opened from its identity's fork (`fork`, HOT-33; step 7), with the fork's name."""


@dataclass(frozen=True)
class Candidate:
    session_id: str
    repo: str
    number: int
    fork: str = ""
    """The fork the pull request comes from (step 7); empty for a branch of the repository itself."""
    task_id: str = field(default="", compare=False)
    """The task of the link the conflict watch builds this for (`watch._paths`): the archives its merge takes are
    recorded for that task (`archives.record_use`, ADR-776); empty where the caller passes the task itself."""

    def key(self) -> tuple[str, str, int]:
        return (self.session_id, self.repo.lower(), self.number)


@dataclass(frozen=True)
class Pull:
    """An open pull request of the repository and its base; `merge_base_sha` equal to `base_sha`: up to date."""

    branch: str
    head_sha: str
    base_ref: str
    base_sha: str
    merge_base_sha: str


@dataclass
class Computed:
    a: Files
    b: Files
    result: Files
    conflicts: dict[str, str]
    store: merge_base.Store
    o: Files
    """The merge base's files."""


@dataclass(frozen=True)
class Row:
    outcome: str
    merge_sha: str | None
    conflicts: list[str]
    created_at: datetime
    notified: bool


@dataclass(frozen=True)
class Stand:
    """The stand-in operation of the identity resolution (module docstring, step 1)."""

    actor_id: str
    type: str = STAND_IN_TYPE
    id: str = pull_status.NIL
    params: Mapping[str, Any] = field(default_factory=dict)
    """`repo` of the candidate a round's client is opened for: the scope of a company account's App token (ADR-681,
    `app.scope_of`; the merge's permissions on that repository, `MERGE_TYPE`)."""
    owner_id: str | None = None
    """The task owner, whose identities alone the round may use (ADR-628)."""
    task_id: str | None = None
    session_id: str | None = None
    """The session the round reads for (named by the alarm line, `identity.foreign`)."""

    def on(self, repo: str) -> Stand:
        """The stand-in for one candidate's repository, scoped as the keeper's merge (`MERGE_TYPE`)."""
        return replace(self, type=MERGE_TYPE, params={"repo": repo})


class Skip(Exception):
    """This round does nothing for the candidate (the reason is logged)."""


def _line(env: Any, text: str) -> None:
    env.log(f"runner.github keeper {text}")


def seen(context: Any) -> dict[tuple[str, str, int], tuple[str, str]]:
    """`Seen`: candidate key -> (base ref, base tip) of the last round that found nothing to do."""
    found: dict[tuple[str, str, int], tuple[str, str]] | None = getattr(context, SEEN_ATTRIBUTE, None)
    if found is None:
        found = {}
        setattr(context, SEEN_ATTRIBUTE, found)
    return found


async def candidates(conn: AsyncConnection[Any]) -> list[Candidate]:
    """The pull requests of the repositories themselves and those from a fork (step 7)."""
    cur = await conn.execute(CANDIDATES)
    found = [Candidate(str(row[0]), str(row[1]), int(row[2])) for row in await cur.fetchall()]
    cur = await conn.execute(FORK_CANDIDATES)
    return found + [Candidate(str(row[0]), str(row[1]), int(row[2]), str(row[3])) for row in await cur.fetchall()]


def prompt_id(item: Candidate, base_sha: str, created_at: datetime) -> str:
    """The stable ID of the notice of one row."""
    seed = hashlib.sha256(f"branch:{item.session_id}:{item.repo.lower()}:{item.number}:{base_sha}".encode()).digest()
    return uuid7(int(created_at.timestamp() * 1000), seed[:10])


def notice_text(row: Row, item: Candidate, pull: Pull, *notes: str) -> str:
    """The notice of a row, then each of `notes` that is not empty (the notes of earlier merges, the paragraph on
    migration numbers) as a paragraph of its own; every paragraph is one line (`speaker.inline`, module docstring)."""
    return "\n\n".join(speaker.inline(part) for part in (_outcome_text(row, item, pull), *notes) if part)


UNNAMED = "(not computed here; github.merge_base names them)"
"""The file list of a conflict whose files the merge cannot name here (`watch._paths`), and of a fork's conflict row
written before c92f3ca0, which held none."""


def _outcome_text(row: Row, item: Candidate, pull: Pull) -> str:
    key = _text_key(row, item)
    paths = row.conflicts or ([UNNAMED] if key == FORKED else [])
    more = f" and {len(paths) - NAMED_MAX} more" if len(paths) > NAMED_MAX else ""
    fields: Mapping[str, object] = {
        "base": pull.base_ref,
        "branch": pull.branch,
        "number": item.number,
        "repo": item.repo,
        "dir": checkout.directory(item.repo),
        "sha": (row.merge_sha or "")[:12],
        "count": len(paths),
        "paths": ", ".join(paths[:NAMED_MAX]) + more,
        "fork": item.fork,
    }
    return TEXTS[key].format(**fields)


def _text_key(row: Row, item: Candidate) -> str:
    """The notice of a row: its outcome's, a conflict of a pull request from a fork `FORKED` (step 7), a `behind` row
    of a merge the App's installation lacks `workflows` for `NO_WORKFLOWS` (step 6)."""
    if item.fork and row.outcome == CONFLICT:
        return FORKED
    if row.outcome == BEHIND and row.conflicts == WORKFLOWS_BLOCKED:
        return NO_WORKFLOWS
    return row.outcome


# -- state of the pull request ---------------------------------------------------------------------------------------


async def read(client: GitHubClient, repo: str, number: int, *, forks: bool = False) -> Pull | None:
    """The open pull request of the repository with its base tip and merge base; None when it is closed, merged, from
    another repository (unless `forks`) or without base or common history. With `forks` a head in a fork - also a
    deleted one - is read in the repository itself, which holds every pull request's head commit (`refs/pull/<n>/head`):
    the conflict watch merges it against the current base tip (`watch._paths`, c92f3ca0); the keeper never merges into
    it."""
    pull = await pulls.read_pull(client, repo, number, settled=False)  # `mergeable` is not read here
    if pull.get("state") != "open" or pull.get("merged") is True:
        return None
    head, base = ops.obj(pull.get("head")), ops.obj(pull.get("base"))
    head_repo = head.get("repo")
    name = ops.obj(head_repo).get("full_name") if head_repo is not None else None
    if not forks and (not isinstance(name, str) or name.lower() != repo.lower()):
        return None
    ref, base_ref = pulls.ref_of(head), base.get("ref")
    if not branch_valid(base_ref):
        raise ops.invalid()
    try:
        tip = await merge_base._tip(client, repo, str(base_ref))
        common = await merge_base._merge_base(client, repo, tip, ref["sha"])
    except CheckFailed:
        return None
    return Pull(ref["ref"], ref["sha"], str(base_ref), tip, common)


async def compute(
    context: Any, client: GitHubClient, repo: str, pull: Pull, head: Files, *, scratch: Path, task_id: str | None = None
) -> Computed:
    """The merge of the base into the head (module docstring, step 3); contents already in `scratch/blobs` (the
    export of the workspace) are not read again, many missing ones come from the base's kept archive (HOT-52), taken
    for `task_id` (`archives.record_use`)."""
    fmt = gitobj.object_format(pull.head_sha)
    o = await merge_base.tree_files(client, repo, pull.merge_base_sha, fmt)
    b = await merge_base.tree_files(client, repo, pull.base_sha, fmt)
    plan = await bulkio.run(merge3.merge_entries, o, head, b)
    store = await bulkio.run(merge_base.Store, scratch / "blobs", set(), gitobj.object_format(pull.head_sha))
    wanted: set[str] = set()
    for path in plan.content:
        wanted |= {head[path][1], b[path][1]} | ({o[path][1]} if path in o else set())
    try:
        await merge_base.fill(context, client, repo, (pull.base_sha,), wanted=wanted, store=store, task_id=task_id)
    except merge_base.TooManyBlobs:
        raise Skip("too_many_blobs") from None
    labels = merge3.Labels(pull.branch, pull.base_ref)
    outcome = await bulkio.run(lambda: merge_base.resolve(plan, o, head, b, store=store, labels=labels))
    return Computed(head, b, outcome.result, outcome.conflicts, store, o)


# -- the session's workspace -----------------------------------------------------------------------------------------


async def workspace_is_head(
    env: SessionEnv, session: LocalSession, repo: str, head: Files, scratch: Path, *, fmt: str = gitobj.SHA1
) -> bool:
    """The workspace equals the branch head and nothing is prepared (module docstring, step 5); the export's contents
    stay in `scratch/blobs`, by their blob SHA of the repository's object format `fmt` (`gitobj`)."""
    if session.state != "idle":
        return False
    async with env.transaction() as conn:
        prep = await merge_prep.latest(conn, session.id, repo)
    if prep is not None and prep.state in (merge_prep.PENDING, merge_prep.COMMITTED):
        return False
    try:
        guest = await snapshot.guest_for(env, session)
        async with guest:
            snap = await snapshot.take(guest, session.id, checkout.directory(repo), None, scratch, fmt=fmt)
    except (snapshot.NoGuest, GuestError, RunnerError, snapshot.TooLarge, snapshot.SnapshotInvalid):
        return False
    if snap.skipped:
        return False
    files = {path: found.blob for path, found in snap.files.items() if not tarsafe.protected(path)}
    view = merge_base.workspace_view(head)
    if merge_prep.digest(files.items(), view) != merge_prep.digest(view.items(), view):
        return False
    return not snap.modes or not await _modes_moved(env, session, repo, snap, head)


async def _modes_moved(env: SessionEnv, session: LocalSession, repo: str, snap: snapshot.Snapshot, head: Files) -> bool:
    """Whether a workspace file's mode differs from the head's where the directory holds git's modes (HOT-62)."""
    async with env.transaction() as conn:
        kept = await checkout.modes_kept(conn, session.id, repo)
    modes = {path: found.mode for path, found in snap.files.items() if not tarsafe.protected(path)}
    return kept and bool(merge_base.mode_changes(modes, head))


def _kind(mode: str) -> str:
    return "commit" if mode == gitobj.SUBMODULE_MODE else "blob"


def tree_entries(found: Computed) -> list[dict[str, Any]]:
    """The entries of `POST /git/trees` on the head's tree: deletions first, then added and changed entries."""
    deleted = [
        {"path": path, "mode": entry[0], "type": _kind(entry[0]), "sha": None}
        for path, entry in sorted(found.a.items())
        if path not in found.result
    ]
    changed = [
        {"path": path, "mode": entry[0], "type": _kind(entry[0]), "sha": entry[1]}
        for path, entry in sorted(found.result.items())
        if found.a.get(path) != entry
    ]
    return deleted + changed


@dataclass(frozen=True)
class Signer:
    """The resolved identity as author and committer of the keeper's merge commit, with its signing seed; `seed` None:
    a company account's GitHub App, whose commits GitHub signs (ADR-681 section 4)."""

    name: str
    email: str
    seed: bytes | None
    co_authors: tuple[dict[str, str], ...] = ()
    """The `Co-authored-by` trailers of an App's merge commit: the acting person, as `github.commit` names them."""


async def _person(env: SessionEnv, operation: Any, account: int) -> tuple[dict[str, str], ...]:
    """The acting person (the stand-in's `actor_id`) as the trailer of an App's merge commit, by that person's own
    primary identity (`people.account`, ADR-113 section 3 as ADR-681 section 4 takes it over); none without one, or
    when it is the committing account."""
    found = await people.account(env.context, str(operation.actor_id))
    if found is None or found[0] == account:
        return ()
    return ({"name": found[1], "email": signing.noreply(*found)},)


async def signer_of(env: SessionEnv, operation: Any, data: Mapping[str, Any]) -> Signer | None:
    """The resolved identity's login, noreply address and signing seed (no seed for a company record's App: GitHub
    signs, and the acting person is its co-author, `_person`); None when it holds no usable key (the keeper then never
    merges itself: `behind`)."""
    try:
        async with ops.identity_body(env.context, operation, data) as body:
            named, key = people.login_of(body), body.get("signing_key")
            if named is None:
                return None
            seed: bytes | None = None  # a company record's App: GitHub signs
            if not identity.company_app(body, str(data.get("identity_kind"))):
                if not isinstance(key, dict):
                    return None
                seed = b64u_decode(key.get("seed"), signing.SEED_BYTES)
    except (ops.NotConnected, CryptoError):
        return None
    if seed is None:  # a company account's App
        return Signer(named[1], signing.noreply(*named), None, await _person(env, operation, named[0]))
    return Signer(named[1], signing.noreply(*named), seed)


async def merge_commit(
    client: GitHubClient,
    repo: str,
    pull: Pull,
    found: Computed,
    signer: Signer,
    *,
    migrations: str = "",
    number: int = 0,
) -> str:
    """The signed merge commit at GitHub (module docstring, step 5); its SHA. The branch does not move here. The note
    of `keeper_migrations` (`migrations`: the renames, or what the branch still has to fix) is added to the message
    before it is signed. A message the rule of ADR-657 refuses (a base or migration name that holds such a word) is
    `Skip("vendor_names")` before anything is uploaded; the log line names it for the operator."""
    message = MESSAGE.format(base=pull.base_ref, number=number) + (f"\n\n{migrations}" if migrations else "")
    # an App's commit carries the acting person as co-author: judged as written, before anything is uploaded
    written = message if signer.seed is not None else commit.full_message(message, signer.co_authors)
    if vendor_names.findings(written):
        raise Skip("vendor_names")
    entries = tree_entries(found)
    known = {sha for _, sha in found.a.values()} | {sha for _, sha in found.b.values()}
    new = {entry["sha"] for entry in entries if entry["sha"] is not None} - known
    answer = await client.request("GET", f"/repos/{repo}/git/commits/{pull.head_sha}")
    tree = ops.text(ops.obj(ops.obj(answer.data).get("tree")).get("sha"), ops.SHA_RE)
    expected = gitobj.build_tree(found.result, gitobj.object_format(pull.head_sha))

    async def read(sha: str) -> bytes:
        content: bytes = await bulkio.run(found.store.read, sha)
        return content

    try:
        # the merged texts go inline into the tree: one write whatever their number (ADR-809 section 2)
        same = await commit.upload_tree(client, repo, tree, entries, new=new, read=read, tree_sha=expected)
    except OperationFailed:
        raise Skip("blob_mismatch") from None  # GitHub stored a blob with another SHA
    if not same:
        raise Skip("tree_mismatch")
    parents = [pull.head_sha, pull.base_sha]
    created: dict[str, Any] = {"message": written, "tree": expected, "parents": parents}
    if signer.seed is not None:  # else a company account's App: the acting person as co-author (`written`)
        person = signing.Person(signer.name, signer.email, int(client.wall()))
        text = signing.commit_text(expected, parents, person, person, message)
        created |= {"author": person.api(), "committer": person.api(), "signature": signing.sign(signer.seed, text)}
    # an App's commit carries no author, committer or signature, so GitHub signs it as the bot (ADR-681)
    answer = await client.request("POST", f"/repos/{repo}/git/commits", body=created)
    return ops.text(ops.obj(answer.data).get("sha"), ops.SHA_RE)


async def packed_import(found: Computed) -> Path:
    """The plain tar of the merged workspace files, written before the switch (the session's lock is never held while
    the whole workspace is written, review of HOT-43)."""
    files = merge_base.workspace_view(found.result)
    packed = found.store.root.parent / "import.tar"
    executable = merge_base.executables(found.result)
    await bulkio.run(merge_base.write_import, packed, files, found.store, executable)
    return packed


async def refresh(
    env: SessionEnv,
    session: LocalSession,
    repo: str,
    found: Computed,
    known: merge_prep.Known,
    *,
    packed: Path | None = None,
) -> bool:
    """The merged files into the workspace and the clean state remembered (module docstring, step 5); False when the
    import failed. `packed`: the tar `packed_import` wrote already."""
    packed = packed if packed is not None else await packed_import(found)
    size = await bulkio.run(sealfile.plain_size, packed)  # the content of a sealed scratch file
    try:
        guest = await snapshot.guest_for(env, session)
        async with guest, contextlib.aclosing(checkout.chunks(packed)) as stream:
            await guest.import_files(session.id, checkout.directory(repo), stream, replace=True, size=size)
    except (snapshot.NoGuest, GuestError, RunnerError):
        return False
    async with env.transaction() as conn:
        await merge_prep.end(conn, session.id, repo)
        await merge_prep.remember(conn, session.id, checkout.directory(repo), known)
    return True


# -- giving way to instructions ---------------------------------------------------------------------------------------

MARKER = (
    "SELECT (SELECT count(*) FROM runner.prompt_delivery WHERE session_id = %s)"
    " + (SELECT count(*) FROM runner.platform_prompt WHERE session_id = %s)"
)


async def _marker(env: SessionEnv, session_id: str) -> int:
    """Every prompt the session ever got, from a person or the platform: it changes when a turn may have run."""
    async with env.transaction() as conn:
        cur = await conn.execute(MARKER, (session_id, session_id))
        row = await cur.fetchone()
    assert row is not None  # a count always answers one row
    return int(row[0])


async def _interrupted(deliverer: Any, session_id: str, marker: int | None) -> bool:
    """A prompt waits for the session - routed to it, or stored for its task and not routed yet (its routing follows
    within `HOLD_S`) - or arrived since `marker` (None: not compared), or the session left `idle`/`suspended`: the
    keeper gives way (module docstring)."""
    env: SessionEnv = deliverer.env
    if session_id in deliverer.wanted:
        return True
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        rows = await queue.open_rows(conn, session_id)
        coming = session is not None and await queue.unrouted_recent(conn, session.task_id, HOLD_S)
    if session is None or session.state not in ACTIVE or rows or coming:
        return True
    return marker is not None and await _marker(env, session_id) != marker


@contextlib.asynccontextmanager
async def _switch(deliverer: Any, session_id: str, marker: int | None) -> Any:
    """The deliverer's lock of the session for the keeper's short switch, only while nobody waits for it and no
    prompt arrived (`_interrupted`); `Skip("prompt_waiting")` otherwise. The keeper never waits for the lock."""
    lock: asyncio.Lock = deliverer.lock(session_id)
    if lock.locked() or await _interrupted(deliverer, session_id, marker):
        raise Skip("prompt_waiting")
    # checked again with no await before the acquire: a delivery that took or queued for the lock meanwhile comes first
    # (an unlocked lock without waiters is taken at once, so the keeper never queues behind an instruction)
    if lock.locked() or session_id in deliverer.wanted:
        raise Skip("prompt_waiting")
    async with lock:
        if await _interrupted(deliverer, session_id, marker):
            raise Skip("prompt_waiting")
        yield


def told_only(
    found: Computed, plan: keeper_migrations.Plan, told: str
) -> tuple[str, str | None, list[str], str] | None:
    """Steps 4, 4a and 4b of the module docstring: the outcome of a round that never merges, None when the keeper
    may merge (it renames migrations of the branch: numbers the base took, or IDs it converts or restamps)."""
    if found.conflicts:
        return CONFLICT, None, sorted(found.conflicts), told
    if not told:
        return QUIET, None, [], ""  # step 4a: a moved base alone never asks a session to do anything (ADR-497)
    if not plan.renames:
        return FINDINGS, None, [], told  # step 4b: nothing the keeper renames, so nothing to merge (ADR-497)
    return None


async def act(
    deliverer: Any,
    session: LocalSession,
    item: Candidate,
    *,
    client: GitHubClient,
    pull: Pull,
    scratch: Path,
    signer: Signer | None,
    widen: Callable[[], AbstractAsyncContextManager[GitHubClient]] | None = None,
) -> tuple[str, str | None, list[str], str]:
    """Steps 3 to 6 of the module docstring: `(outcome, merge sha, conflicting paths, migration note)`; a merged or
    stale outcome has its row written already (`_merged`), a `QUIET` one (step 4a) gets none, a `FINDINGS` one
    (step 4b) is never merged. A company account's App makes and switches to a merge that brings a change below
    `.github/workflows/` (the base since the merge base, `push.app_widens`) with `widen`'s client; when its
    installation does not grant `workflows` (the token leaves it out, `app.narrowed`), GitHub would refuse the move, so
    the round writes nothing and ends `BEHIND` (step 6), like a merge the keeper may not make, with the path
    `WORKFLOWS_BLOCKED`, so its notice gives that reason (`NO_WORKFLOWS`)."""
    env: SessionEnv = deliverer.env
    marker = await _marker(env, session.id)
    head = await merge_base.tree_files(client, item.repo, pull.head_sha)
    found = await compute(env.context, client, item.repo, pull, head, scratch=scratch, task_id=session.task_id)
    series = await keeper_migrations.declared(client, item.repo, found.b)
    try:
        rivals = await keeper_migrations.rivals(
            client, item.repo, series, o=found.o, head=head, base=found.b, base_ref=pull.base_ref, number=item.number
        )
    except GitHubError:
        if not found.conflicts:
            raise
        rivals = keeper_migrations.Rivals()  # a conflict is told now, without the tie-break of the other pull requests
    now = datetime.fromtimestamp(env.wall(), UTC)
    plan = keeper_migrations.check(series, found.o, head, found.b, found=rivals, number=item.number, now=now)
    told = keeper_migrations.note(plan, pull.base_ref, merged=False)
    unmerged = told_only(found, plan, told)
    if unmerged is not None:
        return unmerged
    # the workspace is exported only for a merge the keeper may make (ADR-497: never for a quiet round)
    clean = await workspace_is_head(env, session, item.repo, head, scratch, fmt=gitobj.object_format(pull.head_sha))
    if not clean or signer is None:
        return BEHIND, None, [], told
    wanted = set(merge_base.workspace_view(found.result).values())
    extra = keeper_migrations.base_versions(plan, found.result, found.b)
    try:
        await merge_base.fill(
            env.context,
            client,
            item.repo,
            (pull.base_sha,),
            wanted=wanted | extra,
            store=found.store,
            task_id=session.task_id,
        )
    except merge_base.TooManyBlobs:
        if not extra:
            return BEHIND, None, [], told
        try:  # without the base versions: a file whose base version is missing keeps its text and is named
            await merge_base.fill(
                env.context,
                client,
                item.repo,
                (pull.base_sha,),
                wanted=wanted,
                store=found.store,
                task_id=session.task_id,
            )
        except merge_base.TooManyBlobs:
            return BEHIND, None, [], told
    # a merge happens only with renames (`told_only`, step 4b)
    behind: tuple[str, str | None, list[str], str] = (BEHIND, None, list(WORKFLOWS_BLOCKED), told)
    found.result, edited, done, left = await bulkio.run(
        keeper_migrations.apply, plan, found.result, found.b, found.store
    )
    told = keeper_migrations.note(plan, pull.base_ref, merged=True, edited=edited, done=done, left=left)

    async def merged(writer: GitHubClient) -> tuple[str, str | None, list[str], str]:
        sha = await merge_commit(writer, item.repo, pull, found, signer, migrations=told, number=item.number)
        outcome = await _merged(deliverer, session, item, client=writer, pull=pull, found=found, sha=sha, marker=marker)
        return outcome, sha, [], told

    return await _write(client, item.repo, pull, widen=widen, merged=merged, behind=behind)


async def _write(
    client: GitHubClient,
    repo: str,
    pull: Pull,
    *,
    widen: Callable[[], AbstractAsyncContextManager[GitHubClient]] | None,
    merged: Callable[[GitHubClient], Awaitable[tuple[str, str | None, list[str], str]]],
    behind: tuple[str, str | None, list[str], str],
) -> tuple[str, str | None, list[str], str]:
    """The keeper's merge written with the round's client (`merged`) - or, for a company account's App and a base that
    changed `.github/workflows/` (`push.app_widens`), with `widen`'s token with `workflows: write` (ADR-681 section 2);
    an installation that does not grant it gets no write at all: `behind` (step 6), the session merges."""
    if widen is None or not await push.app_widens(client, repo, pull.head_sha, pull.base_sha):
        return await merged(client)
    async with widen() as wide:
        if wide.app_permissions.get("workflows") != "write":
            return behind
        return await merged(wide)


async def _merged(
    deliverer: Any,
    session: LocalSession,
    item: Candidate,
    *,
    client: GitHubClient,
    pull: Pull,
    found: Computed,
    sha: str,
    marker: int,
) -> str:
    """The switch (module docstring, step 5): row `merging`, the branch moved, the workspace imported, the row
    `merged` or `stale`."""
    env: SessionEnv = deliverer.env
    files = merge_base.workspace_view(found.result)
    async with env.transaction() as conn:
        kept = await checkout.modes_kept(conn, session.id, item.repo)
    # the merged execute bits where the directory holds git's modes (HOT-62), as the workspace protection compares
    executable = merge_base.executables(found.result) if kept else frozenset()
    packed = await packed_import(found)  # outside the lock: the switch holds it only for the ref, import and rows
    async with _switch(deliverer, session.id, marker):
        async with env.transaction() as conn:
            await record(conn, item, pull, outcome=MERGING, merge_sha=sha, paths=[])
        ref = f"/repos/{item.repo}/git/refs/heads/{quote(pull.branch, safe='/')}"
        try:
            await client.request("PATCH", ref, body={"sha": sha, "force": False})
        except GitHubError:
            # GitHub may have moved the branch before the answer was lost (unreachable, a server error): a branch that
            # holds the merge goes on as moved (the workspace is updated now, before any turn runs on it), one that
            # does not loses the row, and when GitHub cannot say the row stays `merging` for the next round's `_open`
            moved = await _moved(client, item.repo, pull.branch, sha)
            if moved is None:
                raise
            if not moved:
                async with env.transaction() as conn:
                    await drop(conn, item, pull.base_sha)
                raise
        known = merge_prep.known_of(files, sha, pull.branch, executable)
        outcome = MERGED if await refresh(env, session, item.repo, found, known, packed=packed) else STALE
        async with env.transaction() as conn:
            await settle(conn, item, pull.base_sha, outcome)
    return outcome


async def _moved(client: GitHubClient, repo: str, branch: str, merge_sha: str) -> bool | None:
    """Whether the branch holds the keeper's merge commit (its head or an ancestor); None when GitHub cannot say."""
    try:
        return await merge_base._contains(client, repo, quote(branch, safe="/"), merge_sha)
    except GitHubError:
        return None


async def merge_note(client: GitHubClient, repo: str, merge_sha: str) -> str:
    """The migration note the message of the keeper's merge commit `merge_sha` carries; "" without one, and for a
    commit GitHub no longer has (a force push dropped it) - another refusal is left to a later round."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/git/commits/{merge_sha}")
    except GitHubError as exc:
        if exc.kind != "not_found":
            raise
        return ""
    message = ops.obj(answer.data).get("message")
    _, found, rest = (message if isinstance(message, str) else "").partition(f"\n\n{keeper_migrations.HEADING}")
    return f"{keeper_migrations.HEADING}{rest}".strip() if found else ""


async def recall(client: GitHubClient, item: Candidate, pull: Pull, row: Row) -> str:
    """The migration note of a notice handed over in a later round (module docstring): for a row the keeper merged the
    note its merge commit message carries ("" without one), otherwise from the trees - without the reads of
    `keeper_migrations.rivals` (its docstring lists them) when they fail, so a conflict or behind notice that waits is
    still handed over (it renames nothing). A `findings`
    notice is never named from such a partial read - an empty note would count as fixed - so the error stays and the
    notice waits for a later round. A tree GitHub lists only truncated (`size_exceeded` of `merge_base.tree_files`)
    never lists whole in a later round: a conflict or behind notice goes without the note then (the conflict watch
    writes such a conflict's row without its files, ADR-608, and an idle session gets its notice here)."""
    if row.merge_sha is not None:
        return await merge_note(client, item.repo, row.merge_sha)
    fmt = gitobj.object_format(pull.head_sha)
    try:
        o = await merge_base.tree_files(client, item.repo, pull.merge_base_sha, fmt)
        head = await merge_base.tree_files(client, item.repo, pull.head_sha, fmt)
        base = await merge_base.tree_files(client, item.repo, pull.base_sha, fmt)
    except OperationFailed as failed:
        if failed.code != "size_exceeded" or row.outcome == FINDINGS:
            raise
        return ""
    series = await keeper_migrations.declared(client, item.repo, base)
    try:
        rivals = await keeper_migrations.rivals(
            client, item.repo, series, o=o, head=head, base=base, base_ref=pull.base_ref, number=item.number
        )
    except GitHubError:
        if row.outcome == FINDINGS:
            raise
        rivals = keeper_migrations.Rivals()
    plan = keeper_migrations.check(series, o, head, base, found=rivals, number=item.number)
    return keeper_migrations.note(plan, pull.base_ref, merged=False)


# -- notice ----------------------------------------------------------------------------------------------------------


async def _notice_vm(deliverer: Any, session_id: str) -> Any:
    """The running VM of the session when a notice may be handed over now - resumed for it when it was suspended -,
    else None (module docstring, "The notice")."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
    if session is None or session.state not in ACTIVE or credit.deferred(env, session):
        return None
    if await _interrupted(deliverer, session_id, None):
        # a prompt of a person waits: the delivery resumes the session for it and hands it over first; the notice
        # follows in a later round (before, the keeper resumed for its notice and the instruction was lost)
        return None
    # the resume (a VM start) runs without the session's lock: an instruction never waits for it
    if session.state == "suspended" and await deliverer.resumer.resume(session) != RESUMED:
        return None
    async with env.transaction() as conn:
        current = await records.get(conn, session_id)
    return None if current is None else await vm_running(env, current)


async def notify(deliverer: Any, session_id: str, notice_id: str, text: str) -> bool:
    """Hand the notice to the session (module docstring, "The notice"); False when it must wait for a later round."""
    env: SessionEnv = deliverer.env
    row = await _notice_vm(deliverer, session_id)
    if row is None:
        return False
    try:
        async with _switch(deliverer, session_id, None):
            async with env.transaction() as conn:
                actor = await acting.still_acting(
                    env.context, conn, session_id, await acting.turn_actor(conn, session_id)
                )
                await acting.continuation(conn, session_id=session_id, prompt_id=notice_id, actor_id=actor, cause=CAUSE)
            async with await env.client(row) as guest:
                await speaker.register(
                    env, guest, vm_id=row.id, session_id=session_id, prompt_id=notice_id, text=text, line=LINE
                )
    except Skip:
        return False  # a prompt of a person comes first; the notice follows in a later round
    except (GuestError, RunnerError) as exc:
        _line(env, f"notice_failed session_id={session_id} code={exc.code}")
        return False
    return True


# -- rows ------------------------------------------------------------------------------------------------------------

ROW_WHERE = "session_id = %s AND repo = %s AND number = %s AND base_sha = %s"


async def stored(conn: AsyncConnection[Any], item: Candidate, base_sha: str) -> Row | None:
    cur = await conn.execute(
        f"SELECT outcome, merge_sha, conflicts, created_at, notified_at FROM runner.branch_keeper WHERE {ROW_WHERE}",
        (*item.key(), base_sha),
    )
    found = await cur.fetchone()
    if found is None:
        return None
    return Row(str(found[0]), found[1], list(found[2]), found[3], found[4] is not None)


async def record(
    conn: AsyncConnection[Any], item: Candidate, pull: Pull, *, outcome: str, merge_sha: str | None, paths: list[str]
) -> None:
    await conn.execute(
        "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome, merge_sha, conflicts)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (*item.key(), pull.base_sha, pull.head_sha, outcome, merge_sha, json.dumps(paths)),
    )


async def settle(conn: AsyncConnection[Any], item: Candidate, base_sha: str, outcome: str) -> None:
    """A `merging` row becomes `merged` or `stale`."""
    await conn.execute(
        f"UPDATE runner.branch_keeper SET outcome = %s WHERE {ROW_WHERE} AND outcome = %s",
        (outcome, *item.key(), base_sha, MERGING),
    )


async def drop(conn: AsyncConnection[Any], item: Candidate, base_sha: str) -> None:
    """A `merging` row whose branch did not move: nothing happened, the next round tries again."""
    await conn.execute(
        f"DELETE FROM runner.branch_keeper WHERE {ROW_WHERE} AND outcome = %s", (*item.key(), base_sha, MERGING)
    )


async def opened_merge(conn: AsyncConnection[Any], item: Candidate) -> tuple[str, str] | None:
    """`(base_sha, merge_sha)` of a `merging` row of the candidate (a daemon stopped during the switch)."""
    cur = await conn.execute(
        "SELECT base_sha, merge_sha FROM runner.branch_keeper WHERE session_id = %s AND repo = %s AND number = %s"
        " AND outcome = %s",
        (*item.key(), MERGING),
    )
    found = await cur.fetchone()
    return None if found is None else (str(found[0]), str(found[1]))


async def _open(deliverer: Any, client: GitHubClient, item: Candidate, pull: Pull) -> bool:
    """Finish a `merging` row (module docstring, step 5); True when there was one."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        found = await opened_merge(conn, item)
    if found is None:
        return False
    base_sha, merge_sha = found
    # the branch holds the merge (its head, or commits came on top since): moved; else nothing happened. A head equal to
    # the merge needs no request.
    moved = pull.head_sha == merge_sha or await merge_base._contains(client, item.repo, pull.head_sha, merge_sha)
    async with env.transaction() as conn:
        if not moved:
            await drop(conn, item, base_sha)
            return False
        await settle(conn, item, base_sha, STALE)  # moved, the import is unknown: the notice asks for a checkout
        row = await stored(conn, item, base_sha)
    assert row is not None
    note = await merge_note(client, item.repo, merge_sha)
    older = Pull(pull.branch, pull.head_sha, pull.base_ref, base_sha, base_sha)
    await _hand_over(deliverer, client, item, older, row, migrations=note)
    _line(env, f"acted session_id={item.session_id} outcome={STALE} conflicts=0 migrations={'yes' if note else 'no'}")
    return True


async def _told(env: SessionEnv, item: Candidate, pull: Pull) -> None:
    async with env.transaction() as conn:
        query = f"UPDATE runner.branch_keeper SET notified_at = now() WHERE {ROW_WHERE}"
        await conn.execute(query, (*item.key(), pull.base_sha))


UNTOLD = (
    "SELECT outcome, merge_sha, created_at FROM runner.branch_keeper WHERE session_id = %s AND repo = %s"
    " AND number = %s AND base_sha <> %s AND merge_sha IS NOT NULL AND notified_at IS NULL AND outcome <> 'merging'"
    " ORDER BY created_at"
)
"""Earlier merges of the keeper whose notices were never handed over; a `merging` row (a switch in progress, or left by
a stopped daemon until `_open` finishes it) is no finished merge."""


async def notice_of(
    env: SessionEnv, client: GitHubClient, item: Candidate, pull: Pull, row: Row, *, migrations: str
) -> tuple[str, list[str]]:
    """The text of the notice of `row` as it is handed over, and the merge SHAs of the earlier merges it names: the
    notes of earlier merges of the keeper on older base tips whose notices were never handed over come first (of a
    merge that could not update the workspace with its notice, which asks to check out the branch again), so a
    renumbering is told also when the base moved again in between. One prompt ID carries one text - the guest refuses
    the same ID with another text (`id_conflict`) -, so the keeper (`_hand_over`) and the conflict watch
    (`agent_runner.github.watch`, ADR-608) both build a row's notice here."""
    async with env.transaction() as conn:
        cur = await conn.execute(UNTOLD, (*item.key(), pull.base_sha))
        earlier = [Row(str(outcome), str(sha), [], created, False) for outcome, sha, created in await cur.fetchall()]
    notes: list[str] = []
    for old in earlier:
        notes += [_outcome_text(old, item, pull)] if old.outcome == STALE else []
        notes.append(await merge_note(client, item.repo, str(old.merge_sha)))
    return notice_text(row, item, pull, *notes, migrations), [str(old.merge_sha) for old in earlier]


async def told_earlier(env: SessionEnv, item: Candidate, untold: list[str]) -> None:
    """The earlier merges a handed notice named (`notice_of`) count as told."""
    if untold:
        async with env.transaction() as conn:
            await conn.execute(
                "UPDATE runner.branch_keeper SET notified_at = now() WHERE session_id = %s AND repo = %s"
                " AND number = %s AND merge_sha = ANY(%s) AND notified_at IS NULL",
                (*item.key(), untold),
            )


async def _hand_over(
    deliverer: Any, client: GitHubClient, item: Candidate, pull: Pull, row: Row, *, migrations: str
) -> bool:
    """The notice of `row` (`notice_of`), True when it reached the session (False: a later round tries again)."""
    env: SessionEnv = deliverer.env
    text, untold = await notice_of(env, client, item, pull, row, migrations=migrations)
    notice = prompt_id(item, pull.base_sha, row.created_at)
    if not await notify(deliverer, item.session_id, notice, text):
        return False
    await _told(env, item, pull)
    if row.outcome == FINDINGS:  # step 4b: told only once it reached the session
        async with env.transaction() as conn:
            query = f"UPDATE runner.branch_keeper SET findings = %s WHERE {ROW_WHERE}"
            await conn.execute(query, (migrations, *item.key(), pull.base_sha))
    await told_earlier(env, item, untold)
    return True


# -- the round -------------------------------------------------------------------------------------------------------


async def _client_data(
    env: SessionEnv, session: LocalSession, actor: str
) -> tuple[Any, dict[str, Any], WorkgroupSettings]:
    async with env.transaction() as conn:
        settings = await workgroup_settings.load(conn, env.storage_key, session.wg_id)
    operation = cast(Any, Stand(actor, owner_id=session.owner_id, task_id=session.task_id, session_id=session.id))
    try:
        found = await identity.resolve(PrecheckRequest(env.context, operation, session, settings, {}))
    except (CheckFailed, HubTransportError):
        raise Skip("identity") from None
    if found is None:
        raise Skip("identity")
    return operation, found.data(), settings


async def owner_writes(context: Any, conn: Any, session: LocalSession) -> bool:
    """The task owner, whose identities the keeper's rounds and the moved-target check use (ADR-628), still writes in
    the session's workgroup (`acting.still_acting`); a session without a known owner counts as writing here, because
    the identity resolution refuses it anyway (`identity.OWNER_UNKNOWN`)."""
    owner = session.owner_id
    return owner is None or await acting.still_acting(context, conn, session.id, owner) is not None


async def keep(deliverer: Any, item: Candidate) -> str | None:
    """One candidate (module docstring, "One round"); the outcome acted on, None for nothing new or for a notice-only
    outcome (conflict, behind, findings) whose notice could not be handed over yet (log `keeper pending`)."""
    env: SessionEnv = deliverer.env
    if _github_waiting(env.context):
        raise Skip("github_waiting")  # held steps of persons ask GitHub first after the reset (HOT-52)
    async with env.transaction() as conn:
        session = await records.get(conn, item.session_id)
        actor = None if session is None else await acting.turn_actor(conn, item.session_id)
        acts = None if session is None else await acting.still_acting(env.context, conn, item.session_id, actor)
        owner_acts = session is not None and await owner_writes(env.context, conn, session)
    if session is None or session.state not in ACTIVE:
        return None
    if actor is None:
        raise Skip("no_actor")
    if acts is None:
        raise Skip("actor_gone")  # that person no longer writes in the session's workgroup
    if not owner_acts:
        raise Skip("owner_gone")  # the task owner, whose identities the round uses, no longer writes there (ADR-628)
    operation, data, settings = await _client_data(env, session, actor)
    if not settings.allows(item.repo):
        raise Skip("repo_not_allowed")
    caller = quota.CALLER.set(("keeper", item.session_id))
    try:
        scoped = ops.on_repo(operation, item.repo, ops.READ_CONTENTS) if item.fork else operation.on(item.repo)
        async with ops.identity_client(env.context, scoped, data) as client:
            if item.fork:  # step 7 only reads: an App's token without `contents: write` (ADR-681 section 2)
                return await watch(deliverer, session, item, client)
            signer = await signer_of(env, operation, data)

            def widen() -> AbstractAsyncContextManager[GitHubClient]:
                return ops.widened_client(env.context, scoped, data, "workflows")

            return await _keep(deliverer, session, item, client, Round(settings, signer, widen))
    except ops.NotConnected:
        raise Skip("not_connected") from None
    finally:
        quota.CALLER.reset(caller)


async def watch(deliverer: Any, session: LocalSession, item: Candidate, client: GitHubClient) -> str | None:
    """A pull request from a fork (step 7): `CONFLICT` when GitHub reports that it no longer merges and its notice was
    handed over now, None otherwise. The keeper never merges into a fork; it tells the conflict once per base tip."""
    if client.low():
        raise Skip("quota_low")  # steps a person waits for keep the rest of the account's quota (HOT-52)
    found = await pulls.read_pull(client, item.repo, item.number)
    if found.get("state") != "open" or found.get("merged") is True or found.get("mergeable") is not False:
        # ended, no conflict, or GitHub does not know yet (`mergeable` null, also with the `mergeable_state` `dirty`
        # of an earlier computation): the next round reads it again
        return None
    from agent_runner.github import watch as central  # noqa: PLC0415 - the central watch builds on this module

    # GitHub's answer may be of an older base tip (it keeps `mergeable` until it recomputed): the
    # conflict is the merge of the current base tip into the head, as the central watch confirms it (c92f3ca0)
    env: SessionEnv = deliverer.env
    pull = await read(client, item.repo, item.number, forks=True)
    if pull is None or await moved(env, item, pull.head_sha):
        # ended meanwhile, the base cannot be read now (no base or common history), or the task moved the pull
        # request into the repository: its conflict is the new pull request's
        return None
    async with env.transaction() as conn:
        row = await stored(conn, item, pull.base_sha)
    if row is not None and row.notified:
        return None  # told for this base tip: no merge is computed again (a new tip that conflicts is told again)
    if credit.deferred(env, session):
        return None  # a session a credit or model pause holds takes no notice: the first round after it tells it
    on_tip = Pull(pull.branch, pull.head_sha, pull.base_ref, pull.base_sha, pull.base_sha)
    if row is None:
        paths = await central._paths(env, client, item, pull)
        if paths is None:
            return None
        async with env.transaction() as conn:
            await record(conn, item, on_tip, outcome=CONFLICT, merge_sha=None, paths=paths)
            row = await stored(conn, item, pull.base_sha)
        assert row is not None
    # a row of this tip the watch or an earlier round wrote is handed with its files
    return await _tell_conflict(deliverer, item, client, on_tip, row)


MOVED = (
    "SELECT EXISTS (SELECT 1 FROM runner.operation o JOIN runner.session s ON s.task_id = o.task_id WHERE s.id = %s"
    " AND o.type = 'github.create_branch' AND o.state = 'succeeded' AND lower(o.params->>'repo') = %s"
    " AND NOT o.result ? 'fork' AND o.result->>'sha' = %s)"
)


async def moved(env: SessionEnv, item: Candidate, head_sha: str) -> bool:
    """Whether the session's task moved the pull request from a fork into the repository as `FORKED` says: a succeeded
    `github.create_branch` of the task on this device in the repository itself (its result names no fork) at the pull
    request's head commit. The old pull request stays open until a person closes it; its conflict is the new pull
    request's then and is never told for it again, which would ask for the move once more on every new base tip
    (review 2 of c92f3ca0). A head that moved on since is a pull request the task works on again."""
    async with env.transaction() as conn:
        cur = await conn.execute(MOVED, (item.session_id, item.repo.lower(), head_sha))
        row = await cur.fetchone()
    return bool(row and row[0])


async def _tell_conflict(deliverer: Any, item: Candidate, client: GitHubClient, pull: Pull, row: Row) -> str | None:
    """The notice of the conflict row `row` of a pull request from a fork (step 7), once per base tip: `CONFLICT` when
    it was handed over now, None when it must wait for a later round."""
    env: SessionEnv = deliverer.env
    if not await _hand_over(deliverer, client, item, pull, row, migrations=""):
        _line(env, f"pending session_id={item.session_id} outcome={CONFLICT} fork=yes")
        return None  # not handed over (a prompt of a person came first, no VM): the next round tries again
    _line(env, f"acted session_id={item.session_id} outcome={CONFLICT} fork=yes")
    return CONFLICT


FINDINGS_TOLD = (
    "SELECT findings FROM runner.branch_keeper WHERE session_id = %s AND repo = %s AND number = %s"
    " AND findings IS NOT NULL ORDER BY created_at DESC LIMIT 1"
)


FORGET_FINDINGS = (
    "UPDATE runner.branch_keeper SET findings = NULL WHERE session_id = %s AND repo = %s AND number = %s"
    " AND findings IS NOT NULL"
)


async def findings_told(env: SessionEnv, item: Candidate, migrations: str) -> bool:
    """Whether the findings `migrations` are the ones whose notice reached the session last (step 4b; stored with
    their row, so a restart of the daemon does not tell them again). A round whose note differs from them - no
    findings, or other ones - forgets them, so the same findings that come back later are told again."""
    async with env.transaction() as conn:
        cur = await conn.execute(FINDINGS_TOLD, item.key())
        found = await cur.fetchone()
        if found is not None and found[0] != migrations:
            await conn.execute(FORGET_FINDINGS, item.key())
    return found is not None and found[0] == migrations


HEADS_ATTRIBUTE = "github_keeper_quiet_heads"


def quiet_heads(context: Any) -> dict[tuple[str, str, int], tuple[str, str]]:
    """Candidate key -> (branch, head) of the round that was quiet (step 4a)."""
    found: dict[tuple[str, str, int], tuple[str, str]] | None = getattr(context, HEADS_ATTRIBUTE, None)
    if found is None:
        found = {}
        setattr(context, HEADS_ATTRIBUTE, found)
    return found


async def _head_unchanged(client: GitHubClient, item: Candidate, known: tuple[str, str] | None) -> bool:
    """Whether the branch of a quiet round still has its head (True without one: only the base decides)."""
    if known is None:
        return True
    try:
        return await merge_base._tip(client, item.repo, known[0]) == known[1]
    except CheckFailed:
        return False


async def _unchanged(client: GitHubClient, item: Candidate, known: tuple[str, str] | None) -> bool:
    if known is None:
        return False
    try:
        return await merge_base._tip(client, item.repo, known[0]) == known[1]
    except CheckFailed:
        return False


@dataclass(frozen=True)
class Round:
    """What a round knows of the candidate's workgroup and identity."""

    settings: WorkgroupSettings
    signer: Signer | None
    widen: Callable[[], AbstractAsyncContextManager[GitHubClient]] | None = None
    """A client of the round's identity whose company App token holds `workflows: write` (`ops.widened_client`), for
    a merge that brings a change below `.github/workflows/` (ADR-681 section 2)."""


async def unnotified(conn: AsyncConnection[Any], item: Candidate) -> tuple[str, Row] | None:
    """`(base_sha, row)` of a finished row of the candidate whose notice was not handed over yet (any base tip: after
    a merge the branch is up to date with the base it merged)."""
    cur = await conn.execute(
        "SELECT base_sha FROM runner.branch_keeper WHERE session_id = %s AND repo = %s AND number = %s"
        " AND notified_at IS NULL AND outcome <> %s ORDER BY created_at DESC LIMIT 1",
        (*item.key(), MERGING),
    )
    found = await cur.fetchone()
    if found is None:
        return None
    row = await stored(conn, item, str(found[0]))
    assert row is not None
    return str(found[0]), row


async def _settled(
    deliverer: Any, session: LocalSession, client: GitHubClient, item: Candidate, pull: Pull
) -> tuple[bool, str | None]:
    """`(True, outcome)` when the round has nothing to compute: a `merging` row finished, a notice handed over late
    (or dropped: a conflict or behind notice the branch caught up with by itself), the branch up to date, the base tip
    acted on already or a credit or model pause holding the session; `(False, None)` otherwise."""
    env: SessionEnv = deliverer.env
    memory = seen(env.context)
    if await _open(deliverer, client, item, pull):
        return True, STALE
    async with env.transaction() as conn:
        acted = await stored(conn, item, pull.base_sha)
    if (
        acted is not None
        and not acted.notified
        and acted.merge_sha is None
        and acted.outcome != FINDINGS
        and pull.merge_base_sha == pull.base_sha
    ):
        # a conflict or behind notice the branch caught up with by itself meanwhile: nothing to tell any more (HOT-54);
        # catching up fixes no migration finding, so a findings notice goes on below (`recall` decides, ADR-497)
        await _told(env, item, pull)
    async with env.transaction() as conn:
        waiting = await unnotified(conn, item)
    while waiting is not None and waiting[0] != pull.base_sha and waiting[1].merge_sha is None:
        # a conflict or behind notice of an older base tip is out of date (the person may have merged meanwhile): it is
        # dropped, the current tip gets its own round (review of HOT-43)
        await _told(env, item, Pull(pull.branch, pull.head_sha, pull.base_ref, waiting[0], waiting[0]))
        async with env.transaction() as conn:
            waiting = await unnotified(conn, item)
    if (
        waiting is not None
        and waiting[0] != pull.base_sha
        and waiting[1].merge_sha is not None
        and acted is None
        and pull.merge_base_sha != pull.base_sha
    ):
        waiting = None  # an untold merge on an older tip comes with the notice of this tip's round (`UNTOLD`, HOT-54)
    if waiting is not None:  # a notice that could not be handed over before (a prompt came first, no VM)
        # a session a credit or model pause holds takes no notice, so its note is not read for nothing (HOT-52)
        return True, None if credit.deferred(env, session) else await _late(deliverer, client, item, pull, waiting)
    if pull.merge_base_sha == pull.base_sha or acted is not None:
        # up to date, or acted on and told: nothing to do until the base moves again - one ref read per round (HOT-52)
        memory[item.key()] = (pull.base_ref, pull.base_sha)
        return True, None
    if credit.deferred(env, session):
        return True, None  # never merged over a session that cannot be told: the first round after the pause acts
    return False, None


async def _late(
    deliverer: Any, client: GitHubClient, item: Candidate, pull: Pull, waiting: tuple[str, Row]
) -> str | None:
    """A notice that could not be handed over before, told now (step 4b: a findings notice whose findings the branch
    fixed meanwhile is dropped instead); the outcome of a conflict, behind or findings notice that reached the session
    now (log `keeper acted`, the counterpart of the `pending` line of its first round), None otherwise. A merge's late
    notice returns None: the merge was acted on, and logged, when it was made."""
    env: SessionEnv = deliverer.env
    base_sha, row = waiting
    older = pull if base_sha == pull.base_sha else Pull(pull.branch, pull.head_sha, pull.base_ref, base_sha, base_sha)
    note = await recall(client, item, older, row)
    if row.outcome == FINDINGS and not note:
        # the branch fixed its findings meanwhile: nothing left to tell, and a told note is forgotten (one an older
        # daemon stored with a row it had told), so the same findings that come back later are told again (ADR-497)
        await _told(env, item, older)
        async with env.transaction() as conn:
            await conn.execute(FORGET_FINDINGS, item.key())
        return None
    handed = await _hand_over(deliverer, client, item, older, row, migrations=note)
    if row.merge_sha is not None:
        return None
    state = "acted" if handed else "pending"
    _line(env, f"{state} session_id={item.session_id} outcome={row.outcome} conflicts={len(row.conflicts)} late=yes")
    return row.outcome if handed else None


def _github_waiting(context: Any) -> bool:
    """Operations of the daemon's pipeline wait for GitHub (its quota or an answer, `Pipeline.github_waiting`)."""
    from agent_runner.operations.pipeline import existing  # noqa: PLC0415 - the pipeline imports this package

    pipeline = existing(context)
    return pipeline is not None and pipeline.github_waiting()


async def _untold_merge(deliverer: Any, client: GitHubClient, item: Candidate, pull: Pull) -> bool:
    """A quiet round (step 4a) still hands over the notice of a merge of the keeper on an older base tip that was never
    handed over (it would otherwise have come with this tip's notice, which a quiet round does not send); True when
    there is one - handed over now, or left for the next round when it could not be."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        waiting = await unnotified(conn, item)
    if waiting is None or waiting[1].merge_sha is None:
        return False
    base_sha, row = waiting
    older = Pull(pull.branch, pull.head_sha, pull.base_ref, base_sha, base_sha)
    await _hand_over(deliverer, client, item, older, row, migrations=await recall(client, item, older, row))
    return True


async def _keep(
    deliverer: Any, session: LocalSession, item: Candidate, client: GitHubClient, about: Round
) -> str | None:
    env: SessionEnv = deliverer.env
    if client.low():
        raise Skip("quota_low")  # steps a person waits for keep the rest of the account's quota (HOT-52)
    memory = seen(env.context)
    heads = quiet_heads(env.context)
    if await _unchanged(client, item, memory.get(item.key())) and await _head_unchanged(
        client, item, heads.get(item.key())
    ):
        return None
    heads.pop(item.key(), None)
    pull = await read(client, item.repo, item.number)
    if pull is None or protected(pull.branch, about.settings.protected_branches):
        memory.pop(item.key(), None)
        return None
    done, outcome = await _settled(deliverer, session, client, item, pull)
    if done:
        return outcome
    name = f"keeper-{item.session_id}-{item.number}"
    scratch = await bulkio.run(snapshot.fresh, env.context, name, session.task_id)
    try:
        outcome, sha, paths, migrations = await act(
            deliverer, session, item, client=client, pull=pull, scratch=scratch, signer=about.signer, widen=about.widen
        )
    finally:
        await bulkio.run(snapshot.remove, env.context, name)
    if await findings_told(env, item, migrations) and outcome == FINDINGS:
        outcome = QUIET  # step 4b: the same findings were told for an earlier base tip - nothing new
    if outcome == QUIET:
        _line(env, f"quiet session_id={item.session_id}")
        if not await _untold_merge(deliverer, client, item, pull):
            # step 4a: two ref reads per round until the base or the branch moves (the branch's own commits may
            # conflict with this base tip, which the branch does not contain)
            memory[item.key()] = (pull.base_ref, pull.base_sha)
            heads[item.key()] = (pull.branch, pull.head_sha)
        return None
    async with env.transaction() as conn:
        await record(conn, item, pull, outcome=outcome, merge_sha=sha, paths=paths)  # a merge's row is written
        row = await stored(conn, item, pull.base_sha)
    assert row is not None
    if not await _hand_over(deliverer, client, item, pull, row, migrations=migrations) and sha is None:
        # a conflict, behind or findings notice is all the keeper does for this round: not handed over (a prompt of a
        # person came first, no VM), nothing was acted on yet - a later round tells it (a merge did act: `merged`)
        _line(env, f"pending session_id={item.session_id} outcome={outcome}")
        return None
    flag = "yes" if migrations else "no"
    _line(env, f"acted session_id={item.session_id} outcome={outcome} conflicts={len(paths)} migrations={flag}")
    return outcome


RUNNING = "branch_keeper_running"


def running(context: Any) -> set[tuple[str, str, int]]:
    """The candidates whose round is in progress in this daemon (a call of `run_once` before an earlier one ended
    leaves them alone; the daemon's loop never makes such a call)."""
    found = getattr(context, RUNNING, None)
    if isinstance(found, set):
        return found
    created: set[tuple[str, str, int]] = set()
    setattr(context, RUNNING, created)
    return created


async def _one(deliverer: Any, item: Candidate) -> None:
    """One candidate's round; every failure is logged and ends only this candidate's round. A candidate whose round
    still runs (a call of `run_once` before an earlier one ended) is left alone (two rounds never work on one pull
    request: one merge, one row)."""
    env: SessionEnv = deliverer.env
    busy = running(env.context)
    if item.key() in busy:
        _line(env, f"skipped session_id={item.session_id} reason=round_running")
        return
    busy.add(item.key())
    try:
        await keep(deliverer, item)
    except Skip as skip:
        _line(env, f"skipped session_id={item.session_id} reason={skip}")
    except GitHubError as exc:
        reason = "rate_limited" if exc.kind == "rate_limited" else f"github_{exc.kind}"
        _line(env, f"skipped session_id={item.session_id} reason={reason}")
    except Exception as exc:  # any other failure: this candidate only, the others go on
        _line(env, f"failed session_id={item.session_id} error={type(exc).__name__}")
    finally:
        busy.discard(item.key())


async def run_once(deliverer: Any) -> None:
    """One round over every candidate (module docstring), all candidates side by side: it ends only when every
    candidate's round ended, so a slow one delays the next tick, and none holds the session's lock for longer than its
    switch."""
    from agent_runner.github import watch  # noqa: PLC0415 - the central watch builds on this module (ADR-608)

    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        found = await candidates(conn)
    found += watch.extra(env.context, found)
    batch = pullbatch.Batch()  # one GraphQL query per repository and key for the round's reads (ADR-809 section 3)
    for item in found:
        batch.want(item.repo, item.number)
    with pullbatch.running(batch):
        await asyncio.gather(*(_one(deliverer, item) for item in found), return_exceptions=True)
