# ADR-2784: The hub reads the lists of test runs and response times

Status: Accepted (2026-12-26), on the owner's order of 2026-12-25.
It extends [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) sections 3 and 4.
Amended by [ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) (2026-12-27): a list may have a folder of entries, which the same two queries read, and one ID stands for the file with its folder.
Amended by [ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md) (2026-12-27): the hub also reads the entries a pull request adds and refuses a test run it ignores without a running repair task or for over 3 days, unless the entry names an overrun of 100 ms and lasts at most 30 days.
Amended on 2026-12-30 ([#4536](https://github.com/DFXswiss/agent/pull/4536)): beside a list of response times with a folder of entries the same two queries read `production-values.csv`, and the one ID stands for it as well ([ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) points 3 and 6); the hub keeps nothing of that file.
Amended on 2026-12-31 ([#4819](https://github.com/DFXswiss/agent/pull/4819)): a list the hub took over is read once more as well when the rules of its reader change, not only a refused one (points 4 and 7).

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67)
- Deviates from DESIGN.md: no
- Summary: The pull reader keeps the list of the test runs and the list of the response times of every core repository in the hub, from `develop` and `staging`.
  The query of every minute asks for the identifiers of the files as well; a file is read only when its identifier changed.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Every core repository keeps one row per test run and one per endpoint in two files ([ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md), [ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md)).
  The hub knew neither, so nothing the platform shows could say what is red, due or ignored.
- The frontend reads the Agent API only, and the budget of GitHub requests is scarce ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 3).

## Decision

1. The reader reads the lists of every core repository on those of its listed branches that are `develop` or `staging`: the pull requests renew the rows on `develop`, and the release into `main` is judged on `staging`.
2. The files are `docs/test-results.csv` and `docs/response-times.csv`; the other paths of this repository stand in `PATHS` of `agent_hub/pulls/lists.py`.
   A branch without a file has no such list, which the hub keeps as a fact, not as an empty list.
   Where GitHub fails on that part of the query, the hub keeps what it knew, marks since when it fails and asks again a minute later.
3. The reconciliation query asks for the blob ID of each file on its first page.
   That adds no request.
4. The content is read only for a blob ID the hub neither holds nor refused by its own rules (point 7): one query per repository for all of its changed files, at most every 300 seconds.
   The time of a question is kept before it is sent, so neither a failed read nor a restart shortens that wait.
   Six repositories with such a branch and a list are at most 72 more requests per hour.
5. `hub.core_list` holds per file the ID GitHub named last, the ID whose rows the hub holds, an ID it refused with the reason (`unreadable`, `too_large`), and since when GitHub fails on it.
   So a reader of the tables can always say whether the rows are the current ones, and since when a newer file waits.
6. `hub.core_list_row` holds each row as the file has it.
   A row out of form, or one that stands twice, is kept as `unreadable`; a row the file no longer has is marked and kept (E-66).
   Whether a row is due, red or still ignored is judged at the time of the question.
   The hub keeps the values of these two lists and no other content of a repository, and never the file itself.
   This is an exception to [E-67](../KONZEPT.md#e-67) by the owner's decision of 2026-12-26 („mach alles vollständig!“, on the question whether the hub may store the values of exactly these two lists).
7. A file that is no text, or has another header, a row without a name or with one over 1,024 bytes, or more than 5,000 rows, is refused as a whole, and the rows of the last file stay.
   A file, refused or taken over, is read again once it changes, or once a hub runs that reads by other rules: what the hub keeps of a read file is its ID together with `READER`, the mark of these rules (`mark`).
   So every list is read once more after a release that changes them, also after a rollback and the way forward again, where a migration would not run a second time; until then it is shown as waiting, never as current.
   `READER` is the digest of the code that turns GitHub's answer into rows or refuses it, also one GitHub cut, and a test computes it from the source: a change of that code without the new value fails, and the failure names the value to set.
   The migration `20261230141308_core_list_maximum` clears the marks of the lists of response times once more, so that the lists the hub holds are read again with their maxima.
   The list of response times may have the two columns `max_ms` and `max_reason` after `ignored_until`; the hub keeps the maximum of each row and not its reason (ADR-4525).
   A row with them below a header without them is unreadable.
8. A failed read of the lists neither fails the reconciliation nor counts as a failed read of the repository, because no pull request rests on it.
   The next reconciliation names the files again.

## Consequences

- The lists in the hub follow a merge within about a minute, and within about five when a repository's lists change more often.
- A renewed row is one version in the row history; an unchanged one writes nothing.

## Alternatives considered

- **Reading on the `push` delivery**: the delivery names the changed paths only up to a bound, and a lost one would need the identifier in the reconciliation all the same.
- **Reading both files every minute**: 60 requests per hour and repository, for files that mostly did not change.
- **Keeping only counts**: a count could not link to the rows behind it, and it would age while nobody writes it.
