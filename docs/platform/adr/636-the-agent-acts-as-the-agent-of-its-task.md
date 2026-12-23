# ADR-636: A session's agent acts as the agent of its task; the person of a turn is named only in the audit

Status: Accepted (2026-12-05)
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper and its App merge commit are gone; the background reads of a task are the conflict watch and the outcome reads (and the moved-target check until ADR-1316 P9b), and the statements below about the keeper are history.

- [KONZEPT](../KONZEPT.md): [E-72](../KONZEPT.md#e-72), [E-52](../KONZEPT.md#e-52), [E-56](../KONZEPT.md#e-56), [A11](../KONZEPT.md#a-11), [A15](../KONZEPT.md#a-15), [E-46](../KONZEPT.md#e-46), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: what an operation of a session may do, and with which connection, follows from its task (the task owner's records, the workgroup's and organization's settings), never from the person whose prompt, typed text or continuation started the turn.
  A typed turn, a prompt of any writer and a continuation of the platform get the same access.
  The owner's own GitHub connection acts only where the owner released it to the workgroup; a session reads only its own workgroup; the owner's released DFX debug sign-in serves every turn of the owner's tasks.
  The person of the turn is kept for the audit, for a typed turn the writer whose verified SSH connection carried the keys.

Decision for [E-72](../KONZEPT.md#e-72).
(Numbered after its pull request, `adr/README.md`.)

## Context
- Since ADR-070 (HOT-14) an operation used the personal connection of the **acting user**, the verified author of the
  prompt that started the turn; without one (a turn of text typed into the pane, E-52/E-56; prompts of two people in
  one turn) every `github.*` operation was refused with `NO_ACTOR` ("cannot be attributed to exactly one person").
  The read scope of ADR-089 was the intersection of the task owner and that person; the DFX debug sign-in of ADR-110
  served only the owner's own turns.
- In the window of E-56 the owner works almost only by typing.
  Every GitHub step was refused there, and the session
  told the owner that the message had no confirmed sender.
  The owner: "ein agent braucht doch zugriff auf diese
  dinge, das soll nicht auf mich begrenzt sein", and then: "der Agent arbeitet als Agent und die Person, die die
  Session angestossen hat, ist egal".
- Three places would hand one person's private access to others if the person simply disappeared from the decision:
  the owner's personal GitHub token (every writer of the task would act with the owner's account), the read of other
  workgroups (every writer would read what the owner may read), the owner's DFX debug sign-in.
  The owner decided them
  on 2026-12-05: 1B, 2C, 3A (below).

## Decision
1. **The task decides, the person of the turn does not** (`agent_runner.credentials.acting`).
   `identity_user(op)` is
   the task owner (`operation.owner_id`, read with the row from `runner.session.credential_owner`); the acting user
   (`operation.actor_id`) plays no part in any check.
   The refusal `NO_ACTOR`, the `no_acting_user` path of the pipeline
   and `acting.unknown_cause` are removed.
   A held operation's `waiting` card names the task owner (`for_user`), who is
   the one who can connect or release; `connection_of` of the result names the owner.
2. **GitHub (1B): the owner's own connection only where released.**
   A `github` credential body may carry the release
   `use: {wgs: [...]}` (`contracts/credentials/github.json`, the form of the mailbox and debug releases).
   The one place
   opens the owner's own record for an operation only while `use.wgs` names the operation's workgroup
   (`acting.released`, `opened`, `opened_identity`; else `CredentialUnavailable("not_released")`).
   The resolution of
   ADR-078 skips an unreleased own record like a missing one; explicit choices, defaults, company records of the
   organization and the operator's account keep their order.
   When nothing else acts the step is refused
   `identity_unavailable` with the remedy (`acting.NOT_RELEASED`, not held: only the owner's release helps).
   The
   person of the turn's own account is never used for a task (it is no record of the task's owner).
   The owner's own
   records act, besides the release, only while the owner still writes in the operation's workgroup by the verified
   log (`acting._owner_writes`, the check of `still_acting`; else `CredentialUnavailable("owner_left")`): an owner
   removed from the organization or without write access there is refused `identity_unavailable` (`acting.OWNER_LEFT`,
   not held), before any request reaches GitHub - for every operation, as `writing_owner` does for the background
   work (Review 2 of #636).
   A device that holds no verified log of the organization cannot tell, so it never says
   `owner_left`: the record does not open (`CredentialUnavailable("not_acting")`) and the call fails as for a record
   the hub refuses.
   A person's own read and the operator's copy stay exempt.
   The owner releases
   with `agent-platform credentials release-github --wg <wg>... | --none` (`agent_platform.creds.release_github`): the
   record, written by the device that made the connection, is opened, its release changed and sealed again as the
   owner; a version a device wrote meanwhile is never overwritten (`github_changed`).
   The settings section "GitHub" of
   the web does the same with checkboxes of the owner's workgroups (`web/src/core/github/release.ts`, the release
   control the mailboxes use, `ui/settings/ReleaseChoice.tsx`).
   A connection made right where an
   operation waits for it - the waiting card of a task (which says so before anything is connected), `agent-platform
   github connect --release-wg` (the card's next step in the agent tool) - is stored released to that workgroup at once
   (`github.connect` `release_wg`, `connect_store._release`), so the held operation goes on without a race against a
   later release.
   The release lives on the primary record only: a further own record stores none and counts only
   through it, and "make primary" moves it to the new primary record (Rollout below).
   A reconnect of the same GitHub account keeps the release (`github.connect_store._carry`).
   A person's own read on their own device
   (`github.pull_status`, `own_read`) needs no release: no task acts there.
   Superseded in part by ADR-1316 (2026-12-15, work packages P1 and P2): `github.pull_status`, the repository overview
   and their stand-in `Reader` are removed; the path of a person's own read without a release (`own_read`) was
   removed with its last producer.
   The background reads of a task (branch
   keeper, pull-request outcomes) act with the task owner's records like its operations
   (`acting.task_owner`); before, they used the person of the last turn and did nothing without one.
   The moved-target check reads no GitHub on the runner since ADR-1316 P9b (the hub runs it,
   `agent_hub.movedtarget`).
   The hub's H2a
   checks the chosen `github_identity` against the task owner (`agent_hub.operations.register`); a `triggered_by` that
   names no active member is no refusal any more, the audit then names nobody.
3. **Reads (2C): only the own workgroup and the organization level** (`agent_runner.queries.rights`).
   Another
   workgroup is `forbidden` (`OWN_ONLY`) for every session, whoever instructs it, before anything is asked of the
   hub or the log - also for the process analysis of ADR-097, whose figure reads of other workgroups are gone (its
   scope `org` analyses the organization level from the task's workgroup).
   The checks
   "the instructing human is no member any more" (`HUMAN_GONE`) and "unknown human" (`UNKNOWN_HUMAN`) are removed.
   The organization level (names sealed under the organization key, #566) follows the workgroup, not the person: while
   the session's workgroup is released to support (ADR-096), support persons write in its tasks and never hold that
   key, so no turn reads it (`ReadScope.require_org`, `SUPPORT_RELEASED`; `get_context` shows IDs instead of names).
4. **DFX debug (3A): the release suffices** (`agent_runner.dfxdebug.access`).
   The owner's sign-in serves every turn of
   the owner's tasks in a workgroup it is released to; only a session without a known owner is refused.
5. **The typed turn and its audit.**
   Only a person with `task:write` can type: the SSH attach of ADR-544 pairs `write`
   only for such a person, and the hub checks the right again every minute.
   While a connection paired with `write`
   runs, its person (`flow.user`, the verified requester of `terminal.attach`, also for a request of the person's
   agent) counts as a writer of the session (`agent_runner.terminal.attached.writing`).
   A turn of typed text (a
   `prompt_accepted` whose prompt ID names neither a delivery nor a continuation of the session, the `typed_prompt` of
   ADR-544) gets as its acting user the one writer attached now or within `GRACE_SECONDS` (`attached.writer`; the
   journal arrives a moment after the keys); none when no or several writers are attached, and none for a turn typed
   into a subagent's pane (every session can be attached since ADR-544's change of 2026-12-04: a child's accepted
   prompt that is no instruction of its parent has no acting user, `acting.instruction_accepted`, and its access is
   the task's all the same).
   The writer is read when the
   journal record arrives, not when the keys were pressed: a journal that arrives more than `GRACE_SECONDS` after its
   writer left, while another person is attached to write, names that other person.
   The name is attribution in the
   audit only and grants nothing (points 1-4), so the limit is accepted and stated here; for the same reason a commit
   never publishes that guess: the operation is stamped as coming from a typed turn at its receipt
   (`runner.operation.actor_typed`, runner migration `20261210131327_operation_actor_typed`), and `github.commit` names its
   writer neither as the automatic first `Co-authored-by` nor accepts them in `co_authors` without a delivered prompt
   (`github.commit._turn_person`).
   A company or App commit of such a turn (and of a turn without one known person)
   names the task owner first instead, whose agent the session is - the same person the keeper's App merge commit names
   - so it still carries a human trailer where a repository's guard requires one (ADR-113 section 5).
     A continuation
     of a typed turn keeps its writer for the audit like every continuation keeps its acting user, and is a typed turn
     again: the pause and the continuation prompt record the person with the typed flag (`acting.TURN_TYPED`,
     `acting.continue_turn`, runner migration `20261210131328_continuation_actor_typed`).
     The guess is not passed on to a child:
     a child's instruction from a typed turn and its sender line carry nobody (`subagents.turns.passed_on`), and a
     child takes no person from a typed `subagent.request` (`acting.stamp`); the runner reports no `triggered_by` to the
     hub for a typed `subagent.request` or `subagent.instruct` (`operations.register.CHILD_TYPES`), so neither the hub's
     child row nor a child on another device (ADR-631 section 7, `subagents.remote`) gets the guess
     (`agent_hub.sessions.attribution`).
     For every other operation of the turn that person is named as its
     `triggered_by` and so as `on_behalf_of` of the hub's audit row `operation.<state>`
     (ADR-095 section 4), next to `terminal.connect {session_id, access}` of the connection itself.
     The name is
     attribution only: what the turn may do follows from the task (points 1-4).
     One thing needs a person's verified
     words and so stays closed to a typed turn: switching a working mode on (`task.mode`, ADR-098 section 3) quotes the
     instruction of the turn, and typed text is stored nowhere (E-46).
     `prompt_accepted` marks such a turn
     (`runner.session.turn_typed`, runner migration `20261210131326_session_turn_typed`; set when the turn's text is accepted and kept after `idle` until the next accepted prompt, so a continuation of the turn reads it), its
     operations carry the mark from their receipt (`runner.operation.actor_typed`, below), and `modes.quote.instructed`
     refuses a `task.mode` whose own stamp is typed `mode_not_instructed` - the stamp, never the session's current flag,
     which a later turn may have changed before the pre-check runs.
6. **The sender line** (`agent_runner.prompts.speaker.PERSON`) no longer says "Personal actions of this turn act as
   this person; GitHub steps act only with a GitHub identity of the task or of its owner" but "You act as the agent of
   this task: its operations use the task's access, whoever instructs it" (also quoted so in ADR-083).
   `RULES.md` says the same ("Who instructs you") and describes the read scope of point 3.

## Security reasoning
- **No personal secret beyond what a task prompt gets.**
  A typed turn uses exactly what a prompt of the task uses: the
  task owner's records as released by the owner, the organization's company records enabled for the workgroup, the
  operator's account, the workgroup's released mailboxes (ADR-099, unchanged) and the owner's released debug sign-in.
  Nothing of the typing person's own is opened, and no token, key or password leaves a device (`credentials.acting`
  stays the one place that opens a personal credential, kept by the structural test of `test_acting_user.py`).
- **Consent instead of the person.**
  Before, one person's connection followed that person's prompts; now it follows
  the owner's explicit release to a workgroup, which every writer of that workgroup's tasks may then use through the
  agent.
  That is the owner's decision (1B); without a release the owner's account never acts for a task.
- **Who may type.**
  Unchanged: writing access is decided by the hub at the pairing and rechecked every minute
  (ADR-544); a reader's `tmux attach -r` takes no keys and is never counted as a writer.
- **Nothing of the terminal is stored** (E-46): the runner counts connections in memory, the audit names the person
  and the access, never content.
- **Reads cannot widen.**
  A session never reads another workgroup's content, so no writer of a task learns through the
  agent what only the owner may read (2C).

## What this changes in earlier decisions
- **[A15](../KONZEPT.md#a-15) / ADR-070 / HOT-14**: the acting user decides no connection any more; it is kept for the audit.
- **ADR-628 decisions 1 and 2**: the identity person is the task owner also for a turn without an acting user (typed
  text, prompts of several people; `NO_ACTOR` is gone), and the owner's own records act only where released to the
  workgroup and while the owner still writes in it.
  Its refusal, counter and alarm for another person's own account stay.
- **ADR-077 decision 2**: the card of a held access refusal asks the task owner (`for_user`).
- **ADR-078 section 2**: the human H is the task owner; the owner's own records act only where released.
- **ADR-078 section 3**: a writer who is not the owner chooses the task's identity among those the owner may use and
  the writer may use as well (`PUT /v1/tasks/{task}/github-identity` checks the caller and the task owner, ADR-628),
  because the task acts with the owner's records.
  The web offers the owner their own accounts and the enabled company
  accounts, another writer "Automatic" and the enabled company accounts (the hub's `usable_others`, ADR-628).
- **ADR-095 section 4**: a `triggered_by` outside the organization is no refusal any more; every audit step and a
  child session name nobody for it (`agent_hub.operations.steps.on_behalf_of`), the audit detail keeps the report.
- **ADR-083**: the sender line names the sender for the conversation and the audit, not for rights.
- **ADR-089 / [A11](../KONZEPT.md#a-11)**: the read scope is the own workgroup, for a process analysis too.
- **ADR-088 section "Rights"**: the person of a child's instruction decides only `triggered_by`.
- **ADR-095 section 6**: "automatic" shows the task owner's released account, not the instructing person's.
- **ADR-096 section 4**: a support person's prompt changes neither the reads nor the GitHub identity of the session.
- **ADR-113 sections 1 and 3** and **ADR-681 sections 3 and 4**: the own account that acts is the task owner's
  released one; the person of the turn is the first co-author, the task owner for a typed turn, and the keeper's App
  merge commit names the task owner.
- **ADR-107 decision 1**: a session counts as its task owner, not as the person of its current instruction.
- **ADR-351**: a `person.request` asks as the task owner: the captured task is the owner's, and the owner is the one
  it may not name (`agent_hub.operations.register._asker`); before, the person of the turn owned it.
- **ADR-352 section 3**: the branch keeper acts with the task owner's identity while the owner writes in the workgroup.
- **ADR-097 section 7**: a process analysis reads no other workgroup, not even figures; scope `org` analyses the
  organization level from the task's workgroup, and the visibility notices no longer promise totals of other workgroups.
- **ADR-098 section 3 / 18-working-modes.md section 3**: a typed turn never passes the quote check of `task.mode`.
- **ADR-098 sections 3 and 4 / 18-working-modes.md section 3**: a driver's operations act with the task's access; the
  chooser is their acting user for the audit only.
  The switch-off when the chooser loses `wg:write` (`chooser_left`)
  stays as a lifecycle rule.
- **ADR-110 section 3**: the owner's instruction is no longer required; the release suffices, also for a continuation
  of another writer's turn (`tests/platform/runner/dfxdebug/test_limits.py`).
- **ADR-484 / ADR-544 / [E-52](../KONZEPT.md#e-52), [E-56](../KONZEPT.md#e-56)**: "a typed turn acts for nobody (no personal credential)" is replaced by
  point 5.
- **ADR-524 section 3**: the owner's instruction is no longer required for the Cloudflare Pages token either; the
  release to the workgroup and the project list suffice, as for the debug sign-in.
  This follows the rule of E-72
  itself ("jede andere Operation", "nie aus der Person"); it is no exception like 1B, 2C or 3A, because the token is
  used only in the owner's own tasks.
  `credentials.released.open_released` asks no person of the turn for either kind
  (`tests/platform/runner/cfpages/test_executors.py`).
- **Decision records** CFP-01 (decision 3), DBG-01 (decision 2), HOT-14, KOR-45 (decisions 3-6), KOR-46 (decisions 9 and 10), KOR-47 (decision 11), KOR-53
  (decisions 6 and 9), FIX-02 (sections 4, 5 and 7) and FIX-03 (the next step of a refusal) carry a later-change note:
  reads, identities and the signing key follow the task; the person of the turn is kept for the audit only.
- **ADR-608 section 2**: the conflict watch reads for the task owner while the owner writes in the workgroup
  (`acting.writing_owner`, as the keeper), not for the person of the last turn (`watch._reader` and `actor_gone` are
  gone); the person of the last turn, or the one sealed into a relayed notice, is a notice's attribution only, and
  never the attached writer of a typed turn - a guess the watch's notice, which is no typed turn, would otherwise name
  as a co-author and pass on (`watch._actor`; `tests/platform/runner/github/test_watch_edges.py`).
- **ADR-371 section 3**: a continuation keeps the person of the interrupted turn for the audit only; it acts with the
  task's access, also without a person.
- **ADR-110 section 2**: `credentials release-dfx-debug` and `credentials release-github` are one implementation
  (`agent_platform.creds.release_record`), so the debug sign-in's release is pinned to the version read as well.

## Overlapping pull requests
- #628 (ADR-628, [E-64](../KONZEPT.md#e-64), merged first) made the task owner the human of ADR-078, with the counter
  and alarm for a choice of another person's own account, but required an acting user and used the owner's own account
  without a release.
  This change builds on it: one `credentials.acting.identity_user` (the task owner, with or without
  an acting user), ADR-628's refusal, counter and alarm (`github.identity.foreign`) and its hub checks stay, and the
  release (1B) is added.
- #680 ("typed text acts as the attached person") attributes a typed turn's **rights** to the attached person; E-72
  decided against that: the person is named only in the audit (point 5 here).
- #608 (merged first) gave the conflict watch reads that act for the person of the session's last turn and skipped
  the read without one (`actor_gone`), like the keeper of before.
  This change makes the watch read as its keeper
  acts, for the writing task owner (ADR-608 section 2 above).
- #433 (merged first, ADR-433, [E-68](../KONZEPT.md#e-68)) reads the organization's skill set when a session starts,
  before any turn, with the task owner's own GitHub connection (`credentials.acting.opened_for_start`).
  The read is
  made for the task's session, and its content reaches every writer of the task, so point 1B holds for it as well:
  this change makes `opened_for_start` open the owner's record only while the owner writes in the session's workgroup
  and released it to it (`skills.fetch` passes the session's organization and workgroup; ADR-433 carries the
  amendment).
- #566 (merged first) kept the organization level from a support person who instructs a session of a released
  workgroup, by the person of the turn (a known non-member, or an unknown one while released).
  With E-72 the person
  decides nothing, so this change keeps its protection by the workgroup alone: while the release is active, no turn
  of the workgroup's sessions reads the organization level, a member's turn included (point 3).

## Acceptance
- Point: a typed turn runs `github.checkout` with the owner's released account; nobody's without the release
  - Test: `tests/platform/runner/github/test_checkout.py`, `tests/platform/runner/github/test_acting_user.py`
- Point: a typed turn runs `mail.find` and `test.run`, like a task prompt, through the real executors
  - Test: `tests/platform/runner/mail/test_typed_turn_mail.py`, `tests/platform/runner/workvm/test_typed_turn_testrun.py`, `tests/platform/runner/operations/test_typed_turn.py`
- Point: the typed turn names the attached writer; a reader, several writers or none name nobody
  - Test: `tests/platform/runner/terminal/test_writers.py`, `tests/platform/runner/operations/test_acting.py`, `test_typed_turn.py`
- Point: only a person with `task:write` types (pairing `write` vs `read`)
  - Test: `tests/platform/hub/stream/test_terminal_tunnel.py` (unchanged)
- Point: the hub's audit row names the writer as `on_behalf_of`
  - Test: `tests/platform/hub/operations/test_github_identity.py`
- Point: reads: own workgroup only, an analysis too
  - Test: `tests/platform/runner/queries/test_cross_workgroup.py`, `test_analysis.py`; end to end E2E-68 and E2E-73 (`e2e/platform/specs/e2e-73-process-analysis.spec.ts`: another workgroup of the organization and one of another organization are refused alike)
- Point: a continuation of a typed turn keeps its writer for the audit and stays typed (`actor_typed`, migration `20261210131328_continuation_actor_typed`)
  - Test: `tests/platform/runner/credentials/test_continuations.py`, `tests/platform/runner/billing/test_pause.py`, `tests/platform/runner/model/test_fallback.py`
- Point: DFX debug with the release, whoever instructs
  - Test: `tests/platform/runner/dfxdebug/test_executors.py`
- Point: the Cloudflare Pages token with the release, whoever instructs; refused only without a known owner
  - Test: `tests/platform/runner/cfpages/test_executors.py`
- Point: no turn reads the organization level while the workgroup is released to support, a member's included
  - Test: `tests/platform/runner/queries/test_cross_workgroup.py`
- Point: `release-github`, the release kept on reconnect, the body forms
  - Test: `tests/platform/tool/test_github_release.py`, `tests/platform/runner/github/test_connect_identities.py`, `web/tests/core/requests/bodies.test.ts`
- Point: the web release, `release_wg` of a connect from a waiting card
  - Test: `web/tests/core/github/release.test.ts`, `web/tests/ui/github.test.tsx`, `tests/platform/runner/github/test_connect_identities.py`
- Point: a commit of a typed turn never names its writer as a co-author but the task owner, also when checked in a later turn (`actor_typed`, migration `20261210131327_operation_actor_typed`)
  - Test: `tests/platform/runner/github/test_commit_identity.py`
- Point: a typed turn cannot switch a mode on (`turn_typed`, migration `20261210131326_session_turn_typed`; the operation's `actor_typed` decides, also when the pre-check runs in a later turn)
  - Test: `tests/platform/runner/modes/test_sentence.py`, `tests/platform/runner/operations/test_acting.py`

## Rollout
Hub and runner together, in one release.
The hub's H2a already checks `github_identity` against the task owner on
develop (ADR-628), so it does not couple the two.
What still differs is the `triggered_by` check: the hub of before
denies an operation whose `triggered_by` names no active member, the new hub registers it and audits it without a
person (`agent_hub.operations.steps.on_behalf_of`).
A new runner never reports such a person on its own (a typed turn's
writer holds `task:write`, ADR-544), so a new runner works against the hub of before too; hub and runner ship together
for the web (release control, `release_wg`, the body check) and the agent tool (`release-github`, `--release-wg`),
which follow in the same release.
Every
existing personal connection carries no `use`, so right after the rollout the owner's own account acts for no task: in a
team organization company accounts enabled for the workgroup and the operator's account act as before; in a private
organization, where only the owner's own record may act (ADR-113), every `github.*` step is refused
`identity_unavailable` - not held, so no waiting card appears - until the owner releases the connection once per
workgroup.
The refusal names the remedy (the web's GitHub settings or `agent-platform credentials release-github`).
Older readers of a `github` body check a strict key list: an agent tool and a cached web client of before show a
released record as unverifiable (`params_invalid`) until they are updated, which the same release does.
"Make primary"
on another own account moves the release with the primary role (`creds.move_github_release` in the agent tool,
`moveGithubRelease` in the web): the release is taken off the record that stops being primary first and given to the
new primary record afterwards, so a demoted record keeps no `use` that would count again once it is made primary again.
A promotion the hub refuses gives the release back to the record that stays primary (a give-back that fails as well is
`github_release_not_given_back` with its workgroups); a release that cannot be read for
a fault of the hub promotes nothing; a release that cannot be given to the new primary record afterwards leaves less
released, never more, and the answer names its workgroups (`github_release_not_moved`, the web's `ReleaseNotMoved`).
Limit: a primary record the promoting client cannot open (no key of its epoch, an author that no longer writes) has no
release that client can read or take off, so the promotion goes ahead and that record keeps its `use`; made primary
again, it counts again.
A client that opens it removes it with a release (`credentials release-github --none` while it
is primary).

## Deviation from DESIGN.md
None.
