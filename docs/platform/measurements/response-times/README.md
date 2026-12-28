# Entries of `response-times.csv`

Every renewed row of [`response-times.csv`](../response-times.csv) is a line of one file here: `<time of the entry>-<mark>.csv`, without a header, with the columns `mark,measured_at,duration_ms,ignored_until,endpoint`.
Only `scripts/response_times.py` adds and removes them; nobody changes one by hand.
The list is the file with its entries, and the newest run of a row counts: `python3 scripts/response_times.py --show` prints it.
Why there is one file per entry says [ADR-3245](../../adr/3245-two-branches-never-conflict-in-a-result-list.md).
