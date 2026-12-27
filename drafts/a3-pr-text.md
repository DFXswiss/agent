# Draft text of A3: the page "Pull Requests" shows at most ten entries of each list

EN: Every list of the page "Pull Requests" shows at most ten entries and reads no more from the Agent API. One link with the total leads to each full list, which keeps the filters and reads on while scrolling. The hub orders, filters and counts these lists.

DE: Jede Liste der Seite „Pull Requests“ zeigt höchstens zehn Einträge und lädt nicht mehr von der Agent API. Ein Link mit der Gesamtzahl führt jeweils zur ganzen Liste, die die Filter behält und beim Scrollen weiterlädt. Der Hub ordnet, filtert und zählt diese Listen.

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
- One new address: `/o/:org/pulls/open`.

Not run yet: lint, types, format, tests, and the measurement of `/o/:org/pulls/open`.

</details>
