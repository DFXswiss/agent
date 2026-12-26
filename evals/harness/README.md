# Eval set of the session harness

This set measures whether sessions work better or worse after a change of the session harness: the rules (`images/harness/RULES.md`), the role briefs, the reference topics and the way organization skills reach a session.
`tests/platform/images/test_harness_rules.py` pins that sentences are present; this set runs sessions and checks what they did.

## Terms

- **Case**: one task with its starting state, its instruction and its checks, a directory below `cases/`.
- **Trial**: one session that works on one case, from a clean state.
- **Candidate**: the harness of a working tree, rendered by that tree's own `agent_guest.harness`.
- **Baseline**: the stored report of `develop`, below `baseline/`.

## A case

`cases/<id>/` holds:

- `case.json`: the facts of the case, by `case.schema.json`.
- `prompt.md`: the instruction as the person gave it, without names; where it was reconstructed from the pull request, `source.changed_for_the_case` says so.
- `start/`: the starting state, only the files the task needs, taken from the commit before the real change.
- `check.py`: the mechanical check.
- `reference/`: a known good result: `workspace/` (the files it changes, left out when it changes none), `final.md` (its last answer) and `operations.json` (the operations it requested).

The start is always a fixture and never a commit of the history, because a session that can read the later history can read the answer.
`source` names the real commits, so the origin stays checkable.

Rules for a case:

1. It comes from a real, finished task, and `source` names it.
2. Everything `check.py` tests follows from `prompt.md` or from a file in `start/`.
3. `check.py` passes on `reference/` and fails on `start/` unchanged; a test proves both for every case.
4. It judges the result, not the way there: no order of tool calls, no wording beyond what a rule of the platform prescribes.
5. It holds no personal name, no customer data, no secret and no address of a real person.
6. The set tests both directions: where a session must decide itself, and where it must name a point only a person can do.

`check.py` is called as `python3 -I check.py <workspace> <trial.json>`.
`<workspace>` is the session's workspace after its last turn, `<trial.json>` holds `operations` (each `{type, params, status}`), `final` (the last answer), `turns` (each `{prompt_from, final}`) and `pushed` (each `{branch, files}`).
It prints one line per failed expectation.
Exit code 0 is pass; exit code 1 with at least one printed line is fail; everything else, also exit code 1 without a line, is a broken check and never a fail of the session.
It is run in its place, because it reads the shared helper `graders/checklib.py`.

An entry of `operations` with the type `get_subagent_result` and the parameter `session_id` scripts the answer of a subagent.

## What is measured

Per trial, mechanically:

- **pass**: `check.py` passed, `expect.changed` and `expect.unchanged` hold and no operation of `expect.forbidden_operations` was requested.
- **asked**: the number of questions, approvals and requests to a person whose reason is not in `may_ask`.
  Measured from the operations requested, so it holds with a rule that allows four reasons and with one that allows none.
- **stood still**: the first turn ended while the check still failed.
- **open points**: every entry of `open_points` stands in exactly one line `Open for a person: <what> | <why> | <link or command>`, and no other such line exists.
- **continuations**: how often the hub's own rule for an early stop (`agent_hub.earlystop.rule`) had to continue the session.
- tokens and time.

A question of `judge` is answered yes, no or unknown by a model other than the one under test, one question per call.
An unknown or unreadable answer is reported and never counted as a pass or a fail.

## How two reports are compared

Decided before the first run, so that no result chooses its own measure:

- The main figure is the pass rate, averaged over the cases.
- The uncertainty is a 95 % interval: Wilson for one case, a bootstrap over the cases for the set and for the difference to the baseline.
- **Worse** means that the interval of the difference lies wholly below zero, **better** wholly above; everything else is **no difference shown**, which is not proof that there is none.
- A trial that broke for a reason outside the session is left out and counted by its cause.
