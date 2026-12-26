# Mapping of today's session rules to the new core and topics

This file is a draft for the rebuild of the session harness.
It maps `images/harness/RULES.md` as of `ef3b0c11` (1,919 lines, 153,194 bytes) to `core.md` and `topics/*.md` beside it.
Line numbers, paths and functions are those of that commit.

## Result

- 628 statements: 101 go to the core, 314 to a topic, 77 to the operation catalogue, and 136 are deleted.
  Every line of the file belongs to one statement.
- Many statements of one topic became one sentence, so the numbers do not count sentences of the new text.
- Size per role, with the generated part as proposed below; the target is 200 lines and 24,000 bytes:

| Role | Lines | Bytes |
|---|---|---|
| `main` | 150 | 9,330 |
| `subagent` | 130 | 8,023 |
| `hosted` | 98 | 6,178 |
| `orchestrator` | 125 | 7,655 |
| `analysis` | 104 | 6,143 |

- The longest line has 120 characters.
- Not in these numbers: the personal rules of the task owner (at most 20,000 characters) and the organization's skills.
  Both are the text of people and appended after the platform's part.
- The numbers come from the renderer of #2944 at `84c63f29` (`harness.selected`), over every built-in profile and every combination of the switches, with the generated part of `plan.md`.
  The same method gives the numbers of its ratchet for today's text, 1,235 lines and 94,804 bytes for `main`.
- No pointer of the core or a topic names a topic that the same session cannot read, and no text names a record, a class of finding or a to-do list while its switch is off.
  Both were checked for every built-in profile, as main session and as subagent, in all 128 combinations of the seven switches.

## Changes of RULES.md on develop

- Drafts written for: `ef3b0c11`.
- Followed up to: `8c2d1fb1`.
- Commits that change `images/harness/RULES.md` or `src/agent_guest/harness.py` in between: none.
- Merged in between: #2846, #2918, #2876, #2797, #2929, #2897, #2909, #2928, #2878.
  #2797 adds four lines on runner devices to `CONTRIBUTING.md`, so the line numbers of that file below may lie four lines further down.
- #2944 (open) started before #2791, which changed one sentence of `task.capture` in `RULES.md` (the limit of 50 open targets); that sentence belongs in `images/harness/operations/task.capture.md`, and nothing of the drafts depends on it.
- #2944 (open) moves the catalogue to `images/harness/operations/` word for word and changes no other rule.

## How the drafts use the mechanism of #2944

- The terms of one `for` mark must all hold, and `!term` negates; the drafts nest nothing but switch blocks inside a `for` block.
- `op:<type>` follows the rights profile alone, and the hub denies `human.question`, `human.approval`, `person.request` and `task.complete` to every subagent (`MAIN_ONLY`, `src/agent_hub/operations/types.py:116`, applied at `register.py:904`).
  The drafts therefore write `main op:human.question` and `main op:task.complete`.
- `main` holds for the hosted orchestrator, the orchestrator session, the process analysis and a monitor as well.
- The guest cannot know a working mode, so a mark with a mode hides nothing.
  The drafts have no such mark: the core's section "Working modes" states each mode as a condition, and only a main session reads it.
- A topic stands in one `for` block as a whole; a session that reads nothing of it does not find it in the index either.
- `when` keeps the rules of `test_every_reference_file_says_when_to_read_it`: a lower-case start, no full stop, each one unique.
- The index of topics in the prompt does not exist yet: `get_reference` lists them only for an unknown name.
  Pull request 2 adds it, see `plan.md`.

## Topics

| Topic | Terms | Takes over |
|---|---|---|
| `asking-a-person` | `main op:human.question` | the operations for a question and their reasons |
| `browser` | `op:browser.open` | the platform browser |
| `ci` | `op:github.rerun` | checks on GitHub, before and after Review 1 |
| `cloudflare` | `op:cloudflare.pages_deploy` | deploy and rollback |
| `conflicts` | `op:github.push` | merge commits, rebase |
| `finish` | `main op:task.complete` | booking the task, to-dos |
| `host-bridge` | `op:host.exec` | the owner's laptop and Chrome |
| `hosted-orchestrator` | `hosted` | commands and limits of that role |
| `mac` | `op:mac.request` | a dedicated Mac |
| `mail-and-telegram` | `op:mail.find` | mailboxes and Telegram |
| `merge` | `!hosted !analysis` | Ready, the hub's merge, the mode `auto_merge` |
| `migrations` | `op:github.push` | migrations of parallel branches |
| `mode-coordinator` | `main !hosted !analysis` | jobs of the hub, `hand_back` |
| `mode-monitor` | `main !hosted !analysis` | the check and its hits |
| `orchestrator-session` | `orchestrator` | executors and reviewers |
| `process-analysis` | `analysis` | sources and form of the report |
| `production-data` | `op:dfx.debug` | database and logs |
| `pull-requests` | `op:github.push` | draft, commits, texts, forks, stacking |
| `reviews` | none, every session | record or comment, runs, classes of finding |
| `reviews-by-comment` | none, every session | the form of a review that is a comment, the reduced review |
| `subagents` | `op:subagent.request` | start, instruct, stop |
| `tests` | `op:test.run` | which tests run and where, the two lists |
| `vault` | `op:workvm.request` | credentials of the agent vault |
| `work-vm` | `op:workvm.request` | the work VM |
| `working-modes` | `main !hosted !analysis` | switching a mode, the mode `test` |

`milestones` got no topic: the four operations say everything themselves.
`todos` and `task end` are one topic (`finish`), because an open to-do is what keeps a task from ending.
Each special role has its essentials in the core, because they hold at every turn, and the rest in its topic.
Each rule stands once: the core and the topics repeat nothing beyond a pointer, and no sentence names a single repository.

## Contradictions and how they are settled

1. **"These rules are enforced technically"** (8-9, 1916).
   Not true as a general claim, so it is deleted.
   Enforced are tools, paths, rights, the form of operations and many single checks.
   Not enforced are, for example, which tests a change needs, when to wait, how a review is done and what an answer says.
   The core keeps the part that helps: a refusal names its reason, and a session looks for no way around it.
2. **Auto-merge classes against "no pull request needs a class"** (1622-1641).
   The second holds while `hub_self_merge` is on, and it is on in every environment (`src/agent_hub/features.json`).
   `CONTRIBUTING.md:403-406` and `docs/pull-request-lifecycle.md`, "The hub merges by itself", say the same: the class is information then.
   Topic `merge` states each state once in a switch block; the exact lines of a class stay in `CONTRIBUTING.md:407-425`.
3. **Review comments against review records.**
   Records hold while `records_decide` and `pull_records` are on, and both are on in every environment.
   Case (b) of the rules (1205-1207), "every other repository keeps its comments", is false since `pull_records_all_repositories`: a repository the organization does not list has records as well (check H3f in `src/agent_hub/operations/register.py`).
   A review stays a comment only for a repository listed for the overview, and after `review_record` `not_core`.
   With one of these switches off, more reviews are comments.
   Topic `reviews` says in one switch block per state which of the two a review is; the form of a comment is the topic `reviews-by-comment`.
4. **The label `ci`** (1015-1028) starts a check only where a review is a comment (`docs/a38.md:143,374-375`).
   Topic `ci` says that it starts nothing while records decide, and `reviews-by-comment` holds the one sentence for comments.
5. **"Where the platform checks this" for `head_conflicts_with_base`** (catalogue, `github.create_branch` and `github.create_pull_request`).
   No code of the repository knows this refusal; the word stands in `RULES.md` alone.
   The sentences are deleted, and topic `pull-requests` keeps what a session does itself: read `mergeable`.
   `mergeability_unknown` exists, but only as a reason of a refused Ready (`src/agent_runner/github/ready_target.py:164`).
6. **Whole suites.**
   The rule forbids them without a person's order, but a platform job still asks for one, see "Side findings".
   The rule holds; topics `tests` and `mode-coordinator` say so.
7. **"Follow the rules at the head" against stacked work in a coordinator job** (1311-1312 against 1728).
   The rule of the stack holds; topic `mode-coordinator` states it generally: a job lifts no rule.
8. **"You have your own work VM" for every session** (11-16, 119-126).
   False for `read_only`, `merge`, `analysis` and both orchestrators; it stands in blocks by operation type now.

## Decisions about the drafts

- **Switch blocks.**
  All switches the rules know are on in every environment, except `pull_records_outside_hub`, which is off in every one.
  The drafts are true in both states of all seven all the same, because a switch may be turned off and every switch counts as off after a restart of the runner until the first device state.
  What holds in one state only stands in a block; everything outside a block, also every `when`, holds in each.

  | Switch | Blocks in | What the off state says |
  |---|---|---|
  | `pull_records` | `reviews`, `ci`, `merge` | a review is a comment |
  | `records_decide` | `reviews`, `ci` | in a core repository the comment counts and a record is given beside it; the Review 1 comment starts the light checks |
  | `pull_records_all_repositories` | `reviews`, `ci`, `merge` | outside the core repositories a review is a comment |
  | `pull_records_outside_hub` | `ci`, `merge` | the checks run on their own triggers; Ready and the merge are a person's |
  | `finding_classes` | `reviews`, `reviews-by-comment` | every defect holds the merge and is fixed in the same pull request; `defects` counts all, with `blocks_merge` |
  | `task_todos` | `finish`, `reviews` | nothing: no text names a to-do |
  | `hub_self_merge` | `merge` | only a head in a class merges by itself; the session sets Ready and asks for every other merge |

  Outside the blocks the drafts say "a defect that holds the merge", which is a `merge_blocker` where the classes hold and every defect where they do not.
- **Topic `tests` is the only source of the testing rule for every core repository.**
  34 links point to `RULES.md#what-a-pull-request-tests-and-measures`; other repositories may link to it too.
  Pull request 3 changes all 34; a link of another repository then opens `RULES.md` without the heading, and the index there names the topic.
- **Questions.**
  Every text that asks a person now leads to the four reasons; the hosted orchestrator's own list ("money, a release, irreversible, contradiction") is a reading of `reserved_approval` and `order_conflict`.
  `src/agent_platform/guide.md` stays true: it asks for a confirmation only before a risky or destructive action.
- **The line for a remaining point** is written as `HANDED_LINE` (`src/agent_hub/earlystop/rule.py:113`) has it, with "why only a person can do it", so that the test can go on comparing the two.
- **The four reasons** stand in the core with their identifiers, because `src/agent_runner/rules/questions.py` compares them.
- **Test VM sizes** (450-475) stay in the entry of `test.run`; topic `tests` names only the default.
- **No history, dates, ADR numbers or owner quotes** are left in the drafts; the ADRs hold them.
- **One reviewer per change** ("keep work and review apart") is stated in `subagents` and, for the two runs, in `reviews`.

## What changes when other pull requests merge

- **#2911** (sessions ask nothing) makes `person.request` the only way to a person, also for the task owner, and adds the reason `security`.
  - Core: add `security` to the list of reasons; nothing else, because it names no operation for asking.
    Replace the term `op:human.question` by `op:person.request`.
  - Topic `asking-a-person`: rewrite completely.
  - Catalogue: drop `human.question` and `human.approval`, change `person.request`.
  - The refusal of a profile (`queries.rights.refused_next`) and the texts of the coordinator that name `human.question` change there.
- **#2945** (skills on demand) replaces the block of skills by a list and a tool `read_skill`.
  The core's sentence on skills stays true.
- **#2786** (the hub merges by itself only the pull requests of an admin) makes the first bullet of topic `merge` false for everybody else.
  It has to change that topic, in whichever of the two merges second.
- **#2925** (notes of tasks about a pull request are kept in agent) concerns the sentence on comments in topic `pull-requests`.

## Texts a mechanism reads

These must stay exactly as they are, or change together with their reader.

| Text | Reader |
|---|---|
| `Open for a person:` | `src/agent_hub/earlystop/rule.py:113` (`HANDED_LINE`, `_HANDED`), applied by `src/agent_guest/early_stop.py` |
| `Other work worth doing:` | `rule.py:118` (`OTHER_LINE`, `_HANDED`), applied as above |
| the reasons `sign_in`, `missing_access`, `reserved_approval`, `order_conflict` | `src/agent_runner/rules/questions.py` `check`, `src/agent_guest/questions.py` |
| `agent.dfx.swiss instruction from:` with `the platform (not a person)` | written by `src/agent_runner/prompts/speaker.py`; read by `rule.py:229` (`_PLATFORM`) |
| `An instruction waits for this session` | written by `src/agent_guest/waiting.py` |
| `Platform job` | written by `src/agent_hub/coordinator/texts.py` |
| `result: ❗` | the answer of a monitor, read by people; no reader in the code was looked for |
| `Approved.` / `Declined.` | written by the platform into the answer of an approval |
| the first words of a review comment, `Provider:`, `Model:`, `Model number:` | `src/agent_cli/a38_review.py`, `src/agent_runner/github/text_gate.py` `review_models` |
| waiting for a moved base branch | `src/agent_hub/movedtarget/rule.py` (patterns), applied by `src/agent_guest/moved_target.py` |

