# Plan for the three pull requests after #2944

This file is a draft for the rebuild of the session harness, beside `mapping.md`, `core.md` and `topics/`.
Paths, functions and line numbers are those of #2944 at `84c63f29` where that pull request touches the file, and of `ef3b0c11` elsewhere.
#2944 is open and may still change; the plan needs its marks (`for`, `when`), its directories `images/harness/topics/` and `images/harness/operations/`, and its ratchet.
Nothing of this plan has been built or tested; the sizes are measured with the renderer of #2944.

## The steps at a glance

| | 2: recipes and roles | 3: process rules and core | 4: entries and conversations |
|---|---|---|---|
| Moves | 12 sections of `RULES.md` and the rules of 16 areas | every other section | the text of the 77 operation entries |
| `RULES.md` afterwards | the process rules and short blocks per role | the core | unchanged |
| `main`, lines and bytes | 1,235 / 94,804 to 941 / 74,308 | to 150 / 9,330 | unchanged |
| Contract or runner change | none | one guest change, see "Old and new versions" | the notice of a resumed conversation |

The three go one after the other, because each lowers the same numbers and edits the same tests.
No step has a feature switch, and none removes one: the seven switches of `RULE_SWITCHES` and their two states stay.
A missing switch is no defect: the texts reach a session with the next golden image.

## Rules for all three

- A sentence moves; it is never copied.
  The step that adds a topic deletes the same content from `RULES.md` and from the operation entries.
- A pointer names a topic only from the step on that has that topic.
- A pin goes with the sentence it holds.
  It is not rewritten to the new wording, because that would freeze the new text as the old one was frozen.
- A pin stays when a mechanism reads the text; then the test compares with the constant of that mechanism.
- Every text is true in both states of every switch the rules name.
  What holds in one state only stands in a switch block, and a `when` line, which no switch hides, holds in every state.
- Negative pins (`FORBIDDEN`, `DELETED_MERGE_RESTRICTION`) stay in all three steps, over the core and the reference (`harness_text.whole`).

Texts that stay because a mechanism reads or writes them ("none" means that no test was found that compares the rules with it):

| Text | Mechanism | Test that compares |
|---|---|---|
| the line `Open for a person: …` in its full form | `src/agent_hub/earlystop/rule.py:113` `HANDED_LINE`, `_HANDED` | `tests/platform/hub/earlystop/test_earlystop.py:242` |
| `Other work worth doing:` | `rule.py:118` `OTHER_LINE`, `_HANDED` | the same test, to be added there |
| the four reasons | `src/agent_runner/rules/questions.py`, `src/agent_guest/questions.py` | `test_harness_rules.py` `REASONS` |
| `agent.dfx.swiss instruction from: …` | `src/agent_runner/prompts/speaker.py` `PREFIX` | `tests/platform/runner/prompts/test_speaker.py:204` |
| `An instruction waits for this session` | `src/agent_guest/waiting.py` | `tests/platform/guest/sessions/test_instruction_waiting.py:69` |
| `Platform job` | `src/agent_hub/coordinator/texts.py:23,199` | none yet; add one with the core's block |
| `Working mode: <name>` | the runner's line and the catalogue's `brief` | `test_every_mode_of_the_catalogue_has_its_brief` |
| `Approved.` and `Declined.` | `src/agent_platform/tasks.py:182` | none yet; add one with topic `asking-a-person` |
| the title and lane lines of a review comment | `src/agent_cli/a38_review.py`, `src/agent_runner/github/text_gate.py` | none yet; add one with topic `reviews-by-comment` |
| one example per operation type | `src/agent_guest/reference.py` `example`, `params_invalid` | `tests/platform/images/test_harness_reference.py` |

### The test of the switch states

Pull request 2 adds it as `tests/platform/images/test_harness_switch_states.py`, and 3 and 4 widen it.
It renders the core and every topic with `harness.selected`, for every built-in profile and for a session without a profile, as main session and as subagent, in nine states: each of the seven switches off alone, all on and all off.
It checks in every state:

