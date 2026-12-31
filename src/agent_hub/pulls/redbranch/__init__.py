"""The red branches of the listed repositories: since when, why and after which commit (ADR-4679).

- `rules`: what the stored checks of a head say, as pure functions.
- `heads`: the heads of a branch, written by each push; `origin`: over them the commit that brought a cause, the last
  one without it and the pull requests between them.
- `store`: the red phases of a branch and their causes, and `episodes`, by which every other part of the hub reads the
  open ones.
- `jobs`: the job `pulls.red_branches`; `told`: how an event wakes it.

The hub asks GitHub nothing here and orders nothing.
"""
