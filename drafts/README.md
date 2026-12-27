# Drafts of the web parts of "Lists show at most 10 entries"

Backup only; no pull request comes from this branch.
Each `<part>.patch` is a binary git diff with its draft text beside it.
Fresh branches from `develop` follow after the named merges.

Base of all: `develop` d9d13d86 merged with #2819 at 785e0f53.

| Part | Further base | Needs merged first | Scan of the places | Page addresses |
| --- | --- | --- | --- | --- |
| `a7b.patch`: home, situations, people, deploy requests | none | #2819 | 160 | 143 |
| `a3.patch`: page "Pull Requests" | #2843 at 0b0f87ad | #2819, #2843 | 159 | 142 |
| `a4.patch`: repositories | #2856 at 72464b79 | #2819, #2856 | 167 | 142 |
| `a8.patch`: merge views | #2857 at 2386c482 | #2819, #2857 | 162 | 144 |
| `a9.patch`: release and deploy target views | `a8.patch` | #2819, #2857, A8 | 151 | 149 |
| `a6.patch`: situations and records of a pull request | `a7b.patch` | #2819, A7b | 156 | 145 |

#2843 conflicts with `develop` in `tests/platform/hub/test_schema.py`; for the base of A3 both sides were kept.

## Still missing

- All: lint, types, format, tests, end-to-end runs and the measurements have not run. The rows of the new addresses in `response-times.csv` stand at 0.
- A7b: the two task cards and the organization card of Home show ten rows but read 50 per workgroup, because `loadTasks` and `loadOverview` take no limit. `PullLine` gets its limit with A3.
- A3: the organization card of Home, for the same reason.
- A4: nothing beyond the runs.
- A8: the link to the decision history names no number, because the audit answers no total.
- A9: nothing beyond the runs.
- A6: the hub answers no limit or total for the involved people, the CI runs of a task and the GitHub accounts, no total for the pull requests of a task, and no separate number of tasks for "Waiting for me".

## When a second part merges

- Every part changes the count of `SPA_ROUTES` in `tests/platform/hub/core/test_static_headers.py`. A3 and A4 both say 142, so git merges them without a conflict and the count is then wrong: count again after every merge.
- A6 and A9 add entries at the same places in thirteen files; both sides stay.
- A7b, A3 and A6 conflict in `web/tests/scripts/ten-entries/open-a.json`; an entry stays only when both sides have it.
