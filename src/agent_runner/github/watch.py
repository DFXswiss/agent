"""The device's part of the central conflict watch (ADR-608; hub side `agent_hub.contexts.watch`, 05-runner.md section
11.5).

Every session that works on a pull request in conflict learns of it, without a person and decided centrally (ADR-608,
2026-12-04). The branch keeper, which told the conflicts of the pull requests this device opened to their idle or
suspended sessions and merged a moved base into their branches, left the runner with ADR-1316 work package P9a
(decision D-4: the hub only detects and instructs, the session makes every commit itself, ADR-1088): this watch tells
every watching session in every live state itself, and computes nothing of a conflict at GitHub.

**One round** (`run_once`, in the tick of the daemon task `github_pr_watch`):

1. **Assignment**: `GET /v1/device/pr-watch` names every link of an open task whose newest main session is on this
   device (and, ADR-695 section 10 point 2, a link with an open auto-merge attempt also after its task closed) -
   whatever made the link (this task's `github.create_pull_request`, another task's, a person's `pr link`) - with that
   session and its state. Each link is opened with the workgroup key of its epoch (`crypto.context.
   open_pr_link`); a link this device cannot open (no key, a body that does not open) or whose session it does not
   hold is left out of the round (and reported `checking`, step 5).
1a. **Pull requests a task continues** without a link of its own (the link belongs to the task that opened it, or
   there is none): every pull request a task on this device brought its base into with `github.merge_base` (any of
   its sessions on this device: `LOCAL` reads this device's operation journal) is watched while the task's newest
   main session is live (`local_links`, at most `LOCAL_MAX` besides the assigned ones and the task's own pull
   requests, newest session first), the same way, with a tag under the workgroup's newest epoch - told to that live
   session only. It is never reported to the hub and never sealed for it (the hub keeps state and notices per link of
   a task, and this task has none); a failed session of such a task is not started again for it.
2. **State from the hub** (ADR-1316 P3, `_hub_round`): an item that carries `pull` names the state the hub derived
   from its reader of ADR-1137 for the link's pull request of a core repository (`agent_hub.contexts.watch`, "The state
   from the hub's reader") - `merged`, `closed`, `checking`, `conflict` or `clean` -, which the round reports as it is:
   this device decides no state of such a link and reads none of it at GitHub. A conflict is told (steps 3 and 4) on
   exactly the head the hub names (`head_sha`; `base_sha` names the row of a new conflict) with no read at
   all: its notice names the pull request, its branch and the base tip (`_notice`), and `github.merge_base` names the
   conflicting files to the session that fixes them, as the hub's order "fix merge conflicts" does (ADR-1088). The
   hub names no fork, and the notice needs none: it asks for a signed merge commit into the pull request's branch,
   also the branch in a fork (`github.merge_base` merges into the task's own fork branch). A pull request the task
   opened from its identity's fork (`Memory.own_forks`, this device's journal) and then moved into the repository
   (`moved`) is told nothing. Only the title and text (step 10, P7) are read at GitHub, with the task's identity
   (below), while the hub says they are due (`text_due`), and their judgement is reported with the hub's mark
   (`text_mark`); a skip of that identity, a low quota or no connection ends only that read. That read is named to
   the round's GraphQL batch for the identity's key alone once the identity is picked and its client exists
   (`pullbatch.want`, ADR-809 section 3) and taken from that key's query when the query holds it and what
   `GET /pulls/{n}` gives the judgement - the title, text and changed file count, an author who
   is a user or a bot (`pullbatch.pull` with `text`) -, else read with REST as before; the base tip comes from the
   batch when the query holds it. A
   `pull` that names another pull request than the link opens to, or is out of form, is ignored. A link the reader
   may cover (`_covered`: a link of the core organization of a repository the assignment's `core_repos` lists) whose
   item carries no `pull` - the round before its first report named it, a reader that does not keep the repository
   current, or a named pull request the hub's records do not tie to the link's task - is `checking` with `pending`
   and read nowhere: there is no device fallback (ADR-1316 section 5); the hub names its own reason past the bound
   (`reader` or `untied`), and the report keeps naming the pull request, so the hub serves it once its records tie
   it. Every other link - another organization, or a repository the reader does not read, which the hub's
   coordination does not cover yet (D-2 of ADR-1316) - is read at GitHub as follows (`_reads_github`).
2a. **State read at GitHub** (a link the reader does not cover): per link, with the identity the task's
   operations use (`stand_in.client_data`: one of the
   task or of its owner, ADR-628), acting for the task owner while the owner still writes in the workgroup
   (`acting.writing_owner`, KONZEPT E-72, ADR-636: the person of the last turn plays no part; else `owner_gone`, or
   `no_owner` while the owner is not known, and no connection is used), scoped to the
   repository with `contents: read` and `pull_requests: read` (`ops.on_repo`, a company App's token, ADR-681): one
   read of the pull request
   (`GET /pulls/{n}`, answered `304` while unchanged) and, for a conflict, of its base tip: `merged` or `closed` when
   it ended,
   `conflict` when GitHub reports that it no longer merges (`mergeable` false), `checking` while GitHub has not
   computed it - also for `mergeable` null with the `mergeable_state` `dirty` of an earlier computation -, else
   `clean`. GitHub keeps `mergeable` of an older base tip until it recomputed (and its `base.sha` is the base of the
   head's last push, which says nothing about that), so a new conflict is only told once GitHub reports it for the same
   head in two rounds of the watch in a row on one base tip, or in three (`MOVING_READS`) on a base that moves between
   them (`_confirmed`; a round that finds GitHub still computing neither counts nor forgets the reports before it; one
   round of disagreement is GitHub's older base and is reported `checking`, c92f3ca0: such
   answers told conflicts git and GitHub did not find on the current base) -
   the device merges nothing to confirm it (the branch keeper's merge left with P9a). A pull request the task opened
   from its identity's fork and moved into the repository (`moved`) is told nothing. The conflict's opaque key binds
   the head alone (`crypto.prnotice.conflict_key`).
3. **One row per conflict** (`Row`, `_conflict_row`; `runner.branch_keeper`, outcome `conflict`; the table keeps the
   branch keeper's name and rows), without a file list. A conflict is a session, a pull request and a head since the
   pull request was last read `clean`. A commit of the base is never a new conflict: the row keeps the base tip it was
   first read on, which is part of its key, its prompt ID and its text, so however often the base moves, the session
   gets one notice, and no time starts anew. New is a head without a row, once the session's agent took the prompt of
   the head before (while that one waits, only the row's head moves) or the hub kept that head as told, and a conflict
   that returns after a clean read. That read ends the rows of the pull request in the store (`_clean`, outcome
   `stale`), so a restart of the daemon tells nothing twice and loses nothing; it counts from the start of its round,
   so an order that took the row meanwhile stays. A clean read only the hub knows of counts by its time
   (`_clean_since`).
4. **Delivery** of a row that was not told, by the state of the session:
   - `idle`: handed over at once (`_hand`); `suspended`: resumed, and handed over by the round that finds it `idle`;
   - `working` and the start states after the agent came up (`agent_starting`, `prompt_delivering`): handed to the
     guest at once (`_hand`). The guest holds a prompt of a working session until the turn ends and meanwhile tells the
     agent with every tool answer to end its turn (`agent_guest.waiting`, #498): the turn is never interrupted and the
     notice arrives at its next step. A prompt of a person that waits for the session comes first; the notice follows in
     a later round. A person's prompt that arrives while the guest holds the notice comes after it, in arrival order
     like two instructions (#498): the agent is told with the first tool answer of the notice's turn to end it, so the
     person's prompt follows after that step. A session that took the conflict of an earlier head gets no second prompt
     for a new head while it is in a turn (each one asks it to end the turn, and it may be fixing it): the new head is
     told once the session is idle, if it still conflicts then (reported `in_turn`);
   - `failed`, `stopped`: no session of this device can take it. The notice text is sealed for the hub
     (`crypto.prnotice.seal_notice`, with the person of the session's last turn while that person still writes in the
     workgroup, else none) and reported (`notice`); the hub keeps it and starts a new main session of the open task
     where the platform may (`agent_hub.contexts.watch`). The device that gets that session hands it over (`relayed`).
   A notice is attributed to the person of the session's last turn, else - for a session without one, such as one the
   hub started - to the person sealed into a notice the hub relays for the link, also when its conflict changed since
   (`_acting`); the name is attribution in the audit only, the notice's turn acts with the task's access (ADR-636).
   Every hand-over re-checks that person (`acting.still_acting` in `_hand`): a person who no longer writes in the
   workgroup is named by nobody, the notice still arrives.
   A notice counts as told only once the session's agent took it (`_accepted`: its platform prompt is accepted); until
   then it is handed over and not handed again (one prompt ID per row, `prompt_id`, the branch keeper's formula, also
   for a relayed notice). One prompt ID carries one text - the guest refuses the same ID with another text
   (`id_conflict`) -: a row's notice depends only on what its prompt ID binds (`_notice`: the pull request, its branch,
   the base and its tip), so whichever round hands it again, the guest takes it.
   A notice the agent will not take any more (`_lost`) makes the conflict untold again: a session that ended (the
   guest's hold went with it) gets it sealed for the hub like any conflict of an ended session, and an idle or
   suspended one gets it handed again once it stayed untaken for `REHAND_S` (the guest withdrew it). A notice the
   agent takes after its row was made untold again (the guest typed it a moment after) is told all the same: a row
   whose prompt ID is accepted counts as told, also when it is marked untold.
   A conflict the hub itself gave a prompt of (`guarded` of the item: its guard of open pull requests or its coordinator
   mode) is reported `handed` and gets no notice of the watch, no relay and no seal: one prompt per conflict.
4a. **A conflict that stands still** (`remind`). The hub decides whether and when a resting session is told a conflict
   again and with which text: the item then carries `remind`, the hub's time of the last prompt of it, and the answer
   `remind_text` with the one place `{pulls}`. This device only puts the names of the pull requests there, which the hub
   cannot open (ADR-608 section 7), hands the session that one prompt for all such pull requests it read in conflict,
   told and at rest - asked again at the hand-over: a session that began to work meanwhile gets none. Once the session's
   agent took it (`_accepted`), the next round reports each of them `reminded` with the time the hub named, so the hub
   starts its time anew and counts only what reached a session, each once. Until then the session gets no other
   reminder, and after `REHAND_S` the prompt is handed again. What a reminder named stays in the rows of its conflicts
   (`Reminded`, `runner.branch_keeper.reminder_prompt_id`) until the hub's answer names the item: a restart or a report
   that got lost repeats the report, never the prompt, also when the hub names other conflicts since. Only a conflict
   still read on the head the reminder named is reported. A pull request of step 1a has no row at the hub and gets none.
5. **Report**: `POST /v1/device/pr-watch` with every link's state, its key and - when the session's agent took the
   row's notice and its head is the current one - the session told (`told_session_id`). A link the round could not
   read or this device could not open is reported `checking`: the hub keeps its stored state and its time and renews
   only `polled_at`, so the link goes behind the ones not reported for longer and never holds the head of every
   assignment. A conflict the hub reports as told already (`told_key`) is not told again here: the session that took
   it handed its context on. An item of a link of the core organization (`core` of the assignment item) whose
   repository the assignment lists (`core_repos`) names its pull request in the clear (`pull {repo, number}`,
   `_pull_named`), as an involvement row does (ADR-1137 section 6), so the hub can join the link to its reader's row
   once its own records tie that pull request to the link's task (step 2), with the hub's `text_mark` of a judgement
   of the title and text the hub asked for (step 10), and with the head of the hub's state the round told the conflict
   of (`head_sha`, only to a hub that says `pull_heads`), so what a session was told never counts for the next push;
   every other item names none, and so does every item to a hub that lists none (an older hub refuses `pull`).
6. **Relayed notices** (`notices` of the assignment): the notice the hub keeps for a link is handed over in that link's
   round, and only when the round read the same conflict (same key, neither told nor handed over yet) for the link's
   session; it carries the prompt ID of the conflict's row and the text the round built for that row (`Found.text`),
   so it and the round's own notice (same text, same person) are one
   notice, told once whichever goes first; a resolved or newer conflict leaves it alone (the
   hub drops it on the round's report). It is opened with the workgroup key, is attributed like every notice of the
   round (`_acting`: the person of the session's last turn, else the person sealed into it; re-checked) and is
   reported as told in the link's own item once the session's agent took it (the hub keeps it until then).

7. **Auto-merge** (ADR-695 section 10, `automerge`): an assignment item that carries `auto_merge` is a link the hub
   made an auto-merge candidate, or one whose attempt's outcome the hub has not taken yet (for every such link whose
   attempt the hub's merge executor does not hold - a candidate or not - the hub orders nothing: `attempt` null with
   the attempt's ID in `pending_attempt`, and `identity_id` null while the workgroup holds it; nothing is read or
   carried out, the stored outcome is reported, and an attempt this device has no row for is recorded and reported
   `outdated`, `automerge.unbegun`). Its report item carries
   `auto_merge {facts, attempt}` with `facts` null (the hub builds them, ADR-1316 P5) and the oldest outcome the hub
   has not taken. The device never merges (RG-04, WP-29a: only the hub's merge executor merges): an attempt an older
   hub still orders, in the assignment or in its answer, is recorded `outdated` like a pending one it has no row for,
   with no GitHub write. An outcome is reported until the hub's answer names its item (`answered`) or the hub answers
   that it no longer awaits it (step 8). An item
   without `auto_merge` is read and reported exactly as before. A link this device cannot open (step 1) whose item
   carries `auto_merge` carries nothing out and reads nothing: its `checking` report carries the oldest outcome the hub
   has not taken, after the attempt the item names (`attempt` or `pending_attempt`) was recorded `outdated` when this
   device has no row for it (`automerge.unopened_item`), so such a link leaves `merging` too. Its requests are the
   background work `automerge.KIND`, never the round's `keeper` (the quota's name of the watch's reads) or `other`
   (`_auto_merge`; `automerge` module docstring, "Consumer").
   Two more orders of the answer (owner decision of 2026-12-14): an older hub's `ready` is left alone (WP-29b of
   ADR-1932: the hub marks a finished draft ready itself, this device writes no Ready), `dispatch` starts the CI
   gate of a head without light checks with the merge account (`automerge.dispatch`, only while the head is the
   ordered one), and `tell` hands the task a notice of the platform the device writes
   (`automerge.tell_text`: merged at the head, refused, stopped, readied, or why a finished head cannot be merged) to
   the link's session (`_told`, `_hand`), again after the next report while the session cannot take it and the link
   is assigned. The head of a notice is the one the tell names in the clear (`head_sha`, ADR-1316 P5: the device reads
   no facts of its own); a notice is handed also without it, and the notices of a link are handed in the order the
   hub told them, none replacing another (`Memory.tells`).
8. **Settled** (`settled`): the device's attempt rows the hub has not taken yet (the oldest, at most
   `automerge.SETTLE_PAGE`) are named to the hub (`POST /v1/device/auto-merge-attempts`); those it answers it no
   longer awaits - it took their outcomes although the report's answer was lost, or no link waits for them any more,
   so no report would ever carry them again - are marked reported (`automerge.settle`), and the wipe of a closed task
   is held by them no more (`taskwipe.wipe`, gate `auto_merge`).
9. **Auto-fix** (ADR-1088 section 6): every assignment item carries `auto_fix {open, fixing}` while the hub's feature
   is on: whether the link's watching task has an open order "fix merge conflicts" (the device hands it by itself,
   `github.autofix`, no GitHub read), and `fixing`, the pull requests (`<owner>/<name>#<number>`) those orders fix. The
   hub cannot read a sealed link, so it names no link: a link is `fixing` only while its own pull request, opened here,
   is in `fixing` (`_fixing`, the repository compared without case). Such a link's conflict is read and reported, told
   once the session's agent took the order and `handed` before (`_ordered`), but neither the watch nor a relayed notice
   hands a notice of it, and nothing is sealed for a start: one prompt per conflict. An order takes the conflict's row
   before it is handed (`claim_order`, `runner.branch_keeper.order_prompt_id`), and a notice does too (`_hand_claimed`),
   so of both only the first reaches the session: after the order's turn the watch tells that conflict no more, and an
   order for a conflict the watch told is not handed - the report says who was told, and the hub drops it. Another
   conflicting pull request of the same task is told as before, and so is an item without `auto_fix`.

10. **Pull request text** (owner decision of 2026-12-14; CONTRIBUTING.md "Pull request text", ADR-702 as amended;
   `_text_round`): the round judges the title and text of every open pull request it read under the binding rule of
   its repository (`pull_text`, exactly as `github.merge` judges them) - again only when the head, the base branch, the
   title, the text or the rule's content changed (`Memory.texts`, `_text_key`), so a text edited on GitHub outside the
   platform and a rule changed on the base are judged in the next round. The rule is read once per base branch, tip and
   identity for all pull requests of that base read with that identity (`_rule_of`, `Memory.rules`; the tip as
   `_deliver` reads it, `merge_base._tip`, from the round's batch, never the pull request's `base.sha`, which GitHub
   does not move with the branch; a read that fails in any way ends every round waiting for it, unjudged): a move of
   the base costs that one shared read per base and identity (`CONTRIBUTING.md` in GitHub's order), and the changed
   files of a pull
   request are read again only when the rule or the pull request changed (ADR-809 section 3). The round reports the
   codes with the link (`text`, empty when the text keeps the rule; absent when the tip, the rule or the changed files
   did not read). The hub keeps them in its pull request state. A text that breaks the rule is handed to the link's
   live session as a notice of the platform (`TEXT_NOTICE`, `_hand`), once per text and verdict (the pull request's own
   key and the codes, never the base's tip; `Memory.text_told`; a restart of the daemon may tell it once more), also
   when the session could not take it in an earlier round; an ended session is not told, its next main
   session is. A local link (step 1a) is judged and told, never reported. A failure of this step ends only this step.
   For a link with the hub's state the hub decides when the pull request is read for it (step 2, `text_due`); while it
   asks for none, the notice of a broken text is handed again from the last judgement with no read (`_hub_retell`).
   Where the hub names its own judgement that the text keeps the rule (`text_kept`), the round reports no code under
   the hub's mark and reads nothing (`_hub_kept`); where it names the count of the changed files of the head
   (`changed_files`), a judgement made before GitHub counted them reads no count (`_hub_text`).
11. **Served for the outcome round** (ADR-2032, the hub's switch `rounds_from_hub`): a `pull` that names `served_until`
   (the hub's time until which its state may be taken, named only from a current row of the hub's reader) and
   `ended_at` (GitHub's time of a merge the hub's reader keeps, null otherwise) is kept per link (`Memory.served`,
   `_keep_served`), and until the hub's `served_until` the outcome round of this daemon takes it instead of reading
   the pull request at GitHub (`served_outcome`, `agent_runner.contexts.outcomes`): a merge with its time, or an open
   state. The device sets no time of its own: it compares the hub's `served_until` with its clock, and drops an entry
   once that time passed or the hub serves the link's open state no more. A close costs one read as before (a pull
   request may be reopened), and so does every link without it - an older hub, the switch off, a link the hub does not
   cover or whose reader's row is not current.
12. **Covered for the outcome round** (ADR-2032, the hub's switch `pr_outcomes_book`): a `pull` that names `covered`
   is a link whose outcome the hub books itself, and the outcome round reads nothing of it at GitHub
   (`covered_outcome`): a merge is final, a close and the open state count only until the hub's `served_until` (a
   pull request may be reopened, so an outdated close never counts as ended). Its state, GitHub's time of its merge
   or close (`covered_ended_at`), the hub's `served_until` and the merged head and base are kept per link
   (`Memory.covered`, `_keep_covered`) while the newest assignment names `covered`. A `pull` without `covered` (the
   switch off) ends the coverage; a link that assignment names without the hub's state (its reader's state is no
   longer served, so the hub books nothing for it and takes the device's report again) and a link it no longer names
   (the hub's watch no longer asks this device for it, and the hub books its end without this watch's report,
   `agent_hub.tasks.hub_outcomes.unwatched`) end it except for a merge, which is final. The link is then read as
   before, and the outcome round logs why once (`uncovered`, `Memory.uncovered`). An assignment that cannot be asked
   ends no coverage. The outcome round drops the links it no longer works on (`keep_covered_of`). The first assignment
   since the start is signalled (`Memory.assigned`): the outcome round's first pass waits for it, so a start reads no
   link the hub covers before the hub named it.

The rounds of the links run at the same time, at most `PARALLEL` at once. Every failure is logged per link and ends
only that link's round; a hub that cannot be reached ends the round (the
next tick tries again). Nothing is logged with a repository, branch or path.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, cast

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto import context as crypto
from agent_runner.crypto import prnotice
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.github import (
    automerge,
    merge_base,
    ops,
    pull_text,
    pullbatch,
    pulls,
    quota,
    stand_in,
    text_rules,
)
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.guestlink.errors import GuestError
from agent_runner.operations.extensions import CheckFailed
from agent_runner.operations.rules import branch_valid
from agent_runner.orgs.keys import load_scope_key
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.deliver import HOLD_S
from agent_runner.prompts.resume import vm_running
from agent_runner.prompts.wake import wake_aside
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/pr-watch"
ATTRIBUTE = "github_pr_watch"
PAGE = 100
PARALLEL = 8
"""Links whose round runs at the same time (`run_once`): a round of many links waits for GitHub only `PARALLEL` at a
time, so the worst case of one tick is `ceil(links / PARALLEL)` link rounds, not the sum of all."""
HELD = frozenset({"working", "agent_starting", "prompt_delivering"})
"""States in which the guest holds a notice until the agent can take it (step 4)."""
ACTIVE = frozenset({"idle", "suspended"})
"""States in which a session takes a notice between its turns (resumed when suspended, step 4)."""
ENDED = records.FINAL
LINE = speaker.check(speaker.PLATFORM_BRANCH)
"""The sender line of a conflict notice: the platform about the task's branches."""
CAUSE = "branch"
"""The cause of a conflict notice's stored platform prompt (`acting.continuation`)."""
CONFLICT, CLEAN, CHECKING, MERGED, CLOSED = "conflict", "clean", "checking", "merged", "closed"
REASON_PENDING, REASON_UNOPENED, REASON_QUOTA, REASON_NOT_CONNECTED, REASON_GITHUB, REASON_FAILED = (
    "pending",
    "unopened",
    "quota",
    "not_connected",
    "github",
    "failed",
)
REASON_HANDED, REASON_WAITING, REASON_IN_TURN = "handed", "waiting", "in_turn"
"""Why a report did not read the link or did not tell its conflict (step 5, `Found.reason`): what happened this round,
reported as it is; the hub decides what it means (`agent_hub.contexts.watch.DEVICE_REASONS`; its `keeper`, the
branch keeper's turn, comes only from an older runner)."""
SKIPPED = frozenset({"owner_gone", "no_owner", "identity", "repo_not_allowed"})
"""The skips of the round's identity (`stand_in.Skip`) the round reports by their own name; any other is
`REASON_FAILED` (step 5, `_reason_of`)."""
UNASSIGNED, UNSERVED, UNCOVERED = "hub_not_assigned", "hub_not_serving", "hub_not_covering"
"""Why the coverage of a link ended (step 12, `_keep_covered`), logged once by the outcome round: the assignment no
longer names the link, names it without the hub's state, or names it without `covered`."""


