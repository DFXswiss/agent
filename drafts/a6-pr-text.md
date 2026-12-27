# A6 – Situations, pull requests, CI runs and GitHub accounts (draft; needs seven merges, below)

EN: The situations, the records and the tasks of a pull request, the pull requests and CI runs of a task and the GitHub accounts show at most ten entries of a list and read no more.
One link leads to a page with the whole list; it names the hub's number where the hub knows one.
Eight pages are new, each for one list.

DE: Die Situationen, die Einträge und Tasks zu einem Pull Request, die Pull Requests und CI-Läufe eines Tasks und die GitHub-Konten zeigen höchstens zehn Einträge einer Liste und lesen nicht mehr.
Ein Link führt zu einer Seite mit der ganzen Liste; er nennt die Anzahl des Hubs, wo der Hub sie kennt.
Acht Seiten sind neu, jede für eine Liste.

## Production impact

(the five lines of the template; no migration, no switch, no changed answer of the hub)

## Depends on

- Depends on: #2819, #2888, #2831, A7b, #2843 with A3, #2836 and the hub draft `lists-ten-entries-hub-last-draft` (merge order: after all of them)

## Details

### New pages

- `/github/:owner/:repo/pull/:number/records/:org`: the records of the earlier heads of a pull request.
- `/github/:owner/:repo/pull/:number/records/:org/:record`: the findings of one review.
- `/github/:owner/:repo/pull/:number/tasks/:org`: every task that worked on a pull request, with the filter `?wg=`.
- `/o/:org/t/:task/pulls/all`: every pull request of a task.
- `/o/:org/t/:task/ci`: every CI run of a task.
- `/o/:org/t/:task/ci/:run`: every check of one run.
- `/settings/connections/github`: every own GitHub account.
- `/o/:org/github/all`: every company GitHub account of an organization.

### What changes

- **Task overview:** the filter "Situation" shows ten tasks; the link leads to `/o/:org/situation?show=…` and takes the search along. `?show=mine` and `?show=blocked` are new there.
- **"Waiting for me":** the badge and the link take `needs_decision_mine_tasks`, the number of tasks alone.
- **Pull requests of a task:** ten with the hub's total. The task head and the line of Home share this one read.
- **CI runs:** the ten newest runs of `GET /v1/tasks/{task}/ci-runs` and ten checks of the open one.
- **Who worked on it:** ten tasks of `pr-involvement`. Their titles come with the answer, so the read per task is gone.
- **GitHub accounts:** ten accounts of one owner (`owner=`, `limit=10`), each verified in the browser as before. The choices of an account keep the full answer, because a page has no `choices`.
- **The scan:** 150 places on the base, 140 after this change; `AttentionGroup.tsx` leaves `LIST_PAGES`.
- **Removed:** `blockersFirst` (the hub orders the findings), the rows of the subscriptions above "Needs a decision" (`SubscriptionRequests.tsx`, `ownerRequests`, `withFiles`).
- **Volume data:** 120 review records of earlier heads of `dfxswiss/agent#1`, the newest with 50 findings.

### Decisions

1. The page of a situation holds one list, its tasks. Subscriptions and deploy requests are no tasks: each is one link with the hub's number to its own list. The empty text reads "No task waits for a decision.", so it does not contradict those links.
2. Every full list uses the shared `FullListPage`. At most 50 entries of a situation are in the DOM, as before.
3. The hub orders the findings and leaves out the current head (`order=class`, `heads=earlier`); the client sorts and filters nothing.
4. The pages of a pull request name the organization in the address, because several organizations may keep records of one pull request.
5. A CI run is shown only once all its events are read, because an unread event could turn a check red. A red check is always among the ten.
6. A single run is compared with the ten newest runs of the task, not with twenty.
7. A review gets its number only when every row of the pull request is read; a number from a part could be wrong. "Pushed after a review" is said only from reviews of the same page.
8. The lookup of a pull request reads two pages of ten, who is responsible and who took part, instead of up to 100 tasks.
9. The company accounts are ordered by a column only while all of them are shown. An order of ten of more would say something about the ten alone.
10. After a change on a list page of accounts the list is read anew from its start, because the hub orders it by the newest change.
11. The workgroups of a release that could not follow the primary mark (up to 50) are one sentence instead of one line each. All names stay, because the reader needs every one to repair it.

### What the hub cannot answer

In these cases the link names no number, or the entry stays:

- The number of checks of a CI run: the events are sealed, so the hub counts states (`events_total`).
- The number of CI runs without those a later run of the same head replaced: `total` counts them too, so the list shows them.
- The number of tasks that took part, above the bound of the hub's count.
- A page of `pr-involvement` holds the link of a task but no row of it when that task stands on a later page. The client then reads on until the task is known.

### Merging with the other drafts

With A9 thirteen files conflict: both add routes, seed rows and e2e entries at the same places, and both sides stay.
The number of `SPA_ROUTES` is counted again after every merge.

### State

Written without a run: lint, types, format, tests, e2e, the seed and the measurements are still to do; the new rows of `response-times.csv` stand at 0.
The volume data holds no GitHub account, so the two pages of accounts are measured empty.
Run without tests: the places script (140 found, 140 listed, no silent read), names imported against names exported, texts used against texts defined, JSON syntax and `git diff --check`.
