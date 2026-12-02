# ADR-497: A moved target branch is never a reason to wait

Status: Accepted (2026-12-02); amends [ADR-352](352-base-into-task-branches-in-seconds.md) sections 3 and 5

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-25](../KONZEPT.md#e-25)
- Deviates from DESIGN.md: no
- Summary: A moved target branch is never a reason for a session to wait, pause, defer tests or reviews or leave work unfinished. The session rules say so to every session, the branch keeper no longer merges a clean base into task branches or tells sessions about it (only a conflict or a migration number the base took gives a notice, and the notice says exactly what to do), and the platform checks every turn end of a session with a pull request: a turn that ends with a moved target branch as its reason while GitHub reports no conflict is counted (metric and audit) and answered with the rule.

The owner, 2026-12-02: "Make sure that in the whole agent project it is guaranteed that an agent never uses the fact
that the target branch has changed as an excuse. Never." (Numbered after its pull request, `adr/README.md`.)

## Context

With more than thirty open pull requests against `develop`, `develop` moved every few minutes on 2026-12-02, and
sessions stopped for that reason:

- a task whose change was finished did not run its full suite and went idle: the suite runs only once, on the final
  state, "when develop stops moving";
- tasks merged `develop` again at every move, reported "develop has moved again, merged, not tested" and went idle -
  a loop that never reached tests, reviews or Ready;
- others wrote that tests "wait for the final state" while their branch held no open change of their own.

What gave them the reason:

1. **The branch keeper** (ADR-352 section 3, `github.keeper`): every 120 s it merged each clean move of the base into
   the branch of every idle task and woke the session with a notice ("merged the new commits of develop ... nothing is
   needed from you"). Each merge is a new head: the local CI report, a review whose later changes are not all
   Markdown, and the CI run of the old head no longer count, so a finished session had to start over - and the next
   move of `develop` made the next merge. Its `behind` notice told a session to merge a base that had no conflict.
2. **ADR-352 section 5**: "the full `make platform-ci` runs once, before the merge into the base" - read together with
   "the exact clean signed final head" (CONTRIBUTING.md, `docs/pull-request-lifecycle.md`) and a personal rule "the
   whole suite only once, on the final state", "final" became "when the base stops moving".
3. **The sender line** of the keeper's notice (`speaker.PLATFORM_BRANCH`): "the base branch of a pull request of this
   task moved" - a movement as such presented as news for the session.

No text said that a moved base is no reason to wait, and nothing noticed a session that stopped for it.

## Decision

### 1. The rule, where every session reads it

The session rules (`images/harness/RULES.md`, section "A moved target branch is never a reason to wait"), which every
session of every organization gets before it works, and `CONTRIBUTING.md` of this repository: a moved target branch
is never a reason to wait, to pause, to go idle, to defer tests or reviews or to leave work unfinished; the target is
merged in only when GitHub reports a conflict (or the platform names a migration number the branch must change) or
the owner orders it; "final state" always means the state of the session's own change. A test fails when the section
is removed (`tests/platform/images/test_harness_rules.py`), and no sentence of the rules may say "stops moving",
"until develop" or "when develop".

### 2. The branch keeper sends nothing for a moved base alone

- **Clean and nothing to fix** (no conflict, no finding of the branch's migration numbers, ADR-386): no merge, no row,
  no notice; the base tip is remembered, so the next round costs one ref read (log `runner.github keeper quiet`). A
  working, idle or suspended session hears nothing and its branch keeps its head - tests, reports and reviews it
  finished stay valid.
- **Conflict**: the notice as before, saying exactly what to do (`github.merge_base`, resolve, commit, push), then to
  run the checks the repository's rules require for the new head and go on - never to wait for the base to stop.
- **The base took migration numbers of the branch** (ADR-386 sections 1 and 3): the branch must change anyway, so the
  keeper still merges and renumbers when the workspace is the branch head (`merged`, `stale`), or names the numbers to
  take (`behind`). Each notice says that the new head needs the checks the repository's rules require for a new head,
  to run them now, and never to wait for the target branch or merge it again without a conflict.
- The sender line `PLATFORM_BRANCH` names a conflict or a migration renumbering, not a movement.
- ADR-352 section 5 is amended: after a merge the tests the repository requires for the new head run at once; the
  full suite runs on the finished change, never "once the base stands still".

### 3. Enforcement: the platform answers a session that stops for it (`github.moved_target`)

In the branch keeper's tick, after its round, the runner checks every main session of a task with a pull request
(the keeper's candidates) once per turn end. A case is:

1. the session is `idle` and its last turn ended normally (`Stop`);
2. its final text has a sentence that names the target branch moving (or standing still) together with waiting,
   deferring or not testing, or that waits for a "final state" (narrow patterns, English and German, tested with the
   observed sentences and with legitimate ones);
3. the turn asked no person and finished nothing: no `human.question`, `human.approval`, `person.request` or
   `task.complete` since the last prompt of a person;
4. GitHub reports no conflict for the session's open pull requests (`mergeable` false or `mergeable_state` `dirty` is
   a conflict being resolved; unknown, closed or merged leaves the session alone).

Each case is counted (metric `agent_runner_device_target_moved_idle_total`) and reported as audit `runner.alert`
`{alert: target_moved_idle, value: <answers in a row>}` with the task and the session, which the people of the
workgroup read in its audit. The session gets the platform's answer with the rule and the instruction to continue
(sender line `speaker.PLATFORM_RULE`, acting for the person of its last turn, cause `branch`), only while it is idle
and no prompt of a person waits. At most two answers in a row per session; after that the case is still counted and
reported, so a session that ignores the rule is shown to people instead of being woken forever.

Structured signals decide everything but item 2. A reliable check without reading the text would need the session to
declare why it ends a turn (an operation or a structured end state) - a larger change of the guest and the harness
that this decision does not make; the text check is kept narrow and is only one of four conditions.

## Consequences

- A moved `develop` changes nothing for a session whose pull request does not conflict: no notice, no new head, no
  repeated tests or reviews.
- A conflict or a renumbering is told at once, with exactly what to do and what the new head needs.
- Pull requests are no longer kept current with their base by the platform: GitHub's own "Update branch" or a merge by
  the owner remains; the human who merges sees the state GitHub reports.
- Not covered: a session that stops for this reason without saying it in a sentence the patterns know; subagent
  sessions (their parent is checked); a session suspended before the next tick (it is not resumed for the answer);
  the in-memory memory of checked turns and the answer limit start again after a restart of the daemon.