1. a topic that a text names is one the same session can read in that state, so its text is not empty;
2. a word that belongs to a switch stands in no text while that switch is off:

   | Switch off | Words that may not appear |
   |---|---|
   | `pull_records` | `review.verdict`, `review_record`, "review record", "is a record", "as a record", `stale_head`, `not_core`, `not_kept` |
   | `records_decide` | "no review comment", "the label `ci` starts nothing" |
   | `pull_records_all_repositories` | "the organization does not list" |
   | `finding_classes` | `merge_blocker`, "merge blocker", `task_todo`, `hint` |
   | `task_todos` | "to-do", `task.todo_`, `reopens` |
   | `hub_self_merge` | "merged by the hub at once" |

3. each of the two states of `pull_records_outside_hub` and of `hub_self_merge` gives a text of topic `merge`, and the two differ.

A counter-test puts one such word outside its block and expects the check to name the file and the state.

| Step | What the test reads |
|---|---|
| 2 | the 16 new topics and the blocks of the core that step 2 adds; the rest of `RULES.md` keeps its present blocks and the tests 980-1565 that hold them |
| 3 | the whole core, all 25 topics and the generated list of operation types: `task.todo_*` is left out while `task_todos` is off |
| 4 | the operation entries as well, and the text handed to a resumed conversation: it is rendered with the switches of this start |

## Pull request 2: recipes and role handbooks

### What changes

- New: the 16 files `images/harness/topics/` `work-vm`, `browser`, `mac`, `mail-and-telegram`, `host-bridge`, `cloudflare`, `vault`, `production-data`, `migrations`, `conflicts`, `working-modes`, `mode-coordinator`, `mode-monitor`, `process-analysis`, `hosted-orchestrator`, `orchestrator-session`.
- `images/harness/RULES.md` loses these sections:
  "Your work VM", "A dedicated Mac", "The platform browser", "Migrations and references in parallel branches", "When the platform has no work VM for you", "Working modes", "Working mode: test", "Working mode: monitor", "Working mode: coordinator", "Process analysis", "Hosted orchestrator" and "Orchestrator session".
- `RULES.md` gains four blocks of the draft core at its end, word for word:
  "Working modes", "You are a process analysis", "You coordinate and write no code" and "You are the user's hosted orchestrator".
  They stand below "Work your task through to the end", so "the four reasons above" is true.
- "Working mode: auto_merge" stays a section until step 3, because its content is the topic `merge`.
- `src/agent_guest/harness.py`:
  - it adds the index of topics, `- <name>: <when>` for every topic the session can read, below a heading "Topics";
  - the three briefs (`ANALYSIS_BRIEF` 193, `ORCHESTRATOR_BRIEF` 200, `TASK_ORCHESTRATOR_BRIEF` 219, used at 637-641) go, because the blocks say the same.
- Operation entries lose what a topic now holds, and keep purpose and example:
  `cloudflare.*`, `mail.*`, `telegram.*`, `host.*`, `web.request`, `dfx.debug`, `loki.query`, `mac.*`, `workvm.*`, `monitor.*`, `task.mode`, `github.merge_base` and `github.rebase`.
- Docs: `docs/platform/spec/05-runner.md` section 8 (the index, no briefs) and the pull request's own ADR.

### Two pointers that wait for step 3

The drafts name topics that only step 3 adds.
In this step the text reads:

| Place | Draft | In step 2 |
|---|---|---|
| block "Working modes" and topic `working-modes` | "those of `auto_merge` the topic `merge`" | "those of `auto_merge` the section of that name above" |
| topic `orchestrator-session` | topics `reviews`, `merge` and `ci` | "what the rules above say on reviews" (the section "Review records" exists only while `pull_records` is on), and the sections "Working mode: auto_merge" and "The checks of a public repository's pull request run on GitHub Actions" |

### References that change with it

- In `RULES.md`: the introduction (names "Your work VM" and "The platform browser"), "No CI before Review 1" (once) and "A moved target branch is never a reason to wait" (twice), which name "Working mode: coordinator".
- In the entries: `monitor.set_check` ("Working mode: monitor") and `task.mode` ("Working modes").
- In the runner: `src/agent_runner/modes/drivers.py:77` becomes "continue as the rules of the mode say", which is true for old and new rules.
- In the runner: `src/agent_runner/modes/session_request.py` adds its line only to a main session (`session.parent_id is None`), because no rule on modes holds for a subagent.
  Its wording stays.
