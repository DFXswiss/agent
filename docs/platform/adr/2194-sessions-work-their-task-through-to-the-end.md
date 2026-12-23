# ADR-2194: Sessions work their task through to the end

Status: Proposed (2026-12-23, the owner's order of the same day).
It amends [ADR-076](076-situation-view-and-attention-categories.md) section 3 (a question of a session names one reason of a closed list where the switch `work_through` is on) and [ADR-098](098-working-modes.md) section 3 (the refusals `mode_not_instructed` and `mode_needs` no longer send the session to ask).
It extends the principle of [ADR-989](989-orchestrator-decides-obvious-choices-itself.md), which the hosted orchestrator follows since 2026-12-11, to every session.
It amends step 8 of the instruction "fix merge conflicts" of [ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md) section 9 (its version stays 2) and the job texts of [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) that tell a session to ask.

- [KONZEPT](../KONZEPT.md): [E-98](../KONZEPT.md#e-98), [E-76](../KONZEPT.md#e-76), [E-72](../KONZEPT.md#e-72)
- Deviates from DESIGN.md: no
- Summary: A session that is unsure of the right method evaluates how the repository and the platform already solve it, decides by the principle "consistent with what exists, and professional", records the decision and goes on.
  It does everything it can do, asks a person only for one of four reasons (`sign_in`, `missing_access`, `reserved_approval`, `order_conflict`), and comes to a standstill only when all of its own work is done, its last answer naming each remaining point in one exact line.
  The question gate and the continuation of an early stop sit behind the switch `work_through`.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's order of 2026-12-23, in the owner's words:

> das harness soll so gebaut sein dass die agents ihren task durcharbeiten, wenn sie nicht sicher sind was die richtige methode ist dann sollen sie evaluieren wie die bestehenden Lösungen aussehen und sie sollen immer nach dem Grundsatz "Konsistent zum bestehenden und profesionell" entscheiden.
> Sessions sollen so alles vollständig abarbeiten was sie tun können und erst wenn alles erledigt ist was sie so erledigen konnten zum stillstand kommen.

- The production example: task #2560 stood idle from 2026-12-22 17:35 UTC on a design question about pull request #2029.
  The repository's own rule [E-76](../KONZEPT.md#e-76) (a device decides nothing) already answered that question, so the session could have decided it itself and gone on.
- Until now the harness rules (`images/harness/RULES.md`) told a session in about a dozen places to "ask with `human.question`" - for a captcha, but also for an unclear mode, a stack, a conflict resolution or a target base - and `human.question` took any question.
- The hosted orchestrator already decides obvious and professional choices itself and asks only for real business decisions ([ADR-989](989-orchestrator-decides-obvious-choices-itself.md)); the sessions that do the work had no such rule.
- A question ends the turn of a main session, and the task waits for a person (`needs_decision/question`, ADR-076).
  Work that did not depend on the answer waited with it.

## Decision

1. **The principle.**
   A session that is unsure of the right method evaluates how the existing solutions in the repository and on the platform look - the code, the rules, the ADRs and earlier pull requests that solved the same kind of thing - and decides by the principle "consistent with what exists, and professional".
   It records the decision and its reason in the pull request text, or in its answer when there is no pull request, and goes on.
   Such a decision is never a question to a person.
2. **The three goals.**
   1. A session does everything it can do; a point only a person can settle does not stop the rest, which it finishes first.
   2. A session comes to a standstill only when everything it could do is done; its last answer then names each remaining point in one exact line: what is open, why only a person can do it, and the link or command that does it.
   3. A subagent reports to its main agent and does not ask; the main agent decides by the same principle.
3. **The closed list of reasons.**
   A person is really needed only for:
   - `sign_in`: a login, a captcha or a second factor;
   - `missing_access`: a missing right, connection or secret;
   - `reserved_approval`: an approval the rules reserve for a person, such as a release to production;
   - `order_conflict`: a contradiction to an explicit order of the person, or a change of the core the person decided.

   Every other open point - a design question, a choice between methods, a name, an unclear review finding, the resolution of a conflict, a step a rule leaves open - the session settles itself by the principle.
   `person.request` follows the same list.
4. **The rule texts.**
   `images/harness/RULES.md` gets the section "Work your task through to the end" (the order verbatim, the principle, the goals, the list and the two switched mechanisms), placed before "When only a person can decide".
   Every other place of the file that told a session to ask was reviewed: a place where a person is really needed keeps its question and names its reason; every other place now tells the session to evaluate, decide, record and go on, or to name the point in its last answer.
   The same review covers the texts outside the file that tell a session to ask: the refusals of `task.mode`, the refusal `workspace_dirty` of `github.merge_base`, the instruction "fix merge conflicts", the job texts of the working mode `coordinator`, the description of `browser_navigate` and the harness line of a rights profile.
   The instruction "fix merge conflicts" changes in all four copies and keeps its version 2: only the meaning of step 8 narrows, and the protocol between hub, tool and web is unchanged.
   The texts that tell a session what a person must do at GitHub or on the platform (an approval at GitHub, a draft hold, a missing workflow or writer, the steps of the agent tool's person) stay, each under one of the four reasons.
5. **One switch.**
   The question gate and the continuation of an early stop sit behind the feature switch `work_through`; its state per environment is set in `src/agent_hub/features.json` (as `CONTRIBUTING.md` asks, this document does not repeat it).
   Switching it on in further environments is a pull request of its own.
   The rule texts hold in both states: they say "Where the platform checks this" as the file does for other switched rules, and asking only for the four reasons is the rule in both states.

## Question gate

To be completed with the final design of part B of pull request #2194: the parameter `reason` of `human.question` with exactly the four values, the refusal of a question without one (planned code `question_needs_reason`), the treatment of the tool `AskUserQuestion`, which carries no reason, and the honest limits of the check.

## Early stop

To be completed with the final design of part C of pull request #2194: how the platform recognises a main session that ends its turn with a question in plain text, an announced next step or known open work it can do itself, and the bound of its continuations.
It also names the cases it never applies to (a legitimate wait, a question with its reason, an answer, a plan or a stop the person asked for) and the honest limits of the recognition.

## Alternatives

- **Keep asking and only answer faster.**
  The stall of task #2560 came from a question whose answer the repository already held; a faster answer would still have stopped every other piece of the work.
- **An open list of reasons, judged by the model.**
  A closed list can be checked by the platform and named in every refusal; an open one would let every design question pass as a reason.
- **Forbid `human.question` altogether.**
  A login, a missing right, a reserved approval and a contradiction to the person's order need a person; without the operation the session would end its turn in plain text, which the situation view does not show as a decision.

## Consequences

- Sessions record more decisions in pull request texts and answers, and the reviews read them like every other part of the change.
- A question to a person always names why only a person can answer it; the person sees the reason with the question.
- The coordinator's own question (job `ask`) names the reason `order_conflict`: the working mode the person chose cannot finish the pull request, so going on differently changes the way of working the person decided.
- A retry of a red check that DFXswiss/agent leaves to a person is asked with the reason `reserved_approval`.
- The new rules reach a session with the guest that carries the new `RULES.md` (its `harness_version`, 05-runner.md section 8); the texts of the hub, the runner and the web reach it with their own release.
