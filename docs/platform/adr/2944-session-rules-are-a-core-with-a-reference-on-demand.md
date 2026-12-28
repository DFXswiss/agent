# ADR-2944: The rules of a session are a core per role, and the rest is read on demand

Status: Accepted (2026-12-26); point 2 amended by [ADR-3248](3248-session-rule-entries-say-what-no-mechanism-says.md) (the bans of the core stand in no entry).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: `RULES.md` becomes a small core that names what holds for the reading session, and everything a session needs only for one kind of work stands in a reference it reads with the platform tool `get_reference`.
  This step builds the mechanism, moves the entries of the operation types into the reference without a change of meaning and stops the growth with a test.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Every session got the whole `images/harness/RULES.md` in its system prompt: 153 KB, whatever its role and its rights.
- A third of it were the entries of 77 operation types, of which a session requests a few.
  Three sections hold for one role each and were read by every other one as well.
- A model follows a short set of instructions better than a long one, and each request of a session carries the whole prompt.
- Every new rule went into the same file, because there was no other place for it, and nothing held its size.

## Decision

1. **Core and reference.**
   The core (`RULES.md`) holds what a session must know before it acts.
   The reference holds what it needs for one kind of work: `images/harness/topics/<topic>.md` and `images/harness/operations/<operation type>.md`.
   The end state is a core of at most 200 lines and 24 000 bytes per role; later pull requests move and shorten the content.
2. **One file per operation type and per topic**, so parallel changes do not meet in one file.
   Its first line `<!-- when: … -->` says when to read it and is the line an unknown name is answered with.
   The entries moved without a change of meaning; entries that described several types together were split, and each part keeps the text they shared or names the entry that holds it.
   A word that pointed to a place in the one file ("below", "above", "the same rules") now names the entry or the section it means.
   A test holds every such reference to a text its reader has.
   A rule of an entry stays in the core when a session can break it without requesting the type - with a tool, in its work VM, in a browser, in a file or with a question -, because it would not have read the entry by then.
   By this criterion two passages stay:
   - in the section "Your work VM", how a command gets a vault item or an SSH key, with the ban on printing, copying or transforming the value and the rule that production hosts are reached only through the bastion; it stood in the entry of `web.request`, but holds for `workvm_exec` and `test.run`;
   - in the section "Every other action is an operation", seven bans, which stand in their entries as well:
     on signing in to the DFX API (`dfx.debug`) or to the log store (`loki.query`) and on reading a mailbox in a work VM (`mail.find`), each with the ban on asking for the signature or the password;
     on deploying with wrangler or a token of one's own (`cloudflare.pages_deploy`);
     on asking for the secret of a vault item and on putting it anywhere oneself (`web.request`);
     on reading GitHub without the platform (`github.get_pull_request`);
     and on writing or editing a local CI report (`github.bundle`).
3. **Marks for some sessions only.**
   The lines between `<!-- for: <terms> -->` and `<!-- for end -->` reach the sessions for which every term holds, and `!` negates a term.
   That is a conjunction like the switch blocks beside it; an alternative is a second block.
   A `for` block may hold switch blocks and never the other way round, and blocks of one kind do not nest.
   Anything malformed makes no rules, and no session starts.
4. **Terms come from the start request alone.**
   `main`, `subagent`, `hosted`, `orchestrator` and `analysis` are the roles the guest already gives a brief.
   `op:<operation type>` and `tool:<name>` name what a session can do and are preferred: the guest knows no profile of the hub by its name (rule E-76), and a new profile then reads what fits it without a change here.
   `op:` holds without a profile, like every right.
5. **A working mode hides nothing.**
   The modes `monitor` and `coordinator` reach the guest as a line of the context, a person or the hub switches them while the session runs, and a resumed conversation keeps its first prompt.
   So a block that names one is read either way.
6. **The tool `get_reference`** takes exactly one of `operation` and `topic`; another kind of reference is one more optional argument.
   The guest answers it alone, filtered with the terms and the switches of the session's start.
   For an operation the answer also says whether the session may request the type and lists the parameters from its contract, so they cannot drift from what the platform checks.
   What a caller sends is looked up in the index the guest loaded: it never becomes part of a path and is never repeated.
7. **No record and no audit row.**
   The answer is text of the image, the same for every session of its kind, and holds no platform data.
   So a runner or a hub without this change meets nothing new.
   The tool has a read limit of its own, so reading rules never costs a session its platform reads.
   It waits at most 40 ms for the control process to say who reads and answers `unavailable` then, so the tool itself stays within 100 ms.
   The check of the session's token comes before every tool of the server.
   It waits for a control process that starts again, because no call of a session may be lost for a restart, and that wait is not part of the 100 ms.
8. **A refused request says how to do it right.**
   `request_operation` answers `params_invalid` with the example of the type and `unknown_type` with the closest known types, each with the next step.
   It names no entry the session cannot read, for example one behind a switch that is off.
   A request without usable parameters and one the runner or the hub refuses with `params_invalid` get the same help after the words of the refusal, which are never cut for it.
   There the advice to request it again holds only unless the refusal names another step.
   A refusal the session reads later with `get_operation`, and an operation that ends `failed`, keep the platform's words alone.
   Only the session's copy says more; the runner and the hub receive the plain error as before.
9. **The version covers everything.**
   `harness_version` is the SHA-256 over the rules and every file of the reference, and an image without one of the directories starts no session.
