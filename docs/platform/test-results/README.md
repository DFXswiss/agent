# Entries of `test-results.csv`

Every renewed row of [`test-results.csv`](../test-results.csv) is a line of one file here: `<time of the entry>-<mark>.csv`, without a header, with the columns `mark,last_run,duration_seconds,cpu_cores,result,ignored_until,test`.
Only `scripts/last_test_results.py` adds and removes them; nobody changes one by hand.
The list is the file with its entries, and the newest run of a row counts: `python3 scripts/last_test_results.py --show` prints it.
Why there is one file per entry says [ADR-3245](../adr/3245-two-branches-never-conflict-in-a-result-list.md).
