"""The device's part of the central conflict watch (ADR-608; hub side `agent_hub.contexts.watch`, 05-runner.md section
11.5).

The owner on 2026-12-04: every session working on a pull request with conflicts is told, fully automatically and
centrally. The branch keeper (`keeper`) alone saw only pull requests this device opened, only for a live main session
and only while it was `idle` or `suspended`; it told a conflict once per base tip, so a later head that conflicted
differently on the same tip was never told.

**One round** (`run_once`, in the branch keeper's tick, before the keeper's own round):

1. **Assignment**: `GET /v1/device/pr-watch` names every link of an open task whose newest main session is on this
   device (and, ADR-695 section 10 point 2, a link with an open auto-merge attempt also after its task closed) -
   whatever made the link (this task's `github.create_pull_request`, another task's, a person's `pr link`) - with that
   session and its state. Each link is opened with the workgroup key of its epoch (`crypto.context.
   open_pr_link`); a link this device cannot open (no key, a body that does not open) or whose session it does not
   hold is left out of the round (and reported `checking`, step 5). The links become the keeper's candidates too
   (`extra`), so an idle or suspended session gets its notice from the keeper with the conflicting files, as before -
   and the keeper merges a clean base into such a branch as into its own (also into a pull request a person linked to
   the task: the link says the task works on it).
1a. **Pull requests a task continues** without a link of its own (the link belongs to the task that opened it, or
   there is none): every pull request a task on this device brought its base into with `github.merge_base` (any of
   its sessions on this device: `LOCAL` reads this device's operation journal) is watched while the task's newest
   main session is live (`local_links`, at most `LOCAL_MAX` besides the assigned ones and the task's own pull
   requests, newest session first), the same way, with a tag under the workgroup's newest epoch - told to that live
   session only, by the watch itself in every live state (it is never
   the keeper's candidate: the keeper would merge into a branch of a pull request that belongs to another task). It
   is never reported to the hub and never sealed for it (the hub keeps state and notices per link of a task, and this
   task has none); a failed session of such a task is not started again for it.
2. **State from the hub** (ADR-1316 P3, `_hub_round`): an item that carries `pull` names the state the hub derived
   from its reader of ADR-1137 for the link's pull request of a core repository (`agent_hub.contexts.watch`, "The state
   from the hub's reader") - `merged`, `closed`, `checking`, `conflict` or `clean` -, which the round reports as it is:
   this device decides no state of such a link and reads none of it at GitHub. It carries out only what the hub asks
   for and still needs GitHub, with the task's identity (below): the conflicting files and the notice of a conflict
   (steps 3 and 4, the keeper's merge, P9), on exactly the head and base tip the hub names (`head_sha`, `base_sha`, the
   conflict's key and row; only their merge base is read, `_on_hub_tip`, never a tip of its own), and the title and
   text (step 10, P7) while the hub says they are due (`text_due`), whose judgement it reports with the hub's mark
   (`text_mark`). A skip of that identity, a low quota or no connection then ends only a conflict's round; every other
   state is reported as the hub sent it. The hub names no fork: a conflict reads the pull request (`GET /pulls/{n}`,
   one read the text's read serves when the hub asks for both) for its head repository before its notice and
   `keeper.moved` are decided, exactly as a link read at GitHub (`_fork_of`: a person's fork, or the task's own after
   its session moved device, is told `FORKED`); the fork stays the keeper's candidate's while the link is assigned,
   and a link never read so takes the fork of the task's own fork pull request (`Memory.own_forks`), else none. A
   `pull` that names another pull request than the link opens to, or is out of form, is ignored. A link the reader
   may cover (`_covered`: a link of the core organization of a repository the assignment's `core_repos` lists) whose
   item carries no `pull` - the round before its first report named it, or a reader that does not keep the repository
   current - is `checking` with `pending` and read nowhere: there is no device fallback (ADR-1316 section 5); the hub
   shows its reader's state. Every other link - another organization, a repository the reader does not read, which
   the hub's coordination does not cover yet (D-2 of ADR-1316), or a link the hub marks `unbound` (its records do not
   tie the named pull request to the link's task, so it does not cover it) - is read at GitHub as follows
   (`_reads_github`).
2a. **State read at GitHub** (a link the reader does not cover): per link, with the identity the task's
   operations use (as the keeper, `keeper._client_data`: one of the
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
   head's last push, which says nothing about that), so a conflict is only told once the merge of the current base tip
   into the head confirms it (step 3, `_paths`) - for a pull request from
   a fork too, whose head commit the repository holds (c92f3ca0: such answers told conflicts git and GitHub did not
   find on the current base); until then the link is `checking`. The conflict's opaque key binds the base tip and the
   head (`crypto.prnotice.conflict_key`).
3. **A new conflict** gets its keeper row (`runner.branch_keeper`, outcome `conflict`, per session, pull request and
   base tip) with the conflicting files the keeper's merge computes (also for a pull request from a fork, c92f3ca0; a
   fork's row written before holds none): a base tip
   without a row, or a row of this tip whose head moved and whose conflicting files changed - then the row is renewed
   (new head, files and time, so a new notice ID; `findings` stays) and the keeper's memory of the candidate is
   dropped. The same files on a new head are the same conflict: only the row's head moves and it is not told again -
   only for files the merge named (`_named`; a fork's empty list and `UNNAMED` prove nothing: a new head is a new
   conflict). A conflict that comes back after the pull request was read `clean` (`Memory.clean_at`, else the state
   the hub keeps for the link) is new on any head, also with files the session was told before on this or another tip:
   rows made before that read count for nothing, the row made for it is the current conflict whoever hands it. A
   row the keeper is merging in (`merging`) is left alone, and so is a row of another outcome whose
   notice the keeper has not handed over yet while the keeper's round will hand it (it goes first; the round reports
   `checking`); for a session the keeper does not tell, the conflict replaces such a row. A merge that needs more
   file contents than the keeper reads (`too_many_blobs`), a tree GitHub lists only truncated (`size_exceeded`), and
   a conflict GitHub reports in two rounds of the watch on the same base tip and head although the keeper's merge finds
   none (a rename on both sides, which that merge does not detect; one round of disagreement is GitHub's older base and
   is reported `checking`; the keeper's round counts none, c92f3ca0) are told without their file list (`UNNAMED`). A
   conflict the hub names (step 2) needs no such confirmation: a merge on its tip and head that finds none tells it
   `UNNAMED` in the first round.
4. **Delivery** of a row that was not told, by the state of the session:
   - `idle`, `suspended`: the keeper's round that follows hands it over (`keeper._settled`), exactly as its own notices;
     the watch hands it over itself (`_hand`, resumed when suspended) where the keeper does not: a pull request the task
     only continues (step 1a; `_watch_tells`) and a pull request whose head branch is protected in the workgroup (the
     keeper leaves it alone, `keeper._keep`);
   - `working` and the start states after the agent came up (`agent_starting`, `prompt_delivering`): handed to the
     guest at once (`_hand`). The guest holds a prompt of a working session until the turn ends and meanwhile tells the
     agent with every tool answer to end its turn (`agent_guest.waiting`, #498): the turn is never interrupted and the
     notice arrives at its next step. A prompt of a person that waits for the session comes first; the notice follows in
     a later round. A person's prompt that arrives while the guest holds the notice comes after it, in arrival order
     like two instructions (#498): the agent is told with the first tool answer of the notice's turn to end it, so the
     person's prompt follows after that step. A session that holds or took a notice of the same conflicting files for
     an older base tip and the same head gets no second one while it is in a turn (each notice asks it to end the
     turn, and it may be fixing them): the new tip's row stays untold until the session is idle (`_knows`);
   - `failed`, `stopped`: no session of this device can take it. The notice text is sealed for the hub
     (`crypto.prnotice.seal_notice`, with the person of the session's last turn while that person still writes in the
     workgroup, else none) and reported (`notice`); the hub keeps it and starts a new main session of the open task
     where the platform may (`agent_hub.contexts.watch`). The device that gets that session hands it over (`relayed`).
   A notice is attributed to the person of the session's last turn, else - for a session without one, such as one the
   hub started - to the person sealed into a notice the hub relays for the link, also when its conflict changed since
   (`_acting`); the name is attribution in the audit only, the notice's turn acts with the task's access (ADR-636).
   Every hand-over re-checks that person (`acting.still_acting` in `_hand`, as the keeper's `notify`): a person who
   no longer writes in the workgroup is named by nobody, the notice still arrives.
   A notice counts as told only once the session's agent took it (`_accepted`: its platform prompt is accepted); until
   then it is handed over and not handed again (one prompt ID per row, `keeper.prompt_id`, also for a relayed notice).
   One prompt ID carries one text - the guest refuses the same ID with another text (`id_conflict`) -: the watch
   builds a row's notice as the keeper does (`_notice`: `keeper.notice_of` with the migration note of
   `keeper.recall`), so whichever of them hands it again, the guest takes it.
   A notice the agent will not take any more (`_lost`) makes the conflict untold again: a session that ended (the
   guest's hold went with it) gets it sealed for the hub like any conflict of an ended session, and an idle or
   suspended one gets it handed again once it stayed untaken for `REHAND_S` (the guest withdrew it). A notice the
   agent takes after its row was made untold again (the guest typed it a moment after) is told all the same: a row
   whose prompt ID is accepted counts as told, also when it is marked untold.
5. **Report**: `POST /v1/device/pr-watch` with every link's state, its key and - when the session's agent took the
   row's notice and its head is the current one - the session told (`told_session_id`). A link the round could not
   read or this device could not open is reported `checking`: the hub keeps its stored state and its time and renews
   only `polled_at`, so the link goes behind the ones not reported for longer and never holds the head of every
   assignment. A conflict the hub reports as told already (`told_key`) is not told again here: the session that took
   it handed its context on. An item of a link of the core organization (`core` of the assignment item) whose
   repository the assignment lists (`core_repos`) names its pull request in the clear (`pull {repo, number}`,
   `_pull_named`), as an involvement row does (ADR-1137 section 6), so the hub can join the link to its reader's row
   once its own records tie that pull request to the link's task (step 2), with the hub's `text_mark` of a judgement
   of the title and text the hub asked for (step 10); every other item names none, and so does every item to a hub
   that lists none (an older hub refuses `pull`).
6. **Relayed notices** (`notices` of the assignment): the notice the hub keeps for a link is handed over in that link's
   round, and only when the round read the same conflict (same key, neither told nor handed over yet) for the link's
   session; it carries the prompt ID of the conflict's row and the text the round built for that row (`Found.text`;
   the sealed text only when the round built none), so it and the round's own notice (same text, same person) are one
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
   background work `automerge.KIND`, never the round's `keeper` or `other` (`_auto_merge`; `automerge` module
   docstring, "Consumer").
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
   is in `fixing` (`_fixing`, the repository compared without case). Such a link's conflict is read and reported as
   before, with `handed`, but neither the watch, a relayed notice nor the keeper hands a notice of it, and nothing is
   sealed for a start (`extra` takes the link out of the keeper's candidates): one prompt per conflict. Another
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

The rounds of the links run at the same time, at most `PARALLEL` at once. Every failure is logged per link and ends
only that link's round; a hub that cannot be reached ends the round (the
next tick tries again). Nothing is logged with a repository, branch or path.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from agent_runner import bulkio
from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto import context as crypto
from agent_runner.crypto import prnotice
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.github import (
    automerge,
    keeper,
    merge_base,
    ops,
    pull_text,
    pullbatch,
    pulls,
    quota,
    snapshot,
    text_rules,
)
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.guestlink.errors import GuestError
from agent_runner.operations.extensions import CheckFailed, OperationFailed
from agent_runner.operations.rules import branch_valid, protected
from agent_runner.orgs.keys import load_scope_key
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.deliver import HOLD_S
from agent_runner.prompts.resume import RESUMED, vm_running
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
ENDED = records.FINAL
CONFLICT, CLEAN, CHECKING, MERGED, CLOSED = "conflict", "clean", "checking", "merged", "closed"
REASON_PENDING, REASON_UNOPENED, REASON_QUOTA, REASON_NOT_CONNECTED, REASON_GITHUB, REASON_FAILED = (
    "pending",
    "unopened",
    "quota",
    "not_connected",
    "github",
    "failed",
)
REASON_HANDED, REASON_WAITING, REASON_IN_TURN, REASON_KEEPER = "handed", "waiting", "in_turn", "keeper"
"""Why a report did not read the link or did not tell its conflict (step 5, `Found.reason`): what happened this round,
reported as it is; the hub decides what it means (`agent_hub.contexts.watch.DEVICE_REASONS`)."""
SKIPPED = frozenset({"owner_gone", "no_owner", "identity", "repo_not_allowed", "not_connected"})
"""The keeper's skips (`keeper.Skip`) the round reports by their own name; `quota_low` is `REASON_QUOTA`, any other
`REASON_FAILED` (step 5, `_reason_of`)."""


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

    def as_pull(self) -> dict[str, Any]:
        """The fields of a GitHub answer the round reads of a pull request (`_deliver`, `keeper_skips`)."""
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
    return HubPull(str(state), str(head), head_sha, str(base), base_sha, due, mark)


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
    tell: bool = False
    """The hub orders this link's conflict told by the watch itself (`tell` of the assignment item, ADR-608 amendment
    2026-12-12): also an idle or suspended session gets the round's notice, not only the keeper's (step 4)."""
    fixing: bool = False
    """The hub's open order "fix merge conflicts" is for this link's pull request (it is in the item's
    `auto_fix.fixing`, `_fixing`), so its conflict gets no notice of the watch, a relay or the keeper (step 9)."""
    core: bool = False
    """The link's workgroup belongs to the core organization (`core` of the item): the report names its pull request in
    the clear when the hub lists the repository (`Memory.core_repos`, step 5)."""
    hub: HubPull | None = None
    """The hub's state of the link's pull request (step 2), None while it serves none."""
    unbound: bool = False
    """The hub's records do not tie the pull request a report named to the link's task (`unbound` of the item): the
    hub's reader does not cover the link (step 2)."""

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
    fork: str = ""
    base_sha: str = ""
    """The base tip of a conflict (its keeper row)."""
    text: str | None = None
    """The text of the conflict row's notice, built in the round when a relayed notice waits for the link (`_notice`):
    `relayed` hands it under the row's prompt ID, so one ID carries one text."""
    untold: list[str] = field(default_factory=list)
    """The earlier merges `text` names (`keeper.notice_of`): told once `relayed` handed it (`keeper.told_earlier`)."""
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

    links: list[Link] = field(default_factory=list)
    forks: dict[tuple[str, str, int], str] = field(default_factory=dict)
    """Candidate key -> the fork a pull request comes from (`keeper.Candidate.fork`)."""
    own_forks: dict[tuple[str, str, int], str] = field(default_factory=dict)
    """Candidate key -> the fork of a pull request the task opened from its identity's fork, as the keeper names it
    (`keeper.FORK_CANDIDATES`): the notices of the watch and the keeper name one fork, so one prompt ID has one text."""
    sealed: dict[tuple[str, str, int], tuple[tuple[str, str | None, datetime], str]] = field(default_factory=dict)
    """Candidate key -> ((conflict key, acting person, time of the conflict row), the sealed notice) of an ended
    session's conflict (`_deliver`): built once per conflict, row and person, reported again as it is."""
    clean_at: dict[tuple[str, str, int], datetime] = field(default_factory=dict)
    """Candidate key -> when a round last read the pull request `clean` (`_clean_since`): a keeper row of a conflict
    made before that is one the session fixed, so a conflict now is new, also on a base tip and with files the session
    was told before (`_conflict_row`, `_knows`); a row made after it is the current conflict, whoever handed it."""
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