@dataclass(frozen=True)
class HubPull:
    """The hub's state of a link's pull request (`pull` of the assignment item, step 2; ADR-1316 P3): derived by the hub
    from its reader's row of ADR-1137 and reported as it is - this device decides none of it and reads none of it at
    GitHub."""

    state: str
    """The link's state as the hub decided it: `clean`, `conflict`, `checking`, `merged` or `closed`."""
    head: str
    head_sha: str
    base: str
    base_sha: str | None
    """The base tip GitHub computed a conflict for (None unless `state` is `conflict`): the conflict's key and row."""
    text_due: bool
    """The hub asks for the title and text to be judged again (step 10)."""
    text_mark: str
    """The hub's mark of its reader's state, named with a judgement made now (`Found.text_mark`)."""
    served_until: datetime | None = None
    """The hub's time until which the outcome round may take this state instead of its own read (step 11,
    `served_outcome`; the hub's switch `rounds_from_hub`, a current row of its reader); None when the hub names none."""
    ended_at: datetime | None = None
    """GitHub's time of the merge the hub's reader keeps; None for any other state or without such a time."""
    covered: bool = False
    """The hub covers the outcome of the link (step 12, the hub's switch `pr_outcomes_book`)."""
    covered_ended_at: datetime | None = None
    """GitHub's time of the merge of a covered link whatever the age of the hub's row, and of its close as the hub names
    it, only from a current row (step 12); None while open or without such a time."""
    text_kept: bool = False
    """The hub judged the title and text itself and they keep the rule (step 10): reported under `text_mark` with no
    read."""
    changed_files: int | None = None
    """The count of the changed files the hub keeps for exactly `head_sha`, None when it names none (step 10)."""

    def as_pull(self) -> dict[str, Any]:
        """The fields of a GitHub answer the round reads of a pull request (`_deliver`)."""
        return {"head": {"ref": self.head, "sha": self.head_sha}, "base": {"ref": self.base}}


HUB_STATES = frozenset({"clean", "conflict", "checking", "merged", "closed"})
MARK_RE = re.compile(r"[0-9a-f]{64}")


def _hub_pull(value: object, repo: str, number: int) -> HubPull | None:
    """The hub's state of the opened link's pull request (`pull` of the item); None when there is none, it names another
    pull request than the link opens to (the hub's join is then not trusted) or a field is out of form - a link the
    hub's reader covers is then `checking` and read nowhere, like one whose item carries no `pull` (step 2)."""
    if not isinstance(value, dict):
        return None
    try:
        named, at = str(value["repo"]), int(value["number"])
        state, head, base, base_sha = value["state"], value["head"], value["base"], value["base_sha"]
        head_sha = ops.text(value["head_sha"], ops.SHA_RE)
        due, mark = value["text_due"], ops.text(value["text_mark"], MARK_RE)
    except (KeyError, TypeError, ValueError, GitHubError):
        return None
    tip = isinstance(base_sha, str) and ops.SHA_RE.fullmatch(base_sha) is not None
    valid = (
        named.lower() == repo.lower()
        and at == number
        and isinstance(state, str)
        and state in HUB_STATES
        and branch_valid(head)
        and branch_valid(base)
        and isinstance(due, bool)
        # the tip of a conflict is its key and its row; no other state names one
        and (tip if state == CONFLICT else base_sha is None)
    )
    if not valid:
        return None
    # a hub with the switch `rounds_from_hub` on names both for a current row; without `served_until` nothing is served
    served_until = _time(value.get("served_until"))
    ended_at = _time(value.get("ended_at")) if served_until is not None and state == MERGED else None
    # a hub with the switch `pr_outcomes_book` on names `covered` (always true) with the end's time (step 12)
    covered = value.get("covered") is True
    covered_at = _time(value.get("covered_ended_at")) if covered and state in (MERGED, CLOSED) else None
    pulled = (str(state), str(head), head_sha, str(base), base_sha, due, mark)
    files = value.get("changed_files")
    return HubPull(
        *pulled,
        served_until,
        ended_at,
        covered=covered,
        covered_ended_at=covered_at,
        text_kept=due and value.get("text_kept") is True,
        changed_files=files if type(files) is int and files >= 0 else None,
    )


@dataclass(frozen=True)
class Link:
    """One assigned link, opened (step 1)."""

    wg_id: str
    epoch: int
    tag: str
    task_id: str
    session_id: str
    repo: str
    number: int
    told_key: str | None
    key: bytes
    """`k_notice` of the link's workgroup epoch (the AEAD key of a sealed notice)."""
    mac: bytes
    """`k_conflict` of the link's workgroup epoch (the HMAC key of the conflict key)."""
    local_only: bool = False
    """A pull request the task works on without a link of its own (step 1a): told to a live session only, never
    reported to the hub."""
    state: str | None = None
    """The state the hub keeps for the link (its last report), None for a local link or one never reported."""
    checked_at: datetime | None = None
    """The hub's time of the report that read `state` (`_clean_since`)."""
    merging: bool = False
    """The assignment item carries `auto_merge`: the hub made the link an auto-merge candidate (step 7)."""
    auto_merge: object = None
    """The item's `auto_merge` as the hub sent it (`automerge.order_of` reads it)."""
    merge_keys: automerge.Keys | None = None
    """`k_head` and `k_facts` of the link's workgroup epoch, for a link that is `merging`."""
    fixing: bool = False
    """The hub's open order "fix merge conflicts" is for this link's pull request (it is in the item's
    `auto_fix.fixing`, `_fixing`), so its conflict gets no notice of the watch or a relay (step 9)."""
    core: bool = False
    """The link's workgroup belongs to the core organization (`core` of the item): the report names its pull request in
    the clear when the hub lists the repository (`Memory.core_repos`, step 5)."""
    hub: HubPull | None = None
    """The hub's state of the link's pull request (step 2), None while it serves none."""
    remind: datetime | None = None
    """The hub orders the session told this conflict again (step 4a): its time of the last prompt, else None."""
    guarded: bool = False
    """The hub gave a session of the task a prompt of the present conflict itself (step 4)."""

    @property
    def candidate_key(self) -> tuple[str, str, int]:
        return (self.session_id, self.repo.lower(), self.number)

    @property
    def report_key(self) -> tuple[str, int, str]:
        return (self.wg_id, self.epoch, self.tag)


@dataclass
class Found:
    """What a round read of one link (step 2)."""

    state: str
    conflict_key: str | None = None
    told: bool = False
    """The session's agent took the notice of the current conflict (`_accepted`)."""
    handed: bool = False
    """The notice was handed to the session and waits for its agent: never handed again (step 4)."""
    notice: str | None = None
    base_sha: str = ""
    """The base tip of a conflict (its row)."""
    text: str | None = None
    """The text of the conflict row's notice (`_notice`): `relayed` hands it under the row's prompt ID, so one ID
    carries one text."""
    reason: str | None = None
    """Why the round did not read the link (`checking`) or did not tell its conflict (`conflict`), reported with it
    (step 5; the hub's `DEVICE_REASONS`): what happened, never a choice of the device."""
    text_codes: list[str] | None = None
    """The codes of the rules the pull request's title and text break (step 9, empty: they keep it), None when the
    round did not judge them."""
    text_mark: str | None = None
    """The hub's `text_mark` the round judged the title and text under because the hub asked for it (step 10), reported
    with the item's `pull`; None otherwise."""


