# PR-LINK-FORK – a pull request from a fork says at once what will not run for it

The hub starts no light checks for a pull request whose branch is in a fork, its heavy runs need green light checks, and the hub does not merge it.
Before this change a task learned of it only by waiting.
A task's branch now lies in the repository itself whenever an account of the task may write it (decisions/HOT-33.md, addendum of 2026-12-31); this contract is about the rest, where only a fork is left.

## Results of the operations

- `github.create_branch` and `github.create_pull_request` carry `fork_notice` beside `fork`: what will not run for the branch and what helps, at most 1024 characters.
- Both are absent when the branch is in the repository.
- A guest without the change `HOT-33-fork-notice` gets the result without `fork_notice`, as before.

## Rows of the linked pull requests

- `pr_link_row` (`GET /v1/workgroups/{wg}/pr-links`) and the read of one link carry `fork: true` for a pull request that is open and whose branch is in a fork of a repository the platform coordinates.
- Every other row has no `fork`, as every row of an older hub.
- The job `contexts.link_states` works it out from the facts of the hub's reader and stores it in `hub.pr_link_state.shown`; a request only reads the stored row.
- The web shows it on the row of the pull request, so also on the page of its task.

## Live frame

- `pr_watch` carries `fork: true` once, from the pass of `contexts.link_states` that stored it first, or from the next one after a request that did or a pass that failed before it sent the frame; the hub wakes that pass as soon as its reader built the facts of a pull request from a fork.
- Every other `pr_watch` frame has no `fork`, and a client then keeps what it knows of the link.

There is no migration and no feature switch.