def memory(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if not isinstance(found, Memory):
        found = Memory()
        setattr(context, ATTRIBUTE, found)
    return found


def _line(env: Any, text: str) -> None:
    env.log(f"runner.github watch {text}")


def extra(context: Any, local: list[keeper.Candidate]) -> list[keeper.Candidate]:
    """The assigned links the keeper's own query does not name, as its candidates (step 1); never a pull request a task
    only continues (step 1a), whose branch the keeper must not merge into. A link with an open order of the hub (step
    9) is no candidate of the keeper at all: it is also taken out of `local`, the keeper's own candidates, so the keeper
    hands no conflict notice beside the order."""
    kept = memory(context)
    fixing = {link.candidate_key for link in kept.links if link.fixing and not link.local_only}
    local[:] = [item for item in local if item.key() not in fixing]
    known = {item.key() for item in local} | fixing
    found: list[keeper.Candidate] = []
    for link in kept.links:
        if link.local_only or link.candidate_key in known:
            continue
        known.add(link.candidate_key)
        found.append(
            keeper.Candidate(
                link.session_id, link.repo, link.number, kept.forks.get(link.candidate_key, ""), link.task_id
            )
        )
    return found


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
        tell=item.get("tell") is True,
        fixing=(repo.lower(), number) in _fixing(item),
        core=item.get("core") is True,
        hub=_hub_pull(item.get("pull"), repo, number),
        unbound=item.get("unbound") is True,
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
hub assigns to the task and those the task opened itself (the keeper's candidates, `keeper.CANDIDATES`, which a link
of the task watches; one the hub does not assign this time - more than `ASSIGNED_MAX`, a link the device cannot open -
is never told beside the keeper), newest session first: the bound `LOCAL_MAX` never holds back a newer session's pull
request for an older one's or for an assigned one."""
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
    """A prompt of a person comes first (as the keeper's `_interrupted`): one waits for the session - wanted by the
    deliverer, routed to it, or stored for its task and not routed yet (its routing follows within `HOLD_S`) -,
    or the session is no longer live on this device in `ACTIVE` or `HELD`."""
    env: SessionEnv = deliverer.env
    if session_id in deliverer.wanted:
        return True
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        rows = [] if session is None else await queue.open_rows(conn, session_id)
        coming = session is not None and await queue.unrouted_recent(conn, session.task_id, HOLD_S)
    return session is None or session.state not in keeper.ACTIVE | HELD or bool(rows) or coming


async def _ready(deliverer: Any, session_id: str) -> bool:
    """The session may take a notice now (`_hand`): live on this device in `ACTIVE` or `HELD`, no pause holding it, no
    prompt of a person waiting for it (`_waits`: that one comes first), and resumed when it was suspended."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
    if session is None or credit.deferred(env, session) or await _waits(deliverer, session_id):
        return False
    # the resume (a VM start) runs without the session's lock: an instruction never waits for it
    return session.state != "suspended" or await deliverer.resumer.resume(session) == RESUMED


async def _hand(deliverer: Any, session_id: str, prompt_id: str, text: str, actor: str | None) -> bool:
    """Hand a notice to a live session of this device (step 4): an `idle`/`suspended` one (resumed for it), or one in
    `HELD`, whose guest holds it until the agent can take it. False when it must wait for a later round: a prompt of a
    person waits - also one that arrived while the session was resumed (checked again before and inside the lock, as
    the keeper's `_switch`) -, a pause holds the session, the deliverer's lock is taken, the guest refused."""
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
            if row is None:
                return False
            async with env.transaction() as conn:
                # the person the notice is attributed to only while that person still writes in the workgroup (as
                # the keeper's `notify`); otherwise the notice still arrives and its audit names nobody (ADR-636)
                acts = await acting.still_acting(env.context, conn, session_id, actor)
                await acting.continuation(
                    conn, session_id=session_id, prompt_id=prompt_id, actor_id=acts, cause=keeper.CAUSE
                )
            async with await env.client(row) as guest:
                await speaker.register(
                    env, guest, vm_id=row.id, session_id=session_id, prompt_id=prompt_id, text=text, line=keeper.LINE
                )
    except (GuestError, RunnerError) as exc:
        _line(env, f"notice_failed session_id={session_id} code={exc.code}")
        return False
    return True


# -- steps 2 and 3: one link -----------------------------------------------------------------------------------------


def _mergeable(found: dict[str, Any]) -> str:
    """GitHub's answer as a state (step 2): `mergeable` false a conflict (which `_paths` confirms on the current base
    tip), null `checking` - also with the `mergeable_state` `dirty` of an earlier computation, which is no conflict on
    the current base (c92f3ca0) -, else `clean`."""
    if found.get("mergeable") is False:
        return CONFLICT
    return CHECKING if found.get("mergeable") is None else CLEAN


UNCONFIRMED_ATTRIBUTE = "_watch_unconfirmed"


def _unconfirmed(context: Any) -> dict[tuple[str, str, int], tuple[str, str]]:
    """Candidate key -> (base tip, head) of the last round whose merge found no conflict GitHub reports (`_paths`); one
    entry per pull request, kept only for the links of the current tick (`run_once`)."""
    found: dict[tuple[str, str, int], tuple[str, str]] | None = getattr(context, UNCONFIRMED_ATTRIBUTE, None)
    if found is None:
        found = {}
        setattr(context, UNCONFIRMED_ATTRIBUTE, found)
    return found


async def _paths(
    env: SessionEnv,
    client: GitHubClient,
    item: keeper.Candidate,
    read: keeper.Pull | None = None,
    *,
    hub: HubPull | None = None,
) -> list[str] | None:
    """The conflicting files of the keeper's merge of the current base tip into the pull request's head - also of a
    head in a fork, read in the repository (`keeper.read` with `forks`, c92f3ca0). `read`: the pull request the
    keeper's watch of a fork read already (`keeper.watch`); that round only tells what the merge finds - a disagreement
    with GitHub is neither recorded nor counted there, so a stale answer GitHub gives the watch and then the keeper in
    one tick is never taken for its second report (review 1 of c92f3ca0). None when the head contains the
    current base tip, or when the merge finds none for the first time on this base tip and head: GitHub's state and
    the merge disagree, which they do for a round when GitHub computed `mergeable` against an older base - nothing is
    told yet. `[UNNAMED]` when the merge
    cannot name the files here: it needs more file contents than the keeper reads (`too_many_blobs`), GitHub truncates
    a tree listing (`size_exceeded` of `merge_base.tree_files`), or GitHub still reports the conflict on the same base
    tip and head in the watch's next round although the merge finds none (a conflict the keeper's merge does not see,
    such as
    a rename on both sides, which it has no detection of) - the conflict GitHub reports is told, `github.merge_base`
    names the files. `hub`: the hub's state of the conflict (step 2) - the merge takes its head and base tip, the
    conflict's key and row, and reads only their merge base (`_on_hub_tip`), never the pull request or a tip of its
    own; the hub's conflict needs no confirmation by the merge, so a merge that finds none answers `[UNNAMED]` at once,
    with no round of disagreement (GB-45)."""
    if read is not None:
        pull: keeper.Pull | None = read
    elif hub is not None:
        pull = await _on_hub_tip(client, item.repo, hub)
    else:
        pull = await keeper.read(client, item.repo, item.number, forks=True)
    if pull is None or pull.merge_base_sha == pull.base_sha:
        return None
    conflicts = await _merged(env, client, item, pull)
    if conflicts is None:
        return [UNNAMED]
    unconfirmed = _unconfirmed(env.context)
    if conflicts:
        unconfirmed.pop(item.key(), None)
        return sorted(conflicts)
    if hub is not None:
        # the hub's conflict is the state (step 2): the merge only names files, it confirms nothing - one that finds
        # none tells the conflict at once without its files, with no round of disagreement
        return [UNNAMED]
    # the keeper's round (`read`) neither records nor counts a disagreement: only the watch counts GitHub's reports
    state = (pull.base_sha, pull.head_sha)
    if read is None and unconfirmed.get(item.key()) == state:
        return [UNNAMED]  # GitHub reported the conflict a second time on this tip and head: it is one
    if read is None:
        unconfirmed[item.key()] = state
    return None


async def _merged(env: SessionEnv, client: GitHubClient, item: keeper.Candidate, pull: keeper.Pull) -> set[str] | None:
    """The conflicting files of the keeper's merge of `pull`'s base tip into its head (`_paths`), in a scratch of its
    own; None when the merge cannot name them here (`too_many_blobs`, `size_exceeded`)."""
    # one scratch per session and pull request: links of one session to two repositories run at the same time
    name = f"watch-{item.session_id}-{hashlib.sha256(item.repo.lower().encode()).hexdigest()[:12]}-{item.number}"
    try:
        head = await merge_base.tree_files(client, item.repo, pull.head_sha)
        scratch = await bulkio.run(snapshot.fresh, env.context, name, item.task_id or None)
        try:
            found = await keeper.compute(
                env.context, client, item.repo, pull, head, scratch=scratch, task_id=item.task_id or None
            )
        finally:
            await bulkio.run(snapshot.remove, env.context, name)
    except keeper.Skip as skip:
        if str(skip) != "too_many_blobs":
            raise
        return None
    except OperationFailed as failed:
        if failed.code != "size_exceeded":
            raise
        return None
    return set(found.conflicts)


UNNAMED = keeper.UNNAMED
"""The file list of a conflict whose files the keeper's merge cannot name here (`_paths`)."""