- Unchanged: `brief` in `src/agent_hub/modes/catalog.py:35,63,88,116`, `contracts/modes/*.json` and their fixtures; the block "Working modes" says where each name leads.
- Comments that name a moved section: `src/agent_guest/harness.py` module docstring, `src/agent_runner/modes/session_request.py:5`, `modes/op_prechecks.py:26`, `src/agent_hub/coordinator/texts.py:217`.
- No link of a document leads to an anchor of these sections.

### Tests

Lines are those of `tests/platform/images/test_harness_rules.py` in #2944.

- Pins that go with their sections:
  - `MANDATORY` 189-244 without 208, 221 and 222 (work VM and browser), 247-248 (Mac), 284 and 307-319 without 317 (process analysis), 321-327 (modes), 331-368 (migrations);
  - `ORCHESTRATOR_DECIDES` 674-692 with the tests 703, 707 and 739;
  - `TASK_ORCHESTRATOR_SECTION` 749-772 with the tests 780 and 796, and `test_the_coordinator_brief_says_what_a_hand_back_asks` 784;
  - in entries: `MANDATORY` 165, 303, 304 and 329, where the sentence moves to a topic.
- Tests that change:
  - `test_every_mode_of_the_catalogue_has_its_brief` 587: each `brief` leads through the block "Working modes" to a topic or section that exists;
  - `test_every_section_a_state_names_is_a_heading_of_that_state` 1432: a named topic counts as well;
  - `test_the_vm_sizes_are_those_of_the_catalogue` 924 reads topic `work-vm`; `contracts/vm/packages.json` is the mechanism behind it;
  - `test_harness_reference.py`: `SECTIONS`, `test_only_the_three_sections_are_marked` and `test_every_session_reads_every_entry_of_the_reference` give way to "every built-in profile reads exactly these topics";
  - `tests/platform/guest/sessions/test_harness.py:178-200,255-265` (briefs and their sections);
  - `tests/platform/runner/modes/test_state.py:141` stays, with one more case: a subagent gets no line;
  - `tests/platform/runner_decisions/` where the runner's texts are recorded.
- New tests:
  - no text names a topic the same session cannot read, for every built-in profile, as main session and as subagent;
  - a topic has fewer than 80 lines in every state of the switches, no line is longer than 120 characters, and `when` has at most 110 characters;
  - the test of the switch states, above.
- Unaffected: `test_ci_start_rule.py`, `test_moved_target_rule.py`, `test_no_larger_work_vm_offered.py` (they read `harness_text.whole`), `test_provisioning.py`, end-to-end test 34.

### Ratchet

`SIZES` in `tests/platform/images/test_harness_reference.py`, as simulated with the drafts; the test names the exact numbers in the pull request:

| Role | #2944 | After step 2 |
|---|---|---|
| `main` | 1,235 / 94,804 | 941 / 74,308 |
| `subagent` | 1,235 / 94,849 | 927 / 73,338 |
| `analysis` | 1,268 / 96,472 | 925 / 72,898 |
| `hosted` | 1,338 / 104,807 | 932 / 73,476 |
| `orchestrator` | 1,275 / 98,116 | 940 / 74,026 |

## Pull request 3: process rules, core and generated part

### What changes

- New: the 9 files `images/harness/topics/` `pull-requests`, `tests`, `ci`, `reviews`, `reviews-by-comment`, `merge`, `finish`, `asking-a-person`, `subagents`.
- `images/harness/RULES.md` becomes `core.md`.
  The file keeps its name and path: the image, the release command, the tests and 53 documents name it.
- `images/harness/topics/reference.md` goes: the core and the description of `get_reference` say it.
- The two places of step 2 get the pointers of the drafts.
- `src/agent_guest/harness.py`:
  - `TOOLS` and its block "Platform tools" go;
  - the list of operation types moves from `RULES.md` into the generated part, grouped by family and only with the types the session may request in the present state of the switches;
  - `GITHUB_CONNECTED` and `GITHUB_NOT_CONNECTED` are shortened as `mapping.md` says.
