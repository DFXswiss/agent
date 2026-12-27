# ADR-3248: An entry says what no mechanism says, and the session rules are examined again with each model generation

Status: Accepted (2026-12-27).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: The entries of the operation types keep the purpose, one example and the rules a session cannot learn from the schema, the answer or a refusal; what several types share is one topic.
  New text of the session rules goes into a topic or an entry, the core stays inside a fixed budget, and each new model generation is an occasion to delete.

(Numbered after its pull request, `adr/README.md`.)

## Context

- [ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md) moved the entries out of the core without a change of meaning.
  They still repeated the parameters that `get_reference` lists beside them, the fields of the answer and the codes a refusal explains by itself.
- Rules on the owner's laptop, mail and Telegram, Cloudflare and production data stood in several entries, so a correction had to reach each copy.
- The rules grew because each incident added a sentence and nothing ever asked for one to go.

## Decision

1. **What an entry holds.**
   When to use the type, exactly one valid example, what the answer asks the session to do, and each rule no mechanism states, with its reason in a few words.
2. **What it does not hold.**
   What the schema says, the names of the answer's fields, a refusal that explains itself, ADR numbers and dates, and a second copy of a rule.
   An entry points to no section of the core: every session reads the core before any entry.
3. **Rules that always stay.**
   Rules on secrets, production, destructive and outward-facing actions, waiting for a person's confirmation and "never repeat blindly" stay in words, also where a mechanism enforces them.
4. **Shared rules are topics**: `cloudflare`, `host-bridge`, `mail-and-telegram` and `production-data`.
   What a command or a test run needs of a vault item stays the topic `vault`; what only `web.request` needs stands in its entry.
   Everyone reads them, without a `for` block.
   An organization's own profile may allow any single type of a topic; a block names one type or the conjunction of several, never "one of these", so it would hide the rules from such a session.
   The price is four lines in the index of topics, 352 bytes.
5. **The bans of the core are not repeated in entries.**
   This changes point 2 of ADR-2944: the bans on the platform's own sign-ins stand in the core and in the shared topic, and the two on reading GitHub and on the local CI report stand in the core alone.
6. **Where new text goes.**
   New text goes into a topic or an entry.
   A change of the core stays inside its fixed budget of 200 lines, 24 000 bytes and 120 characters a line for every role; once a role has used it up, a sentence that comes in takes another one's place.
7. **Each new model generation is an occasion to delete.**
   Core and topics are read again with one question: what does the model do right without the sentence.
   The runbook of the [upgrade gate](../runbooks/claude-code-upgrade-gate.md) holds the step, and the eval set of [ADR-2946](2946-an-eval-set-measures-the-session-harness.md) measures it.
   The rules of point 3 are not deleted for that reason.
8. **The mapping goes on.**
   [session-rules-mapping.md](../session-rules-mapping.md) names for every statement that leaves its place the new place, or the reason and what enforces it.

## Consequences

- All entries together shrink from 59 390 to 41 569 bytes, and the shared topics take 4 376 bytes.
- `tests/platform/images/test_harness_reference.py` bounds an entry at 2 500 bytes and all of them at 540 bytes per operation type, so a new type brings its share.
  It also holds every topic a text names to a file, and every type to the topic it shares.
- `tests/platform/guest/mcp_tools/test_get_reference.py` bounds an answer of `get_reference` at 10 000 bytes, far below the contract's bound.
- A session that sends a mail or acts on the laptop reads one text more before its first request.
- No contract and no switch changes; the new text is active with the next image of the guest.
- The core calls a notice in front of an instruction real for a program without hooks, so the runner marks an instruction that copies one ([ADR-083](083-who-speaks-in-a-shared-session.md), decision "Line"); that part is active with the next release of the runner.
  So the runner is released before the image of the guest, and a rollback goes the other way round.

## Alternatives considered

- **Descriptions for every parameter in the contract first**: it would change the contracts of guest, runner and hub for a text; what the schema lacks stays in the entry in a few words.
- **`for` blocks for the shared topics**: see point 4.
- **One total for all entries that only goes down**: a new operation type would have to shorten the entries of others.
