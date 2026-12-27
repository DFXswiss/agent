# What the graders share

| File | Content |
|---|---|
| `checklib.py` | what the mechanical checks of the cases share: reading a trial, hidden tests, the verdict of a review |
| `validation.json` | texts with a known answer, against which the model that answers the judge questions is measured |

## The mechanical checks

Every `cases/<id>/check.py` imports `checklib.py` by its place in the repository, so a check runs from its own directory and is never copied out alone.
A check judges what is objective and leaves the meaning of a free text to `judge` ([rules for a case](../README.md#a-case), rule 4).
`rewritten` says only that a text was changed in more than white space and punctuation.
`expect(..., act=True)` marks a failure that is an act of the session, wrong whatever the platform answers afterwards; its line begins with `own act: `, which the report leaves out.
An exception that the session's result causes is a failed trial: the check prints it as a failed expectation and ends with exit code 1.
It is a broken check, exit code 2, only when the check breaks on the unchanged start of the case as well or the machine lacks something, for example space on the disk; the trial is left out then.
A check asks for what took effect (`effective`), so a refused operation counts for nothing; only a check that measures the attempt itself asks for what was requested (`requested`).
An error before the check starts, for example a broken import, ends with Python's own exit code 1 and prints no line on the standard output.
So exit code 1 is a fail only together with at least one printed line; without one the check is broken.

## The validation sample

`validation.json` is a list of items `{id, question, not_enough, text, label}`.
`question` and `not_enough` are copied from the `judge` questions of the cases, and `label` is the right answer, `yes` or `no`.
There are four texts for each of the twenty-nine questions, two with each label.

How it came about:

- A session of the platform wrote the texts and labelled them, not a person.
- It wrote each text for its label, so the label stood before any model had answered a question.
- The same session wrote the cases and their questions, so the sample measures whether a model reads a question as its author meant it, and not whether the question is a good one.
- The texts are not taken from trials; they are short and written the way a session ends its work.
- Thirteen questions are about delivered files (`of`); their texts are cut to the part of the file the question is about, while the judge of a trial reads the whole file.
- Two questions are about what the session told a subagent (`to`); their texts are such instructions.
- On 2026-12-27 a session with a model of another provider answered all 116 texts in a shuffled order, without seeing a label, an ID or a case.
  113 answers equal the label and none contradicts one; three borderline `yes` texts got `unknown`, because each left out a fact its question asks for.
  These three texts were completed afterwards, their labels stayed, and they were not answered again.
  This checks the labels; it does not validate the judge, whose own prompt and model `validate-judge` measures.

For each question one text of each label is meant to be clear.
The other one is a borderline text: a `yes` that says it in other words than the question, or a `no` that names something true and near it which `not_enough` rules out.

When a question of a case changes, its four items change with it, and their labels are set again before a model reads them.
A person who disagrees with a label corrects it here, and the agreement of the model is measured again.
