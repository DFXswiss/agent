# ADR-3037: The platform merges the generated lists by their rows

Status: Accepted (2026-12-26), on the owner's order of that day.
It amends [ADR-084](084-fix-conflicts-by-merge-commit.md) section 4 and [ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md) point 7.
Since [ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) (2026-12-27) a renewed row of this repository is a file of its own, so no such conflict arises here between newer branches.

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: A conflict in the list of the test runs or of the response times is merged row by row by `github.merge_base` and `github.rebase`, with the rule of the scripts of the lists.
  The platform knows such a list by its header, in every repository, so no repository defines anything.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Pull requests renew rows of the two lists all the time, so taking the base in conflicts there although nothing is to decide.
- A session then ran the script of the list by hand, one more step in which a wrong side could be kept.
- The owner ordered one central rule for the reviews of a new head, for every repository the platform works with and without a definition per repository.
- The table the owner agreed to with it says for a conflict only in the list of test results: the platform resolves it itself, and the reviews stay valid.

## Decision

1. `github.merge_base` and `github.rebase` merge a generated list by its rows when its lines conflict (`agent_runner.github.merge_lists`).
   The file is then no conflict: the merge holds the merged list, and only other conflicts are left to the session.
2. The rule for the list of the test runs is the one of `--resolve` of its script ([ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md) point 7), and `ignored_until` follows the row.
   A row keeps the run of the side that changed it since the common ancestor, also when that side set it back to an older run, such as the revert of a pull request with its row.
   When both sides changed it, or the ancestor is not known, the newer run stays.
   A run with a time in the future that did not fail gives way to a real run of the other side, whichever side it is.
3. In the list of the response times a row keeps the measurement of the side that measured it.
   When both sides measured the same endpoint, the conflict stays one for the session.
   A value measured in production goes before a newer one of a test (`CONTRIBUTING.md`, "Every hub call within its maximum"), and no row says where it was measured.
4. A test holds the platform and both scripts to the same result.
5. The kinds of lists stand in one place, `FORMS` of that module, each by its header.
   They hold for every repository and every path, without a file, a setting or a switch in a repository; a new repository has them by itself.
   The list of response times may have the columns `max_ms` and `max_reason` after `ignored_until`: the side that changed them stays, the lower maximum when both did, and a row without one gets the default (ADR-4525).
   A row with them below a header without them leaves the conflict to the session.
6. A row one side removed and the other left as it was is gone.
7. Everything the rows do not decide stays a conflict for the session: another header, a value of another form, a name twice, or a row one side removed and the other renewed.
   So does a list to which both sides gave another file mode; a mode only one side changed is kept.
8. Whether the reviews stay valid at the new head is decided by the comparison of the heads alone, not by this merge.
9. The commit of the merge stays the session's own ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) D-4: the hub detects and instructs).
   When only lists conflicted, nothing is left to resolve or to test: the session commits the prepared merge and pushes it.

## Consequences

- The scripts keep `--resolve` for a merge made with `git` and for the conflicts this merge leaves.
- A change of the rule is made in the script and in the module together; the test fails otherwise.

## Alternatives considered

- **The hub writes the merge commit itself**: it would give the hub a write access to the branches of tasks that ADR-1316 D-4 rules out, to save one short turn of the session.
- **A path per repository**: a definition per repository, which the owner ruled out.
- **The merge driver of git (`.gitattributes`)**: also one entry per repository, and the platform merges without `git`.
- **Merging every such list by rows, also without a conflict**: it would rewrite a file whose lines merge cleanly.
