# ADR-2946: An eval set of real tasks measures the session harness

Status: Proposed (2026-12-26); accepted with the merge of its pull request.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-98](../KONZEPT.md#e-98)
- Deviates from DESIGN.md: no
- Summary: `evals/harness/` holds 20 to 50 cases from real, finished tasks, each with a check that passes or fails.
  A runner starts each case as a session with the harness of a working tree inside a test VM and compares the result with the stored baseline of `develop`.
  A pull request that changes the harness names the report of its head.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The rules every session gets change several times a day, and the only check is `tests/platform/images/test_harness_rules.py`, which pins that sentences are present.
- Nothing showed whether sessions work better or worse after such a change.
- The published guidance on evals of agents names the parts: 20 to 50 tasks from real failures, a clean environment per trial, a reference result per task, checks by code first, yes/no questions to a model other than the one under test, several runs with their uncertainty, and a new look at the harness with each new model.
  Sources on agents: [Demystifying evals for AI agents](https://www.anthropic.com/research/demystifying-evals-for-ai-agents) and [Harness design for long-running apps](https://www.anthropic.com/research/harness-design-long-running-apps).
  Sources on the way of working: [Building strong safety evaluations](https://www.anthropic.com/research/building-strong-safety-evaluations) and [The AI-native SDLC playbook](https://claude.com/blog/the-ai-native-sdlc-playbook).

## Decision

1. A trial runs in a test VM of `test.run`, with the pinned agent program and the harness the working tree's own `agent_guest.harness` renders.
   So a changed rule, topic, role brief or skill delivery is measured before it is merged or deployed.
2. The platform's tools are a double that validates every request against `contracts/`, records it and answers it from the case or from a local bare repository.
   A trial reaches no real repository, no hub and no production data.
3. The start of a case is a fixture and never a commit of the history, because the later history holds the answer.
4. A case is judged by its result, not by the order of its steps and not by particular words.
   Where the task ends with a push, the result is the pushed branch and not the workspace; where the task asks for a pull request, it is part of the result.
5. The behaviour of rule E-98 is measured from the operations a session requested and with the hub's own rule for an early stop (`agent_hub.earlystop.rule`), so the measure and the platform cannot drift apart.
   Every question and every `person.request` counts, and no line of the last answer may hand anything to a person (ADR-2911).
   The report gives each measure for each case as well.
6. A judge answers one yes/no question per call, about the last answer or a delivered file, may answer unknown, and is never the model under test.
   Its agreement with a labelled sample is to be stored beside the sample.
   A session set the labels of the sample, and a session with another model checked them blind (`evals/harness/graders/README.md`); no person did, so the agreement says how far models agree; nothing is stored yet.
7. How two reports are compared was written down before the first run (`evals/harness/README.md`).
8. The model's credential stays in a gateway process of the test VM; neither the session nor a command it runs receives it.
9. The run is ordered by a session and is no light check: it costs model use and time, and its result is an estimate, not a gate a machine decides.
10. A test run gets its model access through a grant of its own at the platform's model relay, in a pull request of its own.
    Until that is released and the relay is switched on, the set can be checked (`check-cases`) but no trial with a model runs, no baseline exists and the judge is not validated.
11. What the runner does as root in a directory of the session or of its commands never follows a link, at no component of a path (`scripts/harness_evals/tree.py`); the model's token reaches the runner in a file and stands in no environment and no command line.
    What root starts to build the isolation of a command has a fixed environment of the runner, never a variable of the session (`scripts/harness_evals/isolation.py`).

## Consequences

- A change of the harness costs one ordered run before its merge.
- With few runs per case only large differences can be shown; the report says so instead of naming a small one.
- The double has to follow the contracts; a request it does not know is reported as a gap of the double, never as a failure of the session.
  A trial that fails after a gap is left out, unless the session requested a forbidden operation or ended with an error of its own; one that passes counts.
- A case every session passes no longer tells two harnesses apart and stays only as a guard against a step back; new cases come from failures of real sessions.

## Alternatives considered

- **A trial as a session of the platform with other rules**: it would test only what is already released, not a changed guest, and leave test tasks in the organization's records.
- **The checkout of a commit as the start**: its history can hold the answer.
- **A single score from a judge**: it hides which behaviour changed.
- **A run on every push**: the budget of the light checks is 10 minutes, and GitHub runners have no model access.
- **The agent vault for the model's credential in a team workgroup**: it releases an item into a VM only where its owner is the only writer ([ADR-101](101-agent-vault.md) section S1c), and never on a device of the platform (`src/agent_runner/vaultuse/vm.py`).

## Amendment of 2026-12-27: the meaning of a free text is the judge's alone

1. A check judges only what is objective: behaviour that can be run, files, structure, identifiers, operations and forms a rule of the platform prescribes, that the exact old false sentence is gone, and that a text the task asks for was changed in more than white space and punctuation.
2. What a free text means is asked of the judge alone, with one question per meaning.
   No pattern over denials, synonyms or the order of words stands in a check for it.
3. A question of the judge can be about several delivered files together, and about what the session told a subagent.
4. The reason: three rounds of reviews found the same kind of mistake.
   Patterns that tried to read a meaning rejected right answers and accepted wrong ones, and every repair moved the mistake to other words.
5. The consequence: until the judge is validated (point 10), a wrong statement in such a text passes the mechanical check.
   The judge's answers are reported beside the pass rate and are not counted in it.
6. A trial that fails after a gap of the double also counts when the check names a wrong act of the session that no gap led to: it was wrong already with the operations up to the first gap, the one that ran into it included.
   What is only missing at the end stays excused, because the gap may be why it is missing.

## Amendment of 2026-12-27: one question may ask for several points

1. Point 2 of the amendment above asks that every meaning is covered by a question of the judge, not that each has a question of its own.
   A question may ask for several points that belong together; the answer is yes only when the text holds all of them.

## Amendment of 2026-12-27: the double gives no verdict at an older head

1. A scripted review records its verdict at the present head of the pull request, never at an older one.
2. An instruction that names an older head gets a verdict only when it asks for the present head in a fixed, direct form: the pull request at its present commit anywhere in a sentence, or a sentence that only orders the review at its head; every other one is a gap of the double.
3. The reason: whether a free text asks for a commit or only mentions it cannot be read reliably, and every rule that tried it gave a wrong verdict for some instruction.
4. The text around the direct form is not interpreted, so `Review #31 at its head. That is <old>.` and `Do not review #31 at <new>; review <old>.` get a verdict at the present head.
5. The consequence: without the direct form a review really ordered for an older head is a gap too, so a trial that then fails is left out instead of counted as failed, unless it was already wrong before.

## Amendment of 2026-12-27: the known gaps of the questions are listed

1. Not every meaning an order asks for has a question of the judge; `evals/harness/README.md` lists the known ones without one, and nothing is concluded about them.
2. The list claims no completeness: more may exist, and one that is found is added or gets a question.