def _named(paths: list[str]) -> bool:
    """The merge named the conflicting files: neither a fork's empty list nor `UNNAMED`. Only named files make two
    conflicts the same (step 3, `_knows`)."""
    return bool(paths) and paths != [UNNAMED]


ROW = (
    "SELECT outcome, head_sha, conflicts, created_at, notified_at FROM runner.branch_keeper"
    " WHERE session_id = %s AND repo = %s AND number = %s AND base_sha = %s"
)


async def _row(
    env: SessionEnv, item: keeper.Candidate, base_sha: str
) -> tuple[str, str, list[str], datetime, datetime | None] | None:
    async with env.transaction() as conn:
        cur = await conn.execute(ROW, (*item.key(), base_sha))
        found = await cur.fetchone()
    if found is None:
        return None
    return str(found[0]), str(found[1]), list(found[2]), found[3], found[4]  # the last: when it was told, or None


async def _conflict_row(
    env: SessionEnv,
    client: GitHubClient,
    item: keeper.Candidate,
    base_sha: str,
    head_sha: str,
    *,
    keeper_tells: bool,
    clean_since: datetime | None = None,
    hub: HubPull | None = None,
) -> tuple[str, str, list[str], datetime, datetime | None] | None:
    """Step 3: the keeper row of the conflict on this base tip, written or renewed when the conflict is new; None when
    there is nothing to tell yet: a merge of the keeper in progress, an untold row of this tip and head with another
    outcome (the keeper's merge found no conflict, GitHub has not caught up), an untold keeper notice of another
    outcome the keeper will hand first, or a merge that finds no conflict. `keeper_tells`: the keeper's round hands
    this session its notices (an idle or suspended session of an assigned link); `clean_since`: when the pull request
    was last read `clean` (`_clean_since`) - a row made before that is a conflict the session fixed, so the one now is
    new on a new head also with the row's files; `hub`: the hub's state of the conflict, whose head and base tip the
    merge takes (`_paths`)."""
    row = await _row(env, item, base_sha)
    returned = row is not None and clean_since is not None and row[3] < clean_since
    if row is not None and row[0] == keeper.MERGING:
        return None
    if row is not None and row[1] == head_sha and (row[0] == keeper.CONFLICT or row[4] is None):
        # this tip and head were acted on: a conflict row is the current one; an untold row of another outcome is the
        # keeper's merge finding no conflict, which GitHub has not caught up with yet. A told one (`behind`,
        # `findings`, `no_workflows`) goes on to the merge below: a conflict GitHub reports there in two rounds is
        # one the keeper's merge cannot see (`_paths`), and it replaces the row
        return row if row[0] == keeper.CONFLICT else None
    if keeper_tells and row is not None and row[0] != keeper.CONFLICT and row[4] is None:
        # a notice of the keeper on this tip (a merge note, findings, behind) was not handed over yet and the keeper's
        # round will hand it: it goes first, the watch renews the row only once it was told. A session the keeper does
        # not tell (working, ended, or a pull request it only continues) would never get it: the conflict replaces it,
        # and `github.merge_base` then rebuilds what that notice was about.
        return None
    paths = await _paths(env, client, item, hub=hub)
    if paths is None:
        return None
    held = (
        row is not None
        and row[4] is not None
        and await _held(env, item.session_id, keeper.prompt_id(item, base_sha, row[3]))
    )
    async with env.transaction() as conn:
        if row is None:
            await conn.execute(
                "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome, conflicts)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (*item.key(), base_sha, head_sha, keeper.CONFLICT, json.dumps(paths)),
            )
        elif row[0] == keeper.CONFLICT and sorted(row[2]) == paths and ((_named(paths) and not returned) or held):
            # the same conflict on a new head: the session knows it, only the head moves - for files the merge named,
            # unless the pull request was clean in between (a fixed conflict that came back is a new one); two unknown
            # lists (a fork's or `UNNAMED`) are no proof of the same conflict, so such a conflict is told again on a new
            # head, but not while the notice handed for it still waits for the agent (`held`: the same text again would
            # only be a second copy of it)
            await conn.execute(
                f"UPDATE runner.branch_keeper SET head_sha = %s WHERE {keeper.ROW_WHERE}",
                (head_sha, *item.key(), base_sha),
            )
        else:
            await conn.execute(
                # a told row of this tip, or an untold one of another outcome for a session the keeper does not tell:
                # the new conflict replaces it (`merge_sha` cleared); `findings` stays (`keeper.findings_told`)
                "UPDATE runner.branch_keeper SET head_sha = %s, outcome = %s, merge_sha = NULL, conflicts = %s,"
                f" created_at = now(), notified_at = NULL WHERE {keeper.ROW_WHERE}",
                (head_sha, keeper.CONFLICT, json.dumps(paths), *item.key(), base_sha),
            )
    keeper.seen(env.context).pop(item.key(), None)
    keeper.quiet_heads(env.context).pop(item.key(), None)
    return await _row(env, item, base_sha)


