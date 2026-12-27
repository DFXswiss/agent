# A6 – Situations and the records of a pull request (draft; needs #2819 and A7b)

EN: The situations of the task overview and the records of a pull request show at most ten entries and read no more.
One link leads to a page with the whole list and names the hub's number.
Two pages are new: the records of the earlier heads of a pull request, and the findings of one review.

DE: Die Situationen der Task-Übersicht und die Einträge zu einem Pull Request zeigen höchstens zehn Einträge und lesen nicht mehr.
Ein Link führt zu einer Seite mit der ganzen Liste und nennt die Anzahl des Hubs.
Zwei Seiten sind neu: die Einträge der früheren Heads eines Pull Requests und die Befunde eines Reviews.

## Production impact

(the five lines of the template; no migration, no switch, no changed answer of the hub)

## Depends on

- Depends on: #2819, A7b (merge order: after A7b)

## Details

- **New pages:** `/github/:owner/:repo/pull/:number/records/:org` and `…/records/:org/:record`.
- **Task overview:** the filter "Situation" shows ten tasks; "Show all" leads to `/o/:org/situation?show=…` and takes the search along. `?show=mine` and `?show=blocked` are new there.
- **The scan:** `AttentionGroup.tsx` leaves `LIST_PAGES`, so the shell `FullListPage` is the only entry; `open-a.json` loses the three entries of `PullRecords.tsx`.
- **Shared:** the hub orders the findings, so `blockersFirst` leaves the web client with its test.
- **Removed:** the rows of the subscriptions above "Needs a decision" (`SubscriptionRequests.tsx`, `ownerRequests`, `withFiles`).
- **Volume data:** 120 review records of earlier heads of `dfxswiss/agent#1`, the newest with 50 findings.

### Decisions

1. The page of a situation holds one list, its tasks. Subscriptions and deploy requests are no tasks: each is one link with the hub's number to its own list. The empty text reads "No task waits for a decision.", so it does not contradict those links.
2. The list of a situation uses the shared `FullListPage`, no list of its own. At most 50 entries are in the DOM, as before.
3. The hub's number of "Waiting for me" also counts open deploy requests. While one waits, the link on the task overview names no number, because a wrong one would be worse.
4. The hub orders the findings and leaves out the current head (`order=class`, `heads=earlier`); the client sorts and filters nothing.
5. The page of the records names its organization in the address, because several organizations may keep records of one pull request.

### Not part of it: the hub gives no answer yet

- `Involved.tsx`: `pr-involvement` has no `limit`, cursor or `total`.
- `CiTab.tsx`: nothing lists or counts the CI runs of a task.
- `CompanyAccountsScreen.tsx` and `Accounts.tsx`: `GET /v1/me/github-identities` has no owner filter, `limit`, cursor or `total`.
- `LinkList.tsx`: `GET /v1/workgroups/{wg}/pr-links?task=` has no `total`.

### Merging with the other drafts

A9 adds its routes, seed rows and e2e entries at the same places as A6, so the second of the two resolves conflicts in thirteen files; both sides stay. With A3 and A4 only the number of routes and `open-a.json` (A3) conflict.

### State

Written without a run: lint, types, format, tests, e2e, the seed and the measurements are still to do; the new rows of `response-times.csv` stand at 0.
Run without tests: the places script (156 found, 156 listed, no silent read), names imported against names exported, JSON and Python syntax, `git diff --check`.