- The twin `src/agent_runner/sessions/harness.py` and the runner's lines (`profiles/session_request.py:42`, `subagents/rules.py:33`, `workvm/session_request.py:22`) are shortened for a guest with the new rules only.
- `CONTRIBUTING.md` gets the three rules of this repository that leave the session rules; the sentences stand in `mapping.md`, "Rules that need a new home".
- The entries `github.comment`, `github.create_branch`, `github.create_pull_request`, `github.update_pull_request`, `github.merge`, `github.commit`, `github.bundle`, `github.checkout`, `github.get_checks`, `github.rerun`, `github.workflow_dispatch`, `review.verdict`, `test.run`, `task.capture`, `task.complete`, `task.todo_*`, `human.*`, `person.request` and `subagent.*` lose what a topic now holds and every pointer to a section.
- Docs: `docs/platform/spec/05-runner.md` section 8, `docs/platform/spec/03-api.md` sections 8.1 and 9 where they quote the rules, and an ADR.

### References that change with it

- The anchor `RULES.md#what-a-pull-request-tests-and-measures` becomes `topics/tests.md`, in 34 places:
  - `.github/workflows/` `platform-release-gate.yml:65`, `platform-runner.yml:15`, `platform-web-e2e.yml:8`, `platform-web.yml:15`, `test.yml:11`;
  - `CONTRIBUTING.md:212,541,598,750`; `docs/a38.md:60,360,365,492,679`; `docs/pull-request-lifecycle.md:82,94,214`;
  - `docs/platform/KONZEPT.md:2162,2284,2300,2312`; `docs/platform/spec/01-requirements.md:1588`; `docs/platform/spec/07-testing.md:939,1145`;
  - `docs/platform/adr/` 655:8, 902:22, 1065:10,71, 2559:12,19,167, 2663:39 and 2777:38 (only the target of the link, no word of the record);
  - `src/agent_platform/guide.md:1238`.
- Text that names the section without a link: `Makefile:89`, `.github/workflows/heavy-results.yml:9`, and the first lines of `scripts/affected_tests.py`, `due_tests.py`, `last_test_results.py`, `response_times.py` and `response_times_touched.py`.
- Comments in the code: the list "References in comments, contracts and data" of `mapping.md`.
- Texts a session reads keep their words: `src/agent_hub/coordinator/texts.py:214,321,332,517,723,728`, `src/agent_hub/movedtarget/texts.py:14` and `src/agent_runner/operations/review_record.py:178` speak of "the rules", and the topics are part of the rules.
- `src/agent_hub/coordinator/texts.py:760-764` asks for the full suite of a private repository, which topic `tests` forbids.
  The step goes in this pull request; without that the job and the topic contradict each other.

### Tests

- Pins that go: the rest of `MANDATORY` (143-188, 208, 221-222, 246, 250-305, 317, 371-472), `WORK_THROUGH` 812-857 with 862, 904 and 919, `TODO_TYPES` 567, the tests 560, 624, 667, 719 and 961, and the block on the switches 980-1565.
- What stays of the block on the switches:
  - `test_the_rules_name_exactly_the_switches_the_guest_knows` 1200 as it is, over core, topics and entries: the topics name all seven;
  - the test of the switch states takes the place of the pins per state, now over the whole core and every topic.
- Tests that stay and compare with a mechanism:
  - `REASONS` 858 and `test_every_operation_that_reaches_a_person_carries_a_reason_in_its_example` 877;
  - `test_every_question_the_rules_ask_for_names_a_reason_of_the_closed_list` 885, over core and topics;
  - `test_the_guide_of_the_agent_tool_says_the_same` 941, which pins the guide and no rule.
- Siblings:

| Test | Goes | Stays, and why |
|---|---|---|
| `tests/platform/hub/earlystop/test_earlystop.py:242` | the sentence counts and the bound | `HANDED_LINE`: the hub's pattern takes that line out |
| `tests/platform/runner/prompts/test_speaker.py:204` | the full line of a platform prompt | `PREFIX`: the core quotes it |
| `tests/platform/guest/sessions/test_instruction_waiting.py:69` | "never inside a tool result" after the quote | the quoted notice: `waiting.py` writes it |
| `tests/platform/guest/sessions/test_harness.py:296,301` | the section headings | nothing: the core names both blocks in words |
| `tests/platform/test_ci_start_rule.py:5496` (`ORDER_DOCS`) | `RULES.md` in the list: the order of label and comment is a matter of `docs/a38.md` | the other four documents |
| `tests/platform/test_ci_start_rule.py:7020` (`CURRENT_DOCS`) | nothing | the check that no text states the old behaviour |
| `tests/platform/test_moved_target_rule.py:21` | `RULES.md` in `test_the_rule_stands_in_every_text_in_one_wording` | `WAITS` and `DELETED` over the rules: `src/agent_hub/movedtarget/rule.py` answers such a turn |
| `tests/platform/test_no_larger_work_vm_offered.py:108` | nothing | the offer of a larger VM would be refused by `work_cap.py` |
| `tests/platform/harness_text.py` `AFTER_THE_LIST` | the split of `RULES.md` | `whole` as core, entries and topics |
| `test_the_rules_list_every_type_and_the_tool_that_reads_its_entry` | the list in `RULES.md` | the same check on the rendered text per profile |
| `tests/platform/runner/profiles/test_tools.py`, `runner/workvm/test_work_cap.py` | the long lines for a new guest | the long lines for an older guest |

