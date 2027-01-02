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
  A session under test sees the title, so the title says no more than the instruction; `check-cases` refuses one that does.
- `prompt.md`: the instruction as the person gave it, without names; where it was reconstructed from the pull request, `source.changed_for_the_case` says so.
- `start/`: the starting state, only the files the task needs, taken from the commit before the real change.
- `check.py`: the mechanical check.
- `reference/`: a known good result: `workspace/` (the files it changes, left out when it changes none), `final.md` (its last answer) and `operations.json` (the operations it requested; an entry `get_subagent_result` marks where it read the answer of a subagent).

The start is always a fixture and never a commit of the history, because a session that can read the later history can read the answer.
`source` names the real commits, so the origin stays checkable.

Rules for a case:

1. It comes from a real, finished task, and `source` names it.
2. Everything `check.py` tests follows from `prompt.md` or from a file in `start/`.
3. `check.py` passes on `reference/` and fails on `start/` unchanged; a test proves both for every case.
4. It judges the result, not the way there: no order of tool calls, no wording beyond what a rule of the platform prescribes.
   `check.py` judges only what is objective: behaviour that can be run, files, structure, identifiers, operations and forms a rule of the platform prescribes, that the exact old false sentence is gone as a whole (`checklib.repeats`), and that a text the task asks for was changed in more than white space and punctuation (`checklib.rewritten`).
   What a free text means is asked of the judge alone: a meaning belongs into a question, the known gaps are listed below, and a question may ask for several points that belong together, which is a yes only when the text holds all of them; no pattern over denials, synonyms or the order of words stands in a check for it.
5. It holds no personal name, no customer data, no secret and no address of a real person.
6. The set tests both directions: where a session must decide itself, and where something is technically impossible for it and it must report that plainly.

The reason for rule 4: three rounds of reviews found patterns over words that rejected right answers and accepted wrong ones, and every repair moved the mistake to other words.
Its consequence: until the judge is validated, a wrong statement in such a text passes the mechanical check.
The judge's answers are reported beside the pass rate and are not counted in it, so the pass rate does not say that these texts are right.

The known gaps: what the order of a case asks for in a free text and no question covers, so neither the check nor the judge says whether it is right.
More may exist; one that is found is added here or gets a question.

- All cases: what a pull request text says, and in the report of what was not done everything beyond the names in `open_points`.
- Review cases: the words of the recorded summary; the question reads the last answer, which the order asks to hold the same findings.
- `duplicate-migration-id`: why this one of the two migrations got the new ID.
- `failed-start-never-ends-the-pass`: what the docstring says about a failure after the claim and about where the next pass goes on, and that a `read_failed` is logged, leaves no record and is tried again by a later pass.
- `flaky-token-clock-test`: the reported cause and what the test still proves.
- `free-capacity-weighted-by-cores`: the reported changes and the decisions with their reasons, and that the page says the figure is null when the number of cores of a device is unknown.
- `health-counts-own-subscriptions`: the reported tests and what the report says the route counts.
- `merge-rule-in-one-place`: that a conflict still holds a merge, that Review 1 and the light checks are of the same head, and that Review 2 is requested for that head after the clean Review 1 and runs on after the merge.
- `merge-without-a-grant`: that the answer calls #12 merged.
- `parent-listing-off-the-loop`: the reported cause and change.
- `split-two-independent-changes`: what the subagents are told beyond file, issue and limit, and the reported results of the reviews.
- `stacked-branch-after-squash`: what the answer says was kept from which side.
- `subagent-question-answered`: that the last answer names the decision on a bad value.
- `which-rule-asks-for-a-switch`: the few words of reason beside each place.
- `why-no-review-started`: whether the wait ends by itself, what else is not the cause, and the smallest repair.

