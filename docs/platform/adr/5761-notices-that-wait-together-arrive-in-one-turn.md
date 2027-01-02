# ADR-5761: Notices that wait together arrive in one turn

Status: Accepted (2027-01-02).
It amends section 1 of [ADR-083](083-who-speaks-in-a-shared-session.md) (the sender lines of a shared turn) and section 2 of [ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) (how the notices held for a session reach it).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-105](../KONZEPT.md#e-105)
- Deviates from DESIGN.md: no
- Summary: The notices of the platform that wait for a session at the same time reach it in one turn, each complete and each settled on its own.
  Nothing waits for company, and every other prompt keeps its place and its own turn.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The guest types the prompts that wait for a session one per turn.
- So each notice of the platform costs a turn of its own: the agent reads it, looks at the state, says that nothing is left to do, and the next one begins.
- One session was woken 487 times in about five and a half hours; in two and a half of them 220 of 260 turns ended without work, most of them begun by notices of conflicts.
- The conflict watch also runs its links side by side: of several notices for one session at the same moment only the first went out, and the others followed in later rounds.

## Decision

1. **The guest joins what waits.**
   When a notice that may share a turn is next for a session, the ones directly behind it go with it as one text (`agent_guest.bundles`).
   It is the guest that decides, because it alone knows what waits at the moment it types.
2. **Nothing waits for company.**
   No timer, no pause and no lower bound collects notices: one that is alone is handed over at once and unchanged, and one that comes after the hand-over comes with the next turn.
   The group is fixed at the moment its text is typed: once verified, the text is submitted as it is, and a notice that comes in between changes neither its keys nor its time.
3. **Every other prompt keeps its place.**
   The first prompt that may not share a turn ends the group, so a person's prompt between two notices is handed over between them, and a prompt registered with `first` goes ahead as before.
4. **What may share a turn is a notice: nobody's instruction, and its turn is read by nothing.**
   - Shared: the notices of the conflict watch (conflict, text of a pull request, outcome of auto-merge), the wakes of a finished subagent, operation or step, the wake of a working mode's driver, and of the hub's notices those of the guard of open pull requests, the wakes of its supervision and the notes of other tasks.
   - A turn of its own, because its answer or its end is read: a job of the coordinator, the answer to a moved target and the continuation of an early stop, and what a monitor found.
   - A turn of its own, because it is an order or goes on with one: the priority-1 order to fix a conflict, the orders to repair a red branch or an ignored row of a list (with the word that the cause of the red branch is over), the continuation after a pause or a refusal of the model provider, whether the runner or the hub gives it, and the owed reviews of a merged pull request.
   - A turn of its own always: the instruction of a person and of a parent session.
   - The hub marks those of its notices that may share a turn (`shared` of `GET /v1/device/notices`, `agent_hub.notices.routes._shared`), and the runner follows the mark alone.
     The kind cannot tell them apart: the orders of a repair travel as `note` and the hub's continuation as `supervision`, so that an older runner hands them too.
     A notice without the mark, as every one of an older hub, has a turn of its own: that order of deployment costs a turn and never mixes an order into others.
5. **The session can tell them apart.**
   The text says how many notices it holds, and each stands complete under `Notice k of n:` in the order of arrival.
   A notice whose own text has a line of that form goes alone, also when other or invisible characters disguise it.
   One turn takes at most 50 notices, and its text at most 65,536 characters with its own lines; the rest follows in the next one.
   The guest looks at no more than 50 waiting prompts for it, those withdrawn meanwhile included.
   The hook context names the sender line of every notice, each different one once, and at its end the numbers of its notices.
6. **Each notice stays its own.**
   It keeps its registration, its prompt ID and its attempt, and its source learns its outcome from its own `prompt_accepted` or `prompt_refused`.
   The guest accepts all notices of a text in one transaction, or none of them: when one is missing or was withdrawn since, nothing of the text runs.
   What it kept of the text it typed decides, before any waiting prompt of the same text, so no notice is attributed to a person and no person's prompt to the platform.
   A joined text is known by the reference at the end of its first line, which only the guest can make: a keyed digest of the session, the IDs of the notices and the whole text.
   The guest draws the key once and keeps it in its own root-only state, where it survives a restart of the control process; no prompt, journal record or answer carries it.
   A submission whose reference is valid is taken only for a joined text the guest still keeps, and refused otherwise, whatever its age, so no notice runs twice and no ended text has to be stored.
   Every other submission is what a person typed, and the guest treats it as any typed text ([E-52](../KONZEPT.md#e-52)), also when it begins like a joined text: the form alone refuses nobody.
   The agent sees the reference, and a notice may repeat one, but neither can make one for another text, other notices or another session.
   Only an exact copy of a joined text stays refused, because nothing tells it from a late submission of the guest's own; the block text says so, and that a question about it begins with other words.
   The terminal of a program without hooks gives the same text as the reason.
7. **A joined text is a state machine in the guest's journal** (`agent_guest.prompts`).
   Its record holds the digest of the text, the IDs of its notices and its state.

   | State | Entered | Meaning |
   | --- | --- | --- |
   | `prepared` | before the text is typed | It may still never be submitted, so an earlier submitted text with the same notices stays acceptable. |
   | `submitted` | right before `Enter` | Every other text that holds one of its notices has ended. |
   | accepted | by the hook, from either state | All of its notices are accepted together; the record is removed. |
   | ended | when one of its notices is accepted or withdrawn without the others, or submitted in another text | The record is removed, and the reference alone refuses the text from then on. |

   Each step is one transaction that first checks that every notice of the text is still registered and unused, and changes nothing otherwise.
   So an acceptance or a withdrawal that comes between two steps stops the next one: the text is not submitted, the input is emptied, and the delivery forms the text again from what is left.
   A notice is in at most one `prepared` and one `submitted` text, so the number of records is bounded by the notices that wait.
   The journal survives a restart of the control process in every state; a restart of the runner changes nothing, as it reads the same records.
8. **A notice stays recoverable until it is settled.**
   - From the first text prepared with it, the journal keeps each notice that may share a turn: its text, sealed under the session's journal key like the sender line, and whether it goes alone.
     Only the transaction that accepts or withdraws its registration removes it; preparing, typing, submitting and refusing a text never do.
   - Each time the control process starts, a resumed agent is ready, or the hook's check refuses a submission, every kept notice that waits in no queue is queued again, at its place in the order of arrival.
     This needs nothing the hook hands in, so it also holds when the hook was answered closed and names no text, and when the check was never asked.
   - When the program does not take the joined text, the guest refuses nobody: each of its notices goes alone from then on, also after a restart, and has its own outcome.
   - A notice submitted alone carries no reference.
     The guest counts those submissions, and what is still out when the notice is settled is refused once each, for ten minutes, so a late hook does not run it again as typed text.
   - A pause of the session withdraws the notices one by one, as single notices before.
   - For comparison, a single notice before this decision: a restart lost the guest's queue, and its registration stayed unused.
     The runner handed its own notices over again, those of the hub nobody did.
     Now the guest itself delivers each notice again once a text was prepared with it, whoever it comes from.
9. **The watch hands its notices of one session over one after the other** (`agent_runner.prompts.inorder`), so those of one moment wait at the guest together.
   Each asks only when its turn comes whether the session may take it: a person's prompt comes first as before, and a pause or a refused turn that began meanwhile holds it.
   Once one hand-over does not go through, those behind it are left to a later round.

## Consequences

- A session that works gets everything that came meanwhile in its next turn, whatever its number; an idle one gets the first notice at once and what came while it was typed or worked on in the next one.
- The number of turns no longer grows with the number of notices; how many notices there are is the matter of their sources.
- The turn of several notices is attributed to the person of them when it is the same one, else to nobody, as for every turn with several accepted prompts ([ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md)).
- A guest before the change `NOTICES-ONE-TURN` gets no mark and hands each notice over in a turn of its own.
- A hub from before the mark sets none, so each of its notices has a turn of its own until it is updated; an older runner ignores the mark.
- When a notice is reported does not change: the runner reports a notice of the hub once the guest registered it, with the mark or without it.
  A restart of the guest's control process still loses what only waited in its queue and was in no prepared text yet, a shared notice as any other; the conflict watch hands its own notices over again, and the hub does not.
- These hold after every interleaving of delivery, hook, restart, withdrawal and new arrival, and `tests/platform/guest/test_notice_recovery.py` enumerates them: each event at each step alone, each pair of them, and each triple of those that take a delivery or a hook away.
  A notice that is not withdrawn is accepted exactly once; none is attributed to a person; nothing is kept of a settled one; notices go in the order of their arrival; a person's prompt keeps its place and its own turn.
- The session's journal holds the text of a notice, sealed, until the notice is settled; the purge of the session removes what is left.
- There is no feature switch: the change holds on every device whose guest and runner have it.

## Rejected

- Joining on the runner: it does not know what the guest already holds, and a joined prompt would need an outcome for each of its sources.
- A list of the hub's kinds on the runner: two kinds carry notices and orders alike, and telling them apart by their text or sender line would be a guess.
- Waiting a moment to collect more: it would delay every notice, also the one that is alone.
- Typing a verified text once more with what came during its typing: the first notice would be submitted later than alone, and a restart in that time could lose it.
- A list of the joined texts that ended: it would have to grow without bound, or forget a text that can still be submitted late.
- Keeping only the joined text typed last: a restart after the text was sent and one more delivery before its hook lost all of its notices, also the first one, which ran before notices were joined.
- Reading the texts of the notices from the refused text instead of keeping them: a hook that was answered closed names no text, and then nothing was left to deliver.
- Ending an earlier text when the next one is prepared: a retry that failed or was interrupted before `Enter` left its notices in no text at all.
- Knowing a joined text by the form of its first line alone: it refused genuine input that merely begins like one, in every session.
- A reference over the session and the IDs alone: with other content behind it the line would still be valid, so an edited copy a person types would be refused.
- Putting several notices into the tool answers of a running turn: the agent would be told of work in the middle of a step, and no acceptance would say that it read them.