@dataclass
class Memory:
    """What the rounds of this daemon keep between ticks."""

    own_forks: dict[tuple[str, str, int], str] = field(default_factory=dict)
    """Candidate key -> the fork of a pull request the task opened from its identity's fork (`FORK_CANDIDATES`): such
    a pull request the task moved into the repository is told nothing (`moved`)."""
    sealed: dict[tuple[str, str, int], tuple[tuple[str, str | None, datetime], str]] = field(default_factory=dict)
    """Candidate key -> ((conflict key, acting person, time of the conflict row), the sealed notice) of an ended
    session's conflict (`_deliver`): sealed once per conflict, row and person, reported again as it is."""
    clean_at: dict[tuple[str, str, int], datetime] = field(default_factory=dict)
    """Candidate key -> when a round last read the pull request `clean` (`_clean_since`): a row of a conflict made
    before that is one that ended, so a conflict now is new, also on a head the session was told before
    (`_conflict_row`); a row made after it is the current conflict, whoever handed it."""
    links: dict[tuple[str, str, int], Link] = field(default_factory=dict)
    """Candidate key -> the link as the newest assignment named it, for the hand-over of an order, which runs beside
    the rounds (`claim_order`)."""
    standing: dict[str, list[tuple[Link, str]]] = field(default_factory=dict)
    """Session -> the links of this round whose conflict the hub orders told again (step 4a, `remind`), each with the
    base tip of its conflict's row."""
    remind_text: str | None = None
    """The hub's text of that prompt (`remind_text` of the newest assignment), None when it named none."""
    pull_heads: bool = False
    """The hub takes the head of a pull request a report names (`pull_heads` of the newest assignment, step 5)."""
    round_at: datetime | None = None
    """When the present round began, before it asked for its assignment (`_clean`)."""
    texts: dict[tuple[str, str, int], tuple[str, list[text_rules.Broken] | None, datetime]] = field(
        default_factory=dict
    )
    """Candidate key -> (the text key: head, base branch, the rule's content, title, text and author's kind; the broken
    rules, None in a repository that states no rule; when this daemon judged it) of the pull request's title and text
    (step 9): judged again only when the key changes."""
    text_told: dict[tuple[str, str, int], str] = field(default_factory=dict)
    """Candidate key -> the pull request's own text key and the codes whose notice was handed to the session (step 9):
    told once per text and verdict."""
    rules: dict[tuple[str, str, str], tuple[str, asyncio.Future[tuple[Any, str]]]] = field(default_factory=dict)
    """(repository in lower case, base branch, the client's `cache_key`) -> (the base's tip, the read of its rule and
    digest) (`_rule_of`): one read per base, tip and identity for all its pull requests; only the newest tip per key is
    kept, and only for the keys a round of the last tick asked for (`rules_asked`, `_prune_rules`), so it never grows
    with the bases the daemon ever watched."""
    rules_asked: set[tuple[str, str, str]] = field(default_factory=set)
    """The keys of `rules` the rounds of the current tick asked for (`_rule_of`)."""
    tells: dict[tuple[str, int, str], list[tuple[str, str, str, str]]] = field(default_factory=dict)
    """Report key -> the (session, prompt ID, text, mark) of each notice of auto-merge the session did not take yet,
    in the order the hub told them (step 7, `_told`): handed again after the next report while the link is assigned,
    the oldest first, and never replaced by a newer one."""
    core_repos: frozenset[str] | None = None
    """The core repositories (`owner/name`, lower case) of the last assignment (`core_repos`), whose pull request a
    report names in the clear (step 5); None from a hub that sends none (an older hub, which takes no `pull`)."""
    text_own: dict[tuple[str, str, int], str] = field(default_factory=dict)
    """Candidate key -> the pull request's own text key of the last judgement of a link with the hub's state (step 10):
    the notice of a broken text is handed again from it while the hub asks for no new judgement - the hub decides when
    the text is read (`HubPull.text_due`), this only re-hands what was judged."""
    served: dict[tuple[str, int, str], tuple[str, datetime | None, datetime]] = field(default_factory=dict)
    """Report key -> (the hub's state, GitHub's time of its end, the hub's `served_until`) of every link whose `pull`
    names `served_until` (step 11, `_keep_served`): what the outcome round takes instead of its own read until then
    (`served_outcome`)."""
    covered: dict[tuple[str, int, str], Covered] = field(default_factory=dict)
    """Report key -> what the hub named of a link whose outcome it covers (step 12, `_keep_covered`), kept while the
    newest assignment names it covered (a merge also after that) and the outcome round works on it
    (`keep_covered_of`)."""
    uncovered: dict[tuple[str, int, str], str] = field(default_factory=dict)
    """Report key -> why the coverage of a link ended (step 12, `UNASSIGNED`, `UNSERVED`, `UNCOVERED`), until the
    outcome round logged it (`uncovered`)."""
    assigned: asyncio.Event = field(default_factory=asyncio.Event)
    """Set by the first assignment since the start (step 12): the outcome round's first pass waits for it."""


@dataclass(frozen=True)
class Covered:
    """A link whose outcome the hub covers, as its newest assignment named it (step 12)."""

    state: str
    ended_at: datetime | None
    """GitHub's time of the merge or close (`covered_ended_at`), None while open, without such a time or while the
    hub serves nothing of the link (a merge excepted, which is final)."""
    served_until: datetime | None
    """The hub's time until which the open state and a close may be taken (`covered_outcome`; a merge counts whatever
    it says); None while it names none."""
    head_sha: str
    base: str


