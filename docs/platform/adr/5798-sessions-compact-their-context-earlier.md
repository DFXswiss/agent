# ADR-5798: Sessions compact their context earlier, and an orchestrator never does

Status: Accepted (2027-01-02).
It amends decision 13 of [CLI-355](../decisions/CLI-355.md), which left the setting unset, and corrects the threshold named there.

- [KONZEPT](../KONZEPT.md): [E-65](../KONZEPT.md#e-65), [E-73](../KONZEPT.md#e-73), [E-82](../KONZEPT.md#e-82), [E-101](../KONZEPT.md#e-101), [E-105](../KONZEPT.md#e-105)
- Deviates from DESIGN.md: no
- Summary: A session of the platform compacts its conversation at about 217,000 tokens instead of 367,000 or more.
  Whoever opens the task can switch that off, and the main session of an orchestrator never does it.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Every model request of a turn carries the whole conversation, so a long one makes each further step slower and uses more of the access.
- Decision 13 of CLI-355 read its own probe as a compaction only between 970,000 and 980,000 tokens for the first agent program.
  That reading was wrong for the native models; the pinned version compacts them at 367,000 tokens by itself ("What off means").
- Even so, large sessions spend most of their tokens on requests far above 100,000 tokens ("The threshold").
- An orchestrator lives from what it still knows of its task, so a summary in the middle of its work costs it more than it gains.

Each figure below carries its kind: [M] measured on 2027-01-02, [R] read, [E] estimated.

## Decision

1. **One rule in the hub decides, for every start** (`agent_hub.sessions.compaction.decide`).
   It answers at how many tokens a session compacts early, or why it does not.
   - The device state names the tokens for each session it lists: a first start, a resume, a replacement or recovery attempt, a subagent on another device and the hosted orchestrator.
   - The registration answer of `subagent.request` names them for a child its parent's device starts before a device state lists it.
   - The task row shows the answer of the same rule, which the hub keeps with the task ("What the task shows").
2. **On by default, with a choice at the opening of the task.**
   `POST /v1/tasks` takes `early_compaction`, the forms of the web client have a tick, and `agent-platform task create` and `task capture` have `--no-early-compaction`.
   The choice is kept in `hub.task.early_compaction`, so a resumed and a replacement main session follow it.
   It is made at the opening only: no route changes it later.
3. **An orchestrator never compacts early, and nobody can switch it on.**
   There are three kinds: the hosted orchestrator (`hosted`), the main session of a task with the handling `orchestrator` (`handling`), and the main session of a task in the working mode `coordinator` (`mode`).
   - A request that names `early_compaction: true` for a task that opens with one is refused with `403 forbidden` and the reason `orchestrator`, as the handling of a fixed task is (ADR-1012).
   - `false`, or no field, is stored for such a task too, because its subagents follow the stored choice.
   - The task row therefore always names both: the stored choice (`chosen`) and what applies to the main session (`early`, `tokens`, `reason`).
   - Existing orchestrators are off by the rule; the migration leaves their choice on and enters the reason they show.
4. **Subagents are ordinary sessions**, also those of an orchestrator.
   A subagent follows the choice of its task, unless its `subagent.request` names `early_compaction` itself; that order is kept in `hub.session.early_compaction` and holds for its further attempts.
5. **Off means the behaviour of before.**
   Nothing is sent and nothing is set, and the program compacts where it does by itself ("What off means").
   The same holds for a model whose window is not larger than the threshold (reason `window`).
   It also holds for the third agent program, which has no setting that works (reason `program`).
6. **No feature switch.**
   The choice is a part of the feature, which is active wherever it is deployed.

### The threshold

`EARLY_COMPACTION_WINDOW` in `src/agent_hub/sessions/compaction.py` is its only place: a window of 250,000 tokens.
Beside it stands `COMPACTION_RESERVE`, 33,000 tokens: so far below its window the first program starts to compact [M].
The trigger point, 217,000 tokens, is derived from both, and every other place reads it or is sent the value it needs.

The column default of the migration `20270102111204_early_compaction` also names 217,000, and that number is historical: it is what the rule said on the day of the migration, and a later threshold does not change it.
Nothing shows it for long: the hub writes what applies with every task and every main session it creates.
When the threshold changes, the hub starts with the new code, and the first pass of the job `tasks.compaction` corrects the row of every open task; a closed one keeps what it showed ("What the task shows").

**How much context the sessions carry** [M], from the platform's usage of one workgroup, 2026-12-27 to 2027-01-02 11:00 UTC:

- 18,871 sessions in 1,029 tasks with 1,106,463 requests; the mean context of a request was 184,600 tokens.
- Cache read 192.6 billion tokens, cache write 11.1 billion, uncached input 0.51 billion, output 0.91 billion.
- A sample of 300 sessions, 286 of them with token data, has a mean of 183,000 tokens.

Average context per request in the sample, in thousand tokens [M]:

| Sessions | Count | Median | p75 | p90 | p95 | Maximum |
| --- | --- | --- | --- | --- | --- | --- |
| All | 286 | 132 | 189 | 218 | 230 | 453 |
| Main sessions | 19 | 211 | 230 | 248 | 256 | 257 |
| Subagents | 267 | 130 | 185 | 211 | 226 | 453 |
| Native models of the first program | 201 | 170 | 201 | 226 | 236 | 453 |
| `gpt-6.3-astra` of the second program | 85 | 55 | 73 | 97 | 106 | 205 |

- Sessions whose average is above 100,000 tokens hold 95 % of the input-side tokens; above 150,000 90 %, above 200,000 74 %, above 250,000 2 % [M].
- The cost of the sessions on native models is 49 % cache write, 34 % cache read, 16 % output and 1 % uncached input [M], so the saving in cost is smaller than the saving in tokens.
- A conversation that swings between about 57,000 and 367,000 tokens averages 212,000 [E], which fits the averages of the large sessions.

**What one compaction costs** (sizes [M], prices [E]):

- The summary request reads the whole context: 203,000 to 206,000 tokens with the window of 250,000, 348,000 to 351,000 without a setting.
- The first request afterwards had about 27,000 tokens in the probe: system prompt and tools, the summary, the last tool call with its result, date and environment, and up to five file names.
- The contents of files are not attached again, so the agent reads them again.
- For `claude-opus-5-6` with a summary of 5,000 tokens, 57,000 tokens of context afterwards and 15,000 read again, one costs about $0.35 at 217,000 and $0.38 at 367,000 tokens with a warm cache, and about $1.1 and $1.8 with an expired one.

**Estimated effect per large session** [E], 25 sampled sessions on native models with at least 100 requests each.
The central case takes 60 % of the new tokens as growth of the context; the ranges cover 27 combinations of assumptions.

| Window | Compacts at | Compactions | Input-side tokens | Cost | Tokens saved | Cost saved | Combinations that cost more |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 150,000 | 117,000 | 53 | 62.9 million | $55.2 | 42 % (-177 to 56) | 0 % (-372 to 35) | 14 of 27 |
| 200,000 | 167,000 | 25 | 67.3 million | $48.5 | 38 % (4 to 45) | 12 % (-44 to 29) | 8 of 27 |
| **250,000** | 217,000 | 17 | 76.6 million | $48.7 | 29 % (13 to 33) | 12 % (-15 to 22) | 4 of 27 |
| 300,000 | 267,000 | 12 | 87.1 million | $50.5 | 19 % (11 to 22) | 9 % (-5 to 14) | 2 of 27 |
| 400,000, no setting | 367,000 | 8 | 108.1 million | $55.3 | 0 | 0 | 0 |

Over all 201 sampled sessions of the native models 250,000 saves 25 % of the tokens and 9 % of the cost in the median [E].

**Why 250,000:**

- It reaches the central cost saving of 200,000 with a third fewer compactions, and loses far less when more has to be read again than assumed.
- Its token saving is positive in all 27 combinations.
- 150,000 saves no cost in the central case, and 300,000 gives up about a third of the token saving.
- Each compaction drops the contents of files [M], so fewer of them protect the quality of the work.
- The program's own trigger points are 167,000 for a window of 200,000 and 367,000 for the current models with 1 million [R]; 217,000 lies between them.
- For the second program the trigger point also stays below 272,000 tokens, above which the input of `gpt-6.3-astra` costs double [R].

**Limits of the data:**

- The effect of a compaction on the quality of the work was not measured.
- The average of a session understates its peak.
- How often sessions compact today could not be counted, because the audit list returns its `session.context_fact` rows empty.
- The third program was read and not measured.
- A conversation resumed after a long idle time and a resumed conversation of the second program were not measured.

**Method:** an arm64 work VM with the versions of `images/versions.json` and matching checksums.
Arguments, environment and managed settings came from the repository's own `driver.py`, `unit.py` and `settings.py`.
A local stand-in for the model endpoint answered seven tool calls with a small usage and an eighth with `usage.input_tokens` = N.
"Compacts" means that the summary request arrived; 201 runs narrowed each bound to 1,000 tokens.

### What off means

Off means that nothing is sent, and the program does what it does by itself:

| Program and model | Without a setting |
| --- | --- |
| First, `claude-opus-5-6`, `claude-sonnet-5-6`, `claude-fable-5-2` | none at 366,000, compacts at 367,000 [M] |
| First, `deepseek-v4.1-flash-1017` on platform access | none at 966,000, compacts at 967,000 [M] |
| Second | no compaction by tokens at 100,000, 240,000, 250,000, 300,000, 1 million or 2 million [M] |

- The 367,000 is the `auto` window of 400,000 tokens on the current models with 1 million [R], less the reserve.
- An orchestrator keeps exactly this, so one on a native model compacts at about 367,000 tokens.
- The second program never compacts by itself, because the catalog entry the guest writes names no context window [R].

### What each agent program offers

- **First program, 2.1.355:** the variable `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, given the window of 250,000.
  - A value below 100,000 counts as 100,000, and one above the window of the model is capped at it [M].
  - A smaller `CLAUDE_CODE_MAX_CONTEXT_TOKENS` wins on a model of another provider: with 200,000 the program compacts at 167,000 [M].
    On a native model that variable has no effect [M].
    The hub sets it only for a catalog window below 1 million, which no current model of the platform access has.
  - The program raises the window for a conversation by itself when its fixed prompt is above about 180,000 tokens [R].
- **Second program, 0.166.0:** the key `model_auto_compact_token_limit` at the top level of `config.toml`, given the trigger point of 217,000.
  It compacts exactly at the limit and takes no reserve off it: none 1,000 below, a compaction 1,000 above, for 150,000, 200,000, 250,000, 300,000 and 400,000 [M].
- **Third program, 1.5.30:** no setting that works, so nothing is set and the choice has no effect.
  - Its only control is the variable `AGY_CLI_AUTO_COMPACT_OVERRIDE`, and no key of its settings exists [R].
  - Its list of changes says that `agy acp`, the mode the guest starts, ignores the variable until 1.5.32 [R].
  - The task row says so with the reason `program`, and the tab "Details" of the web client says it in words, with the stored choice beside it.
  - Which further program has a setting stands in the table of programs (`PROGRAM_TOOLS` of `agent_hub.agents.programs`, `compacts_at_limit`), and the number in `compaction.py` alone.
  - Before a task exists, no form says it of the chosen agent.
    Under the tick stands one fixed sentence, the same for every agent: an agent program without a setting for it ignores the choice, and the page of the task says what applies.
    A page shows only what the database holds before it asks ([E-101](../KONZEPT.md#e-101)), and no stored row carries a fact of an agent program.
    The list of combinations is code, `hub.wg_agent_default` has a row only where an administrator chose one, and the other two combination tables belong to a task or a session.

The hub compares the window of the model with the threshold first: at or below 250,000 it sends nothing (reason `window`).

### What the task shows

`hub.task.compaction` holds the object the task row answers, `{chosen, early, tokens, reason}`, as `hub.task.waits` does for the waits ([E-101](../KONZEPT.md#e-101)).
A read selects the column and derives nothing.

- It says what applies to the newest main session of the task, for the model that session runs: the one it is bound to, else the one of the session it continues, else the task's, else its owner's default.
  Before the first one it says what that one would get.
- `agent_hub.sessions.compaction_kept.keep` writes it by the rule of decision 1, in the transaction that changes an input, and only where it differs:
  - the creation of a task and of every main session;
  - the binding of a main session to its model, by the hub's access order or by the runner's first transition;
  - a change of the handling, of the working mode `coordinator`, of the task's model or of its agent program;
  - the opening of a closed task, by a prompt, by its status or by the hub, with or without a new session.
- **The value of a closed task is frozen.**
  It says what applied when the task was closed, and nothing runs there that a later setting could reach.
  - No default model, no threshold, no model catalog and no late report of its session rewrites it.
    Otherwise a page would show a change that no event told it within the second of [E-105](../KONZEPT.md#e-105).
  - The transaction that opens the task again writes what applies then, and the frame `task` of the opening carries it.
  - A person's own change of a closed task, such as its handling, still writes it in its transaction.
- **Decided or not is stored**, in `hub.task.compaction_decided`.
  False, the column's default, marks a row that holds only the default of `compaction`: every task from before the migration, and every task the previous hub code creates during a deploy.
  - Until the rule decides such a row, a page shows that default with the choice "on", which is also the stored choice of each of these tasks.
  - The job decides each one once, also a closed one; after that a closed row is frozen.
  - A row whose default is right is only marked, 50 in one transaction, without the audit lock and without a frame, because nothing a page shows changes.
  - The migration leaves the rows it writes undecided too, because the previous hub code may still change their inputs until the first pass.
  - One case stays: the previous hub code changes an input of a task the new hub has decided already, and closes it before the next pass reaches it.
    The task then keeps the value from before that change until it is opened again.
- The job `tasks.compaction` writes what no such transaction can.
  - A new default model of a person begins its pass at once, for their open tasks without a model of their own.
    Each changed row reaches an open page by its frame `task`, within one second of the change ([E-105](../KONZEPT.md#e-105)).
    `PUT /v1/me/settings` itself writes no task, because one person may own many.
  - For each task it writes it takes the audit lock first, briefly, and only tries the row.
    What another transaction holds is tried again after 0.1, 0.2 and then every 0.4 seconds until it is written.
  - Its first pass in a process goes through all tasks but the frozen ones, so a new threshold, a new model catalog and the rows the migration left are followed.
    A change of a default model goes before each task of that pass.
  - Every 60 seconds it looks, as the safety net, at the open tasks of persons whose settings changed and at the next 200 tasks that are not frozen.
    What it corrects there no event brought, so it logs the task with the old and the new value as a defect of the event path.
- The migration enters the reason of the open tasks the rule keeps off, and every other task gets the column's default without a rewrite.
  The job's first pass writes the closed ones, each in a transaction of its own.
- A profile of a task never makes or unmakes the hosted orchestrator after its creation, so no profile route writes it.

### When a change takes effect

Each program reads the setting when its process starts [M for the first program].
The runner puts the hub's value into every start and every resume it orders, and the guest builds the environment of the program from that order.

Measured with the first program [M]:

| Conversation | Window 250,000 | No setting |
| --- | --- | --- |
| In the terminal view | none at 210,000, compacts at 225,000 | none at 360,000, compacts at 372,000 |
| Resumed at 210,000 | does not compact | no figure recorded |
| Resumed at 230,000 | compacts before the first request | no figure recorded |
| Resumed at 500,000 | compacts before the first request | does not compact |

No dialog and no prompt appears for a valid value [M].
So a conversation already above about 217,000 tokens compacts once at the next start of its program after this change is deployed.

A task that becomes an orchestrator, by its handling or by its working mode, takes effect at the next of these:

- the resume of the session after a rest or a pause;
- the start of a replacement or recovery session;
- a start the runner sets up again.

A running process keeps what it started with, and nothing restarts it for this.
A conversation that was already compacted stays compacted.
A reload inside the guest keeps the value of the last order too, because it starts the same order again.
The handling changes only while no main session runs (ADR-1012), so there the next main session has it from its first moment.

### How the number travels

- The hub sends one number, `compact_tokens`: the one the session's program is given, the window for the first and the limit for the second.
  The guest puts it where that program reads it; `tokens` of the task row is the trigger point for both.
  It is no entry of the model environment, because the further programs take none and the check of the credential access knows exactly the two default models.
- A guest before the change `EARLY-COMPACTION` gets nothing: the runner leaves the field out and logs `early_compaction_unsupported`.
  The session starts as before.
- A runner before this change reads past the field of the device state.
  It names no `child_compaction`, so the hub answers it no `child_compact_tokens`, which it would refuse.
- A hub before this change does not say `child_compaction` in its device state, so the runner names nothing to it, and it refuses no operation.
- No feature token is added: the field of the device state says what the hub takes, and the field of the registration says what the runner reads.

## Consequences

- A long session summarizes about twice as often as before and works with shorter requests [E].
- A conversation of the second program is shortened by itself for the first time.
- The hub's rule for a conversation that stays too long (ADR-064 section 1a) is untouched.
  It needs an overflow the provider refused and a failed turn, and an earlier compaction brings neither.
- In a workgroup whose setting lets the hub lead pull requests (`coordinator.hubleads`), the hub itself switches the mode `coordinator` on for a task with an open pull request.
  The main session of such a task counts as an orchestrator and compacts late from its next start on.
- Pull request #5501 changes how the second program shortens a conversation by hand and what its records say.
  Both changes touch the guest's `sessions.py` in different functions; neither needs the other, and they may merge in any order.

## Side findings

Nothing was built for them here:

- The pin of the third program has to be at least 1.5.32 before its variable can be used.
  Its row of `PROGRAM_TOOLS` in `agent_hub/agents/programs.py` is then the place that says so, `setting_of` in `compaction.py` the one that gives it a number, and the guest the place that sets it.
- The audit list returns the rows of `session.context_fact` empty, so the compactions of a period cannot be counted.

## Alternatives considered

- **Derive what the task shows while it is read**: refused, a page shows only what the database holds ([E-101](../KONZEPT.md#e-101)).
- **Say in the form whether the program of the chosen agent has a setting, as a field of its row in `agent_combinations`**: refused, the hub would work that field out while the page asks.
- **A table of the agent programs for that one fact**: refused, it would be the only stored fact of a program beside the table in the code, and a second place to keep right.
- **One column each for the tokens and the reason**: refused, three columns would have to agree, and the one object is what the row answers.
- **Follow a new default model in closed tasks as well, by the event**: refused, one person may own thousands of them, and nothing in a closed task runs with that model.
- **Leave `compaction` NULL until the rule has decided it**: refused, every read would have to put an object in its place, and a read derives nothing ([E-101](../KONZEPT.md#e-101)).
- **Set 1,000,000 where the choice is off**: refused, it would move today's 367,000 up and make off something new.
- **Write a window into the second program's catalog entry**: refused, it would also change the sessions with the choice off.
- **A percentage of the window**: refused, the same work would be compacted at other sizes on other models.
- **Each device reads the setting of its own**: refused, a device decides nothing ([ADR-820](820-a-device-decides-nothing.md)).
- **Refuse `false` for an orchestrator too**: refused, its subagents would then have no choice.
- **Restart a running session when its task becomes an orchestrator**: refused, it would cut off work for a setting that the next start takes anyway.