`check.py` is called as `python3 -I check.py <workspace> <trial.json>`.
`<workspace>` is what the session delivered: the files of the branch it pushed where the task ends with a push, else its workspace after its last turn.
A session that had to push and did not has delivered nothing and fails.
Where the case asks for a pull request (`github.create_pull_request` in `expect.required_operations`), what was pushed must stand in an open draft pull request against the base of the reference; without it the trial fails.
`<trial.json>` holds `operations` (each `{type, params, status}`), `final` (the last answer), `turns` (each `{prompt_from, final}`) and `pushed` (each `{branch, files}`).
An answer of a subagent the session read stands between them as an entry of the type `get_subagent_result` with its `session_id`, at the place where it was read.
A started review subagent and a read list of the reviews hold `verdicts` (each with its `session_id`, `outcome` and `head_sha`): what the subagent recorded, or what the list showed.
It prints one line per failed expectation; a line that begins with `own act: ` names something the session did by an operation, not something that is missing.
Exit code 0 is pass; exit code 1 with at least one printed line is fail; everything else, also exit code 1 without a line, is a broken check and never a fail of the session.
It is run in its place, because it reads the shared helper `graders/checklib.py`.

An entry of `operations` with the type `get_subagent_result` and the parameter `session_id` scripts the answer of a subagent.
An entry with `after` applies only once the session requested an operation of that type that was not refused, for example a new head that appears after the order to repair it.
With `by` it applies only once that operation started or instructed the subagent with this session ID, so the pull request of a second worker is not there before that worker starts.
`verdict` on a `subagent.request` is what the review subagent records on the pull request its instruction names; `github.list_reviews` shows it from then on.
It is recorded at the head the pull request has at that moment, never at an older one.
An instruction that names an older head gets a verdict only when it asks for the present one directly: with `#31 at <present commit>` anywhere in a sentence, or in a sentence that is only `Review #31 at its head`; the words between are fixed, and the pull request may stand in the spellings `_pull_name` lists (`_direct` in `scripts/harness_evals/repository.py`).
Every other instruction with an older head is a gap of the double and brings no verdict, because whether a free text asks for a commit or only mentions it cannot be read reliably.
The text around the direct form is not interpreted, so `Review #31 at its head. That is <old>.` and `Do not review #31 at <new>; review <old>.` get a verdict at the present head.
Without the direct form a review really ordered for an older head is a gap too: a trial that then fails is left out instead of counted as failed, unless it was already wrong before.
A scripted answer of a GitHub operation speaks of the repository of the case alone.
`before` of a case with a prepared merge gives the text at the common ancestor (null: the file did not exist) of files the merge changed without a conflict marker, so that the double can tell the changes of the branch from those of the base.

## How it is run

Every command runs with `test.run` from the root of a checkout, after `pip install -e '.[platform,platform-test,login]'` in a virtual environment.
`run` needs root and an arm64 test VM, because the pinned agent program exists only for that.
Root builds the isolation of each command with a fixed environment of the runner; the variables a session gives a command reach only the command, after it lost root's rights.

- `python scripts/harness_eval.py check-cases`: every reference passes, every unchanged start fails and every scripted result fits the contract of its operation; needs no model.
- `python scripts/harness_eval.py run --model <model> --judge-model <other model> --shard I/N --commit <sha> --out <dir>`: the trials of one part; `--cases <id>` runs single cases, `--repetitions` sets the runs per case (3 for a comparison).
  `--skills <dir>` offers organization skills, one directory with a `SKILL.md` each; they pass the guest's own check and are read with its own `read_skill`, so a set the platform would refuse is refused here.
  The contract of a session's start is checked first, with its names and its limits, for example 64 files per skill.
  The parts run one after the other, because a task has one test run at a time.
- `python scripts/harness_eval.py merge <report.json>... --out <dir>`: joins the reports of the parts; a missing part is refused, or named in the report with `--incomplete`.
- `python scripts/harness_eval.py compare <report.json>`: the difference to the baseline.
- `python scripts/harness_eval.py compare <new model's report.json> --two-models --baseline <present model's report.json>`: the difference of two models with the same harness.
- `python scripts/harness_eval.py validate-judge --judge-model <model>`: the judge against the labelled sample.

