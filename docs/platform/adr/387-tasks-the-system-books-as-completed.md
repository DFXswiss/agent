# ADR-387: Done tasks are booked as completed by the system and shown as such

Status: Accepted (2026-12-01)
Changed 2026-12-04 (HOME-TOTALS, rule E-58 of the owner): the sum of the situations is the hub's `open_total`, and the tiles over every organization of the user are the hub's sums (`GET /v1/me/attention/summary`); the web client and the agent tool show them and no longer add them up (section 4).
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): for sessions on platform devices the central executor reads the pull requests' state with the acting identity and reports `POST /v1/device/pr-outcomes`; the runner hands it the sealed link (§2, §4, P1 and P4);
with the last steps of P7 the result text of `task.complete` is sealed by the guest under the session key and written by the party open decision D-538-3 names (§4a); devices of an organization keep this decision until D-538-1 (§6).
Amended 2026-12-15 by rule E-88 ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P8; ADR-538 §4b point 6, pull request #1320): the outcomes and obligations of merged pull requests come from the hub's own state, not from the central executor.
Amended 2026-12-26 by pull request #2861: the situation `merge` holds only tasks that lack nothing but a person's merge; the new situation `pull` holds the resting tasks whose pull request lacks something else ([ADR-076](076-situation-view-and-attention-categories.md) section 2, rule 6a).
Extended 2026-12-31 by [ADR-4681](4681-the-hub-closes-delivered-tasks.md): the system also books a task without a pull request, or one reopened after its last pull request ended, once its result is delivered (this replaces the second and fourth point of the consequences), and a merge whose clean reviews the hub read itself waits for no device.