def memory(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if not isinstance(found, Memory):
        found = Memory()
        setattr(context, ATTRIBUTE, found)
    return found


def _line(env: Any, text: str) -> None:
    env.log(f"runner.github watch {text}")


@dataclass(frozen=True)
class Candidate:
    """A watched pull request of one session (step 3): the key of its conflict rows and notices."""

    session_id: str
    repo: str
    number: int

    def key(self) -> tuple[str, str, int]:
        return (self.session_id, self.repo.lower(), self.number)


def prompt_id(item: Candidate, base_sha: str, created_at: datetime) -> str:
    """The stable ID of the notice of one conflict row (step 4): the branch keeper's formula, so a row an older
    runner's keeper or watch handed keeps its ID over the upgrade."""
    seed = hashlib.sha256(f"branch:{item.session_id}:{item.repo.lower()}:{item.number}:{base_sha}".encode()).digest()
    return uuid7(int(created_at.timestamp() * 1000), seed[:10])


FORK_CANDIDATES = (
    "SELECT DISTINCT ON (m.id, lower(o.params->>'repo'), (o.result->>'number')::int) m.id::text, o.params->>'repo',"
    " (o.result->>'number')::int, o.result->>'fork' FROM runner.operation o JOIN LATERAL (SELECT s.id FROM"
    " runner.session s WHERE s.task_id = o.task_id AND s.depth = 0 AND s.ended_at IS NULL ORDER BY s.created_at DESC,"
    " s.id DESC LIMIT 1) m ON true WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded'"
    " AND jsonb_typeof(o.result->'number') = 'number' AND jsonb_typeof(o.result->'fork') = 'string'"
    " ORDER BY m.id, lower(o.params->>'repo'), (o.result->>'number')::int, o.created_at DESC"
)
"""The pull requests a task opened from its identity's fork (`fork` in the result, HOT-33), with the task's newest
live main session and the fork's name (`own_forks`)."""
MOVED = (
    "SELECT EXISTS (SELECT 1 FROM runner.operation o JOIN runner.session s ON s.task_id = o.task_id WHERE s.id = %s"
    " AND o.type = 'github.create_branch' AND o.state = 'succeeded' AND lower(o.params->>'repo') = %s"
    " AND NOT o.result ? 'fork' AND o.result->>'sha' = %s)"
)


async def moved(env: SessionEnv, item: Candidate, head_sha: str) -> bool:
    """Whether the session's task moved the pull request from a fork into the repository, as the notice of a fork's
    conflict asked before the fork's own branch took the merge commit: a succeeded `github.create_branch` of the task
    on this device in the repository itself (its result names no fork) at the pull request's head commit. The old pull
    request stays open until a person closes it; its conflict is the new pull request's then and is never told for it
    again, which would ask for the move once more on every new base tip (review 2 of c92f3ca0). A head that moved on
    since is a pull request the task works on again."""
    async with env.transaction() as conn:
        cur = await conn.execute(MOVED, (item.session_id, item.repo.lower(), head_sha))
        row = await cur.fetchone()
    return bool(row and row[0])


# -- step 1: the assignment ------------------------------------------------------------------------------------------


async def _workgroup_key(env: SessionEnv, wg_id: str, epoch: int) -> bytes | None:
    async with env.transaction() as conn:
        return await load_scope_key(conn, env.storage_key, "wg", wg_id, epoch)


async def _open(env: SessionEnv, item: dict[str, Any]) -> Link | None:
    """The opened link of an assignment item, None when this device cannot open it or does not hold its session."""
    try:
        wg_id, epoch, tag, task = str(item["wg_id"]), int(item["epoch"]), str(item["tag"]), str(item["task_id"])
        session, origin, sealed = str(item["session_id"]), str(item["origin"]), item["sealed"]
        workgroup_key = await _workgroup_key(env, wg_id, epoch)
        if workgroup_key is None:
            return None
        repo, number = crypto.open_pr_link(
            crypto.pr_link_body_key(workgroup_key),
            crypto.pr_link_key(workgroup_key),
            wg_id=wg_id,
            epoch=epoch,
            tag=tag,
            task_id=task,
            origin=origin,
            sealed=sealed,
        )
    except (CryptoError, KeyError, TypeError, ValueError):
        return None
    async with env.transaction() as conn:
        local = await records.get(conn, session)
    if local is None or local.task_id != task or local.depth != 0:
        return None
    told, kept_state = item.get("told_key"), item.get("state")
    merging = "auto_merge" in item
    return Link(
        wg_id,
        epoch,
        tag,
        task,
        session,
        repo,
        number,
        told if isinstance(told, str) else None,
        prnotice.notice_key(workgroup_key),
        prnotice.conflict_mac_key(workgroup_key),
        state=kept_state if isinstance(kept_state, str) else None,
        checked_at=_time(item.get("checked_at")),
        merging=merging,
        auto_merge=item.get("auto_merge"),
        merge_keys=automerge.keys_of(workgroup_key) if merging else None,
        fixing=(repo.lower(), number) in _fixing(item),
        core=item.get("core") is True,
        hub=_hub_pull(item.get("pull"), repo, number),
        remind=_time(item.get("remind")),
        guarded=item.get("guarded") is True,
    )


def _fixing(item: dict[str, Any]) -> frozenset[tuple[str, int]]:
    """The pull requests of the item's `auto_fix.fixing` (`<owner>/<name>#<number>`, the repository in lower case):
    those the open orders of the link's watching task fix (step 9); an entry of another form names none."""
    named = _field(item.get("auto_fix"), "fixing")
    found: set[tuple[str, int]] = set()
    for entry in named if isinstance(named, list) else []:
        repo, mark, number = entry.rpartition("#") if isinstance(entry, str) else ("", "", "")
        if mark and "/" in repo and number.isascii() and number.isdigit() and int(number) > 0:
            found.add((repo.lower(), int(number)))
    return frozenset(found)


def _time(value: object) -> datetime | None:
    """A time of the hub (`…Z`), None when there is none or it does not parse."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


LOCAL = (
    "SELECT DISTINCT ON (s.id, lower(o.params->>'repo'), (o.params->>'number')::int) s.id::text, s.task_id::text,"
    " s.wg_id::text, o.params->>'repo', (o.params->>'number')::int FROM runner.operation o JOIN LATERAL (SELECT n.id,"
    " n.task_id, n.wg_id, n.state FROM runner.session n WHERE n.task_id = o.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1) s ON true WHERE o.type = 'github.merge_base'"
    " AND o.state = 'succeeded' AND jsonb_typeof(o.params->'repo') = 'string'"
    " AND jsonb_typeof(o.params->'number') = 'number' AND s.state <> ALL(%s)"
    " AND concat_ws(' ', o.task_id::text, lower(o.params->>'repo'), (o.params->>'number')::int) <> ALL(%s)"
    " AND NOT EXISTS (SELECT 1 FROM runner.operation c WHERE c.task_id = o.task_id"
    " AND c.type = 'github.create_pull_request' AND c.state = 'succeeded'"
    " AND lower(c.params->>'repo') = lower(o.params->>'repo') AND jsonb_typeof(c.result->'number') = 'number'"
    " AND (c.result->>'number')::int = (o.params->>'number')::int)"
    " ORDER BY s.id DESC, lower(o.params->>'repo'), (o.params->>'number')::int, o.created_at DESC LIMIT %s"
)
"""Step 1a: the pull requests a task on this device brought its base into with `github.merge_base` (any of its
sessions; the platform instruction "fix merge conflicts" and every continuation of another task's pull request do),
while the task's newest main session is live - one per that session and pull request, without the pull requests the
hub assigns to the task and those the task opened itself (a link of the task watches them; one the hub does not assign
this time - more than `ASSIGNED_MAX`, a link the device cannot open - waits for its link), newest session first: the
bound `LOCAL_MAX` never holds back a newer session's pull request for an older one's or for an assigned one."""
LOCAL_MAX = 200


async def local_links(env: SessionEnv, assigned: list[Link]) -> list[Link]:
    """Step 1a: the pull requests of `LOCAL` the hub does not assign (they belong to another task's link or to none),
    with a tag under the workgroup's newest epoch this device holds; the query leaves the assigned ones out before its
    bound."""
    known = sorted({f"{link.task_id.lower()} {link.repo.lower()} {link.number}" for link in assigned})
    async with env.transaction() as conn:
        cur = await conn.execute(LOCAL, (list(ENDED), known, LOCAL_MAX))
        rows = await cur.fetchall()
    found: list[Link] = []
    for session, task, wg_id, repo, number in rows:
        async with env.transaction() as conn:
            cur = await conn.execute(
                "SELECT max(epoch) FROM runner.scope_key WHERE scope = 'wg' AND scope_id = %s", (wg_id,)
            )
            epoch = (await cur.fetchone() or (None,))[0]
        workgroup_key = None if epoch is None else await _workgroup_key(env, str(wg_id), int(epoch))
        if epoch is None or workgroup_key is None:
            continue
        try:
            tag = crypto.pr_link_tag(crypto.pr_link_key(workgroup_key), repo, number)
        except CryptoError:
            continue
        found.append(
            Link(
                str(wg_id),
                int(epoch),
                tag,
                str(task),
                str(session),
                str(repo),
                int(number),
                None,
                prnotice.notice_key(workgroup_key),
                prnotice.conflict_mac_key(workgroup_key),
                local_only=True,
            )
        )
    return found


async def assignment(deliverer: Any) -> tuple[list[Link], list[dict[str, Any]], list[dict[str, Any]]] | None:
    """Step 1: the opened links, the relayed notices and the assigned items this device could not open; None while the
    hub cannot be asked."""
    env: SessionEnv = deliverer.env
    sync = runtime(env.context)
    if sync is None:
        return None
    try:
        answer = await sync.client.request("GET", TARGET)
    except (HubRefusal, HubTransportError) as failed:
        _line(env, f"assignment_failed error={type(failed).__name__}")
        return None
    items = answer.get("items") if isinstance(answer, dict) else None
    notices = answer.get("notices") if isinstance(answer, dict) else None
    core = answer.get("core_repos") if isinstance(answer, dict) else None
    # an older hub sends no `core_repos` and refuses a report's `pull`: nothing is named to it then (step 5)
    memory(env.context).core_repos = (
        frozenset(name.lower() for name in core if isinstance(name, str)) if isinstance(core, list) else None
    )
    # an older hub names no `pull_heads` and refuses the head in a report's `pull`
    memory(env.context).pull_heads = isinstance(answer, dict) and answer.get("pull_heads") is True
    text = answer.get("remind_text") if isinstance(answer, dict) else None
    memory(env.context).remind_text = text if isinstance(text, str) and text.count(PULLS) == 1 else None
    links: list[Link] = []
    unopened: list[dict[str, Any]] = []
    for item in [item for item in (items if isinstance(items, list) else []) if isinstance(item, dict)]:
        link = await _open(env, item)
        if link is None:
            unopened.append(item)
        else:
            links.append(link)
    relayed_ = [item for item in (notices if isinstance(notices, list) else []) if isinstance(item, dict)]
    return links, relayed_, unopened


# -- step 4: handing a notice over -----------------------------------------------------------------------------------


async def _waits(deliverer: Any, session_id: str) -> bool:
    """A prompt of a person comes first: one waits for the session - wanted by the deliverer, routed to it, or stored
    for its task and not routed yet (its routing follows within `HOLD_S`) -, or the session is no longer live on this
    device in `ACTIVE` or `HELD`."""
    env: SessionEnv = deliverer.env
    if session_id in deliverer.wanted:
        return True
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        rows = [] if session is None else await queue.open_rows(conn, session_id)
        coming = session is not None and await queue.unrouted_recent(conn, session.task_id, HOLD_S)
    return session is None or session.state not in ACTIVE | HELD or bool(rows) or coming


async def _ready(deliverer: Any, session_id: str) -> bool:
    """The session may take a notice now (`_hand`): live on this device in `ACTIVE` or `HELD`, no pause holding it, no
    continuation of a turn the model provider refused still due (`queue.continuation_due`), no prompt of a person
    waiting for it (`_waits`: that one comes first), and resumed when it was suspended - `_waits` then holds the notice
    back until the resumed agent is ready and the session `idle` (`prompts.wake.wake_aside`)."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        refused = await queue.continuation_due(conn, session_id)
    if session is None or refused or credit.deferred(env, session) or await _waits(deliverer, session_id):
        return False
    # the resume (a VM start) runs without the session's lock: an instruction never waits for it
    return session.state != "suspended" or await wake_aside(deliverer, session)


async def _hand(
    deliverer: Any,
    session_id: str,
    prompt_id: str,
    text: str,
    actor: str | None,
    *,
    claim: Callable[[], Awaitable[bool]] | None = None,
) -> bool:
    """Hand a notice to a live session of this device (step 4): an `idle` one (a `suspended` one is resumed for it and
    takes it once `idle`, in a later round), or one in `HELD`, whose guest holds it until the agent can take it. False
    when it must wait for a later round: the session was only resumed now, a prompt of a person waits - also one that
    arrived while the session was resumed (checked again before and inside the lock) -, a pause holds the session, the
    deliverer's lock is taken, the guest refused, or `claim`, asked last under the lock, says that the notice is no
    longer to be handed (`_hand_claimed`)."""
    env: SessionEnv = deliverer.env
    if not await _ready(deliverer, session_id) or (lock := deliverer.lock(session_id)).locked():
        return False
    # a prompt that arrived while `_ready` resumed the session comes first; the lock and the deliverer's wish are read
    # again with no await before the acquire: a delivery that took or queued for the lock meanwhile comes first
    if await _waits(deliverer, session_id) or lock.locked() or session_id in deliverer.wanted:
        return False
    try:
        async with lock:
            if await _waits(deliverer, session_id):
                return False
            async with env.transaction() as conn:
                current = await records.get(conn, session_id)
            row = None if current is None else await vm_running(env, current)
            if row is None or (claim is not None and not await claim()):
                return False
            async with env.transaction() as conn:
                # the person the notice is attributed to only while that person still writes in the workgroup;
                # otherwise the notice still arrives and its audit names nobody (ADR-636)
                acts = await acting.still_acting(env.context, conn, session_id, actor)
                await acting.continuation(conn, session_id=session_id, prompt_id=prompt_id, actor_id=acts, cause=CAUSE)
            async with await env.client(row) as guest:
                await speaker.register(
                    env, guest, vm_id=row.id, session_id=session_id, prompt_id=prompt_id, text=text, line=LINE
                )
    except (GuestError, RunnerError) as exc:
        _line(env, f"notice_failed session_id={session_id} code={exc.code}")
        return False
    return True


# -- steps 2 and 3: one link -----------------------------------------------------------------------------------------


def _mergeable(found: dict[str, Any]) -> str:
    """GitHub's answer as a state (step 2a): `mergeable` false a conflict (which `_confirmed` confirms on the current
    base tip), null `checking` - also with the `mergeable_state` `dirty` of an earlier computation, which is no conflict
    on the current base (c92f3ca0) -, else `clean`."""
    if found.get("mergeable") is False:
        return CONFLICT
    return CHECKING if found.get("mergeable") is None else CLEAN


UNCONFIRMED_ATTRIBUTE = "_watch_unconfirmed"


MOVING_READS = 3
"""The reports in a row that confirm a new conflict while the base moves between them (`_confirmed`)."""


def _unconfirmed(context: Any) -> dict[tuple[str, str, int], tuple[str, str, int]]:
    """Candidate key -> (base tip, head, the reports in a row) of the last round in which GitHub reported a new conflict
    not confirmed yet (`_confirmed`); one entry per pull request, kept only for the links of the current tick
    (`run_once`)."""
    found: dict[tuple[str, str, int], tuple[str, str, int]] | None = getattr(context, UNCONFIRMED_ATTRIBUTE, None)
    if found is None:
        found = {}
        setattr(context, UNCONFIRMED_ATTRIBUTE, found)
    return found


def _confirmed(context: Any, item: Candidate, base_sha: str, head_sha: str) -> bool:
    """A new conflict of a link read at GitHub (step 2a) is one once GitHub reported it for the same head in rounds of
    the watch in a row (a clean read, `_github_round`, and another head forget the ones before): in two while the base
    stands still, in `MOVING_READS` while it moves between them. A round in between that finds GitHub still computing
    reports nothing about the conflict: it counts as no report and forgets none, else a base that moves in every round
    would hold the conflict back for good whenever GitHub computes long. GitHub keeps `mergeable` of an
    older base tip until it recomputed, which each read makes it do. So the second report on one tip was computed for
    that tip, while a second report on a new tip may still be the answer for the tip before, which the new one may have
    resolved (c92f3ca0): the round reports `checking`. The third one was computed for the tip of the second or a later
    one, so a base that moves in every round never holds the conflict back for good. A conflict the hub names (step 2)
    needs no such confirmation: its reader keeps the merge state only for the head and base it was computed for
    (ADR-1137)."""
    unconfirmed = _unconfirmed(context)
    base, head, reads = unconfirmed.pop(item.key(), ("", "", 0))
    reads = reads + 1 if head == head_sha else 1
    if reads > 1 and (base == base_sha or reads >= MOVING_READS):
        return True
    unconfirmed[item.key()] = (base_sha, head_sha, reads)
    return False


@dataclass(frozen=True)
class Row:
    """The row of a session's conflict of one pull request (step 3): which conflict it is and what told it."""

    base_sha: str
    """The base tip the conflict was first read on: a name of the row, its prompt ID and its text, nothing more. Later
    tips of the base keep it."""
    head_sha: str
    created_at: datetime
    notified_at: datetime | None
    """When the session was handed the prompt of the conflict, the notice or the hub's order; None while nothing told
    it."""
    order_prompt: str | None
    """The platform prompt of the hub's order that told it (`claim_order`); None for the watch's own notice."""

    def prompt(self, item: Candidate) -> str:
        """The platform prompt that tells the conflict: the hub's order, else the watch's notice."""
        return self.order_prompt or prompt_id(item, self.base_sha, self.created_at)


ROW_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('conflict:' || %s || ':' || %s || ':' || %s, 0))"
"""The turn of one session's conflict of one pull request: the watch and the hand-over of the hub's orders
(`github.autofix`) run side by side, and each reads the row and writes it under this lock."""
ROW_WHERE = "session_id = %s AND repo = %s AND number = %s AND base_sha = %s"
STANDING = (
    "SELECT base_sha, head_sha, created_at, notified_at, order_prompt_id::text FROM runner.branch_keeper"
    " WHERE session_id = %s AND repo = %s AND number = %s AND outcome = 'conflict'"
    " AND (%s::timestamptz IS NULL OR created_at >= %s::timestamptz)"
    " ORDER BY head_sha = %s DESC, notified_at IS NOT NULL DESC, created_at DESC, base_sha LIMIT 1"
)
"""The session's row of the pull request's conflict since its last clean read, whatever its base tip: the one of the
given head first, and of several (an older runner wrote one per base tip) one that was told."""
WRITE_ROW = (
    "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome, conflicts)"
    " VALUES (%s, %s, %s, %s, %s, 'conflict', '[]') ON CONFLICT (session_id, repo, number, base_sha) DO UPDATE SET"
    " head_sha = EXCLUDED.head_sha, outcome = 'conflict', merge_sha = NULL, conflicts = '[]', created_at = now(),"
    " notified_at = NULL, order_prompt_id = NULL, reminder_prompt_id = NULL, reminder_at = NULL,"
    " reminder_handed_at = NULL"
)
SETTLE_ROWS = (
    "UPDATE runner.branch_keeper SET outcome = 'stale' WHERE session_id = %s AND repo = %s AND number = %s"
    " AND outcome = 'conflict' AND created_at < %s"
)
"""A clean read at that time ended the conflicts of these rows: one that comes back is new, also after a restart of the
daemon."""


async def _standing(conn: Any, item: Candidate, head_sha: str, clean_since: datetime | None) -> Row | None:
    cur = await conn.execute(STANDING, (*item.key(), clean_since, clean_since, head_sha))
    found = await cur.fetchone()
    return None if found is None else Row(*found)


async def _lock_row(conn: Any, item: Candidate) -> None:
    session, repo, number = item.key()
    await conn.execute(ROW_LOCK, (session, repo, str(number)))


async def _clean(env: SessionEnv, item: Candidate) -> None:
    """The pull request was read `clean`: the time is kept (`Memory.clean_at`) and its conflicts end (`SETTLE_ROWS`).
    The time is the start of the round: the hub's state is the one of the assignment, and an order the session was
    handed since is for a conflict this round did not see."""
    kept = memory(env.context)
    read_at = kept.clean_at[item.key()] = kept.round_at or datetime.now(UTC)
    async with env.transaction() as conn:
        await _lock_row(conn, item)
        await conn.execute(SETTLE_ROWS, (*item.key(), read_at))


async def _write_row(conn: Any, item: Candidate, base_sha: str, head_sha: str, clean_since: datetime | None) -> None:
    """The row of a new conflict. A clean read only the hub kept (`_clean_since`) ends the rows before it here, so none
    of them stands for the new conflict."""
    if clean_since is not None:
        await conn.execute(SETTLE_ROWS, (*item.key(), clean_since))
    await conn.execute(WRITE_ROW, (*item.key(), base_sha, head_sha))


async def _conflict_row(
    env: SessionEnv,
    item: Candidate,
    base_sha: str,
    head_sha: str,
    *,
    confirm: bool = False,
    clean_since: datetime | None = None,
    in_turn: bool = False,
) -> Row | None:
    """Step 3: the row of the conflict of this head, written when the conflict is new; None while a new conflict of a
    link read at GitHub is not confirmed yet (`confirm`, `_confirmed`). A conflict is the same one while its head and no
    clean read (`clean_since`) ended it, whatever the base tip: the row it has stays, with its prompt ID and text. A new
    head is a new conflict once the one before was told, else only the row's head moves (`_untaken`): one prompt waits,
    never two. While the session is in a turn (`in_turn`) the row of the head it was told of is answered as it is, and
    the new head waits for the turn's end (`_deliver`)."""
    async with env.transaction() as conn:
        await _lock_row(conn, item)
        row = await _standing(conn, item, head_sha, clean_since)
        if row is not None and row.head_sha != head_sha:
            if await _untaken(conn, item, row):
                await conn.execute(
                    f"UPDATE runner.branch_keeper SET head_sha = %s WHERE {ROW_WHERE}",
                    (head_sha, *item.key(), row.base_sha),
                )
                return replace(row, head_sha=head_sha)
            if not in_turn:
                row = None
        if row is not None:
            return row
        if confirm and not _confirmed(env.context, item, base_sha, head_sha):
            return None
        await _write_row(conn, item, base_sha, head_sha, clean_since)
        return await _standing(conn, item, head_sha, None)


async def claim_order(env: SessionEnv, session: LocalSession, conflict: tuple[str, int, str, str], prompt: str) -> bool:
    """The hub's order with the platform prompt `prompt` is about to be handed to the session for the conflict
    `(repo, number, head, base tip)` (`github.autofix`): it takes the conflict's row, so the watch tells the same
    conflict no more, also after the order's turn and after a restart. False when a notice of the watch told the session
    this conflict already, or was handed and may still be taken (`_lost`): then the order is not handed. A clean read
    only the hub kept counts as in a round (`_clean_since`), so after a restart a conflict that returned on the same
    head is no told one. The row the order takes counts from now on, also one that stood before: the clean read of a
    round that began before the order ends neither (`_clean`)."""
    repo, number, head_sha, base_sha = conflict
    item, kept = Candidate(session.id, repo, number), memory(env.context)
    link = kept.links.get(item.key())
    clean_since = kept.clean_at.get(item.key()) if link is None else _clean_since(kept, link)
    async with env.transaction() as conn:
        await _lock_row(conn, item)
        row = await _standing(conn, item, head_sha, clean_since)
        if row is not None and row.head_sha != head_sha:
            row = None
        other = row is not None and row.prompt(item) != prompt
        # asked of the prompt itself: a notice the agent took after its row was made untold again (`_lost`) told it too
        if row is not None and other and (await _took(conn, session.id, row.prompt(item)) or not _gone(session, row)):
            return False
        if row is None:
            await _write_row(conn, item, base_sha, head_sha, clean_since)
        await conn.execute(
            "UPDATE runner.branch_keeper SET order_prompt_id = %s, notified_at = now(), created_at = now()"
            f" WHERE {ROW_WHERE}",
            (prompt, *item.key(), base_sha if row is None else row.base_sha),
        )
    return True


async def release_order(env: SessionEnv, session_id: str, prompt: str) -> None:
    """The order's hand-over failed (`claim_order`): its conflict is untold again."""
    async with env.transaction() as conn:
        await conn.execute(
            "UPDATE runner.branch_keeper SET order_prompt_id = NULL, notified_at = NULL"
            " WHERE session_id = %s AND order_prompt_id = %s",
            (session_id, prompt),
        )


async def _actor(env: SessionEnv, session_id: str) -> str | None:
    """The person of the session's last turn while that person still writes in the session's workgroup
    (`acting.still_acting`), for the attribution of a notice only (step 4, ADR-636); None otherwise, and None for a
    typed turn (`acting.typed_turn`): its person is the attached writer, a guess, which a notice the watch hands or
    seals for the hub never names - its turn would not be typed, so the guess would be named as a co-author and passed
    on (ADR-636 point 5); such a notice is attributed to nobody and acts for the task owner."""
    async with env.transaction() as conn:
        if await acting.typed_turn(conn, session_id):
            return None
        return await acting.still_acting(env.context, conn, session_id, await acting.turn_actor(conn, session_id))


NOTICE = (
    "{base} no longer merges without conflicts into the branch {branch} of pull request #{number} ({repo}): it"
    " conflicts with {base} at {tip}. If this task still works on the pull request, fix them now, as part of your"
    " work, with a signed merge commit of {base} into the pull request's branch (for a pull request from a fork, its"
    " branch in the fork), never with a rebase or a forced push: github.merge_base (it names the conflicting files),"
    " resolve, github.commit with merge: true, github.push. Then run the checks your repository's rules require for"
    " the new head, and go on with your work; never wait for {base} to stop moving."
)
"""The notice of a conflict (step 4). It names no files and no fork: `github.merge_base` names the files, and the same
signed merge commit fixes a pull request from a fork (the platform merges into the task's own fork branch), as the
hub's order "fix merge conflicts" asks (ADR-1088)."""


def _notice(item: Candidate, *, branch: str, base_ref: str, base_sha: str) -> str:
    """The text of the notice of a conflict row, on one line (`speaker.inline`, ADR-083 section 1: the branch names are
    repository data): it depends only on what the row's prompt ID binds - the pull request and the base tip - and on
    the pull request's branch and base, so one prompt ID carries one text whichever round hands it (`id_conflict`)."""
    text = NOTICE.format(base=base_ref, branch=branch, number=item.number, repo=item.repo, tip=base_sha[:12])
    return speaker.inline(text)


def _sealed(env: SessionEnv, link: Link, *, actor: str | None, conflict: str, text: str, created: datetime) -> str:
    """The notice of an ended session's conflict row sealed for the hub (`prnotice.seal_notice`), sealed once per
    conflict, row and person: while the hub starts no session for it (a person's stop, a task HOT-51 gave up on) every
    tick reports the same sealed notice again (`Memory.sealed`)."""
    sealed = memory(env.context).sealed
    kept = sealed.get(link.candidate_key)
    state = (conflict, actor, created)
    if kept is None or kept[0] != state:
        body = prnotice.seal_notice(
            link.key,
            wg_id=link.wg_id,
            epoch=link.epoch,
            tag=link.tag,
            task_id=link.task_id,
            actor=actor,
            conflict=conflict,
            text=text,
        )
        kept = (state, body)
        sealed[link.candidate_key] = kept
    return kept[1]


async def _acting(env: SessionEnv, session_id: str, relay_actor: str | None) -> str | None:
    """The person a notice of this round is attributed to (the audit only, ADR-636): the person of the session's last
    turn who still writes in the workgroup (`_actor`), else the person sealed into a notice the hub relays for the
    link (a session the hub started has no turn of its own yet, step 6), re-checked; None when neither does."""
    actor = await _actor(env, session_id)
    if actor is not None or relay_actor is None:
        return actor
    async with env.transaction() as conn:
        return await acting.still_acting(env.context, conn, session_id, relay_actor)


ACCEPTED = (
    "SELECT EXISTS (SELECT 1 FROM runner.platform_prompt WHERE session_id = %s AND prompt_id = %s"
    " AND accepted_at IS NOT NULL)"
)
REHAND_S = 600
"""How long a notice handed to an idle or suspended session may stay untaken before it is handed again (step 4): the
guest withdraws a held prompt it could not deliver (a pause that suspended the session, a start that took too long) and
never brings it back itself; an idle session takes a notice within seconds."""


async def _took(conn: Any, session_id: str, prompt_id: str) -> bool:
    cur = await conn.execute(ACCEPTED, (session_id, prompt_id))
    row = await cur.fetchone()
    return bool(row and row[0])


async def _untaken(conn: Any, item: Candidate, row: Row) -> bool:
    """Nobody was told the conflict of the row yet: nothing told it, or its prompt waits for the session's agent. A row
    marked told that never got a prompt is one the hub kept as told (`_deliver`): told, and nothing of it waits."""
    cur = await conn.execute(
        "SELECT accepted_at IS NULL FROM runner.platform_prompt WHERE session_id = %s AND prompt_id = %s",
        (item.session_id, row.prompt(item)),
    )
    prompt = await cur.fetchone()
    if prompt is not None:
        return bool(prompt[0])
    return row.notified_at is None or row.order_prompt is not None


async def _accepted(env: SessionEnv, session_id: str, prompt_id: str) -> bool:
    """The session's agent took the prompt of a row (`acting.prompt_accepted` marks its platform prompt): one prompt ID
    per row, `Row.prompt`, for the round's own and the relayed notice alike, or the one of the hub's order."""
    async with env.transaction() as conn:
        return await _took(conn, session_id, prompt_id)


def _gone(session: LocalSession, row: Row) -> bool:
    """`_lost` of the row's prompt; a row nothing told has none to lose."""
    return row.notified_at is None or _lost(session, row.notified_at)


def _lost(session: LocalSession, notified_at: datetime) -> bool:
    """A notice handed to the session that its agent will not take any more: the session ended (the guest's hold went
    with it), or it is idle or suspended and the notice is older than `REHAND_S` (the guest withdrew it)."""
    if session.state in ENDED:
        return True
    return session.state in ACTIVE and (datetime.now(UTC) - notified_at).total_seconds() > REHAND_S


async def _ordered(env: SessionEnv, item: Candidate, head_sha: str, found: Found, clean_since: datetime | None) -> None:
    """A conflict the hub's open order is for (step 9): nothing of the watch tells it. It is told once the session's
    agent took the order, or took a notice of the watch before the order was made - then the hub drops an order no
    device handed yet -, else `handed`."""
    async with env.transaction() as conn:
        row = await _standing(conn, item, head_sha, clean_since)
        current = row is not None and row.head_sha == head_sha and row.notified_at is not None
        found.told = current and await _took(conn, item.session_id, cast(Row, row).prompt(item))
    found.handed = not found.told
    found.reason = None if found.told else REASON_HANDED


async def _mark_told(env: SessionEnv, item: Candidate, base_sha: str, *, told: bool) -> None:
    """The row's prompt reached the session (`told`), or it is untold again (`_lost`): then no order tells it either,
    the watch's own notice does."""
    value = "now()" if told else "NULL, order_prompt_id = NULL"
    async with env.transaction() as conn:
        await conn.execute(
            f"UPDATE runner.branch_keeper SET notified_at = {value} WHERE {ROW_WHERE}", (*item.key(), base_sha)
        )


async def _hand_claimed(
    deliverer: Any, item: Candidate, base_sha: str, prompt: str, *, text: str, actor: str | None
) -> bool:
    """Hand the notice of a conflict row (`_hand`) and mark the row, which is taken first, under the session's lock and
    only while nothing else told the conflict (`claim_order`); a hand-over that fails makes it untold again."""
    env: SessionEnv = deliverer.env
    claimed = False

    async def claim() -> bool:
        nonlocal claimed
        async with env.transaction() as conn:
            await _lock_row(conn, item)
            cur = await conn.execute(
                f"UPDATE runner.branch_keeper SET notified_at = now() WHERE {ROW_WHERE} AND outcome = 'conflict'"
                " AND notified_at IS NULL AND order_prompt_id IS NULL RETURNING 1",
                (*item.key(), base_sha),
            )
            claimed = await cur.fetchone() is not None
        return claimed

    if await _hand(deliverer, item.session_id, prompt, text, actor, claim=claim):
        return True
    if claimed:
        await _mark_told(env, item, base_sha, told=False)
    return False


async def _deliver(
    deliverer: Any,
    *,
    session: LocalSession,
    link: Link,
    item: Candidate,
    branch: str,
    base_ref: str,
    base_sha: str,
    head_sha: str,
    found: Found,
    relay_actor: str | None = None,
    confirm: bool = False,
    clean_since: datetime | None = None,
) -> None:
    """Steps 3 and 4 for a conflict on `base_sha` (the hub's tip, or the base tip read at GitHub) and `head_sha`;
    `relay_actor` is the person sealed into a notice the hub relays for the link (step 6), to whom this round's notice
    is attributed when the session has no person of its own (`_acting`) - the round's notice of a conflict and the
    relayed one carry the same prompt ID, text and person, so whichever goes first is the one; `confirm`: a new
    conflict read at GitHub waits for its confirmation (`_confirmed`); `clean_since`: when the pull request was last
    read `clean` (`_conflict_row`). The watch tells the session itself in every live state."""
    env: SessionEnv = deliverer.env
    found.conflict_key = prnotice.conflict_key(link.mac, head_sha=head_sha, tag=link.tag)
    acts = await _acting(env, session.id, relay_actor)
    if link.fixing:  # the hub's open order is the one prompt of the conflict (step 9): no notice, no relay, no seal
        await _ordered(env, item, head_sha, found, clean_since)
        return
    row = await _conflict_row(
        env, item, base_sha, head_sha, confirm=confirm, clean_since=clean_since, in_turn=session.state in HELD
    )
    if row is None:  # nothing to tell yet: reported once GitHub reports the conflict again
        found.state, found.conflict_key, found.reason = CHECKING, None, REASON_PENDING
        return
    if row.head_sha != head_sha:
        # the session in its turn took the conflict of an earlier head and may be fixing this one: no second prompt asks
        # it to end its turn; the new head is told once the session is idle, if it still conflicts then
        found.reason = REASON_IN_TURN
        return
    found.base_sha, notified = row.base_sha, row.notified_at
    # from here the tip the row, its prompt ID and its text name, however often the base moved since
    tip, base_sha = base_sha, row.base_sha
    notice = row.prompt(item)
    found.text = _notice(item, branch=branch, base_ref=base_ref, base_sha=base_sha)
    # told under the key of an older runner: told, and reported so under the present key
    former = _formerly_told(link, head_sha, (tip, base_sha))
    taken_untold = notified is None and await _accepted(env, session.id, notice)
    if notified is None and (taken_untold or former or link.told_key == found.conflict_key):
        # the session's agent took the row's notice after the row was made untold again (`_lost` reset it a moment
        # before the guest typed it), or a session of the task took this conflict already (its successor holds its
        # context): it is told
        found.told = taken_untold or former
        await _mark_told(env, item, base_sha, told=True)
        return
    if notified is not None:
        taken = await _accepted(env, session.id, notice) or former
        if taken or not _lost(session, notified) or link.told_key == found.conflict_key:
            # told once the session's agent took the notice; until then it was only handed over (the guest holds it
            # for the next step of a turn, #498) and is not handed again
            found.told, found.handed = taken, not taken
            known = taken or link.told_key == found.conflict_key
            found.reason = None if known else REASON_HANDED
            if known and session.state in ACTIVE and link.remind is not None:
                memory(env.context).standing.setdefault(session.id, []).append((link, row.base_sha))
            return
        # the agent will not take the prompt any more (`_lost`): the conflict is untold again - told by the watch's
        # notice to a live session, sealed below for the hub when the session ended, which starts the next session
        await _mark_told(env, item, base_sha, told=False)
        notice = prompt_id(item, base_sha, row.created_at)
    if link.guarded:  # the hub's own prompt is the one of the conflict (step 4): no notice, no relay, no seal
        found.handed, found.reason = True, REASON_HANDED
    elif session.state not in ENDED:
        await _hand_row(deliverer, session, item, found, notice=notice, acts=acts)
    elif not link.local_only:  # a local link has no row at the hub, which cannot keep its notice (step 1a)
        key, created = found.conflict_key, row.created_at
        found.notice = _sealed(env, link, actor=acts, conflict=key, text=found.text, created=created)


def _formerly_told(link: Link, head_sha: str, tips: tuple[str, str]) -> bool:
    """The hub keeps the conflict of this head as told under the key an older runner gave it, which also bound the base
    tip: recognized on the tips the conflict is known on, the present one and the one of its row."""
    return link.told_key in {
        prnotice.former_conflict_key(link.mac, base_sha=base, head_sha=head_sha, tag=link.tag) for base in tips
    }


async def _hand_row(
    deliverer: Any, session: LocalSession, item: Candidate, found: Found, *, notice: str, acts: str | None
) -> None:
    """Hand the conflict row's notice (`found.text`, prompt ID `notice`) to a live session (`_hand`, step 4): handed,
    or `waiting` when a person's prompt, a pause or the session's lock comes first (a later round hands it)."""
    env: SessionEnv = deliverer.env
    if not await _hand_claimed(deliverer, item, found.base_sha, notice, text=str(found.text), actor=acts):
        found.reason = REASON_WAITING
        return
    found.handed = True  # told once its agent takes it (a later round, `_accepted`)
    found.reason = REASON_HANDED
    _line(env, f"told session_id={session.id} state={session.state}")


# -- step 4a: a conflict that stands still ----------------------------------------------------------------------------

PULLS = "{pulls}"
"""The one place of the hub's `remind_text` this device fills."""


REMINDERS = (
    "SELECT k.session_id::text, k.repo, k.number, k.base_sha, k.head_sha, k.outcome = 'conflict',"
    " k.reminder_prompt_id::text, k.reminder_at, k.reminder_handed_at, EXISTS (SELECT 1 FROM runner.platform_prompt p"
    " WHERE p.session_id = k.session_id AND p.prompt_id = k.reminder_prompt_id AND p.accepted_at IS NOT NULL)"
    " FROM runner.branch_keeper k WHERE k.session_id = ANY(%s::uuid[]) AND k.reminder_prompt_id IS NOT NULL"
)
KEEP_REMINDER = (
    "UPDATE runner.branch_keeper SET reminder_prompt_id = %s, reminder_at = %s, reminder_handed_at = now()"
    f" WHERE {ROW_WHERE}"
)
END_REMINDER = (
    "UPDATE runner.branch_keeper SET reminder_prompt_id = NULL, reminder_at = NULL, reminder_handed_at = NULL"
    f" WHERE {ROW_WHERE} AND reminder_prompt_id = %s"
)


@dataclass(frozen=True)
class Reminded:
    """A conflict a reminder named (step 4a), kept in the conflict's row until the hub acknowledged the report of it."""

    session_id: str
    repo: str
    number: int
    base_sha: str
    head_sha: str
    standing: bool
    """No clean read ended the conflict since."""
    prompt: str
    at: datetime
    """The hub's time the reminder was ordered with (`Link.remind`): the report names it back, so the hub counts a
    reminder once, whatever report of it arrives twice."""
    handed_at: datetime
    taken: bool
    """The session's agent took the prompt."""

    @property
    def candidate_key(self) -> tuple[str, str, int]:
        return (self.session_id, self.repo, self.number)

    def ends(self) -> tuple[Any, ...]:
        """The parameters of `END_REMINDER`."""
        return (*self.candidate_key, self.base_sha, self.prompt)


async def _end_reminders(env: SessionEnv, ended: list[Reminded]) -> None:
    if ended:
        async with env.transaction() as conn:
            for one in ended:
                await conn.execute(END_REMINDER, one.ends())


async def _reminders(env: SessionEnv) -> dict[str, list[Reminded]]:
    """Session -> what the reminders at it named and the hub did not acknowledge, for the sessions of this round."""
    sessions = sorted({link.session_id for link in memory(env.context).links.values() if not link.local_only})
    async with env.transaction() as conn:
        cur = await conn.execute(REMINDERS, (sessions,))
        rows = await cur.fetchall()
    found: dict[str, list[Reminded]] = {}
    for row in rows:
        found.setdefault(str(row[0]), []).append(Reminded(*row))
    return found


async def _pending(
    env: SessionEnv, kept: list[Reminded], items: dict[tuple[str, int, str], dict[str, Any]]
) -> tuple[dict[tuple[str, int, str], Reminded], bool]:
    """What this round reports of the reminders a session has (report key -> the conflict, whose prompt its agent took
    and which the round read on the same head), and whether another reminder waits for a later round: while one is not
    taken or not reported, for at most `REHAND_S` after its hand-over. A conflict that ended or got another head, and
    one whose prompt the agent will not take any more, is kept no longer; one this round did not read is."""
    links, holds = memory(env.context).links, False
    reported: dict[tuple[str, int, str], Reminded] = {}
    ended: list[Reminded] = []
    for one in kept:
        recent = (datetime.now(UTC) - one.handed_at).total_seconds() <= REHAND_S
        link = links.get(one.candidate_key)
        item = None if link is None else items.get(link.report_key)
        if not one.taken:
            holds = holds or recent
            if not recent:
                ended.append(one)
        elif link is None or item is None or item["state"] == CHECKING:
            holds = holds or recent
        elif one.standing and item["conflict_key"] == prnotice.conflict_key(
            link.mac, head_sha=one.head_sha, tag=link.tag
        ):
            reported[link.report_key] = one
        else:
            ended.append(one)
    await _end_reminders(env, ended)
    return reported, holds or bool(reported)


async def remind(
    deliverer: Any, items: dict[tuple[str, int, str], dict[str, Any]]
) -> dict[tuple[str, int, str], Reminded]:
    """Step 4a: the hub's prompt, one per session, for the conflicts it orders told again (`Memory.standing`, the ones
    of this round); what the round reports `reminded` (`_pending`), report key -> the conflict. `items` are the round's
    report items. A session whose reminder waits for its agent or for the hub gets no other one this round. Nothing is
    handed without the hub's text."""
    env: SessionEnv = deliverer.env
    kept = memory(env.context)
    frame, standing, kept.standing = kept.remind_text, kept.standing, {}
    reminded: dict[tuple[str, int, str], Reminded] = {}
    try:
        waiting = await _reminders(env)
    except Exception as exc:  # without what the reminders before named, none is handed: the next round tries again
        _line(env, f"reminders_unread error={type(exc).__name__}")
        return reminded
    for session_id in sorted({*waiting, *(standing if frame is not None else ())}):
        try:
            found, holds = await _pending(env, waiting.get(session_id, []), items)
            reminded |= found
            if not holds and frame is not None and (named := standing.get(session_id)):
                named = sorted(named, key=lambda one: one[0].candidate_key)
                if await _remind(deliverer, session_id, named, frame):
                    found, _holds = await _pending(env, (await _reminders(env)).get(session_id, []), items)
                    reminded |= found
        except Exception as exc:  # this session only: the next round tries again
            _line(env, f"reminder_failed session_id={session_id} error={type(exc).__name__}")
    return reminded


async def _remind(deliverer: Any, session_id: str, named: list[tuple[Link, str]], frame: str) -> bool:
    """Hand the hub's prompt `frame` with the names of `named` and keep in their conflicts' rows what it named, until
    the hub acknowledged the report of it (`Reminded`); True when the session's agent took this prompt already, in a
    round that lost the guest's answer. Only a session at rest gets it: it is asked again under the session's lock, last
    before the hand-over, and for one that began to work since the round read it the reminder is dropped - nothing is
    kept or reported, and a later round decides anew."""
    env: SessionEnv = deliverer.env
    text = speaker.inline(frame.replace(PULLS, ", ".join(f"{one.repo}#{one.number}" for one, _base in named)))
    # what the hub named, last told at the same times: the same prompt, until the hub took the report of it
    times = [cast(datetime, one.remind) for one, _base in named]
    told = ";".join(at.isoformat() for at in times)
    seed = hashlib.sha256(f"reminder:{session_id}:{told}:{text}".encode()).digest()
    prompt = uuid7(int(min(times).timestamp() * 1000), seed[:10])

    async def keep(conn: Any) -> None:
        for (one, base_sha), at in zip(named, times, strict=True):
            await conn.execute(KEEP_REMINDER, (prompt, at, *one.candidate_key, base_sha))

    if await _accepted(env, session_id, prompt):
        async with env.transaction() as conn:
            await keep(conn)
        return True

    async def rests() -> bool:
        async with env.transaction() as conn:
            session = await records.get(conn, session_id)
            if session is None or session.state not in ACTIVE:
                return False
            await keep(conn)  # before the hand-over: a daemon that ends now still knows what it named
        return True

    if await _hand(deliverer, session_id, prompt, text, await _acting(env, session_id, None), claim=rests):
        _line(env, f"reminded session_id={session_id} pulls={len(named)}")
        return False
    async with env.transaction() as conn:
        for one, base_sha in named:
            await conn.execute(END_REMINDER, (*one.candidate_key, base_sha, prompt))
    return False


async def _acknowledged(
    env: SessionEnv, reminded: dict[tuple[str, int, str], Reminded], answers: list[dict[str, Any]]
) -> None:
    """The hub answered the items of these reminders: it counted each, or keeps a newer time of the conflict. They are
    reported no more; one it did not answer is kept and reported again, also after a restart."""
    found = {_notice_key(answer) for answer in answers if answer.get("found") is True}
    try:
        await _end_reminders(env, [one for key, one in reminded.items() if key in found])
    except Exception as exc:  # reported again in the next round, which the hub counts once
        _line(env, f"reminders_kept error={type(exc).__name__}")


async def _scope(env: SessionEnv, session: LocalSession, repo: str) -> tuple[Any, Any]:
    """The stand-in operation scoped to `repo` and the identity's data of a read at GitHub (steps 2a and 10), with the
    identity the task's operations use (`stand_in.client_data`), acting for the task owner while the owner still writes
    in the session's workgroup (`acting.writing_owner`, ADR-636: the person of the last turn plays no part); otherwise
    `Skip("owner_gone")`, or `Skip("no_owner")` while the owner is not known, and no connection is used; a repository
    outside the workgroup's list is `Skip("repo_not_allowed")`. The watch only reads: a company App's token for exactly
    this repository with `contents: read` and `pull_requests: read` (the pull request and a ref, ADR-681)."""
    async with env.transaction() as conn:
        owner = await acting.writing_owner(env.context, conn, session)
    if owner is None:
        raise stand_in.Skip("owner_gone" if acting.task_owner(session) is not None else "no_owner")
    operation, data, settings = await stand_in.client_data(env, session, owner)
    if not settings.allows(repo):
        raise stand_in.Skip("repo_not_allowed")
    return ops.on_repo(operation, repo, ops.READ_CONTENTS), data


def _clean_since(kept: Memory, link: Link) -> datetime | None:
    """When the pull request was last read `clean` (`Memory.clean_at`); with no read of this daemon (a restart, or a
    link the last assignments did not name), a link whose state the hub keeps is `clean` counts as read so at the hub's
    time of that report (`Link.checked_at`; now when the hub names none), None otherwise. That time is the hub's clock,
    which `_conflict_row` compares with the device's row times: a device clock a few seconds behind can
    take a row made just after the clean read for an older one and tell its conflict once more - never lose it, which
    would need the device more than a tick ahead of the hub (the device's requests are refused far earlier)."""
    if link.candidate_key not in kept.clean_at and link.state == CLEAN:
        kept.clean_at[link.candidate_key] = link.checked_at or datetime.now(UTC)
    return kept.clean_at.get(link.candidate_key)


def _ended(pull: dict[str, Any]) -> Found | None:
    if pull.get("merged") is True:
        return Found(MERGED)
    return Found(CLOSED) if pull.get("state") != "open" else None


async def _session(env: SessionEnv, link: Link) -> LocalSession | None:
    async with env.transaction() as conn:
        return await records.get(conn, link.session_id)


async def _hub_round(deliverer: Any, link: Link, hub: HubPull, relay_actor: str | None = None) -> Found:
    """Steps 2 to 4 for a link with the hub's state (ADR-1316 P3): the state is the hub's and is reported as it is. A
    conflict is told on exactly the hub's head and base tip with no read (`_hub_conflict`); GitHub is read only for the
    title and text while `HubPull.text_due` (step 10, P7, `_hub_text`), whose failure never changes the state."""
    env: SessionEnv = deliverer.env
    found = Found(hub.state, reason=REASON_PENDING if hub.state == CHECKING else None)
    if found.state in (MERGED, CLOSED):
        return found
    session = await _session(env, link)
    if session is None:
        return Found(CHECKING, reason=REASON_UNOPENED)  # this device holds no record of the session
    kept = memory(env.context)
    if found.state == CLEAN:
        await _clean(env, Candidate(link.session_id, link.repo, link.number))
    if hub.text_due and hub.text_kept:
        _hub_kept(kept, link, hub, found)
    elif hub.text_due:
        await _hub_text(deliverer, session, link, hub, found)
    else:
        await _hub_retell(deliverer, session, link, found)
    if found.state == CONFLICT:
        await _hub_conflict(deliverer, session, link, hub, found, relay_actor=relay_actor)
    return found


async def _hub_conflict(
    deliverer: Any, session: LocalSession, link: Link, hub: HubPull, found: Found, *, relay_actor: str | None
) -> None:
    """A conflict the hub names (step 2), told on its head and base tip (`_deliver`) with no read: a pull request the
    task opened from its identity's fork (`Memory.own_forks`) and moved into the repository (`moved` on the hub's
    head) is `checking` and told nothing - its conflict is the new pull request's."""
    env: SessionEnv = deliverer.env
    kept = memory(env.context)
    item = Candidate(link.session_id, link.repo, link.number)
    if link.candidate_key in kept.own_forks and await moved(env, item, hub.head_sha):
        found.state = CHECKING
        return
    assert hub.base_sha is not None  # `_hub_pull`: a conflict names its tip
    await _deliver(
        deliverer,
        session=session,
        link=link,
        item=item,
        branch=hub.head,
        base_ref=hub.base,
        base_sha=hub.base_sha,
        head_sha=hub.head_sha,
        found=found,
        relay_actor=relay_actor,
        clean_since=_clean_since(kept, link),
    )


def _hub_kept(kept: Memory, link: Link, hub: HubPull, found: Found) -> None:
    """The hub judged the title and text itself and they keep the rule (`HubPull.text_kept`, step 10): no code, reported
    with the hub's mark, with no read; a broken one this daemon judged before is handed to nobody again."""
    found.text_codes, found.text_mark = [], hub.text_mark
    for told in (kept.texts, kept.text_own, kept.text_told):
        told.pop(link.candidate_key, None)


async def _hub_retell(deliverer: Any, session: LocalSession, link: Link, found: Found) -> None:
    """While the hub asks for no new judgement of the title and text (step 10), the notice of a broken one this daemon
    judged last is handed again - a session that could not take it in an earlier round gets it -, with no read and
    nothing reported: the hub keeps the judgement it has."""
    kept = memory(deliverer.env.context)
    judged, own = kept.texts.get(link.candidate_key), kept.text_own.get(link.candidate_key)
    if judged is not None and own is not None:
        await _text_tell(deliverer, session, link, found, judged=judged, own=own, report=False)


async def _hub_text(deliverer: Any, session: LocalSession, link: Link, hub: HubPull, found: Found) -> None:
    """Step 10 for a link with the hub's state while the hub asks for it (`HubPull.text_due`): the pull request read at
    GitHub with the task's identity (`_scope`), from the round's query (ADR-809 section 3) and with REST only as its
    fallback, its title and text judged and reported with the hub's mark (`Found.text_mark`). A skip of the identity, a
    low quota, no connection or a failed read ends only this step: the state of the link stays the hub's, and the hub
    asks again. Once the identity is picked and its client exists, the link names its pull request to the round's
    query of that client's key alone (`pullbatch.want`; a skipped identity names nothing), so the pull request comes
    from that query when it holds it and what `GET /pulls/{n}` gives the judgement (`pullbatch.pull` with `text`), else
    with REST as before."""
    env: SessionEnv = deliverer.env
    kept = memory(env.context)
    try:
        scoped, data = await _scope(env, session, link.repo)
    except stand_in.Skip as skip:
        _line(env, f"text_skipped session_id={link.session_id} reason={skip}")
        return
    caller = quota.CALLER.set(("keeper", link.session_id))
    try:
        async with ops.identity_client(env.context, scoped, data) as client:
            if client.low():  # steps a person waits for keep the account's quota (HOT-52)
                return
            pullbatch.want(client, link.repo, link.number)  # for this identity's key alone, now that it may read
            read = await pulls.read_pull(client, link.repo, link.number, settled=False, text=True)
            if read.get("changed_files", 0) is None and pulls.ref_of(read.get("head")).get("sha") == hub.head_sha:
                read = {**read, "changed_files": hub.changed_files}  # the hub's count for exactly this head
            own = await _text_round(deliverer, client, session, link, pull=read, found=found)
            if own is not None:  # judged: the hub keeps the mark it asked under and asks again on a change
                kept.text_own[link.candidate_key] = own
                found.text_mark = hub.text_mark
    except Exception as exc:  # the text only: the state of the link is reported all the same
        _line(env, f"text_failed session_id={link.session_id} error={type(exc).__name__}")
    finally:
        quota.CALLER.reset(caller)


async def _link_round(deliverer: Any, link: Link, relay_actor: str | None = None) -> Found:
    """Steps 2 to 4 for one link; `checking` with its reason when nothing could be read this round. A link with the
    hub's state (`Link.hub`) takes it from there (`_hub_round`), a link the hub's reader covers without a state now is
    `checking` (`_covered`, no device fallback); only a link it does not cover is read at GitHub here
    (`_reads_github`)."""
    env: SessionEnv = deliverer.env
    if link.hub is not None:
        return await _hub_round(deliverer, link, link.hub, relay_actor)
    if not _reads_github(link, memory(env.context).core_repos):
        # the hub's reader covers the link but the hub serves no state of it now (the round before the first report
        # named it, a reader that is not `ok`, or a name the hub's records do not tie to the task): no device fallback
        # (ADR-1316 section 5), the next round takes it
        return Found(CHECKING, reason=REASON_PENDING)
    return await _github_round(deliverer, link, relay_actor)


def _from_fork(link: Link, pull: dict[str, Any]) -> bool:
    """The pull request GitHub answered comes from a fork: its head repository (`head.repo.full_name`) is another one,
    or one GitHub names no more (a deleted fork)."""
    head_repo = ops.obj(pull.get("head")).get("repo")
    name = ops.obj(head_repo).get("full_name") if head_repo is not None else None
    return not (isinstance(name, str) and name.lower() == link.repo.lower())


async def _github_round(deliverer: Any, link: Link, relay_actor: str | None) -> Found:
    """Steps 2a to 4 for a link the hub's reader does not cover (`_link_round`): the pull request read at GitHub with
    the identity the task's operations use (`_scope`); a new conflict is told once GitHub reported it for the same head
    in rounds in a row (`_confirmed`)."""
    env: SessionEnv = deliverer.env
    session = await _session(env, link)
    if session is None:
        return Found(CHECKING, reason=REASON_UNOPENED)  # this device holds no record of the session
    scoped, data = await _scope(env, session, link.repo)
    caller = quota.CALLER.set(("keeper", link.session_id))
    try:
        async with ops.identity_client(env.context, scoped, data) as client:
            if client.low():  # steps a person waits for keep the account's quota (HOT-52)
                return Found(CHECKING, reason=REASON_QUOTA)
            pull = await pulls.read_pull(client, link.repo, link.number)
            ended = _ended(pull)
            if ended is not None:
                return ended
            kept = memory(env.context)
            found = Found(_mergeable(pull))
            if found.state == CHECKING:
                found.reason = REASON_PENDING  # GitHub has not computed whether it merges
            head = pulls.ref_of(pull.get("head"))
            item = Candidate(link.session_id, link.repo, link.number)
            if found.state == CLEAN:
                _unconfirmed(env.context).pop(item.key(), None)  # reports in a row confirm, never two apart
            if found.state == CONFLICT and _from_fork(link, pull) and await moved(env, item, head["sha"]):
                found.state = CHECKING  # the task moved it into the repository (`moved`): nothing to tell
            if found.state == CLEAN:
                await _clean(env, item)
            kept.text_own.pop(link.candidate_key, None)  # judged from GitHub's answer, never re-handed from the hub's
            try:
                await _text_round(deliverer, client, session, link, pull=pull, found=found)
            except Exception as exc:  # the text only: the merge state of the link is read and reported all the same
                _line(env, f"text_failed session_id={link.session_id} error={type(exc).__name__}")
            if found.state == CONFLICT:
                base_ref = ops.obj(pull.get("base")).get("ref")
                if not branch_valid(base_ref):
                    raise ops.invalid()  # a base ref GitHub should never answer
                base_sha = await merge_base._tip(client, link.repo, str(base_ref))
                await _deliver(
                    deliverer,
                    session=session,
                    link=link,
                    item=item,
                    branch=head["ref"],
                    base_ref=str(base_ref),
                    base_sha=base_sha,
                    head_sha=head["sha"],
                    found=found,
                    relay_actor=relay_actor,
                    confirm=True,
                    clean_since=_clean_since(kept, link),
                )
            return found
    except ops.NotConnected:
        return Found(CHECKING, reason=REASON_NOT_CONNECTED)
    finally:
        quota.CALLER.reset(caller)


# -- step 9: the pull request text -----------------------------------------------------------------------------------

TEXT_NOTICE = (
    "The title or text of pull request {repo}#{number} breaks the binding rule of its repository (CONTRIBUTING.md,"
    " section Pull request text), as it stands on GitHub now: {message} Fix it with github.update_pull_request; until"
    " then {held}."
)
"""The notice of a pull request text that breaks the rule (step 9), with what waits for the fix (`held`)."""
TEXT_HELD = "github.merge and auto-merge refuse the pull request"
TEXT_NOT_READY = "the pull request does not leave draft, but no merge waits for it"
"""What waits when nothing broken holds a merge, such as a missing summary block (`text_rules.Broken.holds`)."""


def _text_key(pull: dict[str, Any], rule_digest: str) -> str:
    """What a judgement of the pull request's title and text depends on (step 9): the head, the base branch, the
    content of the rule read on the base (`rule_digest`, `pull_text.rule_with_digest`: a `CONTRIBUTING.md` changed on
    the base changes it, a commit on the base that leaves it alone does not), the title, the text and the author's
    kind."""
    seen = {
        "head": pulls.ref_of(pull.get("head")).get("sha"),
        "base": pull["base"].get("ref") if isinstance(pull.get("base"), dict) else None,
        "rule": rule_digest,
        "title": pull.get("title"),
        "body": pull.get("body"),
        "user": ops.obj(pull.get("user")).get("type") if isinstance(pull.get("user"), dict) else None,
    }
    return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()


async def _rule_of(kept: Memory, client: GitHubClient, repo: str, base_ref: str, tip: str) -> tuple[Any, str]:
    """The rule of `repo` on `base_ref` and its digest (`pull_text.rule_with_digest`), read once per base branch, tip
    and identity and shared by every pull request of that base the rounds judge with that identity (`Memory.rules`,
    keyed with the client's `cache_key`; the rounds run at the same time, so the others wait for the one read): a move
    of the base costs the rule's read once per base and identity, never a read per pull request. A round with another
    identity reads with its own, so a read one identity may not make never holds back a round of another. Only the
    newest tip per key is kept. The read is resolved on every way out (as `pullbatch.Batch.facts`): a read that fails
    is dropped, so the next round reads again, and every round that waits gets a `GitHubError` - the read's own, or
    `unreachable` for any other failure or a cancellation, which the reading round raises as it is - so no round ever
    waits for a read that never ends."""
    key = (repo.lower(), base_ref, client.cache_key)
    kept.rules_asked.add(key)
    known = kept.rules.get(key)
    if known is not None and known[0] == tip:
        try:
            return await asyncio.shield(known[1])
        finally:  # no cycle with the traceback of its failure (`GitHubClient._ask`)
            del known
    reading: asyncio.Future[tuple[Any, str]] = asyncio.get_running_loop().create_future()
    kept.rules[key] = (tip, reading)
    try:
        found = await pull_text.rule_with_digest(client, repo, base_ref)
    except BaseException as error:
        kept.rules.pop(key, None)  # the next round reads again (a newer read in flight is then only read once more)
        unread = GitHubError("unreachable", cause=type(error).__name__)
        try:
            reading.set_exception(error if isinstance(error, GitHubError) else unread)
            reading.exception()  # every round that waits gets it raised; nobody must retrieve it
            raise
        finally:
            del reading
    reading.set_result(found)
    return found


async def _text_round(
    deliverer: Any, client: GitHubClient, session: LocalSession, link: Link, *, pull: dict[str, Any], found: Found
) -> str | None:
    """Step 9 for an open pull request: judge its title and text under the binding rule of its repository
    (`pull_text`, as `github.merge` judges them) - again only when the text key changed (`Memory.texts`) -, report the
    codes (`Found.text_codes`; not judged when the rule or the changed files do not read) and hand a text that breaks
    the rule to the link's live session once per text (`Memory.text_told`, `_hand`). A local link is never reported.
    The pull request's own text key once it was judged (`_text_tell`), None when it was not judged this round."""
    env: SessionEnv = deliverer.env
    kept = memory(env.context)
    base_ref = pull["base"].get("ref") if isinstance(pull.get("base"), dict) else None
    if not branch_valid(base_ref) or not isinstance(pull.get("title"), str) or "body" not in pull:
        return None  # no base branch to read the rule at, or a read without title and text (a batch answer without)
    try:
        # the base branch's current tip, as `_deliver` reads it (from the round's batch, no request of its own); the
        # pull request's `base.sha` stays where its head was last pushed and never shows a rule changed on the base.
        # The rule is read once per base, tip and identity for the pull requests of that base (`_rule_of`), and the kept
        # judgement is keyed on the rule's content, not the tip: a base that moves without changing the rule costs that
        # one shared read per base and no read per pull request (no changed files, ADR-809 section 3)
        base_tip = await merge_base._tip(client, link.repo, str(base_ref))
        rule, digest = await _rule_of(kept, client, link.repo, str(base_ref), base_tip)
    except GitHubError:
        return None  # not judged this round: the hub keeps what it has
    key = _text_key(pull, digest)
    judged = kept.texts.get(link.candidate_key)
    now = datetime.now(UTC)
    if (judged is None or judged[0] != key) and pull.get("changed_files", 0) is None:
        # a new head, title, text or rule while GitHub has not counted the changed files (`pullbatch.pull`): the count
        # is read before the text is judged; a text judged before under the same key needs none and costs no read
        try:
            pull = await pulls.read_counted(client, link.repo, link.number)
        except GitHubError:
            return None  # not judged this round: the hub keeps what it has
        if ops.obj(pull.get("base")).get("ref") != base_ref:
            return None  # retargeted meanwhile: the rule read above is another base's, the next round judges it
        key = _text_key(pull, digest)
    if judged is None or judged[0] != key:
        try:
            facts = await pull_text.facts_of(client, link.repo, link.number, pull, rule=rule)
        except GitHubError:
            return None  # not judged this round: the hub keeps what it has, and the merge reads it itself
        # a repository that states no rule: nothing to judge or report (None), kept so it is not read again
        judged = (key, pull_text.judged(pull, facts) if pull_text.written(facts) else None, now)
        kept.texts[link.candidate_key] = judged
    own = _text_key(pull, "")
    await _text_tell(deliverer, session, link, found, judged=judged, own=own)
    return own


async def _text_tell(
    deliverer: Any,
    session: LocalSession,
    link: Link,
    found: Found,
    *,
    judged: tuple[str, list[text_rules.Broken] | None, datetime],
    own: str,
    report: bool = True,
) -> None:
    """The codes of a judgement of the title and text (`Found.text_codes`, only with `report`) and the notice of a text
    that breaks the rule, handed to the link's live session once per text and verdict (step 9, `_text_round`; `own` the
    pull request's own text key)."""
    env: SessionEnv = deliverer.env
    kept = memory(env.context)
    broken = judged[1]
    if broken is None:
        return
    codes = sorted({item.code for item in broken}, key=text_rules.CODES.index)
    if report:
        found.text_codes = codes
    # told once per text and verdict: the pull request's own key (head, base branch, title, text, author's kind - never
    # the base's tip or the rule's content) and the codes; a rule changed on the base that judges the same text
    # otherwise is told anew, a base that only moved is not
    told = f"{own}:{','.join(codes)}"
    if not broken or kept.text_told.get(link.candidate_key) == told or session.state in ENDED:
        return
    held = TEXT_HELD if any(item.holds for item in broken) else TEXT_NOT_READY
    message = text_rules.message(broken)
    text = speaker.inline(TEXT_NOTICE.format(repo=link.repo, number=link.number, message=message, held=held))
    seed = hashlib.sha256(f"text:{link.session_id}:{link.repo.lower()}:{link.number}:{told}".encode()).digest()
    notice = uuid7(int(judged[2].timestamp() * 1000), seed[:10])
    if await _hand(deliverer, session.id, notice, text, await _acting(env, session.id, None)):
        kept.text_told[link.candidate_key] = told
        _line(env, f"text_told session_id={session.id}")


# -- step 5 and 6: report and relayed notices ------------------------------------------------------------------------


def _item(
    link: Link,
    found: Found,
    session_id: str,
    core_repos: frozenset[str] | None = None,
    *,
    heads: bool = False,
) -> dict[str, Any]:
    """The report item of a link (step 5); `reason` only for a link not read (`checking`) or a conflict not told;
    `pull` for a link of a core repository (`_pull_named`), with the head the hub's state named and the round told
    the conflict of while the hub takes it (`heads`, `Memory.pull_heads`)."""
    conflict = found.state == CONFLICT
    item = {
        "wg_id": link.wg_id,
        "epoch": link.epoch,
        "tag": link.tag,
        "state": found.state,
        "conflict_key": found.conflict_key if conflict else None,
        "told_session_id": session_id if conflict and found.told else None,
        "notice": found.notice if conflict and not found.told else None,
    }
    if found.reason is not None and found.state in (CHECKING, CONFLICT) and not found.told:
        item["reason"] = found.reason
    if found.text_codes is not None:
        item["text"] = found.text_codes
    named = _pull_named(link, core_repos)
    if named is not None:
        if found.text_mark is not None:
            named["text_mark"] = found.text_mark  # judged under the hub's mark, as the hub asked (step 10)
        if heads and link.hub is not None:
            named["head_sha"] = link.hub.head_sha
        item["pull"] = named
    return item


def _covered(link: Link, core_repos: frozenset[str] | None) -> bool:
    """The link is one the hub's reader may cover (step 2, ADR-1316 P3): a link of the core organization (`Link.core`)
    of a repository the hub lists (`Memory.core_repos`, ADR-1137 section 6); its report names its pull request
    (`_pull_named`). Every other link, and every link of a hub that lists none (an older one), is read at GitHub as
    before."""
    return link.core and core_repos is not None and link.repo.lower() in core_repos


def _reads_github(link: Link, core_repos: frozenset[str] | None) -> bool:
    """The round reads the link's state at GitHub (step 2a): the hub serves no state of it (`Link.hub`) and it is no
    link the hub's reader may cover (`_covered`). A covered link without the hub's state is read nowhere (no device
    fallback, ADR-1316 section 5), also one whose named pull request the hub's records do not tie to the link's task:
    the hub names its own reason for it past the bound (`untied`), and an `unbound` of an older hub is ignored."""
    return link.hub is None and not _covered(link, core_repos)


def _pull_named(link: Link, core_repos: frozenset[str] | None) -> dict[str, Any] | None:
    """`pull` of a report item (step 5, ADR-1316 P3): the link's pull request in the clear, only for a link of a
    repository the hub's reader may cover (`_covered`), so the hub can join the link to its reader's row once its own
    records tie that pull request to the link's task; None for every other link - its tag stays all the hub knows of it
    - and for a hub that lists none (an older one, which takes no `pull`)."""
    if not _covered(link, core_repos):
        return None
    return {"repo": link.repo.lower(), "number": link.number}


def _reason_of(skip: stand_in.Skip) -> str:
    """The reported reason of a skip of the round's identity that ended a link's round (`SKIPPED`)."""
    name = str(skip)
    return name if name in SKIPPED else REASON_FAILED


async def report(deliverer: Any, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Step 5: the items in pages of `PAGE`; the hub's answers (none for a page the hub did not take - the other pages
    still go, so one refused page never holds back the links of the others)."""
    env: SessionEnv = deliverer.env
    sync = runtime(env.context)
    answers: list[dict[str, Any]] = []
    if sync is None:
        return answers
    for start in range(0, len(items), PAGE):
        try:
            answer = await sync.client.request("POST", TARGET, {"items": items[start : start + PAGE]})
        except (HubRefusal, HubTransportError) as failed:
            _line(env, f"report_failed error={type(failed).__name__}")
            continue
        found = answer.get("items") if isinstance(answer, dict) else None
        answers += [item for item in (found if isinstance(found, list) else []) if isinstance(item, dict)]
    return answers


def _opened(env: SessionEnv, link: Link, notice: dict[str, Any], found: Found) -> tuple[str | None, str, str] | None:
    """`(actor, conflict, text)` of a relayed notice that opens with the link's key and names the round's conflict
    inside; None (logged `relayed_unreadable`) otherwise."""
    try:
        actor, conflict, text = prnotice.open_notice(
            link.key, wg_id=link.wg_id, epoch=link.epoch, tag=link.tag, task_id=link.task_id, sealed=notice["sealed"]
        )
    except (CryptoError, KeyError, TypeError, ValueError):
        conflict = ""
    if conflict != found.conflict_key:
        _line(env, "relayed_unreadable")
        return None
    return actor, conflict, text


async def relayed(deliverer: Any, link: Link, notice: dict[str, Any], found: Found) -> bool:
    """Step 6: hand over the notice the hub relays for `link`, only while this round read the same conflict on it
    (`found`, neither told nor handed over yet) and for the link's session; True when it was handed over (the row of
    the conflict counts as handed; the round that finds its agent took it reports it as told)."""
    env: SessionEnv = deliverer.env
    stale = found.state != CONFLICT or found.told or found.handed or found.conflict_key != notice.get("conflict_key")
    if stale or notice.get("session_id") != link.session_id or notice.get("task_id") != link.task_id:
        return False  # resolved, a newer conflict, told or handed meanwhile, or not this link's session
    opened = _opened(env, link, notice, found)
    if opened is None:
        return False
    sealed_actor, _conflict, text = opened
    # the person of the session's last turn first, as every notice of the round (`_acting`): a person who wrote in the
    # task since the notice was sealed drives the session
    acts = await _acting(env, link.session_id, sealed_actor)
    # the prompt ID of the row of this conflict, as the round's own notice: whether the agent took it stays readable
    # when the head moves on the same tip (`_accepted`)
    item = Candidate(link.session_id, link.repo, link.number)
    async with env.transaction() as conn:
        cur = await conn.execute(
            f"SELECT created_at FROM runner.branch_keeper WHERE {ROW_WHERE}", (*item.key(), found.base_sha)
        )
        row = await cur.fetchone()
    # the text of the row's own notice (`Found.text`): one prompt ID carries one text, which the watch hands again later
    # (`_lost`); the sealed text only when the round built none
    if row is None:
        return False
    notice_id = prompt_id(item, found.base_sha, row[0])
    if not await _hand_claimed(deliverer, item, found.base_sha, notice_id, text=found.text or text, actor=acts):
        return False
    found.handed = True  # told once its agent takes it (a later round, `_accepted`); the hub keeps it until then
    found.reason = REASON_HANDED
    _line(env, f"told session_id={link.session_id} relayed=yes")
    return True


def _sealed_actor(link: Link, notice: dict[str, Any]) -> str | None:
    """The person sealed into a notice the hub relays for the link's session, whatever conflict it names (step 6); None
    when it is not this link's session's or does not open."""
    if notice.get("session_id") != link.session_id or notice.get("task_id") != link.task_id:
        return None
    try:
        actor, _conflict, _text = prnotice.open_notice(
            link.key, wg_id=link.wg_id, epoch=link.epoch, tag=link.tag, task_id=link.task_id, sealed=notice["sealed"]
        )
    except (CryptoError, KeyError, TypeError, ValueError):
        return None
    return actor


async def _one(deliverer: Any, link: Link, notice: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """One link's round with its report item: what the round read, or `checking` when it could read nothing (step 5);
    None for a local link (step 1a), which has no row at the hub."""
    env: SessionEnv = deliverer.env
    relay_actor = None if notice is None else _sealed_actor(link, notice)
    found: Found | None = None
    reason = REASON_FAILED
    try:
        found = await _link_round(deliverer, link, relay_actor)
        if notice is not None:
            await relayed(deliverer, link, notice, found)
    except stand_in.Skip as skip:
        _line(env, f"skipped session_id={link.session_id} reason={skip}")
        reason = _reason_of(skip)
    except (GitHubError, CheckFailed) as exc:
        _line(env, f"skipped session_id={link.session_id} reason=github_{getattr(exc, 'kind', 'check')}")
        reason = REASON_GITHUB
    except Exception as exc:  # any other failure: this link only, the others go on
        _line(env, f"failed session_id={link.session_id} error={type(exc).__name__}")
    if link.local_only:
        return None
    kept = memory(env.context)
    read = found or Found(CHECKING, reason=reason)
    item = _item(link, read, link.session_id, kept.core_repos, heads=kept.pull_heads)
    if link.merging:
        item["auto_merge"] = await _auto_merge(env, link)
    return item


# -- step 7: auto-merge ----------------------------------------------------------------------------------------------


def _target(link: Link) -> automerge.Target:
    keys = link.merge_keys or automerge.Keys(b"", b"")  # a merging link has its keys (`_open`)
    return automerge.Target(
        link.wg_id, link.epoch, link.tag, link.task_id, link.session_id, link.repo, link.number, keys
    )


async def _auto_merge(env: SessionEnv, link: Link) -> dict[str, Any]:
    """The `auto_merge` of an auto-merge candidate's report item (`automerge.item`: an attempt an older hub still orders
    recorded `outdated`, never carried out, and the outcome the hub has not taken); attempt null when the device's own
    records fail. Its
    requests are the type of work `automerge.KIND` (background work, counted as its own consumer; `automerge`
    module docstring, "Consumer")."""
    caller = quota.CALLER.set((automerge.KIND, link.session_id))
    try:
        return await automerge.item(env, _target(link), link.auto_merge)
    except Exception as exc:  # this link's auto-merge only
        _line(env, f"auto_merge_failed session_id={link.session_id} error={type(exc).__name__}")
        return automerge.report(None)
    finally:
        quota.CALLER.reset(caller)


def _field(value: object, key: str) -> object:
    return value.get(key) if isinstance(value, dict) else None


async def answered(
    env: SessionEnv,
    links: list[Link],
    items: list[dict[str, Any]],
    answers: list[dict[str, Any]],
    deliverer: Any = None,
) -> None:
    """Step 7 after the report: an outcome the hub took is reported no more (`automerge.acknowledge`) - only an answer
    item that names the item, says `found` true and carries `auto_merge` took it (the hub answers `auto_merge` for
    every item it decided on; one it did not take, `found` false, keeps the outcome for the next report) - and an
    attempt an older hub orders in such an answer is never carried out: it is recorded `outdated` (`automerge.unbegun`,
    RG-04: only the hub's merge executor merges), and that outcome goes with the next report. A `ready` of an older
    hub's answer is left alone (WP-29b of ADR-1932: the hub marks a draft ready itself), then the start of the light
    checks the answer orders (`dispatch`) is carried out (`automerge.dispatch`),
    and what the answer tells the task (`tell`) is handed to the link's session as a notice of the platform
    (`_told`, with the `deliverer` of the round) - with the device's own notice of a start GitHub refused because the
    repository has no such workflow (`automerge.NO_WORKFLOW`), of a start that failed otherwise
    (`automerge.NOT_DISPATCHED`); the hub's `readied` is handed only when its answer ordered no device to mark the
    draft (a hub of WP-29b wrote it itself)."""
    sent = {key: item for item in items if (key := _notice_key(item)) is not None}
    merging = {link.report_key: link for link in links if link.merging and not link.local_only}
    taken: list[str] = []
    found: dict[str, list[tuple[Link, Any]]] = {"attempt": [], "ready": [], "dispatch": [], "tell": []}
    for answer in answers:
        key = _notice_key(answer)
        if key is None or key not in sent:
            continue
        if answer.get("found") is not True or not isinstance(answer.get("auto_merge"), dict):
            continue
        reported = _field(_field(sent[key], "auto_merge"), "attempt")
        if isinstance(_field(reported, "id"), str):
            taken.append(str(_field(reported, "id")))
        if key in merging:
            _orders(found, merging[key], answer["auto_merge"])
    await automerge.acknowledge(env, taken)
    for link, attempt in found["attempt"]:
        # only an older hub orders an attempt (RG-04, WP-29a): it is never carried out, only recorded `outdated` when
        # the device has no row for it, with no GitHub write; its outcome goes with the next report. A link whose
        # assignment holds no order in its form records nothing (ADR-820 section 4)
        if automerge.order_of(link.auto_merge) is None:
            continue
        try:
            await automerge.unbegun(env, _target(link), attempt.id)
        except Exception as exc:  # this attempt only
            _line(env, f"auto_merge_failed session_id={link.session_id} error={type(exc).__name__}")
    # WP-29b of ADR-1932: the hub marks a draft ready itself and orders no device; an older hub's `ready` order is left
    # alone (this device writes no Ready and writes no notice of its own, E-88) and its `readied` is not handed, since
    # nobody marked the draft; the updated hub finds the head without a hub Ready and writes it itself
    # (`agent_hub.operations.readying.failed`, `orphaned`)
    ordered = {link.report_key for link, _wanted in found["ready"]}
    found["tell"] = [
        (link, tell)
        for link, tell in found["tell"]
        if _field(tell, "event") != "readied" or link.report_key not in ordered
    ]
    await _carried_orders(env, found["dispatch"], automerge.dispatch, found["tell"])
    if deliverer is not None:
        await _told(deliverer, links, found["tell"])


async def _carried_orders(
    env: SessionEnv, orders: list[tuple[Link, Any]], carry: Any, tells: list[tuple[Link, object]]
) -> set[tuple[str, int, str]]:
    """Carry out each order of one kind (`automerge.dispatch`) with its link's order; a link whose order is out of form
    carries out nothing. The device's own notices of a failed call (`automerge.NO_WORKFLOW`,
    `automerge.NOT_DISPATCHED`) are added to `tells`; the report keys of the links whose order went through are
    returned."""
    done: set[tuple[str, int, str]] = set()
    for link, wanted in orders:
        order = automerge.order_of(link.auto_merge)
        if order is None:
            continue
        told: list[dict[str, Any]] = []
        if await carry(env, _target(link), order, wanted, told):
            done.add(link.report_key)
        tells += [(link, tell) for tell in told]
    return done


def _orders(found: dict[str, list[tuple[Link, Any]]], link: Link, decided: dict[str, Any]) -> None:
    """The orders of one answer item's `auto_merge` (step 7): an attempt in its form, and a `ready`, a `dispatch` and a
    `tell` that are objects (each checked where it is carried out)."""
    attempt = automerge.attempt_of(decided.get("attempt"))
    if attempt is not None:
        found["attempt"].append((link, attempt))
    for name in ("ready", "dispatch", "tell"):
        if isinstance(decided.get(name), dict):
            found[name].append((link, decided[name]))


def _tell_notice(link: Link, tell: object) -> tuple[str, str, str] | None:
    """The text, the prompt ID and the mark (the link, the head key, the event and the reason, which the prompt ID is
    seeded with) of the notice of one `tell` (`automerge.tell_text`, with the head the tell names in the clear), None
    for one out of form."""
    head_key = _field(tell, "head_key")
    event = _field(tell, "event")
    text = automerge.tell_text(tell, link.repo, link.number)
    if text is None:
        return None
    mark = f"automerge:{link.session_id}:{link.repo.lower()}:{link.number}:{head_key}:{event}:{_field(tell, 'reason')}"
    seed = hashlib.sha256(mark.encode()).digest()
    return text, uuid7(int(datetime.now(UTC).timestamp() * 1000), seed[:10]), mark


async def _told(deliverer: Any, links: list[Link], tells: list[tuple[Link, object]]) -> None:
    """Hand what the hub's answers tell the tasks (step 7, `_tell_notice`) to each link's session as a notice of the
    platform (`_hand`), with a prompt ID of the link, the event, the reason and the head key, so a notice handed twice
    is one; a `tell` out of form is dropped. A session that cannot take a notice now gets it again after the next
    report while the link is assigned (`Memory.tells`): the notices of a link wait in the order the hub told them and
    are handed the oldest first, a newer one never replaces one that waits; an ended session is not told."""
    env: SessionEnv = deliverer.env
    kept = memory(env.context)
    current = {link.report_key for link in links}
    for link, tell in tells:
        found = _tell_notice(link, tell)
        if found is None:
            continue
        text, prompt_id, mark = found
        waiting = kept.tells.setdefault(link.report_key, [])
        if all(entry[3] != mark for entry in waiting):  # the same notice waits already: it keeps its prompt ID
            waiting.append((link.session_id, prompt_id, text, mark))
    for key, waiting in list(kept.tells.items()):
        if key not in current:
            del kept.tells[key]  # the link is assigned no more: nothing to hand it to
            continue
        while waiting and await _hand(deliverer, waiting[0][0], waiting[0][1], speaker.inline(waiting[0][2]), None):
            _line(env, f"auto_merge_told session_id={waiting.pop(0)[0]}")
        if not waiting:
            del kept.tells[key]


async def settled(deliverer: Any) -> None:
    """Step 8: the attempt rows the hub no longer awaits are reported no more (`automerge.settle`) - only IDs this
    question named; a hub that cannot be asked, or an older one without the route, changes nothing."""
    env: SessionEnv = deliverer.env
    sync = runtime(env.context)
    if sync is None:
        return
    ids = await automerge.unreported(env)
    if not ids:
        return
    try:
        answer = await sync.client.request("POST", automerge.SETTLED_TARGET, {"ids": ids})
    except (HubRefusal, HubTransportError) as failed:
        _line(env, f"settle_failed error={type(failed).__name__}")
        return
    named = answer.get("settled") if isinstance(answer, dict) else None
    await automerge.settle(env, [ident for ident in (named if isinstance(named, list) else []) if ident in ids])


async def _unopened(env: SessionEnv, item: dict[str, Any]) -> dict[str, Any] | None:
    """The report of an assigned link this device could not open (`_unread`); with the `auto_merge` of an order in its
    form, the outcome of the attempt it names, which is never carried out (step 7, `automerge.unopened_item`)."""
    found = _unread(item)
    if found is None:
        return None
    task, session, keys = str(item.get("task_id")), str(item.get("session_id")), automerge.Keys(b"", b"")
    target = automerge.Target(found["wg_id"], found["epoch"], found["tag"], task, session, "", 0, keys)
    try:
        merged = await automerge.unopened_item(env, target, item.get("auto_merge"))
    except Exception as exc:  # this link's auto-merge only: nothing is reported of it
        _line(env, f"auto_merge_failed session_id={session} error={type(exc).__name__}")
        merged = automerge.report(None)
    if merged is not None:
        found["auto_merge"] = merged
    return found


def _unread(item: dict[str, Any]) -> dict[str, Any] | None:
    """The report of an assigned link this device could not open (step 5): `checking`, so the hub keeps its state and
    moves it behind the links not checked for longer (`polled_at`); None for an item without its names. Its
    `auto_merge` is added by `_unopened` (step 7)."""
    key = _notice_key(item)
    if key is None:
        return None
    wg_id, epoch, tag = key
    return {
        "wg_id": wg_id,
        "epoch": epoch,
        "tag": tag,
        "state": CHECKING,
        "conflict_key": None,
        "reason": REASON_UNOPENED,
    }


def _notice_key(item: dict[str, Any]) -> tuple[str, int, str] | None:
    try:
        return str(item["wg_id"]), int(item["epoch"]), str(item["tag"])
    except (KeyError, TypeError, ValueError):
        return None


async def own_forks(env: SessionEnv) -> dict[tuple[str, str, int], str]:
    """Candidate key -> the fork of each pull request a task opened from its identity's fork (`FORK_CANDIDATES`,
    `Memory.own_forks`)."""
    async with env.transaction() as conn:
        cur = await conn.execute(FORK_CANDIDATES)
        rows = await cur.fetchall()
    return {Candidate(str(row[0]), str(row[1]), int(row[2])).key(): str(row[3]) for row in rows}


def _prune_rules(kept: Memory) -> None:
    """Drop the rules of the bases no round of this tick asked for (`Memory.rules_asked`), so `Memory.rules` never
    grows with the bases the daemon ever watched; an entry whose read is still pending stays (a round waits for it)."""
    for key in [key for key, (_tip, reading) in kept.rules.items() if key not in kept.rules_asked and reading.done()]:
        del kept.rules[key]


def _keep_served(kept: Memory, links: list[Link], now: datetime) -> None:
    """Step 11: the state of every link whose `pull` names `served_until` is kept with the hub's `served_until`; any
    other state the hub no longer serves so is dropped (a merge stays until its `served_until`: it is final, and the
    merged link leaves the assignment after its report), and so is every entry whose `served_until` passed, so the map
    never grows with the links the daemon ever watched."""
    for link in links:
        key = link.report_key
        if link.hub is not None and link.hub.served_until is not None:
            kept.served[key] = (link.hub.state, link.hub.ended_at, link.hub.served_until)
        elif key in kept.served and kept.served[key][0] != MERGED:
            del kept.served[key]
    for key in [key for key, entry in kept.served.items() if now > entry[2]]:
        del kept.served[key]


def served_outcome(context: Any, link: tuple[str, int, str], now: datetime) -> tuple[str, datetime | None] | None:
    """Step 11, for the outcome round (`agent_runner.contexts.outcomes`): the outcome of the link `(wg, epoch, tag)` as
    the hub served it to this daemon's watch, while `now` is not past the hub's `served_until` - `merged` at GitHub's
    time (a merge is final), `open` for an open state -, None when the round must read the pull request itself: nothing
    served (an older hub, the switch off, a link the hub does not cover or whose reader's row is not current, a link
    watched on another device), a `served_until` that passed, a merge without its time, or a close (a pull request may
    be reopened, so a close costs one read as before). Nothing is ever taken without the hub's word."""
    found = memory(context).served.get(link)
    if found is None:
        return None
    state, at, until = found
    if now > until or state == CLOSED:
        return None
    if state == MERGED:
        return None if at is None else (state, at)
    return ("open", None)