### Ratchet

- `SIZES` goes to the measured numbers: `main` 150 / 9,330, `subagent` 130 / 8,023, `hosted` 98 / 6,178, `orchestrator` 125 / 7,655, `analysis` 104 / 6,143.
- A second, fixed bound joins it: no role above 200 lines and 24,000 bytes, whatever `SIZES` says.
- `ADVICE` stays: new text belongs into a topic or an entry.

## Pull request 4: entries, conversations and upkeep

### What changes

- `images/harness/operations/*.md` as the table "Operations: what to prune" in `mapping.md` says: purpose, one or two traps, one example.
  The files have 58,662 bytes in #2944.
- `contracts/ops/objects.json`: descriptions for the parameters that have none, because `get_reference` shows them and the entries then say nothing about them.
- The current core for a conversation that started with other rules, see the next section.
- `CONTRIBUTING.md`, a short section on session rules: core, topic or entry; a rule stands once; no rule of a single repository in the platform's text; the ratchet only goes down.
- `docs/platform/runbooks/claude-code-upgrade-gate.md`:
  - section 1 gets a step: check the limit of hook context (`SKILLS_PART_CHARS`) and whether a resumed conversation still ignores a new system prompt; when it no longer does, the hand-over of the core goes;
  - section 2 gets a step for a change of the program, the model or the harness: run the eval set of #2946 on the old and the new state and record both in the acceptance file;
  - section 4 gets a case: when a model no longer needs a sentence, delete it and lower `SIZES`.

### The current core for a resumed conversation

A resumed conversation keeps the system prompt of its first start (`src/agent_guest/harness.py`, module docstring), so today it works by old rules for its whole life.

- The guest keeps a hash of the core it rendered in the session's root-only meta file, beside the known facts.
- When the rendered core of this start has another hash, or none is stored, the notice announces it: the text that follows replaces the rules at the start of this conversation, and `get_reference` answers the current topics.
- The core follows in pieces like a changed skill set (`skills_parts`, 3,000 characters each): four notices for `main`.
- A change of a topic or an entry alone hands nothing over, because `get_reference` always answers the current text.
- After a compaction (`src/agent_guest/hook_addons/compaction.py`, `PostCompact`) the core is handed over once more, because the pieces are part of the conversation and not of the system prompt.
- When #2945 is merged first, its form of the pieces is used.

### References and tests

- No section name changes in this step.
- Pins that go: every remaining sentence of an entry in `test_harness_rules.py` (159-171, 297-305, 394, 1153-1155), if step 3 left it.
- Tests that stay: one example per type, valid against its contract; every type has its file.
- The test of the switch states reads the entries as well.
- New tests: a resumed conversation gets the core once, not again without a change, and again after a compaction; the pieces stay within the bound that `tests/platform/guest/sessions/test_notice.py` sums.
- Ratchet: `SIZES` stays; a second number for all entries together starts at the size after the pruning and only goes down.

## Old and new versions together

Guest texts (core, topics, entries, briefs) come with one golden image and never mix.
Runner and hub are released on their own, so these texts meet rules of another age:

