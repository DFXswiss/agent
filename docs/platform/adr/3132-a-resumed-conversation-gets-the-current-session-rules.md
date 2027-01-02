# ADR-3132: A resumed conversation gets the current session rules

Status: Accepted (2026-12-27).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A resumed or restored conversation that began under other session rules gets the current ones through the session notice, once per change and in parts that fit the context of a hook.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The first agent program keeps the system prompt of a conversation in its transcript and ignores a new one on `--resume` ([KOR-33](../decisions/KOR-33.md)).
  So a resumed conversation works by the rules of the day it began.
- Only the session facts and the organization's skills reached it, through the session notice.
- [ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md) made the rules a core per role with a reference on demand, so they become short enough to be handed over.

## Decision

1. **What a conversation knows.**
   The session's meta file keeps the rules of the system prompt and the rules told last, each as one digest per section and one of the whole order.
   So a section that only moved, also below another heading, is a change.
   The rules are `RULES.md` as the session reads it, followed by the operation types it may request and the index of its topics (`agent_guest.harness.rules_text`), without the generated context, the skills and the personal rules.
   So a conversation learns of a new topic, and a change of the index alone is a change.
   A fresh start knows the current rules.
   A restore, a resume into a new sandbox and a meta file from before this change know none.
2. **The whole text, once per change.**
   A resume whose rules differ hands over all of them, headed by one sentence: they replace the rules of the instructions, and a reference entry read earlier is read again before it is relied on.
   A list of differences would leave the reader with two texts to merge.
3. **In parts.**
   Claude Code adds at most 10 000 characters of a hook's context, which other texts of the same answer share.
   A part has at most the 5 000 characters a session notice may take (`harness.NOTICE_CHARS`), and each decorated answer carries one.
   Parts end where a section ends; only a section longer than a part is split, by its lines.
   Each part names its number and the count, and the first says that the rest follows.
   The facts and skills go first, over several answers when they are long, and the first part joins their last notice only when both fit.
   The rules are known only once the last part went out, so a pause in between goes on with the next part.
   One part is out at a time: the hook confirms it (`session.notice_told`) once its answer was written to Claude Code, and parallel hooks get none meanwhile, so the order holds.
   A part nobody confirmed within the 15 seconds of a hook goes out again, so an answer that was discarded or broke off, or a restart of the guest's API loses none.
   The confirmation follows the answer, so it never delays it; when it gets lost, the conversation reads that part twice, which does no harm.
   When other rules cut a hand-over short, the conversation holds a piece that says it replaces its rules.
   So it gets the current rules whole, also when they are the ones it knew before.
4. **A limit for the text.**
   Rules above 24 000 bytes (`rules_notice.CORE_BYTES`) are never handed over.
   The notice then says that the rules of the instructions may be out of date, and names the sections that differ when they are known and fit the notice.
   The sentence of point 2 would be wrong there, because no rules follow it.
5. **After a compaction.**
   The hook `PostCompact`, which follows a finished compaction ([ADR-064](064-fail-closed-hooks-and-session-socket-isolation.md) section 1a), makes a conversation whose system prompt holds other rules get the current ones again.
   The end of the compaction window alone does not: an accepted prompt closes it as well.
6. **The second agent program** has no hook, so all of the rules go in front of a prompt.
   It refuses a prompt above 64 KiB, so rules that do not fit wait for the next prompt instead of failing the turn.
   After a finished compaction of that program, which its own notification names, the conversation gets the current rules again as in point 5 (added 2027-01-02).
   The guest hands it the current text as its developer instructions with every `thread/resume` as well.
7. **The third agent program** resumes no conversation (`sessions.further_limit`) and needs nothing.
8. **Inside the guest.**
   The text is stored in the meta file at the start, so a hook answer asks neither the runner nor the hub and does not read the rules file.
   Measured in a test VM with 23 692 bytes of rules in 6 parts: 240 answers that carry a part took at most 3.4 ms (1.4 ms in the middle), an answer without one at most 1.9 ms; the confirmation follows the written answer.

## Consequences

- A restore hands the rules over even when they did not change, because nothing says what the conversation knows.
- A turn without a tool call takes one part, so the rest comes with the next prompts.
- While the core is above the limit, a resume after a change gets the sentence and the sections alone.
- The change is active in every environment with the next image of the guest; there is no switch.
- Facts and skills told by a notice are not repeated after a compaction, as before.

## Alternatives considered

- **A new conversation for every change of the rules**: the work of the conversation would be lost.
- **Rendering the rules at each hook answer**: it reads about a hundred files on a path that must stay short.
- **Parts up to the 10 000 characters**: the other texts of the answer would push the end of a part out.
- **One digest for the whole text**: it could not name the sections that differ.