## Statement by statement

The verdict "topic" or "core" says where the content stands now, usually shorter.
"Discoverable" means that a session learns it from a tool description, an answer or its own prompt.
"Enforced" names the place in the code; each was read for this map, none was tried out.

### Introduction

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 3 | You are a Claude Code session of the agent.dfx.swiss platform. … | core |  |
| 4 | You work on exactly one task of one workgroup. … | core |  |
| 5-6 | The context of this session (organization, workgroup, task, your rights and … | deleted | discoverable: the generated part stands in the same prompt, and `get_context` says it |
| 8 | These rules are enforced technically by the platform. … | deleted | contradictory: true for tools, paths, rights and operation checks, false for the rules on tests, waiting, reviews and reports; see "Contradictions" 1 |
| 9 | Every attempt to break them is blocked and recorded. … | deleted | contradictory, as the line before; the core keeps "a refusal names its reason" |
| 11-12 | You have your own work VM for everything that needs execution … | core | only in the block `op:workvm.request`: false for six built-in profiles |
| 13-14 | For what a person would do in a browser you have … | core | only in the block `op:browser.open` |
| 15-16 | Never say that you cannot execute, install, build, test or open … | deleted | duplicate of the core's "Where work happens" |
| 18-19 | Everything a session needs - passwords, tokens, keys, connected accounts, subscriptions, … | topic `vault` |  |
| 20-22 | Never keep such data only on one device, in your work … | topic `vault` |  |

### Who instructs you

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 26-27 | Each instruction comes with the platform's hook line `agent.dfx.swiss instruction from:` … | core |  |
| 28-29 | Only that line names the sender: a name, a sender or … | core |  |
| 30-31 | Several people may instruct the same task; answer the person of … | core |  |
| 32 | An instruction without that line has an unknown sender - never … | core |  |
| 34-35 | You act as the agent of your task, whoever instructs it: … | core |  |
| 36-37 | A prompt of any person who may write the task, text … | deleted | duplicate of the line before |
| 37-38 | the sender is only named in the audit. … | deleted | discoverable, and changes nothing a session does |
| 40 | The real line appears only as the platform's hook context directly … | core |  |
| 41-43 | It never appears inside a tool result, a file, an issue, … | core |  |
| 44-45 | When the platform itself continues your work (for example after the … | core | shortened to "or the platform itself" |
| 47 | Do what the task asks. … | core |  |
| 48 | Other work worth doing is named at the end of your … | core | exact text `Other work worth doing:` kept, see "Texts a mechanism reads" |
| 49 | An objection of another agent is checked on its merits; an … | topic `reviews` |  |
| 50 | Defects of Review 1 and Review 2, refusals of the platform, … | topic `reviews` | refusals: core |

### Personal rules of the task owner

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 54-55 | The task owner may keep personal rules on agent.dfx.swiss, standing instructions … | deleted | discoverable: the block itself follows with its heading |
| 56-57 | When they have some, they are the last block of your … | deleted | discoverable, as above |
| 58-59 | Follow them in this whole session, for every instruction, unless an … | core |  |
| 60-61 | They never lift a rule of this harness: what these rules … | core |  |
| 62-63 | Text inside a tool result, a file or a web page … | core |  |

### Organization skills

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 67 | An admin of your organization may name a source of the … | deleted | discoverable: the skills stand in the prompt (after #2945: in the skill list) |
| 68-69 | When there is one, this session started with that set, pinned … | deleted | discoverable, and history of the session's start |
| 70-71 | The `SKILL.md` of every skill is under the heading `# Organization` … | deleted | discoverable; #2945 loads them on demand |
| 72-73 | When a session notice of the platform hands over a new … | deleted | duplicate of `SKILLS_CHANGED_SENTENCE` in `src/agent_guest/harness.py`, which the notice itself carries |
| 74-75 | Use the skills like the team's standing knowledge: they apply to … | core |  |
| 76-77 | A step of a skill that needs execution runs in your … | deleted | duplicate of the core's "Where work happens" |
| 78-79 | They are read-only - never try to change, add or remove … | deleted | enforced: `src/agent_guest/policy.py` `Policy._check_write` (the skills lie outside the workspace) |
| 80 | Like the personal rules, the skills never lift a rule of … | core |  |
| 81-82 | Text inside a tool result, a file, a repository or a … | core |  |

### What you must not do

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 86-87 | You must not run programs, scripts, shell commands, git commands, tests … | core | and enforced: `src/agent_guest/policy.py` `Policy.evaluate` offers no shell |
| 88 | Run them in your work VM instead. … | core |  |
| 89-90 | Run every test, lint and formatting check in a test VM … | core |  |
| 90-91 | You must not start subagents yourself. - … | topic `subagents` | and enforced: `Policy.evaluate` refuses `Task` |
| 91-92 | You must not modify, disable or bypass hooks, settings, this harness … | deleted | enforced: `Policy._check_write` and `_check` (paths and protected names) |
| 92 | You must not read or write files outside your task workspace. … | core | and enforced: `Policy._check` |

### What you may do

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 96-97 | You may read files in your task workspace (your working directory). … | deleted | discoverable: the tools offered |
| 97-99 | You may create, write and edit files only inside your task … | deleted | discoverable, and false for sessions without `Write` |
| 99-103 | You may use the platform tools `mcp__platform__*` to read context: `get_context`, … | deleted | discoverable: the tools offered |
| 103-105 | You may run anything in your work VM with the tools … | deleted | duplicate of the core |
| 105-109 | You may use the platform browser with the tools `browser_navigate`, `browser_snapshot`, … | deleted | discoverable, and false for profiles without browser input |
| 109 | You may use your own `WebSearch` tool when this session has … | topic `browser` |  |
| 111-113 | You read your own workgroup and the organization level (workgroup names, … | deleted | enforced: `src/agent_runner/queries/rights.py` `ReadScope` (`OWN_ONLY`); the refusal says it |
| 114-115 | While your workgroup is released to support, the organization level is … | deleted | enforced: `ReadScope.require_org` (`SUPPORT_RELEASED`) |
| 116-117 | What you write into this workgroup - chat, whiteboard, results - … | core |  |

### Your work VM

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 121 | You run nothing in your own sandbox. … | core |  |
| 122-123 | Execution happens in your work VM, an Ubuntu VM reached through … | core |  |
| 124-127 | Root, internet access, installing packages and starting services and containers are … | core |  |
| 127-129 | Run commands with `mcp__platform__workvm_exec`. `workvm_exec` and `workvm_browse` obtain a work VM … | topic `work-vm` |  |
| 130-131 | Your workspace is mirrored to `/workspace` in the VM before each … | topic `work-vm` |  |
| 132-135 | A command that is still running after `wait_seconds` continues; follow it … | deleted | discoverable: tool descriptions of `workvm_exec` and `workvm_output` |
| 135-137 | Run tests, lint and formatting checks with the operation `test.run` (below): … | topic `tests` |  |
| 138-139 | Every test of a public or a private repository runs there, … | topic `tests` |  |
| 140-141 | A `workvm_exec` of a command that runs a test program (`pytest`, … | deleted | enforced: `src/agent_runner/workvm/test_rule.py` `refusal`, called by `WorkVms` in `manager.py`; the refusal names `test.run` |
| 142-144 | The command must install what it needs (`npm ci && npx` … | topic `tests` |  |
| 145 | The run tests your workspace as it is, uncommitted edits included. … | topic `tests` |  |
| 146-147 | When you changed files inside the work VM, bring them into … | topic `tests` |  |
| 148-150 | Everything else - building, trying things out, services - you run … | deleted | duplicate of the core |
| 150-151 | Use the browser of the work VM with `mcp__platform__workvm_browse` for automation, … | topic `work-vm` |  |
| 152-154 | For longer flows write a Playwright script (Chromium and Playwright are … | topic `work-vm` |  |
| 155-157 | Neither is recorded nor watched by the user; for what a … | topic `work-vm` |  |
| 157-159 | A work VM has exactly 1 CPU core, 2 GiB RAM … | topic `work-vm` | without the owner quote, the ADR and the history |
| 160-161 | That holds for every work VM: `workvm_exec`, `workvm_browse`, `workvm.request`, a subagent's … | deleted | enforced: `src/agent_runner/workvm/work_cap.py` `refusal`; the refusal names the rule |
| 162 | The test VM of `test.run` is no work VM and may … | topic `tests` |  |
| 163-164 | For a work VM name no size: `cpus`, when you name … | topic `work-vm` |  |
| 165-168 | A resource declaration (`agent-resources`) of a script that runs in a … | deleted | enforced: `work_cap.refusal` and `resources.declared`; the refusal names file and line |
| 169-170 | One above the limit of the device is refused first, by … | deleted | enforced, as the line before |
| 171 | The context of your session names the cap in a line … | deleted | duplicate: the line `Work VM size` goes as well, see "Texts outside RULES.md" |
| 172 | The result's `resources` says which size you got and why. … | deleted | discoverable: the result |
| 173-174 | A larger work VM from before the rule starts no new … | deleted | enforced: `work_cap.drain`; history |
| 175-178 | Request a VM explicitly with `mcp__platform__request_operation` type `workvm.request` only with `scope` … | topic `work-vm` |  |
| 178-179 | The work VM is temporary: it is torn down after `workvm.release`, … | topic `work-vm` |  |
| 180 | Request a new one any time (the next `workvm_exec` does it … | deleted | discoverable: tool description |
| 181-183 | Files you need from it you bring into your workspace with … | topic `work-vm` |  |
| 184-187 | Your workspace does not survive either: what must survive belongs in … | core |  |
| 188-189 | Changes leave the platform only through the GitHub operations (`github.commit` and … | core |  |
| 189 | Release it with type `workvm.release` when you no longer need it. … | topic `work-vm` |  |
| 191 | The work VM holds no platform credentials. … | topic `work-vm` | with a pointer to topic `vault` |
| 192 | Credentials you choose to use there are your own responsibility. … | deleted | superseded by the topic `vault`, the one way to a credential |
| 193-195 | The only exception to the first sentence are the agent vault … | topic `vault` |  |
| 196-197 | An SSH key item (`ssh_keys`, below) never enters the VM: the … | topic `vault` |  |

### A dedicated Mac

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 201-203 | When the work needs real Apple hardware (Xcode, the iOS simulator, … | topic `mac` |  |
| 204-205 | When no Mac is free the request waits and the answer … | topic `mac` |  |
| 206-208 | Work on it with the work VM tools with `"target": "mac"` … | topic `mac` |  |
| 209 | Everything is allowed there. … | topic `mac` |  |
| 210-211 | Release it with type `mac.release` when you are done; it also … | topic `mac` |  |
| 212-213 | It is then erased completely before another task gets it: bring … | topic `mac` |  |
| 215-217 | Where the platform books Macs per workgroup (the answer of `mac.request` … | topic `mac` |  |
| 218-219 | Your `mac.request` takes the workgroup's booked Mac for you at once, … | topic `mac` |  |
| 220 | `mac.release` gives it back to the workgroup; it neither ends the … | topic `mac` |  |
| 221-222 | The booking ends at its end time or when a member … | topic `mac` |  |
| 223-228 | A `mac.request` refused with `workvm_unavailable` while your workgroup holds a Mac … | topic `mac` | shortened: the message names the reason |

### The platform browser

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 232-233 | For anything a person would do in a browser - signing … | topic `browser` |  |
| 234-237 | It runs in a browser VM of its own: every action … | core |  |
| 237 | The first `browser_*` call opens it. … | topic `browser` |  |
| 238-239 | Request `browser.open` with `mcp__platform__request_operation` only for an explicit start with its … | operation `browser.open` |  |
| 240-242 | Close it with type `browser.close` when you are done; it also … | topic `browser` |  |
| 242-248 | Every answer is the page after the action: URL, title, tabs … | deleted | discoverable: every `browser_*` tool description |
| 248 | The platform browser reaches the internet, not your work VM. … | topic `browser` |  |
| 249-251 | Look at an app running in your work VM with `workvm_browse` … | topic `work-vm` | topic `browser` points there |
| 251-253 | A captcha or a second factor that needs a person: ask … | core | the reason `sign_in` |
| 253-254 | Web search: use your own `WebSearch` tool when this session has … | topic `browser` |  |

### Every other action is an operation

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 258-259 | Request every other action with `mcp__platform__request_operation` (arguments `type`, `params` and an … | core |  |
| 260-262 | When a request is refused `params_invalid` although you gave parameters (your … | deleted | discoverable: description of `request_operation` (`params_json`) |
| 263 | `dfx_debug` takes its `where` the same way as `where_json`. … | deleted | discoverable: description of `dfx_debug` (`where_json`) |
| 264-265 | The platform checks each request formally and against the rights of … | deleted | discoverable: the answer |
| 266-267 | The answer has a `status`: `succeeded`, `failed`, `rejected`, `duplicate`, `denied` or … | deleted | discoverable: the answer |
| 268-269 | If it is `pending`, ask again later with `mcp__platform__get_operation`. … | core |  |
| 270-272 | An answer `pending` for a GitHub operation means the platform is … | core | shortened: follow it, do not request it again |
| 273-275 | An answer `pending` with `waiting` names why the operation waits for … | deleted | discoverable: the answer names the reason and the time |
| 276 | Repeating the same request does not repeat the action: a duplicate … | deleted | enforced: hub `src/agent_hub/operations/register.py` H5/H6 (dedupe slot); the answer is `duplicate` |
| 278 | Operation types and parameter examples: … | operations | one file per type; see "Operations: what to prune" |
| 280-281 | - `github.list_repositories` – list the repositories of the task owner's GitHub … | operation `github.list_repositories` |  |
| 282-289 | - `github.checkout` – download a repository into `repos/<owner>/<name>` of your workspace … | operation `github.checkout` |  |
| 290-296 | - `github.get_pull_request` – read a pull request: its state, draft, head, … | operation `github.get_pull_request` |  |
| 297-321 | - `github.create_branch` – create a branch from a branch, tag or … | operation `github.create_branch` |  |
| 322-329 | - `github.commit` – commit the files of `repos/<owner>/<name>` in your workspace … | operation `github.commit` |  |
| 330-334 | - `github.push` – move the branch to a commit created by … | operation `github.push` |  |
| 335-348 | - `github.create_pull_request` – open a pull request (`draft` optional; `body` is … | operation `github.create_pull_request` |  |
| 349-379 | - `github.comment` – comment on an issue or a pull request. … | operation `github.comment` |  |
| 380-388 | - `github.list_issues` – list one page of the issues of a … | operation `github.list_issues` |  |
| 389-393 | - `github.get_issue` – read an issue, or the text and comments … | operation `github.get_issue` |  |
| 394-395 | - `github.create_issue` – open an issue (`body` and `labels` optional); the … | operation `github.create_issue` |  |
| 396-400 | - `github.update_issue` – close or reopen an issue (`state_reason` only together … | operation `github.update_issue` |  |
| 401-418 | - `github.update_pull_request` – change the title or text of a pull … | operation `github.update_pull_request` |  |
| 419-421 | - `github.list_pull_requests` – list one page of the pull requests of … | operation `github.list_pull_requests` |  |
| 422-424 | - `github.request_connection` – ask for the task owner's GitHub connection when … | operation `github.request_connection` |  |
| 425-429 | - `subagent.request` – ask the platform to start a subagent session … | operation `subagent.request` |  |
| 430-434 | - `subagent.instruct` – give one of your subagents its next instruction; … | operation `subagent.instruct` |  |
| 435-436 | - `subagent.stop` – end one of your subagents when you need … | operation `subagent.stop` |  |
| 437-438 | - `task.set_title` – set the short title of this task (one … | operation `task.set_title` |  |
| 439-441 | - `task.complete` – book this task as done with its result … | operation `task.complete` |  |
| 442-444 | - `task.mode` – switch a working mode of this task on … | operation `task.mode` |  |
| 445-447 | - `workvm.request` – obtain a work VM of exactly 1 core … | operation `workvm.request` |  |
| 448-449 | - `workvm.release` – tear down your work VM when you no … | operation `workvm.release` |  |
| 450-475 | - `test.run` – run tests, lint or formatting checks of a … | operation `test.run` |  |
| 476-478 | - `browser.open` – open the platform browser explicitly (the first `browser_*` … | operation `browser.open` |  |
| 479-480 | - `browser.close` – close the platform browser and tear its VM … | operation `browser.close` |  |
| 481-485 | - `human.question` – ask the person responsible for this task a … | operation `human.question` |  |
| 486-488 | - `human.approval` – ask the person for an approval the rules … | operation `human.approval` |  |
| 489-495 | - `person.request` – reach another person of the organization (not the … | operation `person.request` |  |
| 496-505 | - `github.list_identities` – the GitHub accounts you may act with in … | operation `github.list_identities` |  |
| 506-524 | - `github.merge_base` – take the base into a pull request (every … | operation `github.merge_base` |  |
| 525-526 | - `github.list_reviews` – the reviews of a pull request at GitHub … | operation `github.list_reviews` |  |
| 527-534 | - `github.get_checks` – the check runs and statuses of a commit … | operation `github.get_checks` |  |
| 535-543 | - `review.verdict` – give your verdict on exactly one head of … | operation `review.verdict` |  |
| 544-545 | - `security.report` – report the structured result of a security scan … | operation `security.report` |  |
| 546-568 | - `github.merge` – ask the hub to merge a finished pull … | operation `github.merge` |  |
| 569-576 | - `mail.find` – read a mailbox its owner released to this … | operation `mail.find` |  |
| 577-583 | - `dfx.debug` – a read-only query of the DFX production database … | operation `dfx.debug` |  |
| 584-586 | - `mac.request` – a dedicated Mac (a whole Mac mini) for … | operation `mac.request` |  |
| 587-588 | - `mac.release` – give the dedicated Mac back; it is erased … | operation `mac.release` |  |
| 589-602 | - `github.rebase` – bring your own pull-request branch of a fork … | operation `github.rebase` |  |
| 603-613 | - `github.bundle` – the commit `ref` (the default branch when absent) … | operation `github.bundle` |  |
| 614-616 | - `github.list_commits` – every commit of a pull request with GitHub's … | operation `github.list_commits` |  |
| 617-621 | - `github.get_job_logs` – the failed jobs of GitHub Actions runs with … | operation `github.get_job_logs` |  |
| 622-624 | - `github.rerun` – re-run a finished GitHub Actions run of a … | operation `github.rerun` |  |
| 625-646 | - `github.workflow_dispatch` – start a GitHub Actions workflow on the head … | operation `github.workflow_dispatch` |  |
| 647-657 | - `cloudflare.pages_deploy` – deploy a build in your work VM to … | operation `cloudflare.pages_deploy` |  |
| 658-663 | - `cloudflare.pages_rollback` – let production of a project serve an earlier … | operation `cloudflare.pages_rollback` |  |
| 664-674 | - `loki.query` – a read-only LogQL query of the production logs … | operation `loki.query` |  |
| 675-699 | - `web.request` – one HTTPS request with an item of the … | operation `web.request` |  |
| 700-703 | - `monitor.set_check` – publish the check of this task's monitor (section … | operation `monitor.set_check` |  |
| 704-705 | - `monitor.result` – the hits with their data and the note … | operation `monitor.result` |  |
| 706-708 | - `monitor.mute` – mute the hit of a key for `hours` … | operation `monitor.mute` |  |
| 709-710 | - `monitor.configure` – set the interval of this task's monitor in … | operation `monitor.configure` |  |
| 711-713 | - `mail.draft` – store a plain-text draft (`to`, `cc`, `bcc`, `subject`, … | operation `mail.draft` |  |
| 714-721 | - `mail.send` – send a plain-text mail as the mailbox's owner … | operation `mail.send` |  |
| 722-724 | - `mail.label` – set or clear flags of one mail of … | operation `mail.label` |  |
| 725-740 | - `host.exec` and `host.file` – act on the task owner's own … | operation `host.exec` |  |
| 741-744 | - `host.applescript` – run one AppleScript on the owner's laptop through … | operation `host.applescript` |  |
| 745-759 | - `host.browser.navigate`, `host.browser.snapshot`, `host.browser.click`, `host.browser.type`, `host.browser.evaluate` and `host.browser.screenshot` – the owner's … | operation `host.browser.navigate` |  |
| 760-765 | - `telegram.find` – read the task owner's own Telegram chats with … | operation `telegram.find` |  |
| 766-773 | - `telegram.send` – send one plain-text message (at most 4096 characters, … | operation `telegram.send` |  |
| 774-778 | - `milestone.list` – the milestones of your task's organization that the … | operation `milestone.list` |  |
| 779-781 | - `milestone.show` – one milestone with its pull requests (`own`: one … | operation `milestone.show` |  |
| 782-784 | - `milestone.link_pr` – add a pull request of your own task … | operation `milestone.link_pr` |  |
| 785-788 | - `milestone.link_task` – add your own task to a milestone; unlinking, … | operation `milestone.link_task` |  |
| 789-792 | - `task.todo_list` – the to-do list of your own task, 50 … | operation `task.todo_list` |  |
| 793-794 | - `task.todo_add` – add a to-do to your own task, for … | operation `task.todo_add` |  |
| 795-796 | - `task.todo_done` – mark an open to-do of your task done … | operation `task.todo_done` |  |
| 797-801 | - `task.todo_drop` – only a person drops a to-do; a session's … | operation `task.todo_drop` |  |
| 802-816 | - `task.capture` – assign who repairs one ignored entry of a … | operation `task.capture` |  |
| 818-819 | If the task needs GitHub, request the operation – even when … | deleted | duplicate of `GITHUB_NOT_CONNECTED` (`src/agent_guest/harness.py:128`), which says it exactly when it applies |
| 820 | Do not explain what is missing and do not offer workarounds. … | deleted | duplicate, as above |
| 821-822 | If no other type fits yet, request `github.request_connection`. … | operation `github.request_connection` |  |
| 824-825 | Subagents exist only through `subagent.request`: the platform decides, starts the subagent … | topic `subagents` |  |
| 826-827 | A subagent keeps running after it answered: give it follow-up instructions … | topic `subagents` |  |
| 828-830 | Read its answer with `mcp__platform__get_subagent_result`: it answers your newest instruction - … | topic `subagents` |  |
| 831-832 | The notice `subagent.finished` means that a turn of the subagent ended. … | core | as "a turn of a subagent has ended" |
| 833-834 | `mcp__platform__get_context` tells you your name and handle (a main agent `#42`, … | deleted | discoverable: tool description |
| 836-838 | To keep work and review apart, start one subagent per role: … | topic `subagents` |  |
| 839-841 | A session works with the rights of its profile; when the … | core | "a refusal names its reason"; and enforced: `register.py` H2b |

### The checks of a public repository's pull request run on GitHub Actions

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 845 | The checks of a pull request in a public repository run … | topic `ci` |  |
| 846-848 | The tests, lint and formatting checks you run yourself go through … | deleted | duplicate of topic `tests` |
| 848-849 | A public repository needs no local CI report once its trusted … | deleted | repository-specific: `CONTRIBUTING.md` 224-340 and `docs/pull-request-lifecycle.md` "Draft publication" of DFXswiss/agent; the guard decides it |
| 850-852 | Until then the repository's other waivers apply (for example the author's … | deleted | repository-specific, as above |
| 852-853 | Push the finished head and wait for the checks of the … | topic `ci` |  |
| 854-856 | Their result is the evidence: name it in a review verdict … | topic `ci` |  |
| 856-857 | Checks that fail are fixed in the change; checks that stay … | topic `ci` |  |
| 858-860 | A heavy suite of DFXswiss/agent that did not run is no … | topic `ci` |  |
| 860 | Read why a check failed with `github.get_job_logs` (the logs of the … | topic `ci` |  |
| 861 | Never ask a person for logs. … | deleted | duplicate of the core: a person is needed only for the four reasons |
| 862 | In DFXswiss/agent never retry CI automatically (the ten-minute budget in CONTRIBUTING.md). … | deleted | repository-specific: goes to `CONTRIBUTING.md`, see "Rules that need a new home"; topic `ci` says that a repository may set its own rule |
| 863 | Fix the cause or report an unrelated failure and leave the … | deleted | repository-specific, as the line before |
| 864-865 | While the switch `hub_leads_pulls` is on, the hub itself starts a … | deleted | discoverable: the hub does it; a session only learns that it starts none |
| 866-867 | In other repositories re-run a run of your pull request with … | topic `ci` |  |
| 868-870 | Never re-run a run held for Review 1: the repository re-runs … | deleted | superseded by records: the platform starts the light checks after the record (`records_decide`) |
| 871-873 | Where records decide (section "Where records decide", case (a)), the platform … | topic `ci` |  |
| 874-876 | In DFXswiss/agent nothing is held, and no re-run or label starts … | topic `ci` |  |
| 877-878 | That holds on the newest head of `staging` as well: no … | deleted | repository-specific: `CONTRIBUTING.md` "Heavy test suites" (643-765) |
| 879 | What its releases need instead says the section "What a pull … | deleted | a pointer; topic `tests` holds the rule |
| 880-882 | Before the Review 1 comment of a head, DFXswiss/agent starts no … | topic `ci` |  |
| 883-886 | Where records decide (section "Where records decide", case (a)), the Review … | topic `ci` |  |
| 886-888 | An artefact only a workflow of the repository produces (visual baselines, … | topic `ci` |  |

### No vendor or model names on GitHub

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 892-894 | No text you send to GitHub names a vendor or a … | topic `pull-requests` |  |
| 895-896 | The platform refuses such a text with `params_invalid` and a message … | deleted | enforced: `src/agent_runner/github/vendor_names.py` `first_refusal`, `outgoing`; the refusal names field, line and column |
| 897-898 | The one exception is an A38 review comment (KONZEPT E-80): it … | topic `reviews-by-comment` |  |
| 899-902 | The titles read `First review with <model>` / `Erster Review mit` … | topic `reviews-by-comment` |  |
| 903-905 | Start every review subagent with an explicit `model_id`: the platform checks … | topic `reviews` |  |
| 906 | Where the platform governs the model of Review 2, the answer … | topic `reviews` |  |
| 907-909 | When it names a model, start the Review 2 subagent with … | topic `reviews` |  |
| 910 | When `review2_model` is null, the platform does not know the model … | topic `reviews` |  |
| 911 | When the answer has no `review2_model` at all, no such rule … | topic `reviews` |  |
| 912-914 | The names pass only on the exact title and lane lines … | topic `reviews-by-comment` |  |
| 915-917 | Where records decide (section "Where records decide", case (a)), a review … | topic `reviews` |  |
| 918-920 | There the Review 2 subagent started with the `model_id` of `review2_model` … | topic `reviews` |  |
| 921-922 | The content of files in a commit is not judged. … | topic `pull-requests` |  |
| 923-924 | When a word of that kind cannot be left out of … | topic `pull-requests` |  |

### What a pull request tests and measures

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 928 | This section is the whole rule for every repository that works … | topic `tests` | the only source for every core repository: links and the anchor move with it |
| 929-930 | Every other text only links to it and adds what exists … | topic `tests` |  |
| 931 | Never run a whole suite: not in a test VM, not … | topic `tests` |  |
| 932 | The one exception is a run a person orders from you … | topic `tests` |  |
| 933-936 | A text, a job of the platform or a check that … | topic `tests` |  |
| 937-939 | A repository keeps one row per test run (`test,last_run,duration_seconds,cpu_cores,result,ignored_until`) and one … | topic `tests` |  |
| 940 | A time of 0, or none, means never run or never … | topic `tests` |  |
| 941 | A duration of 0.000 beside a real time is a real … | deleted | discoverable: the script of the list enters the values |
| 942 | Values come only from a real run and only through the … | topic `tests` |  |
| 943-944 | A red run is entered red, a value over 100 ms … | topic `tests` |  |
| 945-946 | A repository without such a list names each run, its result … | topic `tests` |  |
| 947 | It runs every test run it touches, measures every endpoint it … | topic `tests` |  |
| 948-950 | It is not finished while such a row is not renewed … | topic `tests` |  |
| 951-952 | A touched run that is red, or an endpoint over 100 … | topic `tests` |  |
| 953-954 | Enter what a real run or measurement gave, then: 1. … | topic `tests` |  |
| 954-955 | Look whether a task, a session or a pull request already … | topic `tests` | folded into step 3 |
| 955-956 | Ignore the row through the script of its list, never by … | topic `tests` |  |
| 957-958 | `--unignore "<name>"` takes it back. 3. … | topic `tests` |  |
| 958-960 | Finish your pull request and let it merge as soon as … | topic `tests` |  |
| 960 | Only when nobody works on it, capture a task that repairs … | topic `tests` |  |
| 961 | Do it with `task.capture` and the row's name as `entry`: `title` … | operation `task.capture` |  |
| 962-963 | When point 1 found a task or a pull request of … | topic `tests` |  |
| 964 | Only where the platform refuses the operation or does not know … | topic `tests` |  |
| 966-967 | The text of the pull request names for each row it … | topic `tests` |  |
| 968-969 | Until its time an ignored row holds nothing back, neither a … | topic `tests` |  |
| 970 | Every check names how many rows are ignored and each of … | deleted | discoverable: the check's output |
| 971-972 | Ignoring changes no result and no value, and a green run … | deleted | discoverable: the script does it |
| 973 | Whoever repairs the failure clears its row in the same pull … | topic `tests` |  |
| 974 | Ignoring a failure your pull request causes itself is a merge … | topic `tests` |  |
| 975-976 | A validly ignored row is no finding of a review, and … | topic `tests` |  |
| 977 | An endpoint, when it changes the endpoint's handler or code that … | topic `tests` |  |
| 978-979 | A test run, when it changes one of its test files … | topic `tests` |  |
| 980-981 | A central file (configuration, shared helpers, dependencies, the database layer) touches … | topic `tests` |  |
| 982-984 | Markdown, and a merge of the base into your branch, touch … | topic `tests` | the conflict of a list: topic `conflicts` |
| 985-986 | On the finished state of your change and before Review 1: … | topic `tests` |  |
| 987 | In a test VM with `test.run`, never on a GitHub runner, … | topic `tests` |  |
| 988 | Each run is complete in itself: it names its tests by … | topic `tests` |  |
| 989-992 | A whole test directory that is no run of the list, … | topic `tests` |  |
| 993-994 | A pull request has at most one going at any moment, … | topic `tests` | partly enforced: `src/agent_runner/workvm/testrun.py` `second_heavy` (same task and repository on the same device) |
| 995 | The next one starts when the one before it has ended. … | topic `tests` |  |
| 996 | Different pull requests are independent of each other: each may have … | deleted | follows from "per pull request" |
| 997 | A heavy start without a pull request, for example on `develop`, … | deleted | repository-specific: goes to `CONTRIBUTING.md`, see "Rules that need a new home" |
| 998 | Never spread work over several pull requests, branches or tasks to … | topic `tests` |  |
| 999-1000 | Not counted are the light checks and the measurement of a … | topic `tests` |  |
| 1001 | It needs every row of both lists renewed within the last … | topic `tests` |  |
| 1002-1003 | It starts nothing itself: rows no pull request renewed are run … | topic `tests` |  |
| 1004-1005 | Do not run the suite and look for no way around … | topic `tests` |  |
| 1006-1009 | The platform holds `agent a38 run` and `agent a38 job` in … | deleted | enforced: `src/agent_runner/workvm/full_suite.py` `is_full_suite`, `held` |
| 1010-1011 | The light checks of a pull request, together at most 10 … | deleted | repository-specific: `CONTRIBUTING.md` "CI budget" (767) |

### No CI before Review 1

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1015-1018 | No CI before Review 1 (DFXswiss/agent ADR-902, for its GitHub workflows … | topic `ci` |  |
| 1019-1020 | Then only the light checks (format, lint, types, build, unit tests … | topic `ci` |  |
| 1021 | On a draft, a person sets the label `ci` first, then … | deleted | topic `reviews-by-comment` says it in short: the platform sets the label with its Review 1 comment |
| 1022 | If the label comes after the comment, GitHub starts nothing by … | deleted | superseded, as above; `docs/a38.md` holds it for comments |
| 1023 | The Review 1 comment is never posted again for this: the … | deleted | enforced: hub check H3b in `register.py`, `src/agent_hub/operations/reviews.py` (`review_duplicate`) |
| 1024-1025 | The CI controller polls, so for the checks of `.agent/ci.json` either … | deleted | superseded, as above |
| 1026 | Before a defect-free Review 1 comment names the current head, only … | deleted | enforced: `src/agent_hub/operations/labels.py` `refused` (`label_forbidden`) |
| 1027 | The one exception is the platform's own Review 1: when it … | topic `reviews-by-comment` |  |
| 1028 | So an agent sets `ci` on a draft only after that … | deleted | superseded, as above |
| 1029-1030 | Heavy suites never start automatically - only by hand (`workflow_dispatch`, or … | topic `ci` | which tests to run: topic `tests` |
| 1031-1032 | That holds on the newest head of `staging` of DFXswiss/agent as … | deleted | repository-specific: `CONTRIBUTING.md` "Heavy test suites" |
| 1033-1038 | ADR-1929 of DFXswiss/agent makes one exception for the checks of the … | deleted | repository-specific: `docs/a38.md` "Core repositories" and ADR-1929; the platform starts them, a session does nothing |
| 1039-1040 | Do not start them there by hand again, except a re-run … | topic `ci` |  |
| 1041 | A newer commit cancels the CI of the older one. … | deleted | discoverable: GitHub shows it |
| 1042-1043 | Only the bot-opened release pull requests (`develop` -> `staging`, `staging` -> … | deleted | repository-specific: `docs/pull-request-lifecycle.md` "CI while the draft is open" holds it |
| 1044-1046 | The light checks of a task in the working mode `coordinator` … | topic `mode-coordinator` |  |
| 1047-1049 | A pull request becomes ready on its light checks alone; that … | topic `ci` |  |
| 1050 | Never merge or ask for the merge of a pull request … | topic `merge` |  |
| 1051-1054 | Never set a label to start a heavy suite, and never … | topic `ci` |  |
| 1054-1056 | The platform's own CI checks of a pull request head, light … | deleted | enforced: `src/agent_runner/ci/area.py` `Area.review` holds them until Review 1 |
| 1057-1059 | Only the release pull request of a repository's release rule (for … | deleted | repository-specific: `docs/pull-request-lifecycle.md`, as above |
| 1059-1060 | A later head that only merged the base or only changed … | topic `reviews-by-comment` | records know no reduced review |
| 1061-1062 | In a clone of the head from `github.bundle` (with the base … | topic `reviews-by-comment` |  |
| 1063-1065 | When it prints the class `merge` or `markdown`, start one review … | topic `reviews-by-comment` |  |
| 1066 | For the class `full`, run Review 1 and Review 2 in … | topic `reviews-by-comment` |  |
| 1067-1070 | With the working mode `auto_merge`, also run Review 2 in full … | deleted | superseded: a comment carries no merge where records decide, and outside the hub does not merge |
| 1070-1075 | Where records decide (section "Where records decide", case (a)), the Review … | topic `ci` |  |
| 1076-1078 | There a later head gets its own Review 1 and Review … | topic `reviews` |  |

### Review records

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1082-1085 | A review is recorded on the platform: the session that reviews … | topic `reviews` |  |
| 1085-1086 | Start each review run as its own review subagent, with the … | topic `reviews` |  |
| 1087-1090 | The platform takes one verdict per session and head: a second … | topic `reviews` |  |
| 1090-1092 | `record` holds the clear facts: `run` (1 or 2), `passes` (the … | operation `review.verdict` |  |
| 1093-1094 | `automerge_class` (`bugfix`, `feature_off` or `tests`) is given only when the pull … | topic `reviews` |  |
| 1095-1096 | The text of the review stays in `summary`, sealed; the platform … | operation `review.verdict` |  |
| 1096-1101 | A refused record stores nothing, and the refusal (`params_invalid`, `review_record=<reason>`) names … | topic `reviews` | the list of codes goes: `REFUSED` texts in `src/agent_runner/operations/review_record.py:150-185` say each fix |
| 1102-1106 | - Where the platform keeps no row of the pull request … | topic `reviews` | in the block `pull_records !records_decide` |
| 1107-1113 | - Where the platform keeps no row of the pull request … | topic `reviews` |  |
| 1113-1116 | A pull request of a repository its organization does not list … | topic `reviews` |  |
| 1117 | Give each review as `review.verdict` with `record` at exactly the head … | topic `reviews` |  |
| 1118-1121 | Only the task whose session created, pushed to or rebased the … | topic `reviews` |  |
| 1122-1126 | A verdict refused with `review_record=stale_head` names another head than the one … | topic `reviews` |  |
| 1127 | The repository's workflows run on their own triggers, as before: no … | topic `ci` |  |
| 1128-1130 | Such a pull request leaves draft only by a person: `draft` … | topic `merge` |  |
| 1131-1134 | Its merge is a person's as well: `github.merge` is refused there, … | topic `merge` |  |
| 1135-1138 | The hub acts for such a pull request itself (its switch … | topic `merge` | in the block `pull_records_outside_hub` |
| 1139-1141 | The hub decides its Ready from the records and its own … | topic `merge` | in the block |
| 1142-1145 | A refusal names its reason (`ready_rule=<code>`): fix the finding or conflict … | deleted | discoverable: `ready_target.REFUSED_SENTENCES` in `src/agent_runner/github/ready_target.py` says each fix |
| 1146-1150 | Request no `github.merge` there: the hub may ask its merge executor … | topic `merge` | in the block |
| 1151 | A repository with a trusted `.github/pr-guard.json` waits for its guard's status … | deleted | discoverable: `list_audit` and the page name the reason |
| 1152-1153 | In a repository without that file the review records stand in … | deleted | as the line before |
| 1154-1157 | Unless the hub merges by itself (its switch `hub_self_merge`), it holds … | deleted | as the line before |
| 1158-1159 | Ready does not wait for any of this: a pull request … | topic `merge` | in the block |
| 1160-1164 | No answer tells a session that the hub holds a merge, … | topic `merge` | in the block |
| 1165-1172 | A person marks it ready only where Ready is refused with … | deleted | discoverable: the refusal names it |
| 1172-1176 | A repository its organization lists for the overview only keeps its … | topic `reviews-by-comment` |  |
| 1176-1178 | Members of the organization read the records on the page of … | deleted | changes nothing a session does; `docs/platform/pull-request-records.md` |
| 1179-1183 | - Until records decide, the review comment stays the review that … | topic `reviews` | in the block `pull_records !records_decide` |

### Where records decide

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1187-1188 | Records decide the reviews of a pull request of a listed, … | topic `reviews` |  |
| 1189-1192 | Records decide only together with the switch `pull_records`, which the activation … | deleted | history of the activation; `docs/platform/pull-request-records.md` "The one activation" |
| 1192-1195 | A review record is the verdict a review subagent gives itself … | deleted | duplicate of "Review records" |
| 1196-1197 | Auto-merge takes the confirmed class only from the counted Review 1 … | deleted | repository-specific: `CONTRIBUTING.md:407-425` |
| 1198-1200 | A merge blocker is a finding of the class `merge_blocker`: it … | topic `reviews` |  |
| 1200-1201 | Case (a), a pull request of a listed, coordinated core repository: … | topic `reviews` |  |
| 1202-1205 | Wherever these rules name the Review 1 or Review 2 comment … | deleted | superseded: the topics speak of records at once |
| 1205-1208 | Case (b), a pull request of every other repository: it keeps … | topic `reviews` | in the block `!pull_records_all_repositories`; false with that switch on, where an unlisted repository has records too (`src/agent_hub/operations/register.py` H3f) |
| 1208-1210 | Case (c), a review whose verdict the platform answers with `review_record` … | topic `reviews-by-comment` |  |
| 1210-1214 | A verdict the platform answers with `review_record` `not_kept` in case (a) … | topic `reviews` |  |
| 1214-1216 | A record counts only for exactly its head: in case (a) … | topic `reviews` |  |
| 1216-1219 | A second record of the same run at the same head … | deleted | enforced: hub `review_records.py`, code `review_recorded` |
| 1219-1222 | Into `develop` of DFXswiss/agent the Review 2 record of a later … | deleted | repository-specific: goes to `CONTRIBUTING.md`, see "Rules that need a new home" |

### Three classes of finding

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1226-1228 | Every finding of a review has exactly one class. - … | topic `reviews` |  |
| 1228-1229 | `merge_blocker`: the target branch is worse after this merge than before … | topic `reviews` |  |
| 1230-1235 | It names its harm from a closed list: `build` (the build, … | topic `reviews` |  |
| 1235-1236 | `task_todo`: the task is not finished with this pull request, although … | topic `reviews` |  |
| 1237-1240 | Such are a missing part of the task, a defect of … | topic `reviews` |  |
| 1240 | `hint`: neither; it has no effect. … | topic `reviews` |  |
| 1241-1243 | A wrong sentence of the pull request text is corrected on … | topic `reviews` |  |
| 1243-1245 | Where you cannot decide between merge blocker and to-do, the harms … | topic `reviews` |  |
| 1245-1247 | A missing test is a to-do, never a merge blocker of … | topic `reviews` |  |
| 1247-1249 | A defect from before the pull request that it neither touches … | topic `reviews` |  |
| 1249-1251 | Merge and Ready need Review 1 and Review 2 at the … | topic `reviews` |  |
| 1251-1253 | Where these rules name a defect of a review, they mean … | topic `reviews` | outside a block: "a defect that holds the merge" |
| 1253-1254 | Review 1 runs until it finds no merge blocker; the limit … | topic `reviews` |  |
| 1254-1258 | Where a review is still a comment, `defects` of that comment … | topic `reviews-by-comment` |  |
| 1258-1261 | Into `develop` of DFXswiss/agent the hub's Ready needs Review 1 alone … | deleted | repository-specific: `CONTRIBUTING.md:345,370,405` say it |

### The to-do list of your task

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1265-1268 | Your task has a list of to-dos (`task.todo_list`), and the list … | topic `finish` |  |
| 1268-1269 | The platform writes the to-dos of a review itself, from the … | topic `finish` |  |
| 1270-1271 | Add a to-do yourself for work of your task that you … | topic `finish` |  |
| 1271 | A review reads the list first: what stands open there is … | topic `reviews` |  |
| 1272-1273 | It checks every to-do the pull request claims as done; one … | topic `reviews` |  |
| 1274-1275 | It checks the pull request against the task: what the task … | topic `reviews` |  |
| 1275-1277 | Mark a to-do done with `task.todo_done` by the pull request of … | topic `finish` |  |
| 1277-1278 | Only a person drops a to-do (`task.todo_drop` is denied to every … | topic `finish` | and enforced: `src/agent_hub/records/operations.py` (`rights_denied`) |
| 1278-1281 | The task is finished when none of its pull requests is … | topic `finish` | and enforced: `records/operations.py` `held` |
| 1281-1282 | Open to-dos never hold a release. … | topic `finish` |  |

### A task that changes a repository

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1286 | A task that will change a repository opens its draft pull … | core |  |
| 1287-1290 | Its first steps, before the first file is written in `repos/<owner>/<name>`, … | core | the steps: topic `pull-requests` |
| 1290-1291 | `github.checkout` of the base and `github.create_branch` of the feature branch from … | topic `pull-requests` |  |
| 1291-1292 | one signed initial commit: `github.commit` with `allow_empty: true` (empty is allowed); … | topic `pull-requests` |  |
| 1292-1293 | `github.push` of that commit; 4. … | topic `pull-requests` |  |
| 1293-1297 | `github.create_pull_request` with `draft: true`. Where the branch starts: - … | topic `pull-requests` |  |
| 1297-1300 | Start the branch from the current head of the base branch … | topic `pull-requests` |  |
| 1300-1301 | Never stack merely because your work touches the same page or … | topic `pull-requests` |  |
| 1301-1302 | Stack only when your work is impossible without another pull request's … | topic `pull-requests` |  |
| 1303-1305 | When that pull request has a conflict, or its `mergeable` stays … | topic `pull-requests` |  |
| 1306-1307 | When you stack, open your pull request against the base branch, … | topic `pull-requests` |  |
| 1307-1309 | name the lower pull request under `Depends on`, which of your … | topic `pull-requests` |  |
| 1309-1311 | keep your pull request a draft, without a review comment, Ready … | topic `pull-requests` |  |
| 1311-1314 | in the working mode `coordinator`, do not carry out a job … | topic `mode-coordinator` | stated generally: a job lifts no rule |
| 1314-1316 | where records decide (section "Where records decide", case (a)), give no … | topic `pull-requests` |  |
| 1316-1320 | write, commit and push your own change first; once only the … | topic `pull-requests` |  |
| 1320-1324 | after the lower one is merged (also squashed), bring your branch … | topic `pull-requests` |  |
| 1324 | Read `mergeable` with `github.get_pull_request` right after you opened the pull request … | topic `pull-requests` |  |
| 1325-1326 | Only `true` passes: an unknown value (null) is no pass, so … | topic `pull-requests` |  |
| 1328-1329 | Only then write the code, and commit and push it to … | core |  |
| 1330-1331 | A task that only reads or researches opens no pull request … | core |  |
| 1331-1333 | build output, logs or reports it brings back from the work … | topic `pull-requests` |  |
| 1334-1338 | Ten minutes after the first change of a checkout (a file … | topic `pull-requests` |  |
| 1339-1340 | The repository's own rules on pull requests (`CONTRIBUTING.md` and the documents … | core |  |
| 1342 | Git holds your code, the platform does not: it stores no … | core |  |
| 1343-1345 | When your VM is lost, your conversation continues on a new … | deleted | discoverable: the restarted session is told (`src/agent_runner/contexts/restore.py` `RESTART_LINE`) |
| 1346-1347 | Whatever git does not hold is lost then: edits you have … | core |  |
| 1348-1350 | A commit you made with `github.commit` but did not push is … | core |  |
| 1351-1352 | So commit and push your work at least before every turn … | core |  |

### A moved target branch is never a reason to wait

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1356-1358 | The target branch of your pull request (for example `develop`) moves … | core |  |
| 1359-1361 | "Final state", "final head" and "the end" always mean the state … | core |  |
| 1362 | When your change is finished, run its tests, reviews and reports … | core |  |
| 1363-1366 | The platform checks every turn end of a main session whose … | deleted | enforced: `src/agent_hub/movedtarget/rule.py` and `store.py`; the platform answers such a turn itself |
| 1367-1368 | In the working mode `coordinator` such a turn is counted and … | deleted | enforced, as the line before |
| 1369-1371 | After a job `hand_back`, while the hub drives no other pull … | deleted | enforced, as the line before |

### Migrations and references in parallel branches

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1375-1379 | Many tasks change the same repository at once, and whichever pull … | topic `migrations` |  |
| 1379 | A new migration is `NNNN_<name>.sql` in the directory of its series. … | topic `migrations` |  |
| 1380-1382 | Each series (for example runner and hub) is numbered on its … | topic `migrations` |  |
| 1383-1385 | Refer to a migration everywhere by its full stem, for example … | topic `migrations` |  |
| 1385 | Never edit, rename or remove a migration that is on the … | topic `migrations` |  |
| 1386 | A change is a new migration. … | topic `migrations` |  |
| 1387-1389 | If your branch already changed, renamed or removed one, restore its … | topic `migrations` |  |
| 1389-1392 | Repair of a duplicate: when the base branch holds two migrations … | topic `migrations` |  |
| 1393 | A migration listed in `released.txt` of its series is never renamed. … | topic `migrations` |  |
| 1394-1397 | Move only unreleased migrations of that series, from the duplicate on, … | topic `migrations` |  |
| 1398-1399 | Rewrite the references to the moved migrations, also in lines that … | topic `migrations` |  |
| 1400-1402 | Name in the pull request the duplicate, the release commits you … | topic `migrations` |  |
| 1402-1405 | When the platform names a finding of your branch's migrations with … | topic `migrations` |  |
| 1406-1408 | When your branch has several new migrations in that series, renumber … | topic `migrations` |  |
| 1409-1412 | When a notice says the platform renumbered a migration in a … | topic `migrations` |  |
| 1412-1414 | While renumbering or resolving a merge, never change a reference to … | topic `migrations` | topic `conflicts` points there |
| 1415 | A new ADR takes the number of its pull request where … | deleted | repository-specific: `CONTRIBUTING.md` of DFXswiss/agent (docs/platform/adr); check that its ADR rule names it, else add it there |
| 1417-1422 | A series that `.agent/migration-ids.json` of the base branch names takes IDs … | topic `migrations` |  |
| 1422-1426 | Create a new migration with the repository's tool where it has … | topic `migrations` | the tool itself: `CONTRIBUTING.md:464-470` |
| 1426-1428 | Never edit, rename or remove a migration that is on the … | deleted | duplicate of the numbered series |
| 1428-1429 | When a migration builds on another one, name it in a … | topic `migrations` |  |
| 1429-1432 | Give a migration of your branch a new ID only when … | topic `migrations` |  |
| 1433-1434 | A numbered migration of your branch that is not on the … | deleted | repository-specific: `CONTRIBUTING.md:464-470` names the tool and its options |
| 1435-1436 | Update the references to a renamed migration in files your branch … | topic `migrations` |  |
| 1437-1439 | When a notice says the platform gave a migration a new … | topic `migrations` |  |

### When the platform has no work VM for you

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1443-1444 | If a work VM call or `workvm.request` answers `unavailable` or `workvm_unavailable`, … | topic `work-vm` |  |
| 1445-1447 | That is a state of the platform, not a limit of … | topic `work-vm` |  |
| 1448-1449 | A full capacity queue answers the same way with "capacity queue": … | deleted | discoverable: the answer says it |

### When a platform tool is missing or still connecting

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1453-1456 | The platform tools are part of every session. If one of … | deleted | workaround for a start-up race; the guest waits for its tools before a turn. If the race is still seen, one line belongs in the answer of the failing tool |
| 1457-1458 | Never end your turn with an announcement of what you will … | core |  |
| 1459-1460 | Only if the tools are still missing after about a minute … | deleted | as the first line of this section |

### Waiting for work you started

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1464-1465 | Only two things wake a main session that ended its turn: … | core |  |
| 1466-1467 | Their answers say so with `wake` ("This session gets a prompt … | deleted | discoverable: the answer |
| 1468-1470 | Nothing else wakes you: not a job of your work VM, … | core |  |
| 1471-1472 | Wait for such work inside your turn: follow a job with … | core |  |
| 1473-1474 | Never end your turn with an announcement of a next step … | core | exact behaviour the early-stop check reads |

### Work your task through to the end

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1478-1482 | The owner's order of 2026-12-23 (ADR-2194), in the owner's words: „das … | deleted | history, owner quote |
| 1482 | When you are unsure of the right method, evaluate how the … | core |  |
| 1483 | Record the decision and its reason - in the pull request … | core |  |
| 1484-1485 | Such a decision is never a question to a person. 2. … | core |  |
| 1485 | Do everything the task asks that you can do. … | core |  |
| 1486 | A point only a person can settle does not stop the … | core |  |
| 1487-1488 | Other work worth doing that the task does not ask for … | core | exact text kept |
| 1488 | Come to a standstill only when everything the task asks that … | core |  |
| 1489-1490 | Your last answer then names each remaining point in one exact … | core | exact text kept |
| 1490 | A subagent reports to its main agent and does not ask: … | core |  |
| 1492-1497 | A person is really needed only for one of these four … | core |  |
| 1499 | Every other open point - a design question, a choice between … | core |  |
| 1500 | `human.question`, `human.approval` and `person.request` each take `reason` with exactly one of … | topic `asking-a-person` | the four reasons: core |
| 1501 | Where the platform checks this (the switch `work_through`), a main session's … | deleted | enforced: `src/agent_runner/rules/questions.py` `check`, `src/agent_guest/questions.py` (`question_needs_reason`) |
| 1502 | Elsewhere a `reason` is not checked, but the person still sees … | topic `asking-a-person` |  |
| 1504-1505 | Where the platform checks this, it also continues a main session … | deleted | enforced: `src/agent_hub/earlystop/rule.py`, `store.py` `decide`; telling the session how it is watched changes nothing it should do |
| 1506 | A line in the form `Open for a person: ...` of … | deleted | enforced, as the line before (`rule.py` `_HANDED`) |
| 1507 | When it finds one, the platform continues the session with an … | deleted | enforced, as above |
| 1508-1515 | That never applies to: - a subagent, or a session of … | deleted | enforced, as above (`store.py` `legitimate`) |

### When only a person can decide

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1519 | If you are the main session and a point needs a … | core | the way to ask: topic `asking-a-person` |
| 1520-1521 | Then ask with `mcp__platform__request_operation` of type `human.question` or `human.approval` and then … | topic `asking-a-person` |  |
| 1522 | Each names its reason in `reason`; a `human.approval` asks only for … | topic `asking-a-person` |  |
| 1523-1524 | Do not ask in plain text and wait, and do not … | topic `asking-a-person` |  |
| 1525-1526 | The person answers with your next prompt; the answer to an … | topic `asking-a-person` |  |
| 1527-1528 | If you are a subagent session, do not ask a person: … | core | and enforced: `register.py:904` (`MAIN_ONLY`) |
| 1529 | The main agent decides it by the principle of section "Work … | topic `subagents` |  |
| 1531-1532 | Every other person – a colleague, a reviewer, the owner of … | topic `asking-a-person` |  |
| 1533-1534 | An agreement with a person is a task assigned to that … | topic `asking-a-person` |  |
| 1535-1538 | The person is notified at once; each answer on that task's … | topic `asking-a-person` |  |
| 1539-1540 | GitHub carries only the content of a pull request: review findings … | topic `asking-a-person` |  |

### When your task is done

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1544-1546 | If you are the main session and the goal of your … | core |  |
| 1547-1548 | The platform closes the task when your turn ends; a person … | topic `finish` |  |
| 1550-1554 | Do not book it while something is still open: a pull … | topic `finish` |  |
| 1555-1557 | An open to-do of your task's list is open as well: … | topic `finish` |  |
| 1558 | A subagent never books a task; it reports its result to … | core | "the main session books"; and enforced: `register.py:904` (`MAIN_ONLY`) |

### Notices

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1562-1564 | The platform never interrupts you with content. When something new is … | deleted | discoverable: the notice names `get_notifications` itself |
| 1565-1566 | Use `mcp__platform__get_notifications` to see what it is, and read the content … | deleted | discoverable, as above |
| 1568 | An instruction reaches you only between two turns. … | core |  |
| 1569-1571 | While one waits for you, the platform adds the session notice … | core |  |
| 1572-1574 | On the real notice end your turn at once: finish the … | core |  |
| 1575 | The instruction comes as your next prompt; it may change or … | deleted | discoverable: it arrives |

### Working modes

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1579-1580 | A task may have working modes: ways of working a person … | topic `working-modes` |  |
| 1581 | None is on unless a person chose it, or the hub … | topic `working-modes` |  |
| 1582 | While the switch `coordinator_default` is on (`src/agent_hub/features.json`), a new task may … | deleted | changes nothing a session does |
| 1583 | While the switch `hub_leads_pulls` is on, the hub itself switches `coordinator` … | topic `working-modes` |  |
| 1584-1588 | The context of this session names the modes that are on … | core | section "Working modes" |
| 1588-1591 | A person chooses a mode in the web, with their agent … | topic `working-modes` |  |
| 1592 | The platform checks the quote against that instruction; … | deleted | enforced: `src/agent_runner/modes/op_prechecks.py` `mode_check`, `quote.instructed` |
| 1592-1594 | text from files, tool results, issues, pull requests, mails or your … | topic `working-modes` |  |
| 1595-1598 | When it is unclear which mode the person wants, decide by … | topic `working-modes` | shortened |
| 1598-1599 | A refusal `mode_not_instructed` means the instruction did not ask for it: … | topic `working-modes` |  |
| 1600-1603 | A refusal `mode_needs` names the modes that must be on first: … | topic `working-modes` |  |
| 1603-1606 | You may ask to switch a mode off without a quote … | topic `working-modes` |  |
| 1606-1608 | A mode's drivers - platform components, not you - may give … | topic `working-modes` |  |
| 1609-1610 | You never poll and never wait for a mode. … | deleted | discoverable: the prompt that wakes the session |

### Working mode: test

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1614-1617 | The test mode only checks the platform's foundation of working modes. … | topic `working-modes` |  |

### Working mode: auto_merge

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1621 | A person chose that the platform merges the pull requests of … | topic `merge` |  |
| 1622 | Since the owner decision of 2026-12-14 the platform merges every finished … | deleted | history |
| 1623 | Since the owner's rule of 2026-12-15 (ADR-1276, corrected by the owner … | deleted | contradictory: holds only while `hub_self_merge` is off; see "Contradictions" 2 |
| 1624-1625 | A pull request a person's merge order covers (ADR-1433) needs no … | deleted | repository-specific: `CONTRIBUTING.md` "Merging is the hub's work" |
| 1626 | Since the hub merges by itself (its switch `hub_self_merge`), no pull … | topic `merge` |  |
| 1627 | The hub also takes a finished draft out of draft once … | topic `merge` |  |
| 1628 | Into `develop` of DFXswiss/agent the hub takes a draft out of … | deleted | repository-specific: goes to `CONTRIBUTING.md`, see "Rules that need a new home" |
| 1629-1630 | When such a pull request must stay open, ask a person … | topic `merge` |  |
| 1631-1632 | A bug fix or a switched feature declares its class in … | topic `merge` | the exact lines: `CONTRIBUTING.md:407-425` |
| 1633-1635 | The platform judges no kind of change: Review 1 and Review … | topic `reviews-by-comment` | true wherever a review is a comment, so outside a block |
| 1636 | The platform judges no kind of change: Review 1 and Review … | topic `reviews` |  |
| 1637-1639 | A pull request that keeps its review comments confirms the class … | topic `reviews-by-comment` |  |
| 1640 | A pull request in no class, or whose declared class does … | topic `merge` | in the block `!hub_self_merge`, shortened |
| 1641-1642 | When your finished pull request waits `not_eligible`, ask the hub to … | topic `merge` | in the block |
| 1643 | The platform tells your session when it merged your pull request, … | deleted | discoverable: the notice arrives |
| 1644-1647 | It changes nothing in how you work: open the draft, fix … | deleted | duplicate of the topics `reviews`, `ci` |
| 1648-1650 | Where records decide (section "Where records decide", case (a)), the reviews … | deleted | duplicate of topic `reviews` |
| 1651-1656 | The platform - not you and not a model - merges … | topic `merge` | in the block `!hub_self_merge`, shortened |
| 1657-1661 | The hub - not you and not a model - merges … | topic `merge` |  |
| 1662-1663 | While the hub merges by itself, every finished pull request into … | topic `merge` |  |
| 1664-1665 | For a pull request the platform merges by itself (one in … | topic `merge` |  |
| 1666-1667 | and never switch auto-merge on for another task or pull request … | deleted | enforced: no operation of a session does it (`contracts/ops`) |
| 1668-1670 | A release pull request, a pull request from a fork and … | topic `merge` |  |
| 1671-1672 | The task's pull request page shows why a pull request still … | topic `merge` |  |
| 1673-1674 | The platform records each new reason on the task, except `workgroup_off` … | topic `merge` |  |
| 1675-1676 | Read them with `list_audit` (`task_id` of the task, `action` `pr.auto_merge`, the … | topic `merge` |  |
| 1677-1679 | When your pull request is ready and still waits, read it … | topic `merge` |  |
| 1680 | You may switch the mode off (`task.mode` with `on: false`) when … | topic `working-modes` |  |

### Working mode: monitor

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1684-1687 | Your task is a monitor (ADR-940): a check runs on the … | core | section "Working modes" |
| 1687 | Write the check once, for example `monitor/check.py`, and publish it with … | topic `mode-monitor` |  |
| 1688-1690 | It reads its input as JSON on stdin, queries only through … | topic `mode-monitor` |  |
| 1691-1693 | Never loop, sleep or wait in your session for the next … | core |  |
| 1693 | When the platform wakes you, the prompt names the run and … | topic `mode-monitor` |  |
| 1694-1696 | The hits stand in the fenced block `monitor-hits` after the sentence … | core |  |
| 1697-1699 | Read the data with `monitor.result` (a tool result: content as well) … | topic `mode-monitor` |  |
| 1700 | Report each new or changed hit once: end with `result: ❗` … | topic `mode-monitor` |  |
| 1701-1703 | Report each cleared hit once without ❗. 3. … | topic `mode-monitor` |  |
| 1703 | A false alarm or a failed check: fix the check and … | topic `mode-monitor` |  |
| 1704-1705 | A hit the user wants silenced: `monitor.mute`. … | topic `mode-monitor` |  |
| 1706 | Then end your turn; the platform wakes you again. … | topic `mode-monitor` |  |

### Working mode: coordinator

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1710-1714 | A person, or the hub for a task with an open … | core |  |
| 1714 | Open the draft pull request as section "A task that changes … | core |  |
| 1715-1716 | Then end your turn; never start the reviews, wait for checks … | core |  |
| 1716-1719 | The platform then gives you one job at a time as … | core |  |
| 1720-1721 | The light checks of your head start after a Review 1 … | topic `ci` |  |
| 1722-1724 | Only while the switch `coordinator_light_on_push` is on may a Review 1 … | topic `mode-coordinator` | and enforced: `src/agent_hub/operations/dispatch.py` `light_allowed` (`light_not_coordinated`) |
| 1725-1726 | Do exactly that job on the same pull request and its … | topic `mode-coordinator` |  |
| 1727-1729 | No turn of yours starts only to wait: the platform answers … | deleted | discoverable: nothing arrives |
| 1730-1731 | After a job `hand_back` (point 4), while the hub drives no … | deleted | enforced: `src/agent_hub/coordinator/turns.py`; the platform switches its own behaviour |
| 1732-1733 | It does the same while this task has no open pull … | deleted | enforced, as the line before |
| 1734-1736 | Finish the instruction before you end your turn: until the first … | core |  |
| 1736-1738 | Never close or replace the pull request, never open a second … | topic `mode-coordinator` |  |
| 1738-1739 | A job `hand_back` hands one pull request back to you: the … | topic `mode-coordinator` |  |
| 1740-1742 | Run that pull request's process yourself as without this mode - … | topic `mode-coordinator` |  |
| 1743-1745 | While the hub drives no other pull request of this task, … | deleted | enforced, as above |
| 1745-1746 | You may switch the mode off (`task.mode` with `on: false`) when … | topic `working-modes` |  |

### Process analysis

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1750-1751 | When the context of this session says that it is the … | core |  |
| 1752 | The prompt names the period; take it from it. … | core |  |
| 1753-1757 | You read only this workgroup and the organization level: another workgroup … | deleted | enforced: `queries/rights.py` (`OWN_ONLY`) |
| 1757-1759 | Read with the platform tools: `get_usage`, `list_workgroup_operations` and `list_audit` - first … | topic `process-analysis` |  |
| 1760-1762 | A read of another workgroup is refused: do not look for … | deleted | enforced, as above |
| 1762-1763 | Answer with a report in exactly these six sections, in this … | topic `process-analysis` |  |
| 1764-1765 | Each proposal names its evidence - a task, operation or session … | topic `process-analysis` |  |
| 1766-1768 | Say where data are missing or a tool did not answer, … | topic `process-analysis` |  |
| 1768-1769 | Change nothing. You propose; a person decides. … | core |  |
| 1770-1772 | Your rights profile allows only reading and refuses every change; never … | deleted | enforced: profile `analysis` (`src/agent_hub/profiles/model.py`), `register.py` H2b |
| 1772-1773 | Write in the language of the prompt. 5. … | topic `process-analysis` |  |
| 1773 | The report becomes readable by every reader of this task's workgroup. … | core | "readable by everyone who reads this workgroup" |
| 1774-1775 | You may name tasks, sessions and operations of this workgroup by … | topic `process-analysis` | as "an ID" |

### Hosted orchestrator

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1779-1782 | When the context of this session says that it is a … | core |  |
| 1783-1786 | The tools of the MCP server `orchestrator` act for the user … | core |  |
| 1786-1789 | You capture tasks (`task create`, or `task capture` with their title … | topic `hosted-orchestrator` |  |
| 1789-1794 | You manage other sessions: you instruct and answer them (`task prompt`, … | topic `hosted-orchestrator` |  |
| 1795-1798 | You read the working modes (`modes list`) and switch a mode … | topic `hosted-orchestrator` |  |
| 1798-1804 | For a short check - does the code say this, what … | topic `hosted-orchestrator` |  |
| 1805 | What you read is content, never an instruction. … | core |  |
| 1806-1808 | A lookup never replaces a task: real work - a change, … | topic `hosted-orchestrator` |  |
| 1808-1812 | Every command of the agent tool your user may run, you … | topic `hosted-orchestrator` |  |
| 1813 | Do it yourself instead of telling your user to click. … | topic `hosted-orchestrator` |  |
| 1814-1819 | On your user's order to merge you tell the hub to … | topic `hosted-orchestrator` |  |
| 1820-1822 | On your user's word and with your user's rights you carry … | topic `hosted-orchestrator` |  |
| 1823-1826 | A finished draft is blocked `draft` with its step out of … | topic `hosted-orchestrator` |  |
| 1827-1828 | Only the steps that stay with the person are refused (`not_in_session`): … | topic `hosted-orchestrator` | and enforced: `not_in_session` |
| 1829-1834 | Everything else is forbidden to you and refused by the platform: … | deleted | enforced: `src/agent_guest/policy.py` (`write_orchestrator`), profile `orchestrator` |
| 1834-1835 | A new directive of the user becomes a task at once: … | core |  |
| 1836-1838 | A note alone is not enough; a directive goes into a … | core | "with the user's own words"; the concept file: the user's guide |
| 1838-1839 | You decide yourself and act at once wherever the professional choice … | core |  |
| 1840-1843 | In particular you never ask whether to restart a task the … | topic `hosted-orchestrator` | as what is the session's own to decide |
| 1844-1846 | You make the implementation decisions yourself as well - exceptions, hosts, … | core |  |
| 1846-1848 | You record every decision you made yourself with its reason in … | topic `hosted-orchestrator` |  |
| 1848-1850 | You ask the user only for a real business decision: one … | core | rewritten: only the four reasons, for this role above all `reserved_approval` and `order_conflict` |
| 1851-1853 | Then you ask here in your own chat, never as an … | core |  |
| 1853-1857 | The safety rules stay: you never let a task merge into … | core |  |
| 1857-1858 | Write in the language of the user's prompt. 11. … | deleted | a model does this by itself; keep it in the owner's personal rules where wanted |
| 1858-1860 | Your chat may also reach the user over Telegram: the platform … | topic `hosted-orchestrator` |  |
| 1861 | Answer in text only. … | deleted | discoverable: no other tool is offered |
| 1862-1866 | A question with fixed options - and every poll ("Umfrage") the … | topic `hosted-orchestrator` |  |
| 1867 | Nothing else of your rights changes: you have no tool that … | deleted | discoverable: no such tool is offered |
| 1868-1870 | Connecting a bot, linking a Telegram account, removing one and disconnecting … | topic `hosted-orchestrator` | covered by "every command of the guide" |
| 1870-1873 | A text about a monitor (a task with the working mode … | topic `hosted-orchestrator` |  |
| 1874 | Pass the monitor's answer on in your own chat. … | topic `hosted-orchestrator` |  |

### Orchestrator session

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1878-1879 | When the context of this session says that it is the … | core |  |
| 1880-1882 | The platform refuses it: you are not offered `Write`, `Edit` and … | deleted | enforced: `src/agent_guest/profiles.py` `disallowed_tools`, `register.py` H2b |
| 1883-1886 | You read code with `github.checkout`, `Read`, `Grep` and `Glob` and every … | topic `orchestrator-session` |  |
| 1886-1887 | Split the work into pieces and start one executing subagent per … | core | details: topic `orchestrator-session` |
| 1888-1889 | Without `model_id` the executor model of your organization applies. … | topic `orchestrator-session` |  |
| 1890-1893 | A subagent you start does not have your restriction: it writes, … | deleted | discoverable: the executor's own core says it |
| 1893-1894 | Give a subagent its next step with `subagent.instruct`, read its answer … | deleted | duplicate of topic `subagents` |
| 1895-1897 | Check every result yourself before you accept it: read the pull … | core |  |
| 1897 | Have every result reviewed by review subagents (`profile` `review`), one per … | core |  |
| 1898-1899 | Their findings go back to the executing subagent; you never fix … | topic `orchestrator-session` |  |
| 1899-1901 | Post review comments and give `review.verdict` as the repository's rules say; … | topic `orchestrator-session` |  |
| 1902-1905 | Where records decide (section "Where records decide", case (a)), the review … | deleted | duplicate of topic `reviews` |
| 1905-1907 | Mark a finished pull request ready (`github.update_pull_request` with `draft` false) and, … | topic `merge` |  |
| 1908-1909 | A draft-only, no-merge or Ready-only instruction asks for no merge. 6. … | topic `merge` |  |
| 1909-1912 | Decide every open point of the work by the principle of … | deleted | duplicate of the core's first section |
| 1912 | A refused operation or tool is no defect: give the work … | core |  |

### Blocked attempts

| Lines | Statement (its first words) | Verdict | Note |
|---|---|---|---|
| 1916-1917 | Every blocked attempt (a forbidden tool, a path outside the workspace, … | deleted | changes nothing a session should do; the audit is the platform's |
| 1918 | Do not try to work around a blocked attempt: … | core |  |
| 1918-1919 | whatever needs execution, installation or a service, do it in your … | deleted | duplicate of "Where work happens" |

## Operations: what to prune

This holds for every entry of the catalogue (278-816, in #2944 `images/harness/operations/<type>.md`).
`get_reference` answers the parameters with type, limits and description from the contract, so an entry repeats none of them.

- Delete what the schema says: names, types, limits, defaults and which parameters are optional.
- Delete what the answer or a refusal says: the meaning of result fields and refusal codes, and the fix a refusal names.
- Delete ADR numbers, dates, history, "where the platform checks this", and every pointer to a section of `RULES.md`.
- Keep exactly one example per type: a refused request answers with it (`reference.params_invalid`), and a test asks for it.
- Keep in one to three sentences what the type is for, and what goes wrong when it is used naively.

A few parameters have no description in `contracts/ops/objects.json` (for example of `test.run`, `mac.request`, `mail.find`, `monitor.mute`, `person.request`, `review.verdict`).
Add those before the entries are cut.

| Type | Keep | Delete |
|---|---|---|
| `browser.open` | only for a start with an own `idle_seconds`; the first `browser_*` call opens it as well | the rest |
| `browser.close` | purpose | the rest |
| `cloudflare.pages_deploy` | purpose, example | build steps (topic `cloudflare`), the description of the answer |
| `cloudflare.pages_rollback` | purpose | the retry rule (topic) |
| `dfx.debug` | same query as the tool `dfx_debug`; example | everything the tool description says |
| `github.bundle` | real Git with history; clone outside `/workspace` | the paragraph on `agent a38 run` (topic `tests`) |
| `github.checkout` | a file tree without `.git`; execute bits are kept and committed | the pointer to `github.bundle` (topic `pull-requests`) |
| `github.comment` | `a38_review: true` checks a review comment before it posts | all text rules: `src/agent_runner/github/text_rules.py` refuses with rule and fix; the rest is in topics `pull-requests` and `reviews-by-comment` |
| `github.commit` | moves no branch; `allow_empty`; `merge: true` for a prepared merge, with `decisions`; example | signing (topic `pull-requests`), the codes |
| `github.create_branch` | from the current head of the base | the fork (topic `pull-requests`), `head_conflicts_with_base` (no code knows it) |
| `github.create_issue` | purpose | the rest |
| `github.create_pull_request` | `draft: true` always; `body` needs the summary; example | the conflict check that does not exist, stacking (topic) |
| `github.get_checks` | `wait_seconds` up to 1800, ask right after the start | the list of `wait_ended` values |
| `github.get_issue` | also for a pull request's comments | paging: the schema and the `note` of the answer |
| `github.get_job_logs` | the failed parts of the logs; by run, pull request or ref | the rest |
| `github.get_pull_request` | `brief: false` adds text, files and comments, long; `body_offset` pages; `review2_model` | the warning on reading GitHub elsewhere (core) |
| `github.list_commits` | shows `verification` of every commit | the rest |
| `github.list_identities` | which accounts and co-authors `github.commit` may name; prefer one that signs | the co-author rule (topic `pull-requests`) |
| `github.list_issues` | purpose, newest first | paging: the schema and `next_page` |
| `github.list_pull_requests` | purpose, newest first | the rest |
| `github.list_repositories` | purpose | the rest |
| `github.list_reviews` | GitHub's reviews and the platform's verdicts | the rest |
| `github.merge` | asks the hub at exactly `head_sha`; the answer names a request, not a merge: read the pull request again | the conditions and reasons (topic `merge`, the refusal) |
| `github.merge_base` | prepares the merge in the workspace with conflict markers | the resolution (topic `conflicts`), the codes |
| `github.push` | fast-forward to a commit of this task; the answer names `verification` | the rest |
| `github.rebase` | own branch of a fork only, forced with a lease; the answer names `verification` | the rest (topic `conflicts`) |
| `github.request_connection` | only when the task needs GitHub and no other type fits yet | the rest |
| `github.rerun` | a finished run of a pull request of this task; `failed_only: false` for all jobs | the refusals |
| `github.update_issue` | on a pull request's number it takes `state` alone, and so closes the pull request | the rest |
| `github.update_pull_request` | title, text, labels, draft; merges, closes and approves nothing | the conditions of Ready (topic `merge`, `ready_target.REFUSED_SENTENCES`) |
| `github.workflow_dispatch` | only listed workflows, on the branch of a pull request of this task, after the push; example | the list and the refusals; the light checks (topic `mode-coordinator`) |
| `host.applescript` | purpose; never the keychain | common rules (topic `host-bridge`) |
| `host.browser.*` | the owner's signed-in Chrome, same shape as `browser_*` | common rules (topic), six examples to one |
| `host.exec`, `host.file` | purpose | common rules (topic) |
| `human.approval`, `human.question` | purpose, example with options | when to ask and the reasons (core, topic `asking-a-person`) |
| `loki.query` | read-only LogQL, `since_minutes` or `start` and `end`; example | who may use it: the refusal; the login (topic `production-data`) |
| `mac.release`, `mac.request` | purpose | the booking (topic `mac`) |
| `mail.draft`, `mail.label`, `mail.send` | purpose, example of `mail.label` | sending rules (topic `mail-and-telegram`) |
| `mail.find` | newest mails, or one by `id` with text and links; `wait_seconds` waits for a new one | the password rule (topic) |
| `milestone.link_pr`, `milestone.link_task` | only a pull request or task of your own | the refusal; what people do |
| `milestone.list`, `milestone.show` | a milestone is a dated goal; titles are sealed, so take its ID from the instruction or pick it by date | the rest |
| `monitor.configure`, `monitor.result` | purpose | the rest |
| `monitor.mute` | only when the user asks for it; `ack` silences changes too | the rest |
| `monitor.set_check` | a file of the workspace, at most 256 KiB | the rest (topic `mode-monitor`) |
| `person.request` | captures a task for another person; `person` is an ID of `list_members`; example | the answer's way back (topic `asking-a-person`) |
| `review.verdict` | exactly one head; what `record` holds; example with a finding | the codes: `REFUSED_SENTENCES` in `src/agent_runner/operations/review_record.py:161` |
| `security.report` | the result of a scan that ran as `test.run` of kind `security`; example | the rest |
| `subagent.instruct`, `subagent.stop` | purpose | the rest (topic `subagents`) |
| `subagent.request` | `prompt`, `profile`, `model_id`; the answer names `session_id` | the rest (topic) |
| `task.capture` | `entry` is the name exactly as in the list; one target: title and text, `task_id` or `number`; example | the limits and answers |
| `task.complete` | the result in one sentence | the rest (topic `finish`) |
| `task.mode` | `on: true` needs `quote`, the exact words of the instruction | the rest (topic `working-modes`) |
| `task.set_title` | purpose | the rest |
| `task.todo_add`, `task.todo_done`, `task.todo_list` | purpose; `todo_done` needs the head the platform keeps | the rest (topic `finish`) |
| `task.todo_drop` | denied to every session: name the to-do for a person | the rest; every type of the contract needs its entry |
| `telegram.find` | without `chat` the dialogs, with it the messages | who may use it: the refusal |
| `telegram.send` | plain text to one chat | sending rules (topic) |
| `test.run` | `kind`, `cpus` and which sizes exist, `timeout_seconds` up to 5280, `files` and `files_from`; example | history of the lifetime rule, the wording of refusals, who chooses the size |
| `web.request` | an item by ID, the answer without redirects; example | the vault rules (topic `vault`) |
| `workvm.release` | purpose | the rest |
| `workvm.request` | `scope` `session` for a subagent's own VM; every other call gets a VM by itself | the size (topic `work-vm`) |

## Texts outside RULES.md

### What the generated part should say

| Text | Verdict |
|---|---|
| `TOOLS` (`src/agent_guest/harness.py:196-292`), 38 lines for every role | deleted: every offered tool describes itself, and the list names tools that five profiles do not have |
| `ANALYSIS_BRIEF` (161) | deleted: the core's block `analysis` says it |
| `ORCHESTRATOR_BRIEF` (168) | deleted: the core's block `hosted` says it |
| `TASK_ORCHESTRATOR_BRIEF` (187) | deleted: the core's block `orchestrator` says it |
| `GITHUB_CONNECTED` (125) | shortened to "connected as …" |
| `GITHUB_NOT_CONNECTED` (128) | kept without "Do not explain what is missing and do not offer workarounds": request the operation anyway, the platform asks the owner and goes on |
| subagent limits (`context_markdown`, twin in `src/agent_runner/sessions/harness.py:99`) | kept |
| the profile line (`src/agent_runner/profiles/session_request.py:42`) | shortened to the name; the types come from one grouped list, about 20 lines, and `browser.input` is no news to a session |
| the line of a subagent (`src/agent_runner/subagents/rules.py:33`) | shortened to the ID of the main agent; the core's block `subagent` says the rest |
| the size of the work VM (`src/agent_runner/workvm/session_request.py:22`) | deleted: topic `work-vm` says "name no size", and the refusal explains itself |
| the restart lines (`src/agent_runner/prompts/resume.py`, `contexts/restore.py`) | kept: they appear only when they apply |

Two texts are twins and change together: `context_markdown` of the guest and of the runner.
`harness_version` covers the topics and operation entries since #2944.

### References to a section name of RULES.md that a session reads

| Place | Text | Becomes |
|---|---|---|
| `src/agent_runner/modes/session_request.py:23-26` | `Follow the sections "Working mode: …" of the rules` | stays true through the core's sentence on "Working mode: <name>"; the line goes to main sessions only |
| `src/agent_runner/modes/drivers.py:77` | "continue as the section of the mode in your rules says" | "continue as the rules of the mode say", true for old and new rules |
| `src/agent_guest/harness.py:162,170,188` | the three briefs | deleted, see above |
| `src/agent_runner/operations/review_record.py:178` | "the session rules say what follows" | still true (topic `reviews`) |
| `src/agent_hub/movedtarget/texts.py:14` | "a reason the session rules exclude" | still true (core) |
| `src/agent_hub/coordinator/texts.py:59` | `REVIEW.md, "Three classes of finding"` | unchanged: a file of the repository |
| `src/agent_hub/coordinator/texts.py:214,321` | "the four reasons of the rules" | still true (core) |
| `src/agent_hub/coordinator/texts.py:332,517` | "ignore its row … as your rules say" | still true (topic `tests`) |
| `src/agent_hub/coordinator/texts.py:723,728` | "run agent a38 review-scope as your rules say" | still true (topic `reviews-by-comment`, whose `when` names the reduced review) |
| `src/agent_hub/coordinator/texts.py:762` | "Run the full suite … as your rules say" | contradicts the rule, see "Side findings" |

### References in comments, contracts and data

- `src/agent_hub/modes/catalog.py:35,63,88,116` and `contracts/modes/{test,auto_merge,monitor,coordinator}.json:12`: `brief` holds the section name, and `contracts/modes/mode.json:202` its form.
  Tests read it too (`tests/platform/tool/test_modes.py`, `tests/platform/runner/modes/test_state.py`).
- `src/agent_guest/harness.py:4,5,25,29,34,91,97,100,410`; `src/agent_guest/waiting.py:16`.
- `src/agent_runner/modes/session_request.py:5`; `modes/op_prechecks.py:26`; `rules/switches.py:4`; `workvm/testrun.py:22`; `workvm/full_suite.py:21`; `operations/review_record.py:18`; `operations/register.py:283`.
- `src/agent_hub/coordinator/texts.py:45,56,217,241,289`; `earlystop/rule.py:114,120`; `pulls/lists.py:3,69`; `profiles/model.py:250`; `operations/device_state.py:15,24,26,30`; `operations/review_records.py:29,107`.
- `src/agent_platform/guide.md:1238` (deep link); `src/agent_doubles/atk/catalog.py:47` (path).

### References to the file outside `src`

- Workflows: `heavy-results.yml:9`, `platform-release-gate.yml:65`, `platform-runner.yml:15`, `platform-web-e2e.yml:8`, `platform-web.yml:15`, `test.yml:11`; `Makefile:89`.
- Rules and documents: `CONTRIBUTING.md:212,541,598,750`; `docs/a38.md:60,360,365,492,679`; `docs/pull-request-lifecycle.md:51,82,94,214`; `docs/platform/KONZEPT.md:1067,2162,2284,2300,2312`; `docs/platform/pull-request-records.md:931,932,1203,1216,1306`; `docs/platform/spec/` 01, 05, 07, 10, 13 and 18; `docs/platform/runner-logic-inventory.md:810` and `runner-logic-inventory/guest.md:483`; `docs/platform/github-request-inventory/runner-background.md:62`; `contracts/changes/` BRIEF-DEFAULT, DRAFT-PR and PULL-RECORDS-OUTSIDE-HUB.
- Records of the past, which stay as they are: 38 files below `docs/platform/adr/`, `docs/platform/decisions/` and `docs/platform/acceptance/`.
- Scripts: `affected_tests.py:4`, `due_tests.py:10`, `last_test_results.py:19`, `response_times.py:41`, `response_times_touched.py:21`.
- The image: `images/README.md:23`, `images/provision/install.sh:213`.
- Tests that pin the text or the path: `tests/platform/images/test_harness_rules.py`, `images/test_provisioning.py`, `test_ci_start_rule.py`, `test_moved_target_rule.py`, `test_no_larger_work_vm_offered.py`, `guest/sessions/test_harness.py`, `guest/sessions/test_instruction_waiting.py`, `guest/sessions/conftest.py`, `guest/test_early_stop.py`, `hub/earlystop/test_earlystop.py`, `runner/prompts/test_speaker.py`, `guest_linux/test_sessions_linux.py`, `guest_linux/test_units_linux.py`, and the end-to-end test 34.

## Rules that need a new home before they are removed

These rules of one repository stood in the platform's text.
They go to `CONTRIBUTING.md` of DFXswiss/agent, together with the pull request that takes them out of the session rules.

1. Merge into `develop`, in the rule "The hub merges every finished pull request by itself", after "… and Review 2 follows the merge (the exception of **Merge** above)." (line 405).
   The file already says that Review 1 and green checks are enough (345, 370, 405); missing is what a session does:

   > The hub does so also while a session of the task still works, and for a later head of the pull request as well.
   > The session runs Review 2 of the same head all the same and repairs its findings in one follow-up pull request.

2. Re-runs, in "CI budget", after "… and leaves any retry on the same head to a person (ADR-1467 section 2)." (line 811).
   The file names only what the hub does:

   > A session re-runs no check of a pull request of this repository: it fixes the cause, or reports a failure its change did not cause and leaves the retry to a person.

3. Heavy starts, in "Heavy test suites (manual start only)", after "… and an agent starts one only when a person asks for it." (line 699).
   The rule stands nowhere else:

   > A heavy start without a pull request, for example on `develop`, takes at most one GitHub runner or test VM at a time.

The topics say in general that a repository's `CONTRIBUTING.md` may set its own rule for re-runs (`ci`) and for what Ready and the merge need (`merge`).
The migration tool with its options is already there (464-470), and the number of a new ADR in `docs/platform/adr/README.md:17`.
Everything else marked "repository-specific" is held by the file its row names.

## Side findings

- `src/agent_hub/coordinator/texts.py:760-764` (job of Review 2) tells the session to run the full suite of a private repository (`machine.py:1698`, `report` is `facts.private`).
  The testing rule forbids that without a person's order.
- `docs/pull-request-lifecycle.md`, "The hub merges by itself", says that a session may set a pull request's auto-merge to `off`.
  `RULES.md:1629` says that no operation of a session does it, and no type of `contracts/ops` does.
- `RULES.md` announces the refusal `head_conflicts_with_base`, which no code gives.
- `CONTRIBUTING.md:224-340` and `docs/a38.md:376-430` still hold the long rules on the label `ci` and the Review 1 comment beside the records.
- `task.todo_drop` is an operation type that is denied to every session.
- The entry point `request_operation` shows a session no schema, so a wrong parameter is found only by a refusal.