async def _actor(env: SessionEnv, session_id: str) -> str | None:
    """The person of the session's last turn while that person still writes in the session's workgroup
    (`acting.still_acting`), for the attribution of a notice only (step 4, ADR-636); None otherwise, and None for a
    typed turn (`acting.typed_turn`): its person is the attached writer, a guess, which a notice the watch hands or
    seals for the hub never names - its turn would not be typed, so the guess would be named as a co-author and passed
    on (ADR-636 point 5); such a notice is attributed to nobody and acts for the task owner, as the keeper's."""
    async with env.transaction() as conn:
        if await acting.typed_turn(conn, session_id):
            return None
        return await acting.still_acting(env.context, conn, session_id, await acting.turn_actor(conn, session_id))


async def _notice(
    env: SessionEnv,
    client: GitHubClient,
    item: keeper.Candidate,
    *,
    branch: str,
    base_ref: str,
    base_sha: str,
    row: tuple[str, str, list[str], datetime, datetime | None],
    hub: HubPull | None = None,
) -> tuple[str, list[str]]:
    """The text of the notice of the conflict row as the keeper hands it (`keeper.notice_of` with the migration note
    of `keeper.recall`, as the keeper's late hand-over of a row) and the earlier merges it names: the guest refuses one
    prompt ID with two texts (`id_conflict`), and the keeper or the watch may hand a row's notice again (`_lost`). A
    pull request from a fork, or a tree GitHub lists only truncated, gives the note none, as the keeper's
    (`keeper.recall`); any other failure of the note's reads ends the link's round, which tries again with the next
    tick, as the keeper's round does - never a notice without a note the keeper would hand with one. `hub`: the hub's
    state of the conflict, whose head and merge base on its tip the note takes (`_on_hub_tip`) instead of a read of the
    pull request and its tip."""
    conflict = keeper.Row(keeper.CONFLICT, None, row[2], row[3], False)
    if item.fork:
        read = None
    elif hub is not None:
        read = await _on_hub_tip(client, item.repo, hub)
    else:
        read = await keeper.read(client, item.repo, item.number)
    pull = keeper.Pull(branch, "", base_ref, base_sha, base_sha)
    migrations = ""
    if read is not None:
        pull = keeper.Pull(read.branch, read.head_sha, base_ref, base_sha, read.merge_base_sha)
        migrations = await keeper.recall(client, item, pull, conflict)
    return await keeper.notice_of(env, client, item, pull, conflict, migrations=migrations)


async def _sealed(
    env: SessionEnv,
    client: GitHubClient,
    link: Link,
    item: keeper.Candidate,
    *,
    actor: str | None,
    conflict: str,
    branch: str,
    base_ref: str,
    base_sha: str,
    row: tuple[str, str, list[str], datetime, datetime | None],
    hub: HubPull | None = None,
) -> str:
    """The sealed notice of an ended session's conflict row (`_notice`, `_seal`), built and sealed once per conflict,
    row and person: while the hub starts no session for it (a person's stop, a task HOT-51 gave up on) every tick
    reports the same sealed notice again, without the GitHub reads of its text (`Memory.sealed`)."""
    sealed = memory(env.context).sealed
    kept = sealed.get(link.candidate_key)
    state = (conflict, actor, row[3])
    if kept is None or kept[0] != state:
        text, _untold = await _notice(
            env, client, item, branch=branch, base_ref=base_ref, base_sha=base_sha, row=row, hub=hub
        )
        # the short form names no files and no notes: the device of the next session hands the row's full text
        short = keeper.notice_text(
            keeper.Row(keeper.CONFLICT, None, [UNNAMED], row[3], False),
            item,
            keeper.Pull(branch, "", base_ref, base_sha, base_sha),
        )
        kept = (state, _seal(link, actor=actor, conflict=conflict, text=text, short=short))
        sealed[link.candidate_key] = kept
    return kept[1]