def _keep_covered(kept: Memory, links: list[Link]) -> None:
    """Step 12: what the hub names of every link whose `pull` names `covered`; a link the hub names without it (the
    switch off, `UNCOVERED`) is covered no more, and neither is a link still assigned without the hub's state (its
    reader's state is no longer served: the hub books nothing for it and takes the device's report again once its pass
    wrote that the link left coverage, `UNSERVED`) or a link that left the assignment (`UNASSIGNED`: the hub books its
    end without this watch's report), except a merge, which is final. Why the coverage ended is kept for the outcome
    round's line (`uncovered`)."""
    named: set[tuple[str, int, str]] = set()
    for link in links:
        key, hub = link.report_key, link.hub
        named.add(key)
        if hub is not None and hub.covered:
            kept.covered[key] = Covered(hub.state, hub.covered_ended_at, hub.served_until, hub.head_sha, hub.base)
            kept.uncovered.pop(key, None)
        elif hub is not None or (key in kept.covered and kept.covered[key].state != MERGED):
            _uncover(kept, key, UNSERVED if hub is None else UNCOVERED)
    for key in [key for key, found in kept.covered.items() if key not in named and found.state != MERGED]:
        _uncover(kept, key, UNASSIGNED)
    kept.assigned.set()


def _uncover(kept: Memory, key: tuple[str, int, str], reason: str) -> None:
    """End the coverage of the link `key` (step 12) and keep why, only when it was covered."""
    if kept.covered.pop(key, None) is not None:
        kept.uncovered[key] = reason


