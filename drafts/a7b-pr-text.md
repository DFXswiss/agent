# A7b – Home, situations, people, deploy requests, approval keys (draft; needs #2819)

EN: Home, the situations, the view by person and the deploy pages show at most ten entries of a list and read no more.
One link names the total and leads to the list's own page.
Three pages are new: a person's agents, the other organizations of a situation, and your approval keys.

DE: Start, die Situationen, die Ansicht nach Person und die Freigabeseiten zeigen höchstens zehn Einträge einer Liste und lesen nicht mehr.
Ein Link nennt die Gesamtzahl und führt zur eigenen Seite der Liste.
Drei Seiten sind neu: die Agenten einer Person, die anderen Organisationen einer Situation und deine Freigabeschlüssel.

## Production impact

(the five lines of the template; no migration, no switch, one added response field `total`)

## Depends on

- Depends on: #2819 (merge order: after #2819)

## Details

- **New pages:** `/o/:org/people/:person`, `/o/:org/situation/organizations`, `/settings/approval-keys`.
- **Hub:** `GET /v1/orgs/{org}/deploy-attention` answers `total` (`contracts/changes/LISTS-DEPLOY-ATTENTION.md`); no new statement or index.
- **The scan:** `open-a.json` goes from 42 to 34 entries.

### Decisions

1. A person's agents get a page of their own: the tasks page cannot filter the open main agents of one owner.
2. The other organizations get a page with the same `?show=` or `by=person`, so the link keeps the filter.
3. The approval keys stand at `/settings/approval-keys`: `/settings` is a landing page and `/security` is the anonymous page of the security contact.
4. The agent tree reads the ten newest agents of `GET /v1/tasks/{task}/sessions?limit=10`; an agent whose parent is not among them stands at the top with its own handle. The link leads to the task's tab "Sessions".
5. The deploy approval page shows two keys and one link: the folded rest counted as shown, and the page must keep its height.
6. The deploy approval page's card itself is not touched (#2749).

### Not part of it, and why

- The two cards of tasks on Home show ten rows, but their table still reads the 50 of `loadTasks`; the organization card reads the same way. Both wait until `loadTasks` and `loadOverview` take a limit.
- `PullLine` shows three pull requests with "Show all {n}"; the limit of its read comes with A3, which changes `loadLinks`.

### State

Written without a run: lint, types, format, tests and the measurement of the three new addresses and of the deploy route are still to do; the three new rows of `response-times.csv` stand at 0.
Run without tests: the places script (160 found, 160 listed, no silent read) and `git diff --check`.
