# Drafts of the web parts of "Lists show at most 10 entries"

Backup only; no pull request comes from this branch.
Each `<part>.patch` is a binary git diff with its draft text beside it.
Fresh branches from `develop` follow after the named merges.

Base of all: `develop` d9d13d86 merged with #2819 at 785e0f53.
Where #2888 is merged in, its conflict in `MilestonesScreen.tsx` is resolved with #2888's side and the wording of #2819 (reads on while scrolling).

| Part | Further base | Needs merged first | Scan of the places | Page addresses |
| --- | --- | --- | --- | --- |
| `a7b.patch`: home, situations, people, deploy requests | #2888 at ab06eeb1 | #2819, #2888 | 158 | 143 |
| `a3.patch`: page "Pull Requests" | #2843 at 079bfd60 | #2819, #2843 | 159 | 142 |
| `a4.patch`: repositories | #2856 at 72464b79 | #2819, #2856 | 167 | 142 |
| `a8.patch`: merge views | #2857 at 2386c482 | #2819, #2857 | 162 | 144 |
| `a9.patch`: release and deploy target views | `a8.patch` | #2819, #2857, A8 | 151 | 149 |
| `a6.patch`: situations and records of a pull request | `a7b.patch` | #2819, #2888, A7b | 154 | 145 |

#2843 at 079bfd60 merges without a conflict; the base of A3 is that merge.

## Still missing

- All: lint, types, format, tests, end-to-end runs and the measurements have not run. The rows of the new addresses in `response-times.csv` stand at 0.
- A7b: the two task cards and the organization card of Home read ten rows of every workgroup the reader can open, not ten in all.
  No hub route lists the tasks of an organization across its workgroups; `GET /v1/orgs/{org}/tasks` with `work_state`, `done_today`, `mine`, `overview`, `query` and `limit`, newest activity first, would close it.
  Their figures come from the hub's counts and none is missing. `PullLine` gets its limit with A3.
- A3: nothing beyond the runs. The organization card and the address `?done_today=1` moved to A7b.
- A4: nothing beyond the runs.
- A8: the link to the decision history names no number, because the audit answers no total.
- A9: nothing beyond the runs.
- A6: the hub parts exist but are not merged (#2836, #2843, draft `lists-ten-entries-hub-last-draft`), and the web client does not use them yet. The list stands in `a6-pr-text.md`.

## When a second part merges

- Every part changes the count of `SPA_ROUTES` in `tests/platform/hub/core/test_static_headers.py`. A3 and A4 both say 142, so git merges them without a conflict and the count is then wrong: count again after every merge.
- A6 and A9 add entries at the same places in thirteen files; both sides stay.
- A3 applies on A7b with one conflict, the count of `SPA_ROUTES`; the scan then finds 150 places and 150 are listed.
- A3 and A6 may conflict in `web/tests/scripts/ten-entries/open-a.json`; an entry stays only when both sides have it.