def uncovered(context: Any, link: tuple[str, int, str]) -> str | None:
    """Why the coverage of the link `(wg, epoch, tag)` ended since the outcome round last asked (step 12; `UNASSIGNED`,
    `UNSERVED`, `UNCOVERED`), once; None otherwise."""
    return memory(context).uncovered.pop(link, None)


def covered_outcome(
    context: Any, link: tuple[str, int, str], now: datetime
) -> tuple[str | None, datetime | None] | None:
    """Step 12, for the outcome round (`agent_runner.contexts.outcomes`): None when the hub does not cover the link
    `(wg, epoch, tag)` - the round reads it as before; else the hub's outcome of it, never read at GitHub: `merged` at
    GitHub's time (final), `closed` at GitHub's time and `open` while `now` is not past the hub's `served_until`, and
    `(None, None)` when nothing current is named (an end without its time, a close or an open state past
    `served_until` or without it: a pull request may be reopened, so an outdated close never counts as ended)."""
    found = memory(context).covered.get(link)
    if found is None:
        return None
    if found.state == MERGED:
        return (found.state, found.ended_at) if found.ended_at is not None else (None, None)
    if found.served_until is None or now > found.served_until:
        return (None, None)
    if found.state == CLOSED:
        return (found.state, found.ended_at) if found.ended_at is not None else (None, None)
    return ("open", None)