- [KONZEPT](../KONZEPT.md): [E-41](../KONZEPT.md#e-41), [E-21](../KONZEPT.md#e-21)
- Deviates from DESIGN.md: no
- Summary: A task whose pull requests all ended (merged or closed) and on which no agent works is booked as completed by the system: the device that opened the pull requests reads their state at GitHub and reports it to the hub (`POST /v1/device/pr-outcomes`), the hub closes the task with the reason and the pull requests in the audit row `task.close` and names who booked it (`completed_by` `user`,
  `system` or `agent`); a prompt afterwards opens it again; the first rounds after the update apply the rule to every existing task; a main session books its own task as done with `task.complete` at the end of its turn while nothing is open (stage 2);
  the start page shows one situation per open task instead of "Kein Agent" (Wartet auf Antwort, Bei einer Person, Wartet auf Merge, Braucht eine Entscheidung, Steckt fest, Pausiert, Ergebnis liegt vor, Kein Agent gestartet, Läuft – each in the words of its cards) and "Heute fertig" counts every task closed today, by whoever booked it

Implements HOT-53.
On 2026-12-01 the owner saw the page "Alle Tasks" ("71 Kein Agent – Steckt fest oder ist fertig und
nicht abgeschlossen") and asked: "72 tasks haben keinen agent, warum???".
Of 72 tasks without an agent, 31 were long
done (their pull request merged or closed, or a review delivered and processed); 17 waited only for the owner's merge,
2 were assignments to a person (`task capture --assignee`) and one waited for a colleague's answer.
All stood in the
same tile until a person closed the 31 one by one with `task close`.
The owner: "dann muss es auch im system so gebucht
und angezeigt werden".

Builds on the ticket status of [ADR-107](107-captured-tasks.md) (`todo`/`inProgress`/`completed`, closed ⇔ completed,
hub migration 0044), the pull-request links of ADR-072 §8 and [ADR-084](084-fix-conflicts-by-merge-commit.md) §1 (the
hub knows a task's pull requests only as opaque tags), the attention records of
[ADR-076](076-situation-view-and-attention-categories.md) and the identity resolution of
[ADR-078](078-github-identities.md).
Coordinated with HOT-51 (#371): it keeps the restart of failed sessions, the
guards of transitional states and the situation "Steckt fest"; this ADR takes the booking as completed and the other
situations of the display.

## Decision

### 1. The system books a task as completed

- **Who knows the state of a pull request.**
  Repository and number never reach the hub (zero knowledge).
  Changed by rule E-83 (2026-12-14) for the core repositories: the hub reads their pull requests itself and keeps repository and number in the clear ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).
  Amended 2026-12-22 by decision D-2 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md): for every repository the hub's installation reaches, a named link keeps repository and number in the clear in `hub.pr_link_pull`, and the hub's job `pulls.linked` reads whether a closed task's link ended.
  It books no outcome (`pr_link.outcome` stays the device's report); the tag and the sealed body stay sealed.
  The device
  that opened a pull request (`github.create_pull_request`) reads its state at GitHub and reports only the outcome to
  the hub: `POST /v1/device/pr-outcomes {items: [{session_id, epoch, tag, outcome, at}]}` (`device:session`), with
  `outcome` `merged`, `closed` or `open` and GitHub's time `at`.
  The hub stores the outcome with the link
  (`pr_link.outcome`, `outcome_at`, `outcome_seen_at`).
  While that device has not reported it, the hub books a merge the conflict watch read (ADR-608), at the hub's time of
  that read, and the device's later report brings GitHub's time; a closed pull request waits for its device.
  A merged pull request booked so keeps its task open until the device reported the review facts (ADR-1153).
  Every minute the job `contexts.pulls_done` applies the rule below again to the tasks it may book, so a task closes
  also when no report arrives after its agent went idle.
- **The rule** (`agent_hub.tasks.completion`): a task is booked as completed when it is open, it opened at least one
  pull request and every one of them is merged or closed, no agent works on it and nobody is asked (its attention
  record is `done` or `blocked`, no session runs or starts), and nobody reopened it since its last outcome arrived.
  A pull request that waits for the merge keeps the task open.
- **The booking** is the close of `POST /v1/tasks/{task}/close` with the hub as actor: live sessions stop, the status is
  `completed` (trigger of migration 0044) and the audit row is `task.close {by: "system", reason: "pulls_done", pulls,
  epoch, tag, outcome, at}` - the reason, the number of its pull requests and, by the tag, the link to the last one that
  ended with GitHub's time (the web client opens the sealed body of the link to name it, "PR #N gemergt am …"; the audit
  detail is flat, 02-data-model.md §2.9, so it names one link).
  When the last outcome is one the hub booked from the conflict watch before its device reported it, `at` is the hub's
  time of the watch's read.
  The task row names who booked it: `completed_by`
  `system`; a person's close is `user`, the agent's own report (section 3) `agent`.
- **Written to again, open again.**
  A prompt to a closed task reopens it as before (`add_prompt`); the rule then keeps
  it open until a pull request ends again.
- **Sparing GitHub** (HOT-52): one read of a pull request at most every 15 minutes and 20 per round of five minutes,
  never while a session of its task works on the device; a merged or closed pull request is never read again, a task
  booked or closed is never reported again.

### 2. Applied once to every existing task

The device's rounds reach every pull request it ever registered, also of tasks that ended long ago; a link registered
before the runner kept its epoch and tag is named under every epoch the device holds.
So the update applies the rule
to every existing task within the first rounds; no separate migration of data is needed, and a task booked so carries
the same audit row.

### 3. The agent reports its task done (stage 2)

The owner's assignment: „Ein Agent kann seine eigene Aufgabe als erledigt buchen, mit einem Satz Ergebnis (zum Beispiel
ein Review, das sein Ergebnis abgeliefert hat, oder eine Recherche).
Die Harness-Regeln sagen ihm, wann: Ziel erreicht
und nichts mehr offen; nicht, solange ein PR auf den Merge wartet oder eine Rückfrage offen ist.“

- **The operation** `task.complete {result}` (class `ask`, main sessions only - a subagent is `denied` with
  `rights_denied`, check H4): the result in one sentence (1-280 characters, single line), sealed in `operation.params`
  like every parameter; the hub never reads it.
  The runner has nothing to do; the result is `{}`.
- **Booked at the end of the turn** (`agent_hub.tasks.completion.agent_done`, called by `refresh_task` when the task
  becomes `idle`), never in the middle of it: closing stops every live session, also the one still writing its answer.
  It books when the newest `task.complete` of a main session was accepted after the newest prompt and no prompt waits
  for delivery (somebody who wrote into the task, during the turn or after it, is answered first), no pull request of
  the task is open, its attention record is `done/idle`, no session runs or starts, no question or approval was
  accepted since the last prompt, and no task it captured with `person.request` is still open (its answers come on
  that task's whiteboard; its close ends the wait).
  Changed by [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) (2026-12-27): neither a question nor an open step holds the booking.
  Only a report of the turn that just ended counts, and a pull
  request the task created whose link has not reached the hub yet (the runner registers links in the background)
  keeps it open too.
  A report that waits is checked again by `attention.recheck` every minute, so it is booked once
  the wait ends.
  Then it is closed like a person's close with the session as actor (`completed_by` `agent`) and audited
  `task.close {by: "agent", reason: "agent_done", operation}` (actor `main_agent`, on behalf of the person the agent
  acted for).
- **The harness rules** (section "When your task is done") tell the agent to book it when the goal is reached and
  nothing is open, and not while a pull request waits for its merge (the system books such a task, section 1), a
  question or approval is open, a person reached with `person.request` has not answered, or announced work is not done.
  With the small core of the session rules this is the topic `finish` ([ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md)).

### 4. Showing what really is the matter

The collective tile "No agent" („Steckt fest oder ist fertig und nicht abgeschlossen“) gives way to one situation per
open task (each tile in the words of its cards, the one state per card of #376) (`agent_hub.attention.derive.SITUATIONS`), each in exactly one of the hub's three overviews, so the start page,
the task dashboard and `task overview` count the same tasks:

- Situation: "Wartet auf Antwort" (`answer`)
  - Records: `needs_decision/question`, `approval` - with the question
  - Overview: waiting
- Situation: "Bei einer Person" (`person`)
  - Records: `needs_decision/assigned` - with the person's name ("Wartet auf Ada")
  - Overview: waiting
- Situation: "Wartet auf Merge" (`merge`)
  - Records: `needs_decision/merge` (an idle task whose own open pull requests all lack only a person's merge) - with the link to the pull request
  - Overview: waiting
- Situation: "Pull Request offen" (`pull`, 2026-12-26)
  - Records: `done/pull_*`: the agent rests and an open pull request of the task lacks something else, which the entry names
  - Overview: no_agent
- Situation: "Braucht eine Entscheidung" (`decision`)
  - Records: every other `needs_decision` (connection, credit, computer, model quota)
  - Overview: waiting
- Situation: "Steckt fest" (`stuck`)
  - Records: `blocked` except `quota_wait` - what somebody must push (its restarts and their display are HOT-51's, #371)
  - Overview: no_agent
- Situation: "Pausiert" (`paused`)
  - Records: `blocked/quota_wait`: it waits for model quota and continues by itself
  - Overview: no_agent
- Situation: "Ergebnis liegt vor" (`result`)
  - Records: `done/idle` (and every later `done` reason except `closed`, `unstarted` and `pull_*`): the agent ended its turn and nobody booked the task done
  - Overview: no_agent
- Situation: "Kein Agent gestartet" (`todo`)
  - Records: `done/unstarted` (new reason: a task that never had a main session, a captured task nobody started; `attention.recheck` re-derives the records of before once)
  - Overview: no_agent
- Situation: "Läuft" (`working`)
  - Records: `working`
  - Overview: working
- Situation: "Fertig"
  - Records: `done/closed`: not open; "Heute fertig" counts the tasks closed since local midnight
  - Overview: -

- The summary counts each situation (`open_answer` … `open_result`, `open_todo`, `open_working`), their sum
  `open_total` and `closed_since`; `GET /v1/me/attention/summary` sums them over every organization of the user
  (HOME-TOTALS); the attention list and the task lists take `situation`, the task counters answer `by_situation`;
  `task overview` names the situations of every organization.
- **"Heute fertig" counts every booking** (point 4): inside the category `done` a change of reason (`idle` to `closed`)
  restarts the record's `since`, so a task that lay idle and is then closed - by a person, the system or its agent -
  counts as finished at its close.
  The tile counts only closed tasks (`closed_since`), so a task is never both open and
  "Heute fertig".
- No migration: the attention reason is a free code (`task_attention.reason`, format check only) and the closed list
  of reasons lives in `contracts/enums/attention.json`.

## Consequences

- The tile "Kein Agent" loses the tasks whose work is done; they count as done ("Heute fertig") once booked.
- A task without a pull request of its own (a review, a research) is not booked by this rule; its agent books it
  (stage 2).
- A pull request opened by another device or linked by a person by its address does not count for the rule.
- A task without a pull request of its own is booked by its agent (section 3) or a person; until then it stands under
  "Ergebnis liegt vor" (or "Kein Agent gestartet" when no agent ever worked on it), never under "Steckt fest".
- An old address or bookmark of a former tile opens the tile that holds its tasks now (`no_agent` → "Steckt fest",
  `waiting` → "Wartet auf Antwort").
- An older web client reads the new reason `merge` with the generic text of `needs_decision` and keeps its three
  numbers (the hub still answers `open_waiting`, `open_no_agent` and `open_working`).
