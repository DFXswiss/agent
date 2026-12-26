<!-- when: before you change a repository: draft, branch, stacking, commits, texts, forks -->
# Pull requests

## Open the draft first

Before the first file is written, in this order:

1. `github.checkout` of the base and `github.create_branch` from its current head.
2. `github.commit` with `allow_empty: true`, then `github.push`.
3. `github.create_pull_request` with `draft: true` against the base.
4. `github.get_pull_request`: go on only when `mergeable` reads true.
   Null means that GitHub has not computed it yet, so read again; a conflict is resolved before any further work.

- The base is the repository's working branch, for example `develop`, or its default branch where it has none.
- Read `mergeable` again after every push.
- Ten minutes after the first change of a checkout, a task without a pull request is shown as "no PR" to the
  workgroup.
  Bringing files from the work VM into a checkout counts as a change, so put build output outside `repos/`.
- Your checkout has no `.git`; for real Git, fetch `github.bundle` and clone it in the work VM outside `/workspace`.

## Commits

- Every commit is signed and verified by GitHub: check `verification` in the answer of `github.push`.
  An unverified commit is a defect: name it and ask for no review of it.
- When the signature is refused, commit with the `github_identity` the refusal names.
- Write no co-author, sign-off or committer line into a message; the parameters of `github.commit` set them.

## Texts

- A pull request text and a comment show one short English summary; everything else stands inside `<details>`.
  The repository's `CONTRIBUTING.md` may ask for a title form and visible sections; a refusal names each broken rule.
- Nothing you send to GitHub names a vendor or a model of AI, or carries a "Generated with" footer.
  The one exception is a review comment (topic `reviews-by-comment`).
  File contents are not judged.
  When a path or a branch name forces such a word, name the case as a point for a person.
- A comment holds content of the pull request, never a message to a person.

## A fork

- When the account may only read the repository, branch, commit and push go to its fork by themselves.
  Keep naming the original repository.
- `repo_read_only` means that no fork can be used either: finish what needs no write, then name the missing access.

## Work on top of another pull request

Touching the same files is no reason to stack.
Stack only when your work is impossible without the unmerged code of another pull request that is free of conflicts;
otherwise do the part that does not need it, and name the other pull request as a remaining point.

- Open yours against the base all the same.
  Name the lower one under `Depends on`, with which commits are its own and the order `after <repo>#<n>`.
- Keep yours a draft without review, Ready or merge until the lower one is merged, also when a platform job asks.
  Write and push your own change, then end the turn and name the wait: nothing wakes you when the other one merges.
- After it merged, bring the base in with `github.merge_base`: take the base's side for the lower one's content and
  yours only for your own change.
  Check that the diff against the base shows only your change, and drop the `Depends on`.

## Until it is merged

- Checks: topic `ci`; tests: topic `tests`; reviews: topic `reviews`; Ready and merge: topic `merge`.
- A conflict or an outdated branch: topic `conflicts`; a new migration: topic `migrations`.