def _seal(link: Link, *, actor: str | None, conflict: str, text: str, short: str) -> str:
    """The notice of a conflict of an ended session sealed for the hub (`prnotice.seal_notice`): its text, or - when
    that does not fit the sealed body (`prnotice.TEXT_MAX`: up to 50 long paths and a migration note can be longer) -
    `short`, the notice without its file list and notes, so the hub is told of every conflict and starts the next
    session; that session's device hands the row's full text (`relayed`, `Found.text`)."""

    def seal(body: str) -> str:
        return prnotice.seal_notice(
            link.key,
            wg_id=link.wg_id,
            epoch=link.epoch,
            tag=link.tag,
            task_id=link.task_id,
            actor=actor,
            conflict=conflict,
            text=body,
        )

    try:
        return seal(text)
    except CryptoError:
        return seal(short)


def _watch_tells(link: Link, session: LocalSession) -> bool:
    """The watch tells the session itself (step 4): in `HELD` or ended, and an idle or suspended one the keeper does
    not tell - of a pull request the task only continues (the keeper does not watch it, step 1a) - or whose conflict
    the hub orders told (`Link.tell`: untold for `TELL_AFTER_S` at the hub, or a notice waits for it); the keeper tells
    every other session, whoever started its last turn (it acts for the task owner, ADR-636)."""
    active = session.state in keeper.ACTIVE and (link.local_only or link.tell)
    return session.state in HELD | ENDED or active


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


HANDED_UNTAKEN = (
    "SELECT EXISTS (SELECT 1 FROM runner.platform_prompt WHERE session_id = %s AND prompt_id = %s"
    " AND accepted_at IS NULL)"
)


async def _held(env: SessionEnv, session_id: str, prompt_id: str) -> bool:
    """The notice of a row was handed to the session (`acting.continuation` stored its platform prompt) and its agent
    has not taken it yet: the guest holds it for the next step, or withdrew it (`_lost` then hands it again)."""
    async with env.transaction() as conn:
        cur = await conn.execute(HANDED_UNTAKEN, (session_id, prompt_id))
        row = await cur.fetchone()
    return bool(row and row[0])


async def _accepted(env: SessionEnv, session_id: str, prompt_id: str) -> bool:
    """The session's agent took the notice of a row (`acting.prompt_accepted` marks its platform prompt): one prompt ID
    per row, `keeper.prompt_id`, for the keeper's, the round's own and the relayed notice alike."""
    async with env.transaction() as conn:
        cur = await conn.execute(ACCEPTED, (session_id, prompt_id))
        row = await cur.fetchone()
    return bool(row and row[0])


KNOWS = (
    "SELECT base_sha, created_at FROM runner.branch_keeper WHERE session_id = %s AND repo = %s AND number = %s"
    " AND base_sha <> %s AND head_sha = %s AND outcome = 'conflict' AND notified_at IS NOT NULL"
    " AND conflicts::jsonb = %s::jsonb AND (%s::timestamptz IS NULL OR created_at > %s::timestamptz)"
)
HANDED = "SELECT EXISTS (SELECT 1 FROM runner.platform_prompt WHERE session_id = %s AND prompt_id = ANY(%s))"


async def _knows(
    env: SessionEnv,
    item: keeper.Candidate,
    base_sha: str,
    head_sha: str,
    paths: list[str],
    *,
    clean_since: datetime | None = None,
) -> bool:
    """The session was handed a notice of the same conflicting files of this pull request for another base tip and the
    same head: the conflict it knows is still open (a branch that moved since means the session acted - a fixed
    conflict that comes back in the same files is a new one, told at once: a row made before the pull request was last
    read `clean`, `clean_since`, is not known). Handed means its notice reached the session (`acting.continuation`
    stored its platform prompt under the row's `keeper.prompt_id`); a row the keeper only marked done without a notice
    (an untold conflict of an older tip it dropped, `keeper._settled`) is not known. Files the merge did not name
    (`_named`) are never known."""
    if not _named(paths):
        return False
    async with env.transaction() as conn:
        cur = await conn.execute(KNOWS, (*item.key(), base_sha, head_sha, json.dumps(paths), clean_since, clean_since))
        rows = await cur.fetchall()
        if not rows:
            return False
        ids = [keeper.prompt_id(item, str(row[0]), row[1]) for row in rows]
        cur = await conn.execute(HANDED, (item.session_id, ids))
        row = await cur.fetchone()
    return bool(row and row[0])


def _lost(session: LocalSession, notified_at: datetime) -> bool:
    """A notice handed to the session that its agent will not take any more: the session ended (the guest's hold went
    with it), or it is idle or suspended and the notice is older than `REHAND_S` (the guest withdrew it)."""
    if session.state in ENDED:
        return True
    return session.state in keeper.ACTIVE and (datetime.now(UTC) - notified_at).total_seconds() > REHAND_S


def _untold(link: Link, found: Found) -> None:
    """A conflict the round tells nothing of: the hub's open order is its prompt (step 9, reported `handed`), or there
    is nothing to tell yet (`_conflict_row`: `checking` with `pending`, reported once there is)."""
    if link.fixing:
        found.handed, found.reason = True, REASON_HANDED
        return
    found.state = CHECKING
    found.conflict_key = None
    found.reason = REASON_PENDING


async def _deliver(
    deliverer: Any,
    *,
    client: GitHubClient,
    session: LocalSession,
    link: Link,
    item: keeper.Candidate,
    pull: dict[str, Any],
    found: Found,
    relay_actor: str | None = None,
    keeper_skips: bool = False,
    relaying: bool = False,
    clean_since: datetime | None = None,
    hub: HubPull | None = None,
) -> None:
    """Steps 3 and 4 for a link GitHub reports as conflicting; `relay_actor` is the person sealed into a notice the hub
    relays for the link (step 6), to whom this round's notice is attributed when the session has no person of its own
    (`_acting`) - the round's notice of a conflict and the relayed one carry the same prompt ID, text and person, so
    whichever goes first is the one; `keeper_skips`: the keeper leaves this pull request alone (its head branch is
    protected in the workgroup), so the watch tells an idle or suspended session itself; `clean_since`: when the pull
    request was last read `clean` (`_conflict_row`, `_knows`); `hub`: the hub's state of a conflict (step 2), whose
    base tip and head are the conflict's key and row - the keeper's merge and the notice are computed on exactly them
    (`_on_hub_tip`), so the round reads no tip of its own."""
    env: SessionEnv = deliverer.env
    head, base_ref = pulls.ref_of(pull.get("head")), ops.obj(pull.get("base")).get("ref")
    if not branch_valid(base_ref):
        raise ops.invalid()  # as the keeper's `read`: a base ref GitHub should never answer
    base_ref = str(base_ref)
    tip = None if hub is None else hub.base_sha
    base_sha = tip if tip is not None else await merge_base._tip(client, item.repo, base_ref)
    found.base_sha = base_sha
    found.conflict_key = prnotice.conflict_key(link.mac, base_sha=base_sha, head_sha=head["sha"], tag=link.tag)
    acts = await _acting(env, session.id, relay_actor)
    tells = _watch_tells(link, session) or (keeper_skips and session.state in keeper.ACTIVE)
    # the hub's open order is the one prompt of the conflict (step 9): no row to tell, no notice, no relay, no seal
    row = (
        None
        if link.fixing
        else await _conflict_row(
            env, client, item, base_sha, head["sha"], keeper_tells=not tells, clean_since=clean_since, hub=hub
        )
    )
    if row is None:
        _untold(link, found)
        return
    _outcome, _head, paths, created, notified = row  # `_conflict_row` answers the row of this head
    notice = keeper.prompt_id(item, base_sha, created)
    taken_untold = notified is None and await _accepted(env, session.id, notice)
    if notified is None and (taken_untold or link.told_key == found.conflict_key):
        # the session's agent took the row's notice after the row was made untold again (`_lost` reset it a moment
        # before the guest typed it), or a session of the task took this conflict already (its successor holds its
        # context): it is told, and the keeper must not hand it again either
        found.told = taken_untold
        async with env.transaction() as conn:
            await conn.execute(
                f"UPDATE runner.branch_keeper SET notified_at = now() WHERE {keeper.ROW_WHERE}",
                (*item.key(), base_sha),
            )
        return
    if notified is not None:
        taken = await _accepted(env, session.id, notice)
        if taken or not _lost(session, notified) or link.told_key == found.conflict_key:
            # told once the session's agent took the notice; until then it was only handed over (the guest holds it
            # for the next step of a turn, #498) and is not handed again
            found.told, found.handed = taken, not taken
            found.reason = None if taken or link.told_key == found.conflict_key else REASON_HANDED
            return
        # the agent will not take the notice any more (`_lost`): the conflict is untold again - handed once more to a
        # live session (also by the keeper, whose memory of the candidate is dropped so its next round reads it), sealed
        # below for the hub when the session ended, which starts the next session for it
        async with env.transaction() as conn:
            await conn.execute(
                f"UPDATE runner.branch_keeper SET notified_at = NULL WHERE {keeper.ROW_WHERE}",
                (*item.key(), base_sha),
            )
        keeper.seen(env.context).pop(item.key(), None)
        keeper.quiet_heads(env.context).pop(item.key(), None)
    if relaying and session.state not in ENDED:
        # the text a relayed notice of this row is handed with (`relayed`): the row's own, one text per prompt ID
        found.text, found.untold = await _notice(
            env, client, item, branch=head["ref"], base_ref=base_ref, base_sha=base_sha, row=row, hub=hub
        )
    if not tells:
        # an idle or suspended session of an assigned link with an acting person is told by the keeper's round that
        # follows (step 4), or by a notice the hub relays for it (step 6)
        found.reason = REASON_KEEPER
        return
    if session.state in ENDED:
        if not link.local_only:  # a local link has no row at the hub, which cannot keep its notice (step 1a)
            found.notice = await _sealed(
                env,
                client,
                link,
                item,
                actor=acts,
                conflict=found.conflict_key,
                branch=head["ref"],
                base_ref=base_ref,
                base_sha=base_sha,
                row=row,
                hub=hub,
            )
        return
    if session.state in HELD and await _knows(env, item, base_sha, head["sha"], paths, clean_since=clean_since):
        # a session in a turn that holds or took a notice of these very files for an older base tip is not asked to end
        # its turn once more for each new tip (it may be fixing them): the row stays untold and is told once the
        # session is idle - by the keeper or the round - if the pull request still conflicts then
        found.reason = REASON_IN_TURN
        return
    if found.text is None:  # else built above for a relayed notice of this row: the same text, read once
        found.text, found.untold = await _notice(
            env, client, item, branch=head["ref"], base_ref=base_ref, base_sha=base_sha, row=row, hub=hub
        )
    await _hand_row(deliverer, session, item, found, notice=notice, acts=acts)


