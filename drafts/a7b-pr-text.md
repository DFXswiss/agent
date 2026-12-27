# A7b – Home, situations, people, deploy requests (draft; needs #2819, #2888 and #2831)

EN: Home, the situations, the view by person and the deploy pages show at most ten entries of a list and read no more.
One link names the total and leads to the list's own page.
Two pages are new: a person's agents and the other organizations of a situation.
The tasks page can list the tasks finished today by its address.

DE: Start, die Situationen, die Ansicht nach Person und die Freigabeseiten zeigen höchstens zehn Einträge einer Liste und lesen nicht mehr.
Ein Link nennt die Gesamtzahl und führt zur eigenen Seite der Liste.
Zwei Seiten sind neu: die Agenten einer Person und die anderen Organisationen einer Situation.
Die Aufgabenseite kann über ihre Adresse die heute fertigen Aufgaben zeigen.

## Production impact

(the five lines of the template; no migration, no switch, no changed answer of the hub)

## Depends on

- Depends on: #2819 for the shared parts and the scan, #2888 for the limit of `loadTasks` and `loadOverview`, #2831 for the task list of an organization in one read and the total of the open deploy requests (merge order: after all three)

## Details

- **New pages:** `/o/:org/people/:person`, `/o/:org/situation/organizations`.
- **Hub:** no change of its own. The total of `GET /v1/orgs/{org}/deploy-attention` comes with #2831.
- **Task cards of Home:** "Waiting for you", "My tasks" and the organization card read the ten newest tasks of the organization in one request (`GET /v1/orgs/{org}/tasks`, #2831), no longer ten of every workgroup. Their figures come from the hub's counts.
- **Organization card:** ten rows and one link with the hub's number to `/o/:org/tasks?work_state=<state>`, for "Finished today" to `?done_today=1`. The table's form `byHand` has no caller left and is removed.
- **The scan:** `open-a.json` goes from 41 to 33 entries, `open-b.json` from 60 to 59.

### Decisions

1. A person's agents get a page of their own: the tasks page cannot filter the open main agents of one owner.
2. The other organizations get a page with the same `?show=` or `by=person`, so the link keeps the filter.
3. The approval keys keep the page `develop` gave them (`/o/:org/w/:wg/pulls/release-keys`, ADR-1821), so this change adds none of its own.
4. The agent tree reads the ten newest agents of `GET /v1/tasks/{task}/sessions?limit=10`; an agent whose parent is not among them stands at the top with its own handle. The link leads to the task's tab "Sessions".
5. The deploy approval page shows two keys and one link: the folded rest counted as shown, and the page must keep its height.
6. The deploy approval page's card itself is not touched (#2749).
7. `/o/:org/tasks?done_today=1` lists the tasks the tile "Finished today" counts, in the hub's UTC day. The page names the filter in words with what clears it; its counters leave it out.

### Not part of it, and why

- `PullLine` shows three pull requests with "Show all {n}"; the limit of its read comes with A3, which changes `loadLinks`.

### State

Written without a run: lint, types, format, tests and the measurement of the two new addresses are still to do; the two new rows of `response-times.csv` stand at 0.
Run without tests: the places script (158 found, 158 listed, no silent read), names imported against names exported, texts used against texts defined and `git diff --check`.
