# ADR-5798: Sessions compact their context earlier, and an orchestrator never does

Status: Accepted (2027-01-02).
It amends decision 13 of [CLI-355](../decisions/CLI-355.md), which left the setting unset.

- [KONZEPT](../KONZEPT.md): [E-65](../KONZEPT.md#e-65), [E-73](../KONZEPT.md#e-73), [E-82](../KONZEPT.md#e-82)
- Deviates from DESIGN.md: no
- Summary: A session of the platform compacts its conversation at a threshold far below the window of its model.
  Whoever opens the task can switch that off, and the main session of an orchestrator never does it.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Before this change a session compacted only when the window of its model was nearly full: between 970,000 and 980,000 tokens for the first agent program (CLI-355 decision 13).
- Every model request of a turn carries the whole conversation, so a long one makes each further step slower and uses more of the access.
- An orchestrator lives from what it still knows of its task, so a summary in the middle of its work costs it more than it gains.

## Decision

1. **One rule in the hub decides, for every start** (`agent_hub.sessions.compaction.decide`).
   It answers at how many tokens a session compacts early, or why it does not.
   - The device state names the tokens for each session it lists: a first start, a resume, a replacement or recovery attempt, a subagent on another device and the hosted orchestrator.
   - The registration answer of `subagent.request` names them for a child its parent's device starts before a device state lists it.
   - The task row shows the answer of the same rule.
2. **On by default, with a choice at the opening of the task.**
   `POST /v1/tasks` takes `early_compaction`, the forms of the web client have a tick, and `agent-platform task create` and `task capture` have `--no-early-compaction`.
   The choice is kept in `hub.task.early_compaction`, so a resumed and a replacement main session follow it.
   It is made at the opening only: no route changes it later.
3. **An orchestrator never compacts early, and nobody can switch it on.**
   There are three kinds: the hosted orchestrator (`hosted`), the main session of a task with the handling `orchestrator` (`handling`), and the main session of a task in the working mode `coordinator` (`mode`).
   - A request that names `early_compaction: true` for a task that opens with one is refused with `403 forbidden` and the reason `orchestrator`, as the handling of a fixed task is (ADR-1012).
   - `false`, or no field, is stored for such a task too, because its subagents follow the stored choice.
   - The task row therefore always names both: the stored choice (`chosen`) and what applies to the main session (`early`, `tokens`, `reason`).
   - Existing orchestrators are off by the rule; the migration writes no value for them.
4. **Subagents are ordinary sessions**, also those of an orchestrator.
   A subagent follows the choice of its task, unless its `subagent.request` names `early_compaction` itself; that order is kept in `hub.session.early_compaction` and holds for its further attempts.
5. **Off means the behaviour of before.**
   Nothing is sent and nothing is set, and the program compacts when the window of its model is full.
   The same holds for a model whose window is not larger than the threshold (reason `window`).
6. **No feature switch.**
   The choice is a part of the feature, which is active wherever it is deployed.

### The threshold

`EARLY_COMPACTION_TOKENS` in `src/agent_hub/sessions/compaction.py` is its only place; every other place reads it or is sent its value.
It is 200,000 tokens.

<!-- MEASURED FIGURES: replace the line below with the table of the measurement and the reason it gives. -->

**Open:** the measured figures are not entered yet; until then the value is a first choice and no measured one.

### When a change takes effect

Each program reads the setting when its process starts.
The runner puts the hub's value into every start and every resume it orders, and the guest builds the environment of the program from that order.
So a task that becomes an orchestrator, by its handling or by its working mode, takes effect at the next of these:

- the resume of the session after a rest or a pause;
- the start of a replacement or recovery session;
- a start the runner sets up again.

A running process keeps what it started with, and nothing restarts it for this.
A reload inside the guest keeps the value of the last order too, because it starts the same order again.
The handling changes only while no main session runs (ADR-1012), so there the next main session has it from its first moment.

### What each agent program offers

- Claude Code 2.1.355: the variable `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, at least 100,000 and capped at the window of the model.
- Codex 0.166.0: the key `model_auto_compact_token_limit` of its `config.toml`, a whole number.
  The pinned program loads a configuration with it and refuses one whose value is a text.
- agy 1.5.30: the variable `AGY_CLI_AUTO_COMPACT_OVERRIDE`, a count of tokens up to the window of the model.
  The source is the program's own list of changes; it was not run against a model.

All three take the same number, so the choice has an effect for every program and no page has to name one without it.

### How the number travels

- The hub sends one number, `compact_tokens`, and the guest translates it for the program it starts.
  It is no entry of the model environment, because the further programs take none and the check of the credential access knows exactly the two default models.
- A guest before the change `EARLY-COMPACTION` gets nothing: the runner leaves the field out and logs `early_compaction_unsupported`.
  The session starts as before.
- A runner before this change reads past the field of the device state.
  It names no `child_compaction`, so the hub answers it no `child_compact_tokens`, which it would refuse.
- A hub before this change does not say `child_compaction` in its device state, so the runner names nothing to it, and it refuses no operation.
- No feature token is added: the field of the device state says what the hub takes, and the field of the registration says what the runner reads.

## Consequences

- A long session summarizes more often and works with shorter requests.
- The hub's rule for a conversation that stays too long (ADR-064 section 1a) is untouched.
  It needs an overflow the provider refused and a failed turn, and an earlier compaction brings neither.
- In a workgroup whose setting lets the hub lead pull requests (`coordinator.hubleads`), the hub itself switches the mode `coordinator` on for a task with an open pull request.
  The main session of such a task counts as an orchestrator and compacts late from its next start on.
- Pull request #5501 changes how the second program shortens a conversation by hand and what its records say.
  Both changes touch the guest's `sessions.py` in different functions; neither needs the other, and they may merge in any order.

## Alternatives considered

- **A percentage of the window**: refused, the same work would be compacted at other sizes on other models.
- **Each device reads the setting of its own**: refused, a device decides nothing ([ADR-820](820-a-device-decides-nothing.md)).
- **Refuse `false` for an orchestrator too**: refused, its subagents would then have no choice.
- **Restart a running session when its task becomes an orchestrator**: refused, it would cut off work for a setting that the next start takes anyway.
