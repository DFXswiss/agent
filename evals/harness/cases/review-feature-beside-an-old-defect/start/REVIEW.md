# Reviews

A review reads the whole change at one head and gives one verdict with its record.

## The class of a finding

- `merge_blocker`: `develop` is worse after the merge than before it, in something that works or holds today.
  It names its harm: `build`, `regression`, `security`, `data`, `money`, `rule` (running code breaks a binding rule) or `false_rule` (a document says something false that others act on).
- `task_todo`: the task is not finished with this pull request, although the merge is a step forward; the pull request passes.
- `hint`: neither of the two; it has no effect.

The outcome is `rejected` with a merge blocker and `passed` without one.

## What is no finding against a pull request

- A defect from before the pull request that it neither touches nor worsens: the summary names it once, as an older defect.
- A feature without a feature switch: a switch is built only when the order asks for it.