10. **The size has a fixed bound.**
    `tests/platform/images/test_harness_reference.py` renders every role with every built-in rights profile in every combination of the switches and holds each of them to 200 lines and 24 000 bytes: rules with operation types and index, and context.
    Text above it belongs into a topic or an entry.
    The personal rules and the organization's skills are not counted: they are not the platform's text.

The sizes of the first step, the most of any combination of the switches, in lines / bytes:

| Role | Before | After |
| --- | --- | --- |
| `main` | 1947 / 160588 | 1270 / 98111 |
| `subagent` | 1947 / 160633 | 1270 / 98156 |
| `analysis` | 1951 / 160801 | 1303 / 99779 |
| `hosted` | 1951 / 162165 | 1407 / 111457 |
| `orchestrator` | 1951 / 161191 | 1310 / 101423 |

## Addendum: the sections for one kind of work or one role are topics (#3125)

- The sections on the work VM, the dedicated Mac, the platform browser and the migrations, those of the working modes `test`, `monitor` and `coordinator`, and those of the process analysis, the hosted orchestrator and the orchestrator session of a task are topics.
  What a session can break before it reads a topic stays in the core in one or two sentences.
  [session-rules-mapping.md](../session-rules-mapping.md) names for every statement where it stands now, or why it was deleted; every later step extends it.
- After the rules `agent_guest.harness.render` writes `## Topics`: one line per topic the session can read, with its `when` line, by the same filter as the answer of `get_reference`.
  A session cannot ask for a topic it does not know, so the index is part of the prompt.
- The three briefs at the end of the context (process analysis, hosted orchestrator, orchestrator session) are gone: the core holds a block for each of these roles, so a role is told once.
- The line of the runner keeps naming the sections `Working mode: <name>`; the section "Working modes" of the core maps each name to its topic, and the section of `auto_merge` stays for now.

The size now also counts the lines the runner adds to the context of a session, in their longest form for each session: the working modes, the rights profile, the size of the work VMs and, for a subagent, its own line.
`tests/platform/images/test_harness_reference.py` takes them from the runner's own functions, so a longer line there counts as well.

The sizes with this step, with the index and without the briefs, both columns with the lines of the runner, in lines / bytes:

| Role | Before | After |
| --- | --- | --- |
| `main` | 1266 / 100418 | 996 / 81545 |
| `subagent` | 1267 / 100825 | 984 / 80670 |
| `analysis` | 1299 / 101305 | 944 / 76761 |
| `hosted` | 1403 / 112779 | 968 / 78604 |
| `orchestrator` | 1306 / 103132 | 967 / 78679 |

## Addendum: the small core

- `RULES.md` is the core of point 1: the first section says how a session works its task through, what it decides itself and the five reasons a person is needed for.
  The sections after it say who instructs a session, where work happens, what holds for secrets and production, what holds for a change of a repository and its tests and what ends a turn.
  What a session can break without reading a topic stays, for every role it holds for; [session-rules-mapping.md](../session-rules-mapping.md), "Step 4", names where every other statement went.
- After the rules `agent_guest.harness.rules_text` writes `## Operations`, the types the session may request, from the files of the reference, and `## Topics`.
  The types stand grouped by their area, and topics that one moment calls for share one line of the index.
  The list of the platform tools is gone: every tool carries its description and its schema.
  A resumed conversation is handed the same text (ADR-3132); it is at most 12 900 bytes, within the 24 000 bytes that notice hands over.
- The lines the runner adds are short for a guest with the contract change `HARNESS-CORE` (`contracts/changes/HARNESS-CORE.md`); an older guest gets the former ones, whose words its rules refer to.
- The bound of point 1 replaces the sizes of point 10: 200 lines, 24 000 bytes and 120 characters in a line, the same for every role, profile and combination of the switches, also for a session that was restarted or starts without its saved state.
  The test takes the lines of the runner from the runner's own functions, and its message sends new text into a topic.

The sizes with this step, both columns with the lines of the runner, in lines / bytes:

| Role | Before | After |
| --- | --- | --- |
| `main` | 473 / 37169 | 183 / 13828 |
| `subagent` | 458 / 36021 | 156 / 11422 |
| `analysis` | 409 / 31574 | 154 / 10705 |
| `hosted` | 427 / 32962 | 160 / 11099 |
| `orchestrator` | 439 / 33840 | 173 / 12467 |

A restarted session reads one line and 121 bytes more.
One that starts without its earlier conversation or saved state reads at most three lines and 349 bytes more; the runner says there what happened and where to go on, in half the lines it took before.

## Consequences

- A session reads the entry of a type before it requests it for the first time; one more call, answered without the runner and the hub.
- A pinned sentence may stand in the core or in the reference: the tests of the wording read both (`tests/platform/harness_text.py`).
- A pull request that adds text to the core fails the size test and has to put it into the reference.
- The change is active in every environment with the next image of the guest; there is no switch.

## Alternatives considered

- **One file per role**: a rule for two roles would stand twice, and the copies drift.
- **Profile names as terms**: the guest would need the hub's list of profiles, against rule E-76.
- **Files in the workspace a session opens with `Read`**: a session could change them, they would not be filtered for it, and a profile could lack the tool.
- **A list of the terms that hold, joined by "or"**: the same line would mean "and" in a switch block and "or" in a block beside it.
- **A journal record for every call like the other reads**: an older runner refuses a record of a tool it does not know, and there is no platform data to account for.
