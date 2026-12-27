# Draft text of A3: the page "Pull Requests" shows at most ten entries of each list

EN: Every list of the page "Pull Requests" shows at most ten entries and reads no more from the Agent API. One link with the total leads to each full list, which keeps the filters and reads on while scrolling. The hub orders, filters and counts these lists. The tasks page can list the tasks finished today by its address.

DE: Jede Liste der Seite „Pull Requests“ zeigt höchstens zehn Einträge und lädt nicht mehr von der Agent API. Ein Link mit der Gesamtzahl führt jeweils zur ganzen Liste, die die Filter behält und beim Scrollen weiterlädt. Der Hub ordnet, filtert und zählt diese Listen. Die Aufgabenseite kann über ihre Adresse die heute fertigen Aufgaben zeigen.

## Production impact

(five lines, as the template asks: no migration, no new permission, no switch, less load, rollback by revert)

## Depends on

(#2819 for the shared parts and the scan, #2843 for the order, filters and totals of the hub; merge order after both)

<details>

Decisions:

- The opening state of the page stays ("Mine", older than 24 hours, nothing read until the person is known). A list page has no defaults, so every link names the chosen person and age.
- With "Mine" nobody else's list is read for a moment, and `person=all` is never sent to the hub as a person.
- The lists of the page are keyed by their query. The former lists per person and age (`loadFigures`, `filteredListKey` and their helpers) have no caller left and are removed with their tests.
- A change of a link reads the lists on the screen again; the hub decides what they hold.
- `/o/:org/tasks?done_today=1` lists the tasks the tile "Finished today" counts, in the hub's UTC day. The page names the filter in words with what clears it; its counters leave it out.
- One new address: `/o/:org/pulls/open`.

Not in this change: the organization card of Home (`OrgCard`). Its table reads through `loadOverview` and `loadTasks`, which take no limit yet. Once they do, it shows ten rows and links with the total to `/o/:org/tasks?work_state=<state>`, and for "Finished today" to `/o/:org/tasks?done_today=1`. Its entry stays in `web/tests/scripts/ten-entries/open-a.json`.

Not run yet: lint, types, format, tests, and the measurement of `/o/:org/pulls/open`.

</details>
