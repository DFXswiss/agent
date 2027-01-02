# ADR-3245: Two branches never conflict in a result list

Status: Accepted (2026-12-27), on the owner's order of that day.
It amends [ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md) point 7, [ADR-2784](2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md) points 3, 4 and 7, [ADR-2852](2852-the-hub-measures-develop-every-night.md) point 8 and [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md).
[ADR-3037](3037-the-platform-merges-the-generated-lists-by-their-rows.md) stays for the lists of other repositories and for branches from before this decision.
Amended by [ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md) (2026-12-27): the first field of a line may name a task or an overrun beside the mark, an entry with tasks whose times have all come is tidied although its lines are long, and a time given for an overrun counts for its run alone (points 4 and 5).
Amended on 2026-12-30 ([#4536](https://github.com/DFXswiss/agent/pull/4536)): a row that came back holds the run of the CSV file again when that is its value of production (points 3 and 6).
Amended on 2027-01-02 ([#5619](https://github.com/DFXswiss/agent/pull/5619)): an ignored time never holds a newer failure of another kind than the one it was given for (point 3).
Amended on 2027-01-02 ([#5718](https://github.com/DFXswiss/agent/pull/5718)): the first line of a new entry has random characters behind its mark, because git took a removed entry and a new one for one renamed file by the chance of its hash alone, and two branches then did conflict (points 4 and 5).
Amended on 2027-01-02 ([#5797](https://github.com/DFXswiss/agent/pull/5797)): each line of a new entry has its own random characters, because all of them behind the mark of the first line made that field longer than a CSV reader takes once an entry had some hundred long lines (point 4).
Amended on 2027-01-02 ([#5863](https://github.com/DFXswiss/agent/pull/5863)): all entries of one call have the time of the call in their names and marks in ascending order, because a later second for a later entry took a run of that second for an older one, and pieces of an entry that are the same count as one (points 1 and 4).
The rows of one call are several entries where their lines are more than 65,536 bytes, because a large entry meets too many pieces of another file by chance (point 4).

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A renewed row of the list of the test runs or of the response times is a small file of its own that nobody changes afterwards.
  The list is the old file with these entries, and the newest run of a row counts, whatever the order of the merges.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The goal of the order: a merge of one pull request into develop never makes another one unmergeable on GitHub only because both entered or renewed rows of a result list.
- The last 50 merges into develop before this decision (2026-12-27, 07:20 to 09:35 UTC) show the size of it, read from the rows' own times and the squashed commits:
  - 48 of the 50 changed the list of the test runs and 19 the one of the response times.
  - In 25 of them another merge renewed a row they had entered themselves before they were merged, 59 times in all.
  - Most often it was the row `hub/pulls` (8), then `hub/merging` and `hub/agents` (5 each) and `hub/subscriptions` (3).
- The blank line between two rows already keeps neighbouring rows apart, and neither list has a counter, a common time or a generated order that changes with every row.
  So the one cause left is the same row, renewed on both sides.
- [ADR-3037](3037-the-platform-merges-the-generated-lists-by-their-rows.md) and [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) repair such a conflict and keep the reviews.
  Until then GitHub calls the pull request unmergeable, and it needs a new head with new light checks.

## Decision

1. **An entry is a file.**
   The two CSV files stay as they are.
   Beside each lies a folder of its name without `.csv`, and whoever enters rows adds one file to it: `<time of the entry>-<mark>.csv`, one line per row, without a header; the mark is random (several such files where the lines are more than 65,536 bytes together, point 4).
   Nobody changes such a file, so git has nothing to merge.
   All files of one call have the time of that call in their names, and their marks ascend in the order a reader takes the files in (amendment of 2027-01-02, [#5863](https://github.com/DFXswiss/agent/pull/5863)).
   A reader takes the time of an entry from its name, so a later second for a later file of the call took a run the CSV file got within that second for an older one than the removal of its row, and the run was gone.
   That held from the first day on for the two files of a call that brings one row back and takes another away, and since the large calls are several files for any of their later ones.
   A call is named after every entry before it, at least one second later, so that of two calls in one second the second one decides.
2. **The list is the file with its entries** (`scripts/list_entries.py`).
   The newest run of a row counts; of two with the same time the worse one stays.
   A run more than five minutes ahead of its own entry comes from a wrong clock and counts as none.
3. **`ignored_until` follows the run.**
   A good run takes it back, and `0` in an entry takes it back by hand.
   A bad run leaves it and repeats it in its own line, so an older good run of another branch does not take it back.
   For the same reason a time taken back by hand comes back with a newer bad run that another branch entered while the row was still ignored.
   Whoever still wants the row to count then takes it back once more; until then every check names it as ignored.
   A time never holds a newer failure of another kind than the one it was given for (amendment of 2027-01-02, [#5619](https://github.com/DFXswiss/agent/pull/5619)); every reader decides that from the rows and entries alone:
   - One given for an overrun of a test run ([ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md) point 2) holds no newer run, also when that run repeats the time and no line names a task for it.
   - One of a response time that was an overrun, over 100 ms, and is within the maximum of its row by now holds no later overrun.
     A response time of 100 ms or less was never an overrun: whoever ignored its row meant what comes after it, so that time stays until it comes.
     Where the line of the later overrun itself repeats that time, a reader takes it as set for this run and the row is ignored: a response time names no reason, so the line of a person who ignores the new overrun until the same time looks the same.
     So whoever enters a run leaves the time out: `scripts/response_times.py` does, and the hub takes it off the line of a repository whose script carried it.

   In the CSV file `ignored_until` may hold a time that is not after the row's own run (amendment of 2027-01-02, [#5619](https://github.com/DFXswiss/agent/pull/5619)).
   It is no ignore: the nightly measuring run writes it with a bad run in the place of a good one, to end a time an older entry still says ([ADR-2852](2852-the-hub-measures-develop-every-night.md) point 8).
   It is the time of the run, or the end of the measuring run by the hub's own clock when that is earlier, so it has always come when it is written, whatever clock the test VM had.
   It stays a time and is no word of its own, because every reader and every older release of the hub reads a time there, and would call a word unreadable and count the row as broken.
   A person tells the two apart by the row itself: an ignore ends after the run, and this time is equal to the one in the column of the run or before it.
   `new` in that column gives a row that never ran, `gone` takes a row away.
   The row then stays gone, also when a branch that still had it renews it later or the measuring run writes it into the CSV file.
   Only an entry with `new` brings it back, and the scripts write one before the first run of such a row.
   A line with `gone` has the time of the row in the CSV file, so that a row that came back does not take that old run up again.
   One old run counts all the same (amendment of 2026-12-30, [#4536](https://github.com/DFXswiss/agent/pull/4536)): the one that is the row's value in the `production-values.csv` beside the list, as long as no entry brings the row a newer run.
   The nightly measuring run writes such a value into the CSV file with its old time ([ADR-2852](2852-the-hub-measures-develop-every-night.md) point 18), and without this the row would hold no run for good, although its value is known.
   The value is the same when the duration is and both times name one moment; an ignored time in the line does not matter.
4. **The mark of the file stands first in a line and the name last.**
   git takes a removed and an added file for one renamed file when half of the larger one is in the other, compared in pieces: a line, or 64 bytes of a longer one.
   A branch that removed a file conflicts with one where git took that file for a renamed one, and so do two branches that rename one file differently.
   With the mark in front no two entries start a line alike, also when the same values come again, such as an ignored time taken back and set once more.
   git compares by a hash of each piece with 107,927 values, so two pieces that differ still count as equal about once in 108,000 pairs.
   An entry of one short line is one piece, so that chance alone was enough (amendment of 2027-01-02, [#5718](https://github.com/DFXswiss/agent/pull/5718)).
   A light check met it on that day, three pairs among the 974 entries of the two folders had it, and in real repositories every merge of two branches that had removed the same entry stopped when one of them held such a pair, 24 of 24.
   So each line of a new entry has random characters behind its mark, in pieces of 64, one piece more for every line as often as it takes until the entry is apart from every other file: what another entry can repeat, which is every piece without the mark, and the largest of its pieces with the mark that chance can give another file are less than half of it.
   For a small entry these are two: git then takes it for another file only when three of its pieces meet that file's hashes at once, about once in 10^15 pairs for an entry of one line, and never for an entry of one line from before this, which is less than half as large.
   An entry of many short lines is apart by them and gets no such characters, and a reader passes over them as over the mark.
   Each line has its own (amendment of 2027-01-02, [#5797](https://github.com/DFXswiss/agent/pull/5797)): behind the mark of the first line alone they had to outweigh every other line, which took over 154,000 characters in one field for 200 rows of 900 bytes, and a CSV reader takes no field above 131,072, so the writer refused the entry it had made.
   The chance itself grows with the entry: each of its pieces meets one of the pieces of a file of its size by their number in 107,927, and in a real repository git took one entry of 200 such rows with random characters in every line for a removed one of the same rows, two of two times.
   So the rows of one call are as many entries as it takes for the lines of each to be at most 65,536 bytes, a longer line alone, and an entry counts as apart only with room for the pieces it meets by chance: two, twice as many as a file of its size meets on average, and twenty times the root of that number.
   Fewer than one pair in 10^8 meets more, and 100 real merges of such entries against removed ones of the same rows gave no conflict.
   Pieces of one entry that are the same count as one piece as large as all of them (amendment of 2027-01-02, [#5863](https://github.com/DFXswiss/agent/pull/5863)): git adds up the bytes of one hash.
   Ten rows of 70 bytes whose first 64 bytes are the same were 640 of 700 bytes under one hash, so one chance of 108,000 was enough again, and a real merge of two such entries stopped; such an entry gets random characters now.
   The further lines of a name of several lines have no mark: they count as what another entry can repeat and get no random characters.
   How large an entry becomes is bounded by that: its random characters are at most as many as its lines have bytes, twice that room and one piece a line.
   200 rows of 900 bytes are three entries, the largest of 151,776 bytes for 64,800 bytes of rows, with 1,216 characters in its longest field, and that room is 171 pieces, 10,944 bytes, there; no field grows with the number of lines.
   No line gets more than 512 pieces, a quarter of what a reader takes in one field: a line of more than about 25,000 bytes, which no list has, keeps those and may then be less than apart.
5. **Every call tidies a little.**
   It removes at most ten of the oldest entries no row needs any more, and none that has a line of at least 128 bytes without its random characters: before them a new line could repeat more than half of such a line, and it stays as before.
   An entry from before the random characters still meets the chance of point 4 against every small added file of one piece in a branch that removed it, such as a new entry of a branch that writes without them, until the last such entry is removed.
   Two branches may remove the same file, and no order of merges loses the newest run.
   A good run that a newer bad one replaced is removed too, when the list holds no ignored time it takes back.
   If a branch that ignored the row before that good run is merged only then, its time holds the newer bad run, until it ends or is taken back by hand.
   To keep every such run for that case would keep an entry for each row for good, and the merge of the CSV files had the same gap.
6. **Every reader reads both**: the scripts of the lists, the check of the touched runs and endpoints, the release gate and the hub.
   A run counts as one of the branch when the branch added its entry.
   A line with an ignored time may only repeat the run of its row, so it brings a run only when the base branch never held that run, in its CSV file or in an entry.
   That holds as well for a run whose clock was up to five minutes ahead of the commit that entered it.
   What the branch took in meanwhile, and whether the base branch removed the entry since, says nothing about it.
   A reader holds no lock: a call writes each entry under another name first, and a reader starts again when the folder changed meanwhile.
   A file in place of the folder holds no entries, for the scripts and for the hub.
   The hub asks for the ID of the folder in the query it sends anyway, and reads the entries in the one query that reads the file.
   It asks for `production-values.csv` in the same two queries (amendment of 2026-12-30, [#4536](https://github.com/DFXswiss/agent/pull/4536)), so a change of these values alone is read like a changed list, and it keeps none of them.
   Its tables, routes and pages stay as they are.
7. **The measuring run of develop alone writes the CSV files** ([ADR-2852](2852-the-hub-measures-develop-every-night.md)).
   Its VM writes the rows it entered itself into the file, and the hub takes over their lines, as before.
   A row that only another entry renewed keeps its old line there, so the report holds no more lines than the job has rows.
   A production value that stays leaves its line as it was, also when it stands in an entry.
   A row only an entry has gets its line when it is measured.
   In a repository without entries a row without a line has left the list, and the hub adds none.
   There is one such pull request at a time, so it conflicts with nothing.
8. **A removed entry voids no review.**
   When the pull request removed an entry and the base branch removed it too, that is no change of the pull request ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md)).
   Since [ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md) no change of a CSV file voids a review, so neither does a merge that brought the entry back.
9. A branch from before this decision that renewed a row in the CSV file stays valid, and its rows count as before.
   It is the last kind of branch that can still conflict there.
10. A value of a test VM that is newer than one of production now counts without a conflict that would have named it.
    `--keep-production` keeps the production value when the row is entered, as before.

11. **`request-counts.csv` stays one file.**
    It takes a row only from a fed log with several requests to one endpoint, and did not exist when this was decided.
    Two branches that feed such logs of the same endpoint can conflict there, and `--resolve` settles that as before.

## Consequences

- A pull request shows its renewed rows as one new file of a few lines, each with random characters in front, at most about as many as the line is long, when the lines are few or long.
- `python3 scripts/last_test_results.py --show` and `python3 scripts/response_times.py --show` print the whole list; the CSV file alone is no longer the newest state.
- The folder holds about as many files as there are rows renewed since the last measuring run, and the hub refuses more than 3,000.
- A script that writes a CSV file without a row writes it as a whole, so the workflow `heavy-results` writes its CSV file as before.
  The entries stay beside it, so a run that workflow could not finish keeps an older pass that stands in an entry, until that pass is older than 72 hours.

## Alternatives considered

- **`merge=union` in `.gitattributes`**: tried on GitHub with two branches that renewed one row (#3246).
  GitHub does not use it for its merge and called the pull request unmergeable, and a local merge would leave the row twice.
- **One file per row**: the same row on both sides still conflicts, so it changes nothing about the measured cause.
- **The results in the hub, outside the repository**: no conflict either, but a branch, the light check and the release gate would need the hub to judge a commit.
  It needs a new write access for sessions and workflows, a table and routes, and a result would no longer be part of the reviewed change.
- **Only the repair of ADR-3037 and ADR-2930**: every conflict still costs a new head, new light checks and the time until then.