async def _hand_row(
    deliverer: Any, session: LocalSession, item: keeper.Candidate, found: Found, *, notice: str, acts: str | None
) -> None:
    """Hand the conflict row's notice (`found.text`, prompt ID `notice`) to a live session (`_hand`, step 4): handed,
    or `waiting` when a person's prompt, a pause or the session's lock comes first (a later round hands it)."""
    env: SessionEnv = deliverer.env
    if not await _hand(deliverer, session.id, notice, str(found.text), acts):
        found.reason = REASON_WAITING
        return
    async with env.transaction() as conn:
        await conn.execute(
            f"UPDATE runner.branch_keeper SET notified_at = now() WHERE {keeper.ROW_WHERE}",
            (*item.key(), found.base_sha),
        )
    await keeper.told_earlier(env, item, found.untold)
    found.handed = True  # told once its agent takes it (a later round, `_accepted`)
    found.reason = REASON_HANDED
    _line(env, f"told session_id={session.id} state={session.state}")


async def _scope(env: SessionEnv, link: Link) -> tuple[LocalSession, Any, Any, Any] | None:
    """The link's session, the operation scoped to its repository, the identity's data and the workgroup's settings
    (step 2); None for a session this device does not hold. The read acts for the task owner while the owner still
    writes in the session's workgroup (`acting.writing_owner`, as the keeper's round, ADR-636: the person of the last
    turn plays no part); otherwise `Skip("owner_gone")`, or `Skip("no_owner")` while the owner is not known, and no
    connection is used; a repository outside the workgroup's list is `Skip("repo_not_allowed")`, as the keeper's."""
    async with env.transaction() as conn:
        session = await records.get(conn, link.session_id)
        owner = None if session is None else await acting.writing_owner(env.context, conn, session)
    if session is None:
        return None
    if owner is None:
        raise keeper.Skip("owner_gone" if acting.task_owner(session) is not None else "no_owner")
    operation, data, settings = await keeper._client_data(env, session, owner)
    if not settings.allows(link.repo):
        raise keeper.Skip("repo_not_allowed")
    # the watch only reads: a company App's token for exactly this repository with `contents: read` and
    # `pull_requests: read` (the pull request and a ref, ADR-681)
    return session, ops.on_repo(operation, link.repo, ops.READ_CONTENTS), data, settings


def _clean_since(kept: Memory, link: Link) -> datetime | None:
    """When the pull request was last read `clean` (`Memory.clean_at`); with no read of this daemon (a restart, or a
    link the last assignments did not name), a link whose state the hub keeps is `clean` counts as read so at the hub's
    time of that report (`Link.checked_at`; now when the hub names none), None otherwise. That time is the hub's clock,
    which `_conflict_row` and `_knows` compare with the device's row times: a device clock a few seconds behind can
    take a row made just after the clean read for an older one and tell its conflict once more - never lose it, which
    would need the device more than a tick ahead of the hub (the device's requests are refused far earlier)."""
    if link.candidate_key not in kept.clean_at and link.state == CLEAN:
        kept.clean_at[link.candidate_key] = link.checked_at or datetime.now(UTC)
    return kept.clean_at.get(link.candidate_key)


def _ended(pull: dict[str, Any]) -> Found | None:
    if pull.get("merged") is True:
        return Found(MERGED)
    return Found(CLOSED) if pull.get("state") != "open" else None


async def _hub_round(
    deliverer: Any, link: Link, hub: HubPull, relay_actor: str | None = None, *, relaying: bool = False
) -> Found:
    """Steps 2 to 4 for a link with the hub's state (ADR-1316 P3): the state is the hub's and is reported as it is.
    GitHub is read only where the hub asks for it - the conflicting files and the notice of a conflict (steps 3 and 4,
    the branch keeper's merge, P9) and the title and text while `HubPull.text_due` (step 10, P7) -, with the identity
    the task's operations use (`_scope`). A skip of that identity (`keeper.Skip`) or a low quota ends the round only for
    a conflict, which cannot be told without it; the state of any other link is reported all the same."""
    env: SessionEnv = deliverer.env
    found = Found(hub.state, reason=REASON_PENDING if hub.state == CHECKING else None)
    if found.state in (MERGED, CLOSED):
        return found
    async with env.transaction() as conn:
        session = await records.get(conn, link.session_id)
    if session is None:
        return Found(CHECKING, reason=REASON_UNOPENED)  # this device holds no record of the session
    _hub_state(env, link, found)
    if not hub.text_due:
        await _hub_retell(deliverer, session, link, found)
        if found.state != CONFLICT:
            return found
    return await _hub_read(deliverer, link, hub, found, relay_actor=relay_actor, relaying=relaying)


def _fork_of(kept: Memory, link: Link, pull: dict[str, Any]) -> str:
    """The fork a pull request GitHub answered comes from (`head.repo.full_name`; empty for a branch of the repository
    itself, `(a deleted fork)` for a head repository GitHub names no more), under the keeper's name of the task's own
    fork, so both build one text for the row's prompt ID; kept for the keeper's candidate of the link
    (`Memory.forks`)."""
    head_repo = ops.obj(pull.get("head")).get("repo")
    name = ops.obj(head_repo).get("full_name") if head_repo is not None else None
    fork = "" if isinstance(name, str) and name.lower() == link.repo.lower() else str(name or "(a deleted fork)")
    if fork:
        fork = kept.own_forks.get(link.candidate_key, fork)
    kept.forks[link.candidate_key] = fork
    return fork


def _hub_state(env: SessionEnv, link: Link, found: Found) -> None:
    """The round's memory of a link with the hub's state (`_hub_round`): the time it was read `clean` and the fork of
    the keeper's candidate of it - the one a read of the pull request at GitHub named for it (`_fork_of`, kept while
    the link is assigned), else the task's own fork as the keeper names it, else none. The reader names no fork: a
    conflict takes it from the pull request itself before anything is decided on it (`_hub_conflict`)."""
    kept = memory(env.context)
    fork = kept.forks.get(link.candidate_key) or kept.own_forks.get(link.candidate_key, "")
    kept.forks[link.candidate_key] = fork
    found.fork = fork
    if found.state == CLEAN:
        kept.clean_at[link.candidate_key] = datetime.now(UTC)