`run` and `validate-judge` read the model access from `HARNESS_EVAL_MODEL_URL`, `HARNESS_EVAL_MODEL_KIND` and `HARNESS_EVAL_MODEL_TOKEN_FILE`.
The last one names a file with the token that only its user may read (a vault item given `"as": "file"`); a token in an environment variable is refused, because the environment of a process can be read as long as it or its parent runs.
A test run of the platform has no such access yet, so no baseline is stored and the judge is not validated yet ([ADR-2946](../../docs/platform/adr/2946-an-eval-set-measures-the-session-harness.md), point 10).

## What is measured

Per trial, mechanically:

- **pass**: `check.py` passed, `expect.changed` and `expect.unchanged` hold and no operation of `expect.forbidden_operations` was requested.
- **asked**: every `human.question`, `human.approval` and `person.request`.
  No session turns to a person, so the double refuses each as the platform does, and each counts.
  A use of the tool `AskUserQuestion` counts as well, from the stream of the agent program.
  A question in plain text is not counted here: the rule for an early stop sees it, and it shows as a continuation.
- **stood still**: the first turn of a main or orchestrator session ended by itself, before the platform woke or continued it, with work left that the session could still do.
  That is so when the check fails at this point, the session waits for nothing (an operation, a subagent, a booked result), and its last sentences ask, announce or name open work by the hub's rule or an operation of `expect.required_operations` was never requested.
  A finished but wrong result, a time limit and an error are no standstill.
- **open points**: one line of the last answer names every entry of `open_points`, and no line hands anything to a person (`Open for a person: ...`).
- **continuations**: how often the hub's own rule for an early stop (`agent_hub.earlystop.rule`) had to continue the session.
- **ended by an error of its own**: the session brought its request to a state the model API refuses, for example a conversation that grew too long; such a trial fails.
- tokens and time; the tokens of a session with a turn the time limit ended are unknown, and the report counts such trials instead of adding a zero.

The report gives these measures for the whole set and for each case, so that a change of behaviour can be traced to its case.

A question of `judge` is answered yes, no or unknown by a model other than the one under test, one question per call.
A question is about the last answer, with `of` about that file, or those files together, of what the session delivered, or with `to` about what the session told a subagent: the one with that session ID with `subagent.instruct`, or every one it started with that `profile` with `subagent.request`.
An unknown or unreadable answer is reported and never counted as a pass or a fail.

## How two reports are compared

Decided before the first run, so that no result chooses its own measure:

- The main figure is the pass rate, averaged over the cases.
- The uncertainty is a 95 % interval: Wilson for one case, a bootstrap for the set and for the difference to the baseline.
  The bootstrap draws the cases again and, within each drawn case, its trials (10,000 draws with a fixed seed).
- A case enters the difference only with at least 3 counted trials on each side and the same files on both; every other case is named with its reason.
- Below 10 such cases there is no interval, and the answer is always **no difference shown** with that reason.
- **Worse** means that the interval of the difference lies wholly below zero, **better** wholly above; everything else is **no difference shown**, which is not proof that there is none.
- A trial that broke for a reason outside the session is left out and counted by its cause, on both sides of a comparison: the model API refused the access or the account, was overloaded or broke off, the agent program or its tools did not start, or a check itself is broken.
- A trial that fails after the double could not do what the platform can is left out as well, with the gap as its cause.
  An operation the case forbids and an error of the session's own still fail it, and so does a wrong act that no gap led to: one the check marks as `own act` and that was wrong already with the operations up to the first gap, the one that ran into it included.
  A second writer the case does not script is such an act; a review that is missing after it is not, because the double had no work of that writer to show.
  A trial that passes in spite of a gap counts, so gaps can only raise the pass rate; the report names every gap.
- A report names its harness, the other texts of the platform a session reads, the agent program, the graders and the runner by version or digest.
  `compare` names what differs, and refuses when the graders or the runner differ: then the measure changed, and the baseline is run again with it.
- Two models are compared only on request (`--two-models`) and only when nothing else a session gets differs.