| Text | Older sender, new rules | New sender, older rules |
|---|---|---|
| `Follow the sections "Working mode: …"` (runner) | the block "Working modes" says which topic each name is | wording unchanged, the sections exist |
| the same line for a subagent (runner) | names rules for main sessions; `get_reference` lists what the subagent can read, and its main agent instructs it | the line is absent; an old rule on modes then finds no mode that is on, which is right for a subagent |
| the wake of a mode, "as the section of the mode in your rules says" (runner) | the prompt of a mode; the same block leads to the topic | "the rules of the mode" are the section |
| `brief` of the catalogue (hub, contract) | unchanged | unchanged |
| `Work VM size: …` (runner) | true, and says a little more than topic `work-vm` | sent as today: the old rules point to this line |
| the long profile line with every type (runner) | true, and repeats the list of types | sent as today |
| the long line of a subagent (runner) | true, and repeats the core's block | sent as today |
| `as your rules say`, "the four reasons of the rules" (hub) | the topics and the core are the rules | the sections are the rules |
| `REVIEW.md, "Three classes of finding"` (hub) | a file of the repository | the same |
| "Run the full suite …" (older hub, until step 3) | contradicts topic `tests`; the topic says that a platform job does not lift the rule | the job no longer asks for it |
| the states of the seven switches (runner) | the topics have a block for each state | unchanged |

- How the runner tells the guests apart: a change `HARNESS-CORE` in `src/agent_guest/contract_changes/` and `Change("HARNESS-CORE")` in `src/agent_runner/subagents/guest_features.py`, added by step 3.
  With it the runner sends the short lines, without it the lines of today.
- The branch for older guests goes when no device has a golden image without the change any more.
- A line whose wording changes is a changed fact: each resumed conversation gets it once as a session notice, which is harmless.
- After a restart of the runner every switch counts as off until the first device state (`src/agent_runner/rules/switches.py`).
  A session that starts then reads the off state of every topic, as it reads the off state of `RULES.md` today: reviews are comments, and it asks for Ready and the merge itself.
  The hub still decides each request.

## Order against other open pull requests

| Pull request | Effect |
|---|---|
| #2911, sessions ask nothing | whichever merges second adapts: core (one more reason, `person.request` as the term), topic `asking-a-person`, entries of `human.*`; `mapping.md` lists it |
| #2945, skills on demand | touches the skills section, which step 3 deletes; its tool joins `get_reference` or stays beside it |
| #2786, own merges only for an admin | changes the first bullet of topic `merge` in step 3, or the section "Working mode: auto_merge" before |
| #2946, eval set | wanted before step 3, which changes the most text; step 3 does not wait for it |

## Decisions

1. **The core keeps the path `images/harness/RULES.md`.**
   Image, release command, tests and documents name it, and a rename would only move references.
2. **`brief` and the runner's line on modes keep their wording; one sentence of the core maps the names.**
   One permanent sentence is cheaper than a contract change with two forms, and it serves every version.
3. **The guest renders the index of topics, from step 2 on.**
   A list by hand would drift from the files, and without an index a session does not know that a topic exists.
4. **The role blocks of the core come in step 2, not in step 3.**
   Otherwise the briefs would point to sections that are gone.
5. **"Working mode: auto_merge" moves in step 3.**
   Its content is the topic `merge`, which needs the topics `reviews` and `ci`.
6. **The three sentences for `CONTRIBUTING.md` come in step 3, not in step 4.**
   Step 3 takes them out of the session rules, and a rule may not be missing in between.
7. **The job that asks for a full suite is corrected in step 3.**
   It is a hub text, but it contradicts the topic that step 3 adds.
8. **Short runner lines need a guest change; the guest's own texts need none.**
   The older rules point to the line `Work VM size`, so leaving it out for them would make a dead reference.
9. **The list of operation types leaves out what the hub denies to a subagent.**
   The guest gets the four names of `MAIN_ONLY` as a constant, and a test compares it with the hub's.
   The profile alone would show a subagent `human.question`.
10. **Both states of all seven switches stay true, with a small text for the off state.**
    Existing switches stay as they are, also those that are on in every environment.
    The off state is one or two sentences in a `!name` block that lead to the topic that holds then; no topic exists twice.
11. **Every operation entry keeps one example.**
    A refused request answers with it, which helps more than a longer entry.
12. **Topics are hidden from a session that cannot use them.**
    The index gets shorter, and no session reads about a tool it does not have.
13. **A resumed conversation gets the whole core, once per changed core.**
    A list of differences would be shorter, but the model would have to merge it with 90,000 bytes of older rules.
14. **Pins are deleted, not rewritten.**
    A test that repeats a sentence proves nothing about how a session behaves; the eval set does.
15. **The budget counts the platform's text only.**
    Personal rules and skills belong to people and have their own limits.