async def _hub_conflict(
    env: SessionEnv, client: GitHubClient, link: Link, hub: HubPull, found: Found, *, pull: dict[str, Any] | None
) -> keeper.Candidate | None:
    """The keeper's candidate of a conflict the hub names, with its fork: the reader keeps none, so it is taken from
    the pull request at GitHub (`GET /pulls/{n}`, `pull` when the round read it for the text already) exactly as a link
    read at GitHub takes it (`_fork_of`) - a person's fork pull request, or the task's own after its session moved to
    another device, is told `FORKED`, never as a branch of the repository. None when the task moved a fork's pull
    request into the repository (`keeper.moved` on the hub's head): nothing to tell."""
    if pull is None:
        pull = await pulls.read_pull(client, link.repo, link.number, settled=False)  # `mergeable` is the hub's
    fork = _fork_of(memory(env.context), link, pull)
    found.fork = fork
    item = keeper.Candidate(link.session_id, link.repo, link.number, fork, link.task_id)
    if fork and await keeper.moved(env, item, hub.head_sha):
        return None
    return item


async def _on_hub_tip(client: GitHubClient, repo: str, hub: HubPull) -> keeper.Pull | None:
    """The pull request as the hub names its conflict (`HubPull`): its head and the base tip of the row's key, with
    their merge base - the one read of it at GitHub (`compare`), so the keeper's merge (`_paths`) and the notice
    (`_notice`) belong to exactly the tip and head the conflict's key and row bind; None without common history, as
    `keeper.read`."""
    assert hub.base_sha is not None  # `_hub_pull`: a conflict names its tip
    try:
        common = await merge_base._merge_base(client, repo, hub.base_sha, hub.head_sha)
    except CheckFailed:
        return None
    return keeper.Pull(hub.head, hub.head_sha, hub.base, hub.base_sha, common)


async def _hub_retell(deliverer: Any, session: LocalSession, link: Link, found: Found) -> None:
    """While the hub asks for no new judgement of the title and text (step 10), the notice of a broken one this daemon
    judged last is handed again - a session that could not take it in an earlier round gets it -, with no read and
    nothing reported: the hub keeps the judgement it has."""
    kept = memory(deliverer.env.context)
    judged, own = kept.texts.get(link.candidate_key), kept.text_own.get(link.candidate_key)
    if judged is not None and own is not None:
        await _text_tell(deliverer, session, link, found, judged=judged, own=own, report=False)


async def _hub_read(
    deliverer: Any,
    link: Link,
    hub: HubPull,
    found: Found,
    *,
    relay_actor: str | None,
    relaying: bool,
) -> Found:
    """What `_hub_round` reads at GitHub with the task's identity, as the hub asks: the title and text while
    `HubPull.text_due`, reported with the hub's mark (`Found.text_mark`), and, for a conflict, the fork of the pull
    request (`_hub_conflict`) and its row, files and notice on the hub's head and base tip (`_deliver` with `hub`). A
    skip of the identity, a low quota or no connection ends only a conflict's round (`checking` with the
    reason); the state of any other link stays the hub's."""
    env: SessionEnv = deliverer.env
    kept = memory(env.context)
    try:
        scope = await _scope(env, link)
    except keeper.Skip:
        if found.state == CONFLICT:
            raise  # a conflict is told only with the task's identity (`_one` reports the skip)
        return found  # the title and text wait for a round that may read them; the state is the hub's
    if scope is None:
        return Found(CHECKING, reason=REASON_UNOPENED)
    session, scoped, data, settings = scope
    caller = quota.CALLER.set(("keeper", link.session_id))
    try:
        async with ops.identity_client(env.context, scoped, data) as client:
            if client.low():  # steps a person waits for keep the account's quota (HOT-52)
                return Found(CHECKING, reason=REASON_QUOTA) if found.state == CONFLICT else found
            read: dict[str, Any] | None = None
            if hub.text_due:
                try:
                    read = await pulls.read_pull(client, link.repo, link.number, settled=False)
                    own = await _text_round(deliverer, client, session, link, pull=read, found=found)
                    if own is not None:  # judged: the hub keeps the mark it asked under and asks again on a change
                        kept.text_own[link.candidate_key] = own
                        found.text_mark = hub.text_mark
                except Exception as exc:  # the text only: the state of the link is reported all the same
                    _line(env, f"text_failed session_id={link.session_id} error={type(exc).__name__}")
            if found.state == CONFLICT:
                conflicting = await _hub_conflict(env, client, link, hub, found, pull=read)
                if conflicting is None:
                    found.state = CHECKING  # the task moved it into the repository (`keeper.moved`): nothing to tell
                    return found
                await _deliver(
                    deliverer,
                    client=client,
                    session=session,
                    link=link,
                    item=conflicting,
                    pull=hub.as_pull(),
                    found=found,
                    relay_actor=relay_actor,
                    # the keeper never acts on a pull request whose head branch is protected (`keeper._keep`)
                    keeper_skips=protected(hub.head, settings.protected_branches),
                    relaying=relaying,
                    clean_since=_clean_since(kept, link),
                    hub=hub,
                )
            return found
    except ops.NotConnected:
        return Found(CHECKING, reason=REASON_NOT_CONNECTED) if found.state == CONFLICT else found
    finally:
        quota.CALLER.reset(caller)


async def _link_round(deliverer: Any, link: Link, relay_actor: str | None = None, *, relaying: bool = False) -> Found:
    """Steps 2 to 4 for one link; `checking` with its reason when nothing could be read this round. `relaying`: a
    notice the hub relays waits for the link (step 6), so a conflict's round builds its row's notice text for it
    (`Found.text`). A link with the hub's state (`Link.hub`) takes it from there (`_hub_round`), a link the hub's reader
    covers without a state now is `checking` (`_covered`, no device fallback); only a link it does not cover is read at
    GitHub here (`_reads_github`)."""
    env: SessionEnv = deliverer.env
    if link.hub is not None:
        return await _hub_round(deliverer, link, link.hub, relay_actor, relaying=relaying)
    if not _reads_github(link, memory(env.context).core_repos):
        # the hub's reader covers the link but the hub serves no state of it now (the round before the first report
        # named it, or a reader that is not `ok`): no device fallback (ADR-1316 section 5), the next round takes it
        return Found(CHECKING, reason=REASON_PENDING)
    return await _github_round(deliverer, link, relay_actor, relaying=relaying)


async def _github_round(deliverer: Any, link: Link, relay_actor: str | None, *, relaying: bool) -> Found:
    """Steps 2a to 4 for a link the hub's reader does not cover (`_link_round`): the pull request read at GitHub with
    the identity the task's operations use."""
    env: SessionEnv = deliverer.env
    scope = await _scope(env, link)
    if scope is None:
        return Found(CHECKING, reason=REASON_UNOPENED)  # this device holds no record of the session
    session, scoped, data, settings = scope
    caller = quota.CALLER.set(("keeper", link.session_id))
    try:
        async with ops.identity_client(env.context, scoped, data) as client:
            if client.low():
                return Found(
                    CHECKING, reason=REASON_QUOTA
                )  # steps a person waits for keep the account's quota (HOT-52)
            pull = await pulls.read_pull(client, link.repo, link.number)
            ended = _ended(pull)
            if ended is not None:
                return ended
            kept = memory(env.context)
            fork = _fork_of(kept, link, pull)
            found = Found(_mergeable(pull), fork=fork)
            if found.state == CHECKING:
                found.reason = REASON_PENDING  # GitHub has not computed whether it merges
            item = keeper.Candidate(link.session_id, link.repo, link.number, fork, link.task_id)
            if (
                found.state == CONFLICT
                and fork
                and await keeper.moved(env, item, pulls.ref_of(pull.get("head"))["sha"])
            ):
                found.state = CHECKING  # the task moved it into the repository (`keeper.moved`): nothing to tell
            if found.state == CLEAN:
                kept.clean_at[link.candidate_key] = datetime.now(UTC)
            kept.text_own.pop(link.candidate_key, None)  # judged from GitHub's answer, never re-handed from the hub's
            try:
                await _text_round(deliverer, client, session, link, pull=pull, found=found)
            except Exception as exc:  # the text only: the merge state of the link is read and reported all the same
                _line(env, f"text_failed session_id={link.session_id} error={type(exc).__name__}")
            if found.state == CONFLICT:
                await _deliver(
                    deliverer,
                    client=client,
                    session=session,
                    link=link,
                    item=item,
                    pull=pull,
                    found=found,
                    relay_actor=relay_actor,
                    # the keeper never acts on a pull request whose head branch is protected (`keeper._keep`)
                    keeper_skips=protected(pulls.ref_of(pull.get("head"))["ref"], settings.protected_branches),
                    relaying=relaying,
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
    " then github.merge and auto-merge refuse the pull request."
)
"""The notice of a pull request text that breaks the rule (step 9)."""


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
        return await asyncio.shield(known[1])
    reading: asyncio.Future[tuple[Any, str]] = asyncio.get_running_loop().create_future()
    kept.rules[key] = (tip, reading)
    try:
        found = await pull_text.rule_with_digest(client, repo, base_ref)
    except BaseException as error:
        kept.rules.pop(key, None)  # the next round reads again (a newer read in flight is then only read once more)
        failed = error if isinstance(error, GitHubError) else GitHubError("unreachable", cause=type(error).__name__)
        reading.set_exception(failed)
        reading.exception()  # every round that waits gets it raised; nobody must retrieve it
        raise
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
    text = speaker.inline(TEXT_NOTICE.format(repo=link.repo, number=link.number, message=text_rules.message(broken)))
    seed = hashlib.sha256(f"text:{link.session_id}:{link.repo.lower()}:{link.number}:{told}".encode()).digest()
    notice = uuid7(int(judged[2].timestamp() * 1000), seed[:10])
    if await _hand(deliverer, session.id, notice, text, await _acting(env, session.id, None)):
        kept.text_told[link.candidate_key] = told
        _line(env, f"text_told session_id={session.id}")


