<!-- when: a pull request has a conflict, or its branch needs the base or a rebase -->
# Conflicts and outdated branches

- A conflict is fixed with a merge commit: `github.merge_base`, resolve, `github.commit` with `merge: true` and
  without `paths`, then push to the same branch.
  Every merge is a new head to review, so merge the base only for a conflict or when you need something from it.
- `github.merge_base` replaces the checkout of the repository.
  `workspace_dirty` means that you have uncommitted work there: commit it, or discard only what is yours and unneeded.
- A conflict without markers, and every merged file you changed on purpose, needs an entry in `decisions`.
- Resolve so that both intentions hold.
  When you are unsure, decide as in the core and record it in the pull request.
- In a conflict of the list of test runs or of response times, the newer run of each row stays.
- Never change a reference to a migration or a decision record that is on the base branch.
- `github.rebase` rewrites the branch and is only for your own branch of a fork, where that repository allows it.
  Never use it for a conflict, nor for a branch whose lower pull request was merged.
- Merge or close the pull request only when your instruction asks for it.