def lists_core(context: Any, repo: str) -> bool:
    """Whether the newest assignment listed `repo` as a core repository (`core_repos`): only a pull request of one is
    named to the hub in the clear (`agent_runner.contexts.outcomes`)."""
    return repo.lower() in (memory(context).core_repos or frozenset())


def covered_pull(context: Any, link: tuple[str, int, str]) -> tuple[str, str] | None:
    """The merged head and base the hub named of a covered merged link (step 12), for the review facts of the merge
    (`agent_runner.contexts.obligations.read`); None for any other link."""
    found = memory(context).covered.get(link)
    if found is None or found.state != MERGED:
        return None
    return (found.head_sha, found.base)


def keep_covered_of(context: Any, links: set[tuple[str, int, str]]) -> None:
    """Drop the covered links that are not in `links`, the outcome round's work (step 12), so the map never grows with
    the links the daemon ever watched; the watch names a link it still assigns again at its next tick. Why a dropped
    link's coverage ended is dropped too (`uncovered`)."""
    kept = memory(context)
    for key in [key for key in kept.covered if key not in links]:
        del kept.covered[key]
    for key in [key for key in kept.uncovered if key not in links]:
        del kept.uncovered[key]


async def run_once(deliverer: Any) -> int:
    """One round (module docstring); the number of items reported."""
    env: SessionEnv = deliverer.env
    kept = memory(env.context)
    kept.round_at = datetime.now(UTC)
    found = await assignment(deliverer)
    if found is None:
        return 0
    links, notices, unopened = found
    _keep_served(kept, links, datetime.fromtimestamp(env.wall(), UTC))  # the outcome round's clock (`ContextEnv.now`)
    _keep_covered(kept, links)
    links += await local_links(env, links)
    kept.links = {link.candidate_key: link for link in links}
    kept.own_forks = await own_forks(env)
    # what the rounds keep per pull request is kept only for this tick's links, so it never grows with the sessions
    # the daemon ever held
    current = {link.candidate_key for link in links}
    for kept_map in (
        kept.clean_at,
        kept.sealed,
        kept.texts,
        kept.text_told,
        kept.text_own,
        _unconfirmed(env.context),
    ):
        for gone in [key for key in kept_map if key not in current]:
            del kept_map[gone]
    relayable = {key: notice for notice in notices if (key := _notice_key(notice)) is not None}
    gate = asyncio.Semaphore(PARALLEL)

    async def bounded(link: Link) -> dict[str, Any] | None:
        async with gate:
            return await _one(
                deliverer, link, None if link.local_only else relayable.get((link.wg_id, link.epoch, link.tag))
            )

    batch = pullbatch.Batch()  # one GraphQL query per repository and key for the round's reads (ADR-809 section 3)
    for link in links:
        # the hub decides the state of a covered link: the round reads none of it (step 2), only its title and text
        # while the hub asks for them (step 10), named to the same query once its identity is picked (`_hub_text`,
        # `pullbatch.want`)
        if _reads_github(link, kept.core_repos):
            batch.want(link.repo, link.number)
    kept.rules_asked, kept.standing = set(), {}
    with pullbatch.running(batch):
        items = [item for item in await asyncio.gather(*(bounded(link) for link in links)) if item is not None]
    _prune_rules(kept)
    by_key = {cast(Any, _notice_key(item)): item for item in items}
    reminded = await remind(deliverer, by_key)
    for key, one in reminded.items():
        by_key[key]["reminded"] = format_time(one.at)
    items += [entry for item in unopened if (entry := await _unopened(env, item)) is not None]
    if items:
        answers = await report(deliverer, items)
        await _acknowledged(env, reminded, answers)
        await answered(env, links, items, answers, deliverer)
    await settled(deliverer)
    return len(items)