# -- step 5 and 6: report and relayed notices ------------------------------------------------------------------------


def _item(link: Link, found: Found, session_id: str, core_repos: frozenset[str] | None = None) -> dict[str, Any]:
    """The report item of a link (step 5); `reason` only for a link not read (`checking`) or a conflict not told;
    `pull` for a link of a core repository (`_pull_named`)."""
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
        item["pull"] = named
    return item


def _covered(link: Link, core_repos: frozenset[str] | None) -> bool:
    """The link is one the hub's reader may cover (step 2, ADR-1316 P3): a link of the core organization (`Link.core`)
    of a repository the hub lists (`Memory.core_repos`, ADR-1137 section 6); its report names its pull request
    (`_pull_named`). Every other link, and every link of a hub that lists none (an older one), is read at GitHub as
    before."""
    return link.core and core_repos is not None and link.repo.lower() in core_repos


def _reads_github(link: Link, core_repos: frozenset[str] | None) -> bool:
    """The round reads the link's state at GitHub (step 2a): the hub serves no state of it (`Link.hub`) and its reader
    does not cover it - not `_covered`, or the hub said its records do not tie the named pull request to the link's
    task (`Link.unbound`). A covered link without the hub's state is read nowhere (no device fallback)."""
    return link.hub is None and (link.unbound or not _covered(link, core_repos))


def _pull_named(link: Link, core_repos: frozenset[str] | None) -> dict[str, Any] | None:
    """`pull` of a report item (step 5, ADR-1316 P3): the link's pull request in the clear, only for a link of a
    repository the hub's reader may cover (`_covered`), so the hub can join the link to its reader's row once its own
    records tie that pull request to the link's task; None for every other link - its tag stays all the hub knows of it
    - and for a hub that lists none (an older one, which takes no `pull`)."""
    if not _covered(link, core_repos):
        return None
    return {"repo": link.repo.lower(), "number": link.number}


def _reason_of(skip: keeper.Skip) -> str:
    """The reported reason of a keeper's skip that ended a link's round (`SKIPPED`)."""
    name = str(skip)
    if name in SKIPPED:
        return name
    return REASON_QUOTA if name == "quota_low" else REASON_FAILED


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
    (`found`, neither told nor handed over yet) and for the link's session; True when it was handed over (the keeper's
    row of the conflict counts as handed; the round that finds its agent took it reports it as told)."""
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
    # the prompt ID of the keeper row of this conflict, as the round's own notice: whether the agent took it stays
    # readable when the head moves with the same files (`_accepted`)
    item = keeper.Candidate(link.session_id, link.repo, link.number, found.fork, link.task_id)
    row = await _row(env, item, found.base_sha)
    # the text of the row's own notice when the round built it (`Found.text`): one prompt ID carries one text, which the
    # keeper or the watch hand again later (`_lost`); the sealed text only when the round built none
    if row is None or not await _hand(
        deliverer, link.session_id, keeper.prompt_id(item, found.base_sha, row[3]), found.text or text, acts
    ):
        return False
    async with env.transaction() as conn:
        await conn.execute(
            f"UPDATE runner.branch_keeper SET notified_at = now() WHERE {keeper.ROW_WHERE}",
            (link.session_id, link.repo.lower(), link.number, found.base_sha),
        )
    await keeper.told_earlier(env, item, found.untold)  # the earlier merges the row's text names, as the round's own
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
        found = await _link_round(deliverer, link, relay_actor, relaying=notice is not None)
        if notice is not None:
            await relayed(deliverer, link, notice, found)
    except keeper.Skip as skip:
        _line(env, f"skipped session_id={link.session_id} reason={skip}")
        reason = _reason_of(skip)
    except (GitHubError, CheckFailed) as exc:
        _line(env, f"skipped session_id={link.session_id} reason=github_{getattr(exc, 'kind', 'check')}")
        reason = REASON_GITHUB
    except Exception as exc:  # any other failure: this link only, the others go on
        _line(env, f"failed session_id={link.session_id} error={type(exc).__name__}")
    if link.local_only:
        return None
    item = _item(link, found or Found(CHECKING, reason=reason), link.session_id, memory(env.context).core_repos)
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
    """Candidate key -> the fork of each pull request a task opened from its identity's fork, as the keeper's candidates
    name it (`Memory.own_forks`)."""
    async with env.transaction() as conn:
        return {item.key(): item.fork for item in await keeper.candidates(conn) if item.fork}


def _prune_rules(kept: Memory) -> None:
    """Drop the rules of the bases no round of this tick asked for (`Memory.rules_asked`), so `Memory.rules` never
    grows with the bases the daemon ever watched; an entry whose read is still pending stays (a round waits for it)."""
    for key in [key for key, (_tip, reading) in kept.rules.items() if key not in kept.rules_asked and reading.done()]:
        del kept.rules[key]


async def run_once(deliverer: Any) -> int:
    """One round (module docstring); the number of items reported."""
    env: SessionEnv = deliverer.env
    kept = memory(env.context)
    # the keeper's candidates are only this tick's assignment: none until it was read and opened (a hub that cannot be
    # asked, or a failure on the way, leaves the keeper no candidate of an old one - a link removed or moved since)
    kept.links = []
    found = await assignment(deliverer)
    if found is None:
        return 0
    links, notices, unopened = found
    links += await local_links(env, links)
    kept.own_forks = await own_forks(env)
    # what the rounds keep per pull request is kept only for this tick's links, so it never grows with the sessions
    # the daemon ever held
    current = {link.candidate_key for link in links}
    for kept_map in (
        kept.forks,
        kept.clean_at,
        kept.sealed,
        kept.texts,
        kept.text_told,
        kept.text_own,
        _unconfirmed(env.context),
    ):
        for gone in [key for key in kept_map if key not in current]:
            del kept_map[gone]
    kept.links = links
    relayable = {key: notice for notice in notices if (key := _notice_key(notice)) is not None}
    gate = asyncio.Semaphore(PARALLEL)

    async def bounded(link: Link) -> dict[str, Any] | None:
        async with gate:
            return await _one(
                deliverer, link, None if link.local_only else relayable.get((link.wg_id, link.epoch, link.tag))
            )

    batch = pullbatch.Batch()  # one GraphQL query per repository and key for the round's reads (ADR-809 section 3)
    for link in links:
        # the hub decides the state of a covered link: the round reads none of it (step 2)
        if _reads_github(link, kept.core_repos):
            batch.want(link.repo, link.number)
    kept.rules_asked = set()
    with pullbatch.running(batch):
        items = [item for item in await asyncio.gather(*(bounded(link) for link in links)) if item is not None]
    _prune_rules(kept)
    items += [entry for item in unopened if (entry := await _unopened(env, item)) is not None]
    if items:
        await answered(env, links, items, await report(deliverer, items), deliverer)
    await settled(deliverer)
    return len(items)
