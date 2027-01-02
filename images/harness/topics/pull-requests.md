<!-- when: before you change a repository or seek the cause of a red run: draft, stacking, commits, texts, forks -->
<!-- for: op:github.push -->
# Pull requests

## Open the draft first

In this order, before you write the first file, and in DFXswiss/agent also before you only run a test run, look for the
cause of a red one or enter a result row (the run, the cause, the repair and the row all belong to that pull request):

1. `github.checkout` of the base and `github.create_branch` from its current head.
2. `github.commit` with `allow_empty: true`, then `github.push`.
3. `github.create_pull_request` with `draft: true` against the base.
4. `github.get_pull_request`: go on only when `mergeable` reads true.
   Null means that GitHub has not computed it yet, so read again; a conflict is resolved before any further work.

- The base is the repository's working branch, for example `develop`, or its default branch where it has none.
- Read `mergeable` again after every push.
- A change of rules documents (`rules/`, root `CONTRIBUTING.md`, `REVIEW.md`, `AGENTS.md`) is a pull request of its own,
  never mixed with other files.
- Ten minutes after the first change of a checkout, a task without a pull request is shown as "no PR" to the
  workgroup.
  Bringing files from the work VM into a checkout counts as a change.
- Your checkout has no `.git`; for real Git, fetch `github.bundle` and clone it in the work VM outside `/workspace`.

## Commits

- Every commit is signed and verified by GitHub: check `verification` in the answer of `github.push`.
  An unverified commit is a defect: name it and ask for no review of it.
- When the signature is refused, commit with the `github_identity` the refusal names.
- Write no co-author, sign-off or committer line into a message; the parameters of `github.commit` set them.

## Texts

- Read the entry of `github.comment` before you write a title, a text or a comment: it holds their form
  and the rule on names of AI, which holds for commit messages and labels as well.
  A refusal names each broken rule.
- When another pull request has to be merged before yours, write `after #12` into the line `Merge order` of
  `Depends on / conflicts with`: the hub holds yours by that line alone and reads no sentence elsewhere in the text.
  One of another repository (`after example-org/example-repo#12`) holds nothing in a core repository.

## A fork

- When the account may only read the repository, the platform writes with another account of the task that may write
  it, and only without one branch, commit and push go to a fork.
  Keep naming the original repository.
- An answer with `fork_notice` means a fork: no light check starts there and the hub does not merge it.
  Do not wait for the checks; say in your answer what the notice names.
- `repo_read_only` with a `github_identity` in its message: request the operation again with that identity.
  Without one no fork can be used either: finish what needs no write, then say in your answer what you did not do
  and why.

## Work on top of another pull request

Touching the same files is no reason to stack.
Stack only when your work is impossible without the unmerged code of another pull request whose `mergeable` you just
read as true; otherwise do only the part that does not need it, and name what must be merged or free of conflicts first.

- Open yours against the base all the same.
  Name the lower one under `Depends on`, with which commits are its own and the order `after <repo>#<n>`.
- Keep yours a draft until the lower one is merged and your branch is brought over.
  What it may not get before, and what you answer a platform job that asks for it, says the topic `reviews`.
- Write and push your own change, then end the turn and say what it waits for: nothing wakes you.
- After it merged, also squashed, bring the base in with `github.merge_base`, never with a rebase: take the base's
  side for the lower one's content and yours only for your own change.
  Check that the diff against the base shows only your change, and drop the `Depends on`.

## Until it is merged

- Checks: topic `ci`; tests: topic `tests`; reviews: topic `reviews`; Ready and merge: topic `merge`.
- A conflict or an outdated branch: entry of `github.merge_base`.
- A new migration: topic `migrations`.
<!-- for end -->
