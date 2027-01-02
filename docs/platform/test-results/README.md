# Entries of `test-results.csv`

Every renewed row of [`test-results.csv`](../test-results.csv) is a line of one file here: `<time of the entry>-<mark>.csv`, without a header, with the columns `mark,last_run,duration_seconds,cpu_cores,result,ignored_until,test`.
The mark of each line has random characters behind it where the lines are few or long, so that git takes no entry for another one renamed; a reader passes over them.
A line that sets `ignored_until` names the task that repairs the row in its first field, `<mark> <task ID>`, or the overrun it is red for, `<mark> 106.2 ms: <statement or call>` ([ADR-3374](../adr/3374-a-new-ignore-of-a-test-row-names-its-repair-task.md)).
No run is red for a time over a bound any more ([ADR-3753](../adr/3753-software-tests-and-the-100-ms-measurement-are-separate.md)), so a new line names no overrun; an older one stays until its time.
A test marked `timing` that its run skips for that reason counts neither as missing nor as a pass.
A run that skipped all of its tests for that reason tested nothing: it is no result, and its row stays as it is.
Only `scripts/last_test_results.py` adds and removes them; nobody changes one by hand.
The list is the file with its entries, and the newest run of a row counts: `python3 scripts/last_test_results.py --show` prints it.
Why there is one file per entry says [ADR-3245](../adr/3245-two-branches-never-conflict-in-a-result-list.md).
