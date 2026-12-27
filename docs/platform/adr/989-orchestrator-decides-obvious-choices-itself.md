# ADR-989: The hosted orchestrator decides obvious and professional choices itself

Status: Accepted (2026-12-11, the owner's directive of the same day); amends [ADR-320](320-hosted-orchestrator.md) §3a
point 2

- [KONZEPT](../KONZEPT.md): [Idee 34](../KONZEPT.md#k-idee-34), [E-11](../KONZEPT.md#e-11)
- Deviates from DESIGN.md: no
- Summary: The hosted orchestrator chooses the professional, obvious option itself and acts at once - restarting a task the user asked for that failed, continuing ordered work, choosing repository, branch, base, reviews, tests and scope, following the user's earlier decisions - records each such decision with its reason in the task's prompt and tells the user afterwards;
  it asks only for a real business decision, one question at a time with a recommendation.
  The safety rules stay.

(Numbered after its pull request, `adr/README.md`.)

## Context

ADR-320 §3a point 2 let the orchestrator make the implementation decisions itself and ask the owner "only for business
decisions".
It read every choice that was not plainly technical as a business decision.
On 2026-12-11 it asked the
owner whether a task the owner had ordered, which had failed, should be restarted (options: restart, change,
leave it), and then the same question for two more failed tasks.
The owner, verbatim: „ich verstehe deine frage nicht,
ist es nicht offensichtlich was die korrekte antwort ist?" and then: „stelle bitte sicher dass du in zukunft nicht
wieder so unnötige fragen stellst sondern eigenständig die profesionelle version wählst und direkt selbst entscheidest"

The orchestrator session cannot write the user's personal rules (ADR-344); its own fixed instructions are the durable
place for the rule.

## Decision

1. **Decide and act.**
   Wherever the professional choice is obvious or follows from what the user already said, the
   orchestrator decides itself and acts at once; such a choice never becomes a question.
   Never a question: restarting
   a task the user asked for that failed or was stopped without its result; continuing work the user ordered; choosing
   repository, branch, base, reviews, tests and scope; following a rule or decision the user already gave.
   The
   implementation decisions of ADR-320 §3a point 2 stay with it.
2. **Record and report.**
   Every decision it made itself is recorded with its reason in the prompt of the task it
   concerns, and the user is told briefly afterwards what it decided.
3. **Ask only for a real business decision**: one whose answer does not follow from the user's earlier instructions
   and whose options have materially different consequences - money, a release to production, an irreversible or
   outward-facing action, or instructions of the user that contradict each other.
   Then in its own chat (ADR-320 §3a,
   ADR-706), never as an operation, one question at a time, with the option it recommends and why.
4. **Safety rules stay**: the orchestrator never lets a task merge into `main` or release to production without the
   user's explicit order; a repository's own merge rules apply on top of that (in this repository only the owner
   merges into `main` and an agent never merges, CONTRIBUTING.md and ADR-758); and a risky or destructive action needs
   the user's confirmation first.
   The orchestrator's rights (ADR-320 §3, ADR-912) do not change.

## Where it is written

- The section "Hosted orchestrator" of the session rules (`images/harness/RULES.md`, points 6 to 9).
- The harness brief of the hosted orchestrator (`agent_guest.harness.ORCHESTRATOR_BRIEF`).
  Since #3125 the section and the brief are the block "You are the user's hosted orchestrator" of `images/harness/RULES.md` and the topic `hosted-orchestrator`; the constant is gone ([ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md)).
- The guide of the agent tool (`src/agent_platform/guide.md`, "Where your user is needed"), which the orchestrator
  reads first and which every orchestrator of a user follows: "never decide for them" now means a business decision,
  and what follows plainly from the user's instructions is decided already.

## Consequences

- Tests: `tests/platform/images/test_harness_rules.py` checks the statements of the section and of the guide,
  `tests/platform/guest/sessions/test_harness.py` those of the brief.
- The rules and the brief reach a hosted orchestrator with the next golden (ADR-093); the guide with the next release
  of the agent tool and the hub.
  No contract, no migration, no change of rights.

## Alternatives considered

- A personal rule of the owner (ADR-344): the orchestrator cannot write it, and it would hold for this owner only,
  while the defect is in the fixed instructions of every hosted orchestrator.
  The owner may add it there as well.
- A list of the cases that may still be asked: kept short and by consequence (point 3) instead, because a closed
  list of questions would again turn every unlisted case into a question.
