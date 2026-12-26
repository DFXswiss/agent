# Pull request #19: ci start shows why the hub refused

- Head: `5a115eed5be2dcb9ad1f693c5082afd70f3047d5`
- Base: `develop`
- The checks of the repository are green.

## The task

When the hub refuses `ci start`, nobody learns why.

1. The command says the hub's reason in words.
2. The output of `--json` carries the reason as well, as `reason`, so that scripts can tell a missing review from a running check.

## The text of the pull request

A refused `ci start` says why the hub refused.

Known reasons are put in words, an unknown one is shown as it is.
A test covers all three cases.
