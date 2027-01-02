# ADR-1516: An open pull request overview whose repositories are an organization's setting

Status: Proposed (2026-12-17); amends [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) sections 1 and 7 narrowly.
Amended 2026-12-18 by the owner's decision on release #1560 (finding B2): section 4 keeps no exception; the page is a calm page under C2, C3, C14 and E-61 like every other.
Amended 2026-12-19 by the owner's decision on one entry "Pull Requests" (#1828): sections 5 and 6 move the page to `/o/:org/pulls`, add one repository's open pull requests and the filter by responsible person.
Amended 2026-12-19 by the owner's order of the open pull requests over time (section 8): the chart stands open at the top of the landing page, above its summary (C6, C14; ADR-796 section 10); every other criterion stays.
Amended 2026-12-21 by the owner's order of one complete page (section 9, the feature `pulls_one_page`): `/o/:org/pulls` shows every view of the pull requests on one page in place of the calm overview of section 4, and the workgroup pages lead there.
Amended 2026-12-21 by the owner's second order (section 9): the filter "Responsible person" with its numbers per person stands at the very top, above the chart, and filters the whole page.
Amended 2026-12-22 by the owner's order of a complete view of every open pull request (section 10): the full list holds every open pull request of the setting's repositories, also those linked to no task.
Amended 2026-12-22 by the owner's order of the age filter (section 11, the feature `pulls_age_filter`): "> 24h", "> 3d" and "> 7d" beside the person filter replace the figure "Older than 24 h", and the chart counts per age.
Amended 2026-12-26 (section 9): the chart stands directly below the filter, and the numbers per responsible person of the amendments before stand below the chart.
Amended 2026-12-26 (sections 6, 9 and 11): the one page starts with the reader's own pull requests older than 24 hours, "All" has a value of its own in the address, and one sentence offers "Show all" when nothing matches.
Amended 2026-12-26 by the owner's order of at most ten entries per list (section 12): it replaces the whole lists, "Load more" and "Load all" of sections 9 and 10; each list of `/o/:org/pulls` has ten entries and a list page of its own.
Amended 2026-12-26 by the owner's order on explaining texts (the amendment at the end of the decision): the explaining sentences of sections 4, 9 and 11 stand behind the i symbol.
Amended 2026-12-29 by the owner's order of a correct overview (section 13): every state, blocker, next actor, age class, count, total and chart figure is stored before a page asks; it replaces what sections 3, 6, 8, 10 and 11 say about counting in the request.
Amended 2026-12-29 by the owner's order of a correct and tidy page (section 15): `/o/:org/pulls` is an overview of figures without a single pull request, and the list pages have one row design, one vocabulary and the totals the hub stored.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the setting still says which repositories the hub reads and lists, but every list, count, total and chart shows and counts only the repositories its reader reaches; admins see all of them.
Amended 2026-12-29 by the owner's order of a correct overview (section 14): a linked pull request is open only while the hub holds it as open, and its state, age and figures are stored.
Amended 2026-12-31 by the owner's order of one filter for the whole page (section 16): a bar per responsible person takes the place of the chart over time and of the figures by age, and a person counts over every workgroup the reader reads.
Amended 2026-12-31 (section 17): the chart over time comes back below the bars, with a past rebuilt from the times GitHub names, so that every point counts what the set filter and the total count.
Amended 2027-01-02 (section 18): a release pull request is never counted as an open pull request; it stays in the list of the releases.

- [KONZEPT](../KONZEPT.md): [E-58](../KONZEPT.md#e-58), [E-61](../KONZEPT.md#e-61), [E-66](../KONZEPT.md#e-66), [E-70](../KONZEPT.md#e-70), [E-83](../KONZEPT.md#e-83), [E-88](../KONZEPT.md#e-88), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: A calm page `/o/:org/pulls`, the landing page of the one entry "Pull Requests" (until section 5 `/o/:org/open-pulls`), opens with its heading, the chart of the open pull requests over time (section 8), two figures of the hub and the first ten rows of a table with the columns "Organization", "Repository" and "Open pull requests".
  The sub-page `/o/:org/pulls/repos` shows every row, and each repository opens its open pull requests at `/o/:org/pulls/repos/:owner/:name`; with the one page they stand at `/o/:org/pulls/open?orepo=<owner>/<name>` (section 15).
  A filter by responsible person narrows the counts, the chart and the lists to one person's pull requests (sections 6 and 8).
  Its rows are the repositories of an organization's setting, which admins edit at `/o/:org/settings/pull-overview`; the hub's pull reader of ADR-1137 also reads them.
  A count is every pull request GitHub lists as open without the release pull requests (section 18), and a dash where the hub holds no current read.

(Numbered after its pull request, `adr/README.md`.)

## The order

The task 01a28589 passed on the order as the owner's request, in these words of the task's instructions:

- "Dedicated page whose entire content is ONLY a table with two columns Repository and Open PRs."
- "No totals, status widgets, heading, controls, cards, filters or extra copy."
- "Show unavailable counts inline as a dash instead of false zero."
- "Repository selection MUST be a persistent editable DFX workspace setting, managed in workspace settings separately, with workspace authorization and isolation."
- "Both sync and page use that setting exclusively."
- "No hardcoding, seeds, defaults or fallback repo lists in source or migrations."
- "Preserve A38 coordination rules and existing views."
- "apply the narrow C14 and E61 exceptions for this page as needed and document them."

The owner's decision of 2026-12-18 on release #1560 (finding B2) replaces the parts of that order about the page's content and its exceptions, in the words the task passed on:

- "NO exceptions for open pull request overview."
- "Apply normal C2 C3 C14 E-61 rules to /o/:org/open-pulls."
- "Preserve distinct count semantics, settings, isolation, access to all rows, accessibility; avoid duplicate views."

## Context

- ADR-1137 keeps the pull requests of the core repositories of `docs/a38.md` in the hub's tables and reads them with the hub's read-only GitHub App, on webhook deliveries and in a reconciliation every 60 seconds.
- The list of those repositories is the versioned file `core_repos.json`; it also decides A38 coordination: task links, merge obligations, auto-merge facts, stages, automatic conflict resolution and the device's list of core repositories.
- ADR-1137 rejected a database list for that coordination.
- The organization's settings of the platform follow one pattern: one row per organization, written by an admin, kept by `hub.keep_row()`, read by every member (`hub.org_task_handling`, ADR-1012).

## Decision

### 1. The setting

- `hub.core_pull_overview` holds at most one row per organization: the ordered list of `owner/name`, at most 50, each once in any case.
- No migration writes a row and the code holds no list: an organization without a row has an empty list.
- `GET /v1/orgs/{org}/pull-overview` answers it to every member; `PUT` takes the whole list from an admin (`org:admin`), audited `org.pull_overview` with the number of entries before and after.
- An unchanged list writes nothing; a change overwrites the row, and `hub.row_history` keeps the old one (E-66).
- The page `/o/:org/settings/pull-overview` (category "Organization") shows the list as one field; an admin edits and saves it, a member reads it.

### 2. What the reader reads

- The job `pulls.sync_repos` and every change of the setting of the core organization (`AGENT_HUB_CORE_REPOS_ORG`) write the reader's list: the entries of `core_repos.json` and, in addition, every repository of the setting that no entry of the file takes.
- Such an additional repository is listed in `hub.core_repo` with `coordinated` false and without branches.
- A change of the setting sends the frame `pulls`, and the list follows it (the amendment below): the reader reads a new repository in its next reconciliation, within about a minute, without a code change or a deploy.
- A repository the setting drops is unlisted (`unlisted_at`); nothing is deleted.
- Only a coordinated repository takes part in A38 coordination: the device's list of core repositories, the task links by operation and by title (written and read), merge obligations, the stages of merged pull requests, automatic conflict resolution, the auto-merge facts the hub builds and their reasons, and the coordinator's facts and carry-over read `coordinated` rows only.
  So does the open-pull guard of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md).
- `tests/platform/hub/pulls/test_coordinated_reads.py` fails on every statement of the hub that takes a listed `hub.core_repo` row without reading `coordinated`, except the reader's own modules, so a coordination reader added later reads it too.
- For coordination a repository with `coordinated` false is what an unlisted one was before: one moved from `core_repos.json` into the setting keeps its rows and task links (E-66), and no coordination acts on them any more.
- The reads of ADR-1137 section 7 read `coordinated` rows only as well: the summary, the list, one pull request, the change feed and the ignore list; only the counts of section 3 take the other rows.
- The job reads the setting under the lock of the list, so a change that commits while a pass waits for that lock is the one the pass writes.
- Amendment for ADR-1191 V51 (proposed by #1889 for the owner's confirmation, for this route): the save no longer writes the list in its transaction, which made it wait for the lock of the list and, before that, for the global audit lock.
  - The job `pulls.sync_overview` writes the list within a second once it lags the setting, taking the lock of the list only with a try that answers at once.
  - A repository the save removes is out of effect at the save's commit: the authorized scope of ADR-1778, the reader's reads and the webhook hand-off take a row the list holds only for the setting while the committed setting still names it (`github_access.IN_EFFECT`); the setting adds nothing by itself.
  - `list_pending` in the answer of `GET` and `PUT` says whether the list still lags the setting.
  - The save's audit row and the write log's first row of a key of this route wait for their place in `hub.audit_read_wait` while another transaction holds the global audit lock, as the read log's rows do (ADR-063 section 3).
  - Later changes of develop let further write routes take the same way (`readwait.ORDERED`, `readwait.ROUTES`); the rows of every route outside those lists are appended as before.
- So `core_repos.json` stays the one list of A38 coordination, and the existing views stay as they are.
- The setting of any other organization lists nothing: the App reads for the core organization only.

### 3. The counts

- `GET /v1/orgs/{org}/pulls/open-counts` (`org:member`) answers, per repository of the organization's setting in its order, the number of rows of `hub.core_pull` in the state `open` of that organization's listed repository of that name.
- That number holds drafts, every author, every base, pull requests with or without a task and the ones a person ignores: it is GitHub's count of open pull requests.
  Amended 2027-01-02: without the release pull requests (section 18).
- It is null - a dash on the page, never a zero - while the organization lists no such repository, its read never ran, its newest read failed, no reconciliation of it ever completed (`reconciled_at`, ADR-1490), or its newest read is older than 600 seconds (twice the reconciliation interval while GitHub's bucket runs low).
- So a repository read for the first time, or first read after a read error before any reconciliation of it completed (a private repository refused `forbidden` from its first read), shows a dash until its first reconciliation wrote every open pull request, never the zero or the part written so far.
- A repository that completed a reconciliation before its read error keeps that mark (`reconciled_at` only moves forward), so after the error it counts its stored open pull requests again from the first page on, as a repository between two reconciliations does.
- The same answer holds the two figures of the page's summary (section 4): `total`, the sum of the counts that are not null, null while no repository has one, and `uncounted`, the number of repositories whose count is null.
- The hub computes both from the rows of the same statement; the page computes nothing (E-58).
- The answer is one indexed statement (with the filter `person` of section 6, two statements before it: the workgroups of the organization the caller reads by its own access, and the person's tasks in them); its time is observed in `agent_hub_pulls_read_seconds` under the route `open_counts`.
- Isolation: the route requires membership of the organization in the path, and the statement reads only that organization's rows, so a setting of another organization that names a core repository answers a dash.

### 4. The page, a calm page with one exception

This section as the owner's decision of 2026-12-18 amends it; until then it held exceptions to C2, C3, C14 and E-61, which are withdrawn.
The owner's order of 2026-12-19 adds the one exception of the chart of section 8 (C6, C14; ADR-796 section 10).

- The landing page `/o/:org/open-pulls` (category "Tasks", after "Repositories"; since section 5 `/o/:org/pulls`, the entry "Pull Requests") is built from the calm building blocks and keeps every criterion of [06-web.md section 12.3c](../spec/06-web.md#123c-calm-pages) but that one exception.
- It opens with its heading "Open pull requests", one sentence that says what the count counts, the chart of section 8 open below the heading, and then its summary (C14): the figures "Open pull requests" (`total` of section 3, a dash while it is null) and "Repositories without a current count" (`uncounted`).
  Amended 2026-12-26: what the count counts stands behind the i symbol beside the heading.
- Below the summary stand the first ten repositories of the setting, in its order, in one `ResponsiveTable` with the columns "Organization", "Repository" and "Open pull requests" (C3).
- The columns "Organization" and "Repository" are the hub's `owner/name` split at its first slash for display only, in the casing the hub answers; the count stands at the end of its row.
- Every key, `data-repo` and the search of the sub-page keep the full `owner/name`, and the rows of the sub-page show the same three parts.
- With more than ten, "Show all {n}" leads to the sub-page `/o/:org/open-pulls/all` (since section 5 `/o/:org/pulls/repos`), the one place of the whole table (C4): every repository of the setting in the shared sub-page shell, with the way back, the heading, the number of rows, a search over the names and the shared windowed list.
  Amended 2026-12-29: with the one page on, the hub's total replaces the number of rows, and none stands where the hub stores none (section 15).
- So every row stays reachable, and the landing page stays within the height of C2 at both sizes; neither page is in `C2_ACCEPTED` of `web/e2e/volume/calm.ts`, and the guard knows no exception to C3 any more.
- A setting without a repository shows one sentence instead of the table; before the first answer the page says that it reads, and a failed read says so with its reason and "Reload" (role `alert`) and shows no row and no figure, so nothing looks current that is not.
- Both pages read the counts with every visit and again on every frame `pulls` of the organization, so they follow every write of the reader and every change of the setting without a reload.
- One read of an organization runs at a time: a frame, "Reload" or the fallback that comes while one runs asks for at most one follow-up read, started when the running one ends; an answer for another organization, of an older read or after the page closed is dropped.
- As a fallback beside the frames, a page reads the same endpoint again every 20 seconds while it is visible, at once when it becomes visible again or its window gets the focus (one read per return to the page), and after a reconnect of the live channel, through the shared `useFreshReload`.
  Amended on 2026-12-30 by [E-105](../KONZEPT.md#e-105): the frames have to be the way an event reaches the page, and these 20 seconds may only be a safety net.
- The landing page has the compact look the owner chose on 2026-12-18: the heading "<org> · Open pull requests", the line "Agent API · HH:MM:SS · every 20 s" with the time of the newest answer, and the three-column table in its card at most 680 px wide.
- That look replaces the prototype's tiles, search card, sorting and "Manage the list" on the landing page; the search stays on the sub-page and the setting in the navigation of the organization.
- E-61 holds without an exception: the count of this page is GitHub's count of open pull requests of the setting's repositories, and no other page shows it.
- The count "Open" of the repositories page of ADR-1137 is another figure (the pull requests from a feature branch into the counting base, without release pull requests and without those the reader ignores) of another list of repositories; neither page shows the other's figure, and the sentence of each page names what it counts.
  Amended 2026-12-26: that sentence stands behind the i symbol of each page.
  Amended 2027-01-02: neither figure holds a release pull request (section 18); they still differ in the bases, the ignored ones and the repositories.
- The setting stays the one place of the list of repositories (section 1), and the counts stay the organization's own rows (section 3).

### 5. One entry "Pull Requests"

This section is the owner's decision of 2026-12-19.

- The two lists of pull requests become one navigation entry "Pull Requests" at `/o/:org/pulls`; its landing page is the page of section 4, which shows repositories and their counts and no single pull request.
- The page of section 4 moves there: `/o/:org/open-pulls` is replaced by `/o/:org/pulls` and `/o/:org/open-pulls/all` by `/o/:org/pulls/repos`, query and fragment kept; the entry "Open pull requests" is gone.
- The landing page of the default workgroup that stood at `/o/:org/pulls` stays at `/o/:org/w/:wg/pulls` as a secondary page of the same entry, with its full list, its people and its obligations; `/o/:org/pulls/all`, `/o/:org/pulls/people` and `/o/:org/pulls/obligations` keep their meaning, and `/o/:org/pulls?people=1` of before leads to the default workgroup's page with the same query.
- A repository of the setting opens its open pull requests inside the Agent at `/o/:org/pulls/repos/:owner/:name`, read with `GET /v1/orgs/{org}/pulls/open-list` (`org:member`).
  Amended 2026-12-29: this holds with the one page off; with it on, section 15 replaces it, and the repository leads to `/o/:org/pulls/open?orepo=<owner>/<name>`, read with `GET /v1/orgs/{org}/pulls/open-all`.
- That read is one statement (with `person`, the two of section 3 before it) over exactly the rows its count of section 3 counts, newest number first, at most 50 per page addressed by `after`; `open` is null and no row is listed while that count is null (section 3, also before the first completed reconciliation), and a repository the setting does not name is `404 not_found`.
- The repositories page of ADR-1137 is no substitute: its reads take coordinated repositories only and leave out release pull requests and the ones the reader ignores, so it would not list what the count counts.
- The page reads again on every frame `pulls`, on "Reload" and every 20 seconds while visible, one read at a time, the page of the address kept.
- Each row holds GitHub's facts and whether the reader ignores it; the read joins no task, workgroup or review, so it widens neither the access to a workgroup nor to coordination; its statement is the second one that takes repositories with `coordinated` false (section 2).

### 6. The filter by responsible person

This section is the owner's decision of 2026-12-19; the semantics were decided by the task's orchestrator on the owner's standing rule.

- The landing page, the sub-page of every repository and the page of one repository offer "Responsible person" (default "All") in the calm filter bar (C5, a chip with "Reset" while chosen); the choice stands in the address as `?person=<user ID>` (or `mine`) and goes with "Show all", the repository links, the loaded pages and the live reads.
- Amended 2026-12-26: the default "All" holds for the page of one repository and, with the one page off, for the former pages; the one page of section 9 starts with "Mine".
- The page of one repository is a full-list sub-page in the shared shell (C4) with search and orders; "Load more" reads the next page of 50 and the number of loaded pages stands in the address (`?pages=`, at most 20), so a reload, a link and back show the same rows and a live read reads the same pages again.
- The default workgroup's former sub-pages `/o/:org/pulls/all`, `/o/:org/pulls/people` and `/o/:org/pulls/obligations` lead to the same pages of the default workgroup (`/o/:org/w/:wg/pulls/...`), query and fragment kept.
- The hub filters `open-counts` and `open-list` by `person`: a pull request counts for the responsible person of its responsible task (ADR-1137 section 6), the task's person, else its owner, an agent read as its user - the rule `agent_hub.tasks.people.PERSON_SQL` that the workgroup's pages fall back to.
- Only a task in a workgroup the caller reads by its own access (one statement over its workgroup access, as the live channel decides it; a support release widens nothing) names a person, so the filter reveals nothing of another workgroup, and the options are the people of the organization the page already knows.
- The person a member sets on one workgroup link by hand is not part of it: those links are sealed and name no repository the hub could count (ADR-014), so a hub count by them is impossible and a count in the browser would break E-58 and read every link page.
- A repository the hub reads only for the overview links no task (section 2): with a person chosen it counts zero.
- Cost: the person's tasks are read once; until #2094 the rule ran in one grouped pass over the task links of the claimed open pull requests (`agent_hub.pulls.tasks.RESPONSIBLE_BY_ROWS`) at each request, up to 154 ms on one core (ADR-1191 V47).
- Since #2094 the reads take the person's open pull requests by their stored responsible task (`hub.core_pull.responsible_task`, the index `core_pull_open_responsible`).
- The database keeps it in the transaction of every write of its inputs (ADR-1137 section 6, amendment of 2026-12-22), so the answer stays the rule's; measured in `test_pull_overview_timing.py` and `test_open_counts_person_timing.py`.

### 8. The open pull requests over time

The owner's order of 2026-12-19 adds a line chart at the very top of the Pull Requests page: how many pull requests were open at each time.
Superseded 2026-12-31 by section 17: the chart is counted from the times of the pull requests, not from snapshots.
What follows here about the figures holds only for a client that asks without `form=3`; with `pulls_one_page` off the chart keeps its place at the top of the page.

- The figure is an absolute stock: the count of section 3 at that time, never creations, merges, throughput or net changes.
- The hub holds no reliable history of that stock: it reads a repository only from its listing on, so a pull request closed before that is unknown, and `hub.core_pull` keeps only the newest `closed_at`, so the closed spans of a reopened pull request are lost.
  Superseded 2026-12-31 by section 17: GitHub names both, the pull requests closed before the listing and every closing and reopening.
- So the history starts at the activation and is never rebuilt: the job `pulls.open_history` (`agent_hub.pulls.history`) writes at most one snapshot per organization and slot of 30 minutes into the append-only `hub.core_pull_open_snapshot`.
- One transaction of REPEATABLE READ reads the counts with the function of `GET /v1/orgs/{org}/pulls/open-counts`, so a complete snapshot equals the page's total at the same database state.
- A snapshot is complete when the setting names a repository and every count is current; otherwise it is partial, written only in the last minutes of its slot, so a later pass of the slot may still find every count.
- For a complete snapshot the job also writes the open pull requests per responsible person and workgroup into `hub.core_pull_open_person`: the person of the responsible task of ADR-1137 section 6 (its `assignee_id`, else its owner) at that time, never GitHub's author and never a person of a later time.
- The rest, the pull requests without a responsible task, is `unattributed` of the snapshot; the job writes no snapshot where the rows read differ from the count.
- `GET /v1/orgs/{org}/pulls/open-history` answers one point per slot of the window (24 hours, 7 or 30 days): `complete` with its count, `partial` or `missing` without one.
- Without a person the count is the total; with one, the sum of that person's rows in the workgroups the reader reads, so a reader never sees a figure of a workgroup they do not read.
- The chart draws a partial or missing slot as a gap, never as a zero and never as a line across it, and says when there is no snapshot yet, only one, or none complete in the window, how fresh the newest snapshot is and since when the hub takes them.
- Below 861 px the chart is drawn across the content width of its card, 128 px high, with its value range and its time range and a count between two gaps as a dot at its time, never as a small drawing beside its label ([ADR-3670](3670-every-chart-spans-its-card.md)).
- The read is two or three bounded range reads by index, at most 1,440 rows each; the request reads nothing from GitHub and computes no history.
- The person filter follows the responsible-person filter of the unified page (`?person=<id>`); the attribution by the responsible task is the hub's own, because the person a member sets on a sealed link of ADR-608 is not readable by the hub.

### 9. One complete page

The owner's order of 2026-12-21, verbatim: "das ist alles vollständig komplett falsch, das muss eine website sein die alles vollständig gesamthaft übersichtlich darstellt, niemals diese krüpppellösung".
It replaces the calm overview of section 4, and the split of section 5 into an overview and the secondary pages of a workgroup, by one page.
The change is behind the feature switch `pulls_one_page` (`src/agent_hub/features.json`, contracts/changes/PULLS-ONE-PAGE.md); while it is off, sections 4 to 6 stand as they are.

The owner's second order of 2026-12-21, verbatim: "Nach verantwortlicher Person muss ganz oben sein, das ist ja ein filter der sich auf alles auswirkt was auf der website dargestellt wird, inkl des diagramms".
It puts the filter at the very top of the page, and the first order's section "By responsible person" further down is gone.

Amended 2026-12-26: the chart stands directly below the filter.
Nothing stands between the filter and the chart, at any width, with any choice of the filter, also while the chart loads and when its read fails.
The numbers per responsible person, which stood in the filter until then, follow directly below the chart, and the sentence what the filter filters stands behind the (i) in the filter's row.

Amended 2026-12-26: the page starts with the reader's own pull requests older than 24 hours, for every person and every workgroup.

- An address that names no person means "Mine", and one that names no age means "> 24h"; each filter takes its default for itself, and an empty or unknown value names nothing.
- An address that leads to the numbers per person (`#people`) and names no person means "All" instead of "Mine", because those numbers stand on the page only while no person is chosen; its age keeps the default.
- The same holds for an address that names "No task" (`otask=none`) and no person, because that filter of section 10 stands on the page only while no person is chosen.
- A filter the address names always wins over its default.
- "All" is the value `all` of either key (`?person=all`, `?age=all`), so it stays with a reload, back and forward and a shared link; it is a value of the address only, and the reads of the hub send no `person` and no `age` for it.
- The controls show the default as chosen, and opening the page writes nothing into the address.
- Every choice is written into the address, the default as well; removing the person's chip and "Reset" write `person=all`.
- No part of the page reads anything without the default: while the signed-in person is not known yet, the page reads nothing but the chart, which asks the hub for the caller's own.
- With the feature `pulls_age_filter` off the page has no age and only the default of the person; with `pulls_one_page` off the former pages have no default.
- The links from the page to one repository, to another workgroup and to a person name both choices, "All" included, and so does the way back from one repository; the page of one repository itself has no default.
- An address inside the platform that promises every pull request names `all` for each filter it does not carry: the former sub-pages of the workgroup and `/o/:org/pulls/repos`, the way from one pull request to its workgroup's pull requests and the way from the setting to the page.
- The navigation entry, the tab of a workgroup and the former landing pages open the page with its defaults.
- When nothing matches the filters, one sentence with the control "Show all" stands directly below the chart; the control names both filters as `all` in one entry of the history.
- The sentence follows from the hub's answers alone: no open pull request in the repositories of the setting with every count current, none in the workgroup's open list and none in its list of the merged ones; it never stands while an answer is missing, after a failed read, while the workgroup is locked or with both filters on "All".

Amended 2026-12-26: section 12 replaces what this section says about whole lists, "no cut at ten rows", "Load more", "Load all", the page that shows everything (`data-calm-page="full-list"`) and the former sub-pages that lead to the one page.

- `/o/:org/pulls` shows every view of the pull requests on one page, top to bottom, first the heading with the time of the newest read.
- Directly below it stands the one filter "Responsible person" of the whole page.
- The (i) in the filter's row says what it filters: the chart, the figures, the repositories, the list and the merged pull requests; "Who worked on a pull request?", "Link a pull request" and the production release are actions and lookups and stay unfiltered.
- Directly below the filter stands the chart of section 8.
- While no person is chosen, the hub's numbers of the chosen workgroup per person (`#people`) stand directly below the chart: each person with their open pull requests and those older than 24 hours, "should be 0" in the bad tone while there are any.
- Those numbers are the hub's `open_people` and `stale_people` of the workgroup's whole open list; the client counts nothing.
- Amended 2026-12-24 by the owner's order, verbatim: "Offene Pull Requests von DFX nach verantwortlicher Person macht keinen sinn wenn ich oben eine person im filter ausgewählt habe".
  With a chosen person the numbers per person are neither shown nor loaded, and their choice "All" is gone, because the filter itself resets the person.
  Figures loaded before the choice are still read anew with the other loaded lists after a link changes.
  Choosing a person there moves the focus to the filter, because the numbers leave the page with the link.
- Then the pull requests of the chosen workgroup: the workgroup in the address as `wg` (the default workgroup without it), the workgroups the reader reads as tabs, and the five figures of the hub (open, with a conflict, not told or not read, auto-merge waiting, older than 24 hours with "should be 0").
- Each figure filters the list on the same page instead of leading to a sub-page.
- Then the table of section 4 with every repository of the setting, no cut at ten rows, and one sentence why its count and the workgroup's "Open" may differ.
  Amended 2026-12-26: this sentence is not visible; why the two may differ stands behind the i symbol beside the table's heading.
- Then the whole list of the workgroup's open pull requests with search, filters, order, every row with its actions, "Load more" and "Load all".
- Then the merged pull requests with reviews or fixes pending, "Who worked on a pull request?", the production release and, for a writer, "Link a pull request".
- The two counts are labelled by what they count: the table's "Open on GitHub, repositories of the setting" counts GitHub's open pull requests of the setting's repositories (section 3), the workgroup's "Open, linked to tasks" counts the open pull requests linked to tasks of the chosen workgroup.
- The chosen person drives the chart, the table, the figures and the lists alike.
- For the workgroup's parts the hub filters `GET /v1/workgroups/{wg}/pr-links` by the query `person` (the rule of PR-STALE-BY-PERSON), in the rows, the cursor, every figure and the breakdown per person; the web client counts nothing.
- The first page of the workgroup's open list adds `open_people`, the open links per responsible person, counted from the same rows as `counts` without a further statement.
- The workgroup's pages `/o/:org/w/:wg/pulls`, `.../all`, `.../people`, `.../obligations`, the default workgroup's `/o/:org/pulls/all`, `/people`, `/obligations` and `/o/:org/pulls/repos` lead to the one page with their query and the fragment of their section (`#list`, `#people`, `#obligations`, `#repos`).
- One repository's page `/o/:org/pulls/repos/:owner/:name` stays the detail page the table links.
  Superseded 2026-12-29 by section 15: the table links `/o/:org/pulls/open?orepo=<owner>/<name>`, and that page leads there.
- The page declares itself as the page that shows everything (`data-calm-page="full-list"`, `Page` with `fullList`); its long lists stay windowed with "Load more", and no entry of `web/e2e/volume/calm-allow.ts` is added.
- E-61 holds: the workgroup's views move to this page and their former addresses lead here, so every view keeps one place.

### 10. Every open pull request in the full list

The owner's order of 2026-12-22, verbatim: "die aller oberste prio muss sein eine vollständig profesionelle übersicht über alle offenen pr zu bekommen, das ist das was mit abstand am dringendsten ist".
Until then the full list of section 9 held only the pull requests linked to tasks of the chosen workgroup, so the page gave no complete view.
It is part of the one page of section 9 and follows its switch `pulls_one_page` (contracts/changes/PULLS-EVERY-OPEN.md).
Amended 2026-12-26: on the page each of the two lists has at most ten entries, and the complete view is its list page; section 12 replaces "Load more" and "Load all" below.

- The one page shows "Every open pull request" (`#open`) right after the table of the repositories: every open pull request GitHub lists of a repository of the setting whose read is current, exactly the rows the counts of section 3 count, also those linked to no task and those of other authors.
- The hub answers it (`GET /v1/orgs/{org}/pulls/open-all`, `agent_hub.pulls.every`) from what the central synchronizer stored (`hub.core_pull`, ADR-1137, [KONZEPT E-93](../KONZEPT.md#e-93)); the page reads only that answer.
- The feature pull requests and the release pull requests (the stored fact `release`: the head branch is `develop` or `staging`) are two lists with a total each; the release list stands below the feature list under its own heading, and every release pull request says that a person merges it.
  Amended 2027-01-02: the list and the counts take the releases of section 18, by head and base.
- Each row names the repository and number with the link to the pull request on GitHub, the title, the author, the responsible task and person or "no task", the age, the last change, the state, what blocks it and who acts next.
  Since [ADR-3368](3368-every-open-pull-request-shows-its-next-step.md) it also names the next step, who has it, since when and until when, or that nothing works on it.
- The state is the first that holds, in this order of precedence: draft, conflict (GitHub's merge state), red (the CI of the head failed), review_defects, review_missing, waiting (both reviews hold, the checks of the head, GitHub's merge state or a condition of the hub's merge are not through yet) and ready (`merge_ready` of ADR-1137 section 5).
  Since #4602 the row names the condition of the hub's merge in `merge_hold` ([ADR-1869](1869-e93-agent-db-authority-implementation.md) section 7).
  Section 13 brought this order and split the former state "review missing" in two; it replaces the order this section had, where ready stood before the reviews.
- No author is waived Review 2 for waiting or ready, as no merge waives it (ADR-1153; the one-review waiver of `one_review_authors` held here until #2451).
- What blocks it is every stored fact that keeps it from its merge, not only the first: draft, conflict, a merge state GitHub has not computed for the head, checks red, running or missing, each review missing or with defects, "superseded" and, for a release pull request, the person's merge.
- Who acts next is the responsible person, else the author for a pull request without a responsible task the reader reads, also for a waiting one without any check; "the checks run" for a waiting one whose checks still run, or whose checks passed while GitHub computes its merge state; "merge" for a ready one; "a person merges" for a release pull request.
- The responsible task and person follow the rule of section 6 and name only a task of a workgroup the reader reads; a task of another workgroup shows as such, without its number or person.
- The filters are the hub's: repository, state, age (older than 24 hours, 7 days or 30 days; with the switch of section 11 the age filter at the top instead) and the responsible person of the filter at the top of the page.
- While no person is chosen there, the list also filters the pull requests without a responsible task ("No task").
- The orders are newest, oldest, last change and state; each list has "Load more" and "Load all" over pages of 50.
- The total of each list is counted in the same statement as its page, so the figure and the rows agree; the web client counts nothing.
- The persisted decision of every open pull request with every blocker of [KONZEPT E-93](../KONZEPT.md#e-93) is not built yet ([part D](../KONZEPT.md#d-offen)): the hub keeps the auto-merge state per sealed link of a workgroup only, so the blockers of the list are the stored facts of the pull request.
- The workgroup's list of linked pull requests (`#list`) stays below with its figures, filters and actions (auto-merge, responsible person, unlink), retitled "Linked to tasks of the workgroup", because those actions belong to a sealed link the hub cannot name by its pull request.

### 11. The age filter at the top

The owner's order of 2026-12-22 about the choices "älter als 24 h 318 · sollte 0 sein", verbatim:

> "das entspricht nicht meiner vorstellung von schöner ux. oben beim filter soll man nach person filtern können (kann man jetzt schon) und dort soll man auch auswählen können "> 24h" und dann bekommt man in diagramm und co nur pr angezeigt die älter sind als 24h. zusätzlich als option bitte auch noch "> 3d" und ">7d""

The change is behind the feature switch `pulls_age_filter` (`src/agent_hub/features.json`, contracts/changes/PULLS-AGE-FILTER.md); while it is off, section 9 stands as it is.
The web client shows and sends the age only while `pulls_one_page` is on as well, so with the one page off the former pages of sections 4 to 6 show no age control and send no `age`, whatever the address says.

- Beside "Responsible person" at the very top stands the filter "Age": All, > 24h (the default of the one page since the amendment of 2026-12-26, section 9), > 3d, > 7d, one choice at a time, always visible, one click (the segmented control of the calm blocks).
- Age and person combine, and both act on everything the person filter acts on: the chart, the figures, the numbers per person, the repository table, the list of every open pull request, the workgroup's list and the merged pull requests, and the page of one repository; the sentence behind the (i) of the filters names both.
- The choice stands in the address as `age` (`24h`, `3d`, `7d`, and `all` for "All") and goes with the links between the pages, so a reload, back and a shared link show it again; the former `age=stale` of the figure "Older than 24 h" reads as `24h`.
- The figure "Older than 24 h" with its "should be 0", the old pull requests in the numbers per person and the list's own filter "Age" leave the page: the age filter replaces them.
- The hub filters and counts: every read of the page takes the query `age`, and the web client counts nothing (E-58).
- One definition of age for the whole page: the time since GitHub opened the pull request, as the central synchronizer stored it (`hub.core_pull.created_at`).
- A pull request opened exactly 24 hours, 3 days or 7 days before the hub's time is not older than that bound.
- A link of a workgroup is sealed and names no pull request in the clear; its age is the one of the pull request that the link's involvement rows name in the clear for the core organization (`hub.core_pull_task`, under the involvement row's own ID, ADR-1137 section 6).
- For a link the hub cannot name that way (a repository outside the core list, or a person's link without an involvement row that names it), the closest time the hub holds is the time of the link itself; this decision is recorded here.
- The chart counts at each slot the pull requests that were open and older than the chosen age at that time, never today's old ones projected back.
- The snapshots of section 8 therefore count, from the very rows the job reads for each complete snapshot, the open pull requests older than 24 hours, 3 days and 7 days, in total and per responsible person and workgroup (migration `20261222132551_core_pull_open_history_age`), whatever the switch, so the figures exist once it is switched on.
- A snapshot written before the migration holds no such figure: its point is `absent`, the chart shows a gap there and one sentence says since when the figures exist, never a zero and never an estimate.
  Superseded 2026-12-31 by section 17 for the one page: the age at a past time follows from the creation, so every slot has its figure.
- Every read stays one bounded statement or the reads of section 8; the figures of the 100 ms bound are in [hub-call-inventory.md](../hub-call-inventory.md).
- The list of every open pull request of section 10 (#2021) follows the age filter as well, with the same definition of age: its rows and the total of each list are those older than the chosen age, at the hub.
- Its own filter "Age" (older than 24 hours, 7 days or 30 days) leaves its filter bar while the switch is on, so the page has one age filter and no two that contradict each other.
- The hub interface: `GET /v1/orgs/{org}/pulls/open-all` takes the page's values `24h`, `3d` and `7d` as `age` while the switch is on and refuses its own `day`, `week` and `month` at `/age`.
- While the switch is off it takes `day`, `week` and `month` exactly as section 10 built them and refuses the page's values, so the list stays as it was merged.
- One parameter with the set chosen by the switch, rather than a second parameter beside the list's own, keeps one age per read, and the request schema names both sets.
- #2045 reached `develop` second, so it made this connection.

### 12. At most ten entries per list

Amendment of 2026-12-26.
The owner's order of that day, about the page `/o/:org/pulls`, verbatim:

> "hier werden mehr als 50 einträge oder so geladen, das ist viel zu viel.
> listen dürfen maximal 10 einträge enthalten, ausser die website hat keine andere aufgabe als eine liste anzuzeigen, dann gilt die begrenzung nicht.
> das muss als repo regel erfasst aufgenommen werden und in einem separaten pr auf das gesamte repo umgesetzt werden.
> sowas wie 50 weitere Einträge – anzeigen darf es nicht geben, dafür soll es die listen subpages geben."

It replaces section 9 where that section puts whole lists on one complete page with "Load more" and "Load all", and what section 10 says about the same controls.
The order of the page and its explaining sentences are not part of this amendment.

The rule, for the whole web client ([ADR-796](796-calm-pages.md) section 12, [06-web.md section 12.3c](../spec/06-web.md#123c-calm-pages)):

- A list on a page that shows anything else as well has at most 10 entries, and no more than these are loaded from the Agent API.
- If there are more, one link with the total leads to a page of its own for this list ("Alle 137 anzeigen" / "Show all 137"), which keeps the chosen filters.
- Only two views have no limit of 10: a page whose single purpose is one list, which has search, filters and order (`web/src/ui/calm/FullListPage`), and a conversation.
- A list page may also carry the actions on its own list, the one that adds an entry included, because they serve only that list; anything else (another list, figures that do not filter it, other content) makes it a mixed page.
- A conversation (chat, transcript, messages) is the single purpose of its view; its older entries come while scrolling.
- A control such as "50 weitere Einträge – anzeigen", "Load more", "Load all" or "Search further" exists nowhere.
- The rule holds for tables, cards, trees and lists in dialogs alike; a selection field with search is no list.

The decision how a list page brings further entries, for the whole client: it loads while scrolling and has no numbered pages.

- The shared `WindowedList` already keeps a bounded window of rows, the reading position, the focus and `aria-setsize`/`aria-posinset`, and the hub's lists page by cursor, which knows no page number.
- A failed read shows its error with "Try again"; that is no control for more.
- The hub does the filter, the order or the grouping wherever it can.
- Only where the content is sealed or the hub has no such order does a list page read the further pages by itself, one request at a time, and say how many it has read.
- A search in sealed texts goes on by itself while scrolling, in bounded steps, and says how far it has searched.

What it means for `/o/:org/pulls`, as the pull request of that area brings it; until then the built page is the one of sections 9 to 11:

- The lists of every open pull request (the feature and the release ones), of the pull requests linked to tasks, of the merged ones, of the repositories and of the persons have at most ten entries each on the page.
- Each has one link "Show all {n}" with the hub's total to its list page, which keeps the chosen workgroup, person, age and filters.
- The former sub-pages are real list pages again and no longer lead to the one page: `/o/:org/pulls/repos`, `/o/:org/w/:wg/pulls/all`, `/o/:org/w/:wg/pulls/people` and `/o/:org/w/:wg/pulls/obligations`; the addresses of the default workgroup lead to its list pages as in section 6.
- The list page of every open pull request is `/o/:org/pulls/open`, the release ones with `?kind=release`; its rows, filters, orders and totals are those of section 10.
- The workgroup's landing page `/o/:org/w/:wg/pulls` still leads to the one page.
- The page is no longer a page that shows everything and does not carry `data-calm-page="full-list"`; C3 holds for each of its lists.
- It may be higher than C2 allows, because it holds every view of the pull requests; its exceptions to C6 and C14 stay.
- The list page of one repository (section 6) reads its next page of 50 while scrolling in place of "Load more".

No feature switch belongs to the rule.
The web client is brought to it area by area, and the guard's list of open places only shrinks.

### 13. Every fact and figure is stored before the page asks

Amendment of 2026-12-29, on the owner's order that the page is a correct overview: every figure leads to a list of exactly the rows it counts, and state, blockers and next actor never contradict each other.
It carries out [KONZEPT E-101](../KONZEPT.md#e-101) for the four reads `open-counts`, `open-all`, `open-list` and `open-history` (contracts/changes/PULLS-OVERVIEW-FIGURES.md).
Until then a request worked out state, blockers, next actor, age, totals and the gaps of the chart itself, and summed a person's figures over the workgroups the caller reads.

What is stored (migration `20261229140500_pull_figures`):

- `hub.core_pull_shown`, one row per open pull request: its state, blockers, next actor, next step (ADR-3368), age class, kind, responsible task with workgroup and person, and whether it counts.
  It counts while it is open and of a repository of the setting with a current count.
- `hub.core_pull_counted`, one row per organization: the repositories of the setting, whether each has a current count and when a pass last worked out all of it, how many they are and how many have none, whether the totals are known, and when the hub last checked the figures against the rows.
  The first save of a setting writes it with no repository counted, so no request works out a state of "not counted yet".
- `hub.core_pull_figure`: the figures of a scope, an age and a kind: open, per state, per next actor, per repository, and without a responsible task.
- `hub.core_pull_open_slot`, `hub.core_pull_open_point` and `hub.core_pull_open_window`: the chart's slots, its points per scope, and what the page says beside its line.

The rules:

- A scope is the whole setting, one workgroup, or one person in one workgroup.
  No figure depends on which workgroups the caller reads, and no request adds figures up.
- A person's figures therefore always belong to one workgroup: the query `wg` names it, and without it the default workgroup is meant.
  A workgroup the caller does not read is `404 not_found`, with or without a person.
- An age class is the largest bound a pull request has passed: 24 hours, 3 days, 7 days or 30 days.
  The job moves a row to its next class when it passes the bound; no request compares a time.
- A total is answered only where a stored figure has exactly the filters of the request: scope, age and kind with at most one of state, next actor, repository or "no task".
  Any other combination has `total` null, and its list goes on by `more` and `next`.
- Whether a repository has a current count is stored, and the job changes it, so a request compares no time with 600 seconds.
- A list and its total come from one snapshot of the database, and the job writes rows and figures in one transaction, so they agree at every moment.

The job `coordinator.next_steps` writes the rows and figures every five seconds:

- For each page of 50 pull requests it reads the facts, derives the next step and stores the step, the facts and the figures in one transaction.
  So the next actor and the step of [ADR-3368](3368-every-open-pull-request-shows-its-next-step.md) come from one derivation.
- At the end of a pass it settles each organization: which repositories have a current count, which rows count, and every figure counted again from the rows.
- Each of these transactions reads one snapshot of the database (`REPEATABLE READ`), so the facts of one head never stand beside the step of another.
- The step stands in the row of the facts: a hub of the release before still writes its own into `hub.core_pull_next` during a deployment, and the lists read nothing of it.
- An advisory lock per organization lets two hubs of a deployment write one after the other; no request takes it.
  It is a lock of the session, taken before the transaction begins and given back after it ended, for a page and for the end of a pass alike.
  So the snapshot of each writer holds what the one before it committed, also which repositories the setting names and which of them count.
  A lock taken within the transaction would not do: the statement that asks for it already fixes the snapshot, and PostgreSQL refuses only a write to the same row.
  No statement waits for it: a hub that finds it taken tries again three times, a tenth of a second apart; then the page waits for its next pass.
- A repository gets a current count only from a pass that worked out every one of its open pull requests while its read is current (section 3), the first time as well as after every loss of its count.
  So a first pass that failed is never shown as a count of the rest, nor a pass that came before the first reconciliation completed.
  It keeps the count while its read is current and the last such pass is at most 10 minutes back.
  In a counted one a new pull request that has no row yet is missing in the list and its total alike, and so is a reopened one until a pass worked it out again.
- A pull request that cannot be worked out keeps its last row and hides no other: a kept row says what held when the hub last worked it out, with the age, person and state of that time.
  `counted_at` of its organization then stays where it was, so the age of the last complete check is visible, and the other organizations' moves on.
  After 10 minutes without a pass that worked out all of its repository that one has no current count any more: it is one of `uncounted`, its count is null and its rows are in no list, until a pass works out all of it again.
  So no kept row is shown as a present one without an end, and the chart does not read these rows at all.

The state "review" is split in two: `review_defects` when Review 1 or Review 2 found defects at the head, `review_missing` when none did and one is missing.
The two need different work, so one figure for both led nobody anywhere.

A page that was open during the deployment runs a client that knows neither the two states nor the new next actors nor a total of null, and refuses the whole list for one of them.
So the present client asks for the present words with `form=2`, as this repository does with a field an older side does not know (contracts/changes/PR-3378.md); without it the hub answers in the former words.
A former client expects a number for every total, and no request counts one, not for it either.
So without `form` the hub answers only the filters whose total it stores, and refuses every other set of filters, and every value only the present form knows, with `409 client_outdated`: that page shows a failed read until it is loaded again.
A person's figures are of one workgroup now, where that page means the sum over every workgroup the caller reads.
So without `form` a chosen person is `409 client_outdated` in all four reads, and never answered with other figures under the same filter.
The other way round, the present client asks a hub from before only for what that hub means the same by; a person's figures of one workgroup and either state of a review it cannot answer, and the read fails instead of showing a wider list.
The filter `state=review` of a kept address stays and means both states, with a stored figure.

The chart (superseded 2026-12-31 by section 17 for the one page):

- A snapshot is append-only, so it copies no stored figure: those are up to a pass older than its moment, and keep the last facts of a pull request that cannot be worked out.
  The job counts the open pull requests of the setting itself, with the workgroup and person of their responsible tasks and their ages at that moment, in one snapshot of the database and 500 per statement.
  A changed person or responsible task, a crossed age, a pull request that opened or closed and a changed setting therefore never leave a wrong count.
  It is complete only while the read of every repository of the setting is current at that moment.
  Else the job tries again until the last three minutes of the slot, and keeps a partial one then.
- An advisory lock per organization, a different one from that of the figures, lets two hubs of a deployment write the history one after the other.
  Each transaction takes it first and none waits for it: a hub that finds it taken leaves the organization to a later pass.
- The job `pulls.open_history` settles the slots also in a pass whose snapshot failed, so the chart shows the gap.
- It settles each slot once, as complete, partial or missing, and as the age filter shows it, and stores its points per scope.
  A slot whose snapshot is still to come is no gap: one without a snapshot is settled as missing only 60 seconds after its end, because another hub of the deployment may still commit the snapshot it took, and a settled slot never changes.
- The number of slots, of slots with a count and of gaps, the sign that the newest snapshot is old, and what the points count are stored or taken from the stored scope.
- A person's points follow the workgroup of the scope; the sum over several workgroups of section 8 is gone.

What follows from it:

- After the deploy the first pass fills the rows and figures, and the history follows from the kept snapshots, a day per transaction, within about a minute.
  Until then the totals are null and the chart is empty; nothing shows a zero that is not counted.
- A change of the setting shows after the next pass, at most about five seconds later.
- A figure that fell to nothing stays stored as 0, and a figure without a row is 0.
- All six tables are derived (class `3c` of the data model) and in no export; a restored hub fills them again.
  Until its first pass, some seconds, its reads answer as without a setting.
- When [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) is built, its reach becomes one more scope of these figures; until then the scopes are those above.

There is no feature switch.

### Amendment 2026-12-26: the explaining sentences stand behind the i symbol

The owner's order of 2026-12-26, verbatim:

> „die website beinhaltet sehr viel erklär text, sowas wie Die verantwortliche Person und das Alter filtern alles, was diese Seite zeigt: den Verlauf, die Zahlen, die Repositories, die Listen und die gemergten Pull Requests;
> „Wer hat an einem Pull Request gearbeitet?“, „Pull Request verknüpfen“ und das Produktions-Release werden nicht gefiltert.
> erklärtexte gehören in eine i symbol versteckt.
> das einmal als pr als neue regel hinzufügen und einmal als pr im gesamten repo flächendeckend anwenden“

The rule is criterion C15 of [06-web.md section 12.3c](../spec/06-web.md#123c-calm-pages) ([ADR-796](796-calm-pages.md#amendment-2026-12-26-explanations-stand-behind-the-i-symbol)).
On the pages of this ADR it replaces the visible sentences as follows; the text behind each symbol is short and repeats nothing the page shows.

- What the filters "Responsible person" and "Age" filter, and what stays unfiltered (sections 9 and 11): behind one i symbol beside the filters.
- Why the count of a repository and the workgroup's "Open" may differ (section 9): behind the i symbol beside the heading of the table.
- What the count counts (section 4): behind the i symbol beside the heading of the page.

These sentences stay visible, because they are states: the sentence of a setting without a repository, a failed read with its reason, and since when the chart has its figures (sections 4, 8 and 11).
The pages follow in a pull request of their own.

### 14. The linked pull requests: one definition of open, stored states and figures

Amendment of 2026-12-29 by the owner's order of a correct, tidy overview; the interface is `contracts/changes/PULLS-LINK-STATES.md`.
On that day the figure "Open, linked to tasks" said 253: the hub held 43 of them as open, had never read 206, and held 4 as merged or closed.

It replaces what sections 9 and 11 say about how the workgroup's links, their figures and their age are read.

- A link is open only while the hub holds its pull request as open; a link whose pull request it holds as merged or closed, or a device reported as ended, is ended.
- The hub has two sources, the row of its reader and its own read of the named pull request, and the reader's row decides while the reader holds the pull request current, else the newest evidence of the two; an end is final against older or equally old evidence.
  A failed read is no evidence and takes nothing from an end read before it, and an own read of a state GitHub changed since, as a late delivery brings it, is none either.
  So a close the own read saw while the reader fails ends the link although the reader's older row says open, and without newer evidence that row counts on.
- The state is stored per link: of several links of one pull request one that goes on stands for it, and a link reported closed beside it has ended for its own task.
- A close is not final: a pull request whose links are all closed is open again once the hub read it as open strictly after the newest close, of the outcome and of the conflict watch alike.
- Which pull request several links marked as one are is decided over all of them first: the one the hub's own records tie any of them to, else the one their names say.
  A name of another pull request says nothing of them, so a wrong name does not end links one of which the hub's records tie to their own pull request, and no name stores an end on a conflict watch against such a tie or another name.
  A member's corrected name takes back what the wrong one stored on the other links while nothing tied them; the contract names the one end this rule does not reach.
- Everything else follows the rules of before; the contract lists the five differences, and a table test holds the combinations of the facts against them (`tests/platform/hub/contexts/test_pr_link_states_table.py`).
- Every other link is unknown, with one reason of a closed list: the hub does not read the repository, nobody named the pull request to the hub, it is not read yet, or its read failed.
  An unknown link is in no open figure and no open list; it has a figure and a list of its own.
- "With a conflict", "not told or not read" and "auto-merge waiting" count open links alone, and the last one only those the hub can act on ([ADR-695](695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-29 on the figure).
- A merge is final: it ends the pull request whatever a newer or better row still says, so no row that says open hides it.
- The job `contexts.link_states` works out the state, the age class, the responsible person, what a row shows (watch, `untold`, auto-merge, obligation) and every figure in the background and stores them; a request selects and sorts stored rows ([KONZEPT E-101](../KONZEPT.md#e-101)).
- Whoever changes a counted row stores the workgroup's figures in the same transaction, under one lock per workgroup: the job for about 100 links at a time, a member's change of a link and a device's report of an outcome for their own.
  Nobody waits for that lock under the global audit lock: a change whose transaction writes under the audit lock stores the states in a transaction of its own after its commit.
  So a list and its figures agree in every snapshot, and no transaction is long.
  The states and figures are derived, so the commits that store them do not wait for the disk; the one that stores an end on the watch row of a closed task's link does.
- What a request changed beyond its share, or could not store because another writer was busy, it asks of the pass it wakes by the keys of the links: a link reported as opened again, or as closed beside one that goes on, keeps its state of before until then, and a pass finds only links that go on by itself.
- A pass works out a pull request only when the snapshot of its facts holds exactly the links the pass planned for it, so two links marked as one meanwhile are never both the counted one.
- The links of before are worked out by the job `contexts.link_states_fill` and not by the migration, which would hold every writer of a link back for the time of its batches.
  The job runs before the hub serves its first request, waits for another process instead of skipping, and stops the start when a link stays without a state.
- A total exists only where a figure with exactly the list's filters is stored, also one for the list of each task; in every other list the field `total` is absent, never null.
  The list of a task and its total read the same stored watching task, so they change together.
- The lists by state have the order of the organization's list, newest first by GitHub's opening.
- Every commit that changed a stored list or figure is followed by the live frame `pr_links` of the workgroup, so a client needs no timer of its own to learn of it ([E-105](../KONZEPT.md#e-105)).
  The events `contracts/changes/PULLS-LINKS-FRAME.md` names begin a pass at once, among them a member's change of a link, another person or the end of its task, a task asked to work on it, the workgroups a company account of GitHub is enabled for, a merge obligation, an outcome, a report of a watch, an auto-merge decision, a merge order, and a pull request GitHub opened or ended.
  Every other input of a link's stored row follows at the next pass of the job's interval, such as what time alone changes, a repository that is listed or no longer listed or whose reader fails or works again, what a failed pass left, and the main session and the device presence behind the reason of `untold`, which change too often to begin a pass.
  A change on a link that is stored as ended follows in the walk over the ended links.
- There is no new feature switch.

Rejected: the frame `pulls` of the organization for this: every reader of the organization would then read the figures of the repositories again for each change of a link, and a client could not tell which workgroup changed.
Rejected: the stored state inside the frame `pr_watch`: it leaves before the states are stored and says nothing of the lists a link enters or leaves, nor of the figures.
Rejected: marks set by triggers on every input table, as `hub.core_pull.responsible_task` has them.
The state of a link follows from more than ten tables, among them the watch and the auto-merge state that devices write all the time; a pass over the links that go on reads less and cannot miss an input.
Rejected: a migration that works the states out: it would hold its locks for as long as the pass runs, so it writes no link's row, and the job `contexts.link_states_fill` makes and fills them.

### 15. An overview of figures, and list pages with one row, one vocabulary and stored totals

The owner's order of 2026-12-29: the page "Pull Requests" must be correct in content and logic, without duplicate displays, and single pull requests belong on list pages.
It holds where `pulls_one_page` is on, and it replaces what sections 9, 10 and 12 say about lists on the page itself.

The page `/o/:org/pulls` is an overview:

- It shows no pull request, only figures, and every figure is the link to the list it counts, with the same person, age and workgroup.
- Every figure is one value the hub stored; the page adds, subtracts and compares none, also not the gaps and the age of the chart, and a figure the hub does not hold is "–".
  "–" is a link as well: the list exists without the number and says there what is missing, a repository without a current read or a failed read.
  The number of the repositories without a current read is the link to exactly these: the job stores with each repository whether it is one of that number, and `open-counts` names them with `show=uncounted` (contracts/changes/PULLS-UNCOUNTED-REPOS.md).
  Until the follow-up of #4408 it was no link, because the hub had no list of exactly these.
- "Open" is what the hub knows as open.
  A linked pull request whose state the hub does not know has a figure of its own, with one figure per reason, and is in no figure of open pull requests.
- From top to bottom: the heading with the time of the count, the filters "Responsible person" and "Age", the chart, the figures, the pull requests linked to tasks, and the closed lookup "Who worked on a pull request?".
- The title and the legend of the chart name the person, the workgroup and the age the hub's answer counts.
- The figures of the repositories of the setting: how many are open, in all and by age side by side with the chosen age marked, and for the chosen age what holds them (`states`), who acts next (`next`), and their kind with those without a responsible task; below them the number of the repositories, which follows no age.
- The figures of the linked ones: open, auto-merge waiting, not told or not read, merged with reviews or fixes pending, state unknown, and the responsible people while no person is chosen.
  "With a conflict" is not repeated there, because the state "Conflict" stands above, and neither is an age.
- With a person chosen every figure counts within one workgroup, as the hub counts a person; the workgroup tabs then stand above all of them, else above the linked ones, which alone depend on the workgroup.
- The figures of the linked ones and every list of them on the screen are read again at the frame `pr_links` of the workgroup (section 14) and after a reconnect; the page reads them on no interval.
- A workgroup of the address goes out with a person only once the organization's log confirms it, on the overview, on the way from a former address and on the list of every open pull request; an unknown one is said to be not found, and none takes its place.
- What acts on a list stands on that list: "Link a pull request" on the open linked ones, the entry of the production release on the release pull requests.
- An address with a filter, an order or a search of a former list on the page leads to that list page, and one with the fragment of a former section shows the part that took its place.
  Where it names choices of several lists, the list it opens offers a link to each other one with its choices.
- It may be higher than C2 allows on the desktop only: measured on 2026-12-30 it is 1 157 px high there and 2 047 px on the phone, and with the card of the four reasons of an unknown state up to 1 430 px and 2 332 px.
  The heights of the page with the bars and the course below them stand in section 17.

The list pages:

- A row of `/o/:org/pulls/open` and a row of the linked pull requests have the same columns in the same order: the pull request, "State and what blocks it", "What happens next" and "Opened".
  Both lists start with the newest pull request by the time GitHub opened it.
  A linked one says "Opened" only where the hub says that it knows that time, and "Linked" else.
- Each fact stands once in a row: a blocker that the state already names is left out, and an error text wraps inside its own column.
- State, blockers, next actor and next step are the values the hub stored; the client derives none from another and adds no sentence of its own such as "Nothing blocks it".
- The one number of a list page is the total the hub stored for exactly its filters.
  Where the hub stores none the page shows no number, and it never counts its rows.
  The list of a task's links shows the stored total of that task too; one that is still behind the loaded rows is not shown.
  The list of the persons has the hub's order only, because an order by name would be made in the client.
- With the one page off, the pages of sections 4 to 6 still filter, order and count in the client; they stand in [part D of the KONZEPT](../KONZEPT.md#d-offen) as an open deviation from E-101.
- `/o/:org/pulls/open` holds every kind; `?kind=feature` and `?kind=release` are its filter "Kind", and "Who acts next" (`?onext=`) is a filter beside the state.
  Amended 2027-01-02: without the filter "Kind" it holds no release pull request (section 18).
- With a person chosen the list holds the pull requests whose responsible task lies in one workgroup, as the hub counts them; the page names that workgroup and leads to the others.
- A linked pull request whose state the hub does not know is not open: it stands on `…/pulls/all?held=unknown` with its reason and in no list and no figure of open pull requests.
  It is a filter of the existing list page rather than an address of its own, as `?kind=release` is.
- This replaces, while the one page is on, what sections 5, 6 and 9 say about the page of one repository: a repository leads to `/o/:org/pulls/open?orepo=<owner>/<name>`, and its former page `/o/:org/pulls/repos/:owner/:name` leads there too with its person, age, workgroup, order and search text: two lists of the same pull requests with different rows would be one view in two places (E-61).
- The words are "Pull Requests" and "pull requests" in German and English, never "PRs".

### 16. A bar per responsible person, and one filter for the whole page

The owner's order of 2026-12-31, in the words of this ADR: the main chart of `/o/:org/pulls` shows who is responsible for how many open pull requests, and nothing on the page shows a figure of another filter than the one set at its top.
It replaces what sections 8, 9, 11, 13 and 15 say about the chart, the figures by age and a person's workgroup on that page and on its list pages; the interface is `contracts/changes/PULLS-PERSON-BARS.md`.

The page:

- Below the filters stands one total, the open pull requests of the set filter, and below it a bar per responsible person, the largest first, each with its number.
  The bars add up to the total; each is a link to the list of its pull requests, on which the filter names that person.
- The filter keeps its defaults, "Mine" and "> 24h" (section 9), and holds for the chart like for everything else: an address without a person opens it with the reader's own bar alone, and "All" shows everybody's.
- Every person with at least one such pull request has a bar, so the bars are the one figure of the page without a limit of ten: they are one chart, not a list, and a cut would make their sum another number than the total.
- A pull request without a responsible task has no responsible person: these are the bar "Without a responsible person".
  Those whose task lies in a workgroup the reader does not read are the bar "In a workgroup you cannot read", which names no person and no workgroup (section 6).
  Both are values of the filter "Responsible person", `none` and `hidden`.
- The four figures by age side by side are gone: they showed three ages the filter had not chosen.
  Only the filter chooses the age.
- The number of the repositories is gone, because it follows neither the person nor the age; the link to their list stays.
  The number of repositories without a current read, those the hub does not read and those it has not read yet stay: they are no figure of pull requests and say what is missing in every one.
- The chart over time leaves the page until its past counts what the filter says; until then the pages with `pulls_one_page` off alone show it.
  Superseded 2026-12-31 by section 17: its past counts the filter now, and it stands below the bars.
- A figure of the linked pull requests counts the ones linked to tasks of the chosen workgroup, for the person and the age of the filter.
  With `none` or `hidden` chosen there can be none, and one sentence says so in place of the figures.
- A test of the page holds every read against the set filter and fails for a figure of another one (`web/tests/ui/pulls-one-filter.test.tsx`).

A person's figures:

- With `form=3` a chosen person counts over every workgroup the caller reads, in `open-counts`, `open-list` and `open-all` alike.
  A person in one workgroup alone could not add up to the total, and the click on a bar would have shown another number.
  The workgroup tabs above the figures and on the list of every open pull request are gone with it; they stay at the linked ones, which belong to one workgroup.
- `hub.core_pull_person_figure` holds these figures per reach: the workgroups a member reads, of those with a counted pull request.
  Members who read the same ones share one, and there are as many as different accesses to workgroups with open pull requests, not as many as members or sets of all workgroups.
- The job counts them from the rows with the other figures in one transaction, so the bars, the total, the figures and the lists are one state of the database.
- A request works out the caller's reach from their access at that moment and reads the stored figures of exactly that reach.
  The commit of an entry of the membership log wakes the job `coordinator.readers` ([E-105](../KONZEPT.md#e-105)): it counts the figures for the present access from the stored rows and sends the frame `pulls`, so the page has them well within a second.
  Until that commit the page shows "–" for a set of workgroups nobody read before, never the figures of the access before.
  The pass of `coordinator.next_steps` every five seconds counts them too and is the safety net only: a change of access it finds without the entry's signal it logs as a lost event.
- A figure that fell to nothing and the figures of a set nobody reads any more are removed, so the table holds the present figures alone.
- `form=2` keeps the meaning of section 13 for a page that was open during the deployment, and so does `open-history`.

There is no feature switch.

### 17. The open pull requests over time, counted for exactly the set filter

Amendment of 2026-12-31: the chart over time shows at every point what the filters and the total of the page count, and stands below the bars and smaller than they are.
It replaces section 8, the chart of sections 11 and 13 and the last sentence of section 16 for the page `/o/:org/pulls`; the interface is `contracts/changes/PULLS-COURSE.md`.

What was wrong: a snapshot counted the repositories that counted at its time, so the line jumped wherever a repository began or ceased to count.
A person's line counted one workgroup, an age had no figure before its migration, and the newest point was up to a slot older than the total beside it.

The rules:

- Every point counts the repositories the page counts now, for the person and the age of the filter, and since section 18 no release pull request.
- A pull request counts at a time from its opening up to, and not at, its end; it is older than an age when GitHub opened it longer before that time.
- The last point is the stored total of the page for the same filter at the time it was counted, read in one snapshot of the database with the points, so both are one number.
  No point is newer than that total: the job counts a slot only once the total is of that slot or later.
  Until it counted the slot of the total there is no line, so none has a hole before its last point; the pass that moved the total into another slot begins that count.
  The time of the total is that of its last check against the rows (`settled_at` in `hub.core_pull_counted.repos`), which moves also while a repository is behind: the total follows the others then, and `counted_at` stays at the last complete check.
- **The responsible person.**
  The hub does not know who was responsible at a past time for a pull request it did not keep then.
  So a pull request counts at every time for the person responsible for it today, and one sentence beside the chart says so.
  One without a responsible task counts as "Without a responsible person", one whose task the reader cannot read as "In a workgroup you cannot read", as in the bars.
  One rule for every point keeps the line free of a step at the day the hub began to keep persons, and lets the lines of all persons add up to the line of everybody.
- **A reopened pull request.**
  GitHub names every closing and every reopening, so it counts as open exactly in its open spans and not in the closed ones between.
  This removes the ground on which this ADR rejected a rebuilt history.
  Until GitHub has been asked again after a reopening, it is open again from the last change of the hub's own row; that read follows within the next passes.
  GitHub names times in whole seconds, so an event in the second it was asked in may be missing in its answer: then it is asked again.
  Where a pull request ended and was reopened within one second, the hub's row does not tell the two apart, and the answer GitHub gave later holds.
  Where GitHub is not asked for the times of a repository (below, "What the platform created elsewhere"), the pull request is open exactly when the hub's row is.

What is stored (migration `20261231104300_pull_course`), all of it derived (class `3c` of the data model):

- `hub.pull_life`: per pull request its creation, its openings and its ends, and the responsible task where the hub keeps no row of its own; `hub.pull_life_repo`: per repository when it was read and when it last counted.
- `hub.pull_course`: per organization the set of repositories its lines count, the reaches (section 16) and the last slot; `hub.pull_course_line`: one line of 1,440 slots of 30 minutes per reach, person and age.

The job `pulls.lives` asks GitHub, as part of the central synchronizer ([KONZEPT E-93](../KONZEPT.md#e-93)):

- It reads the pull requests of a counted repository that changed within 31 days: whatever ended within the longest window of 30 days changed within it, and an open one nobody touched since stands in the hub's own rows.
- A read is one request per 100 pull requests, one point of GitHub's budget each, and beside core repositories it stops below the floor of the covered reader (2,000 remaining points).
  For about 77 repositories that is an estimated 100 to 150 requests once and again each day, of 5,000 points an hour.
- A repository is read when it counts for the first time, daily, after a reopening, and before its past is shown again when it did not count for more than 15 minutes.
- Every other opening and end follows from the hub's own rows without a request to GitHub.
- GitHub names the newest 100 closings and reopenings of a pull request with it; where there are more within the 31 days, the read asks for the ones before them, 100 per request.
- A read that fails is tried again after five minutes.
  The answer names since when (`failed_since`) and the page says so: while the chart waits for a past that is not known because of it, and beside the line of a past that is known but could not be checked again ([E-101](../KONZEPT.md#e-101) point 3).
  The read that succeeds again tells the pages, also when the line stays the same.
- **The newest question counts.**
  During a deployment two hubs can read one repository at once, and the one that asked first can finish last.
  Its answer, failure or hold then changes nothing, because an answer to a later question is stored; an answer beside a later failure is stored, and that failure stays said and due; an earlier failure or hold does not replace it.
  The same holds where the past that was known stopped being known after the question, for example because another repository took the name: an earlier failure or hold does not delay the read of the new past.
  Nor does an earlier answer, which is stored, and a later failure stays said until that read; where the repository only counts again, the read comes with that failure's next try.
  Where that next try is already under way then and fails too, the new past waits the five minutes after it, as after every failure.
- A read the budget holds stays due and goes on by itself.
  In the five minutes after a failure no read is due, so none is held then.
  The hub keeps since when it is held; the answer names this time (`held_since`) in the same two cases, and the page names the cause with it.
- **No statement waits for the other job.**
  A count of the course holds its rows for seconds at volume, longer than a statement may take ([E-87](../KONZEPT.md#e-87)).
  So each transaction that writes these tables takes the organization with a lock nobody waits for; where it is held, the reader tries again every 0.2 seconds with its answer in memory, and the course with its next pass.
- **Another repository under the name.**
  The read asks by name and keeps GitHub's ID of the repository it got.
  An answer for another repository than the hub's row names is refused; once the row names another one, the past is not known, and the next read deletes the former times and starts anew.

The job `pulls.course` counts the lines from these times:

- It counts anew when the slot, the repositories, a read, a reach, a counted pull request or its responsible person changed, or something about a task, and stores all lines with the set they count in one transaction.
  It deletes the lines nothing counts for any more.
- The event begins its pass ([E-105](../KONZEPT.md#e-105)): the commit of `coordinator.next_steps` or `coordinator.readers` that changed what the page counts, the signal `task.links`, for a task whose pull requests all ended, and each finished read of `pulls.lives`.
  It wakes that read in turn as soon as it lacks the past of a repository or a reopening needs GitHub's exact time.
  A look every five seconds and a count every 60 seconds are the safety net only.
  Each event names its organization and its source: the page's figures or readers, a read of GitHub, or a task.
  The look says which of them the change it found comes from, also where a new slot began with it, and logs each one without an event of that source as lost; an event of another source does not stand in for it.
  It waits ten seconds for the event first, because a pass can see a commit before its event arrives.
- **A changed set.**
  The answer compares the stored set with the one the total counts.
  While they differ, a repository's past is not read yet, or the reader's reach or the slot of the total is not counted yet, the answer is `building` without a point.
  The page says then that the past is being counted anew, and shows no line; the next count has the past of the new set, so no step appears.
- **What the platform created elsewhere** ([ADR-4675](4675-the-hub-keeps-the-state-of-every-pull-request-the-platform-created.md)).
  In a repository the page does not count as a whole, these pull requests alone count, at every time from their creation to their end, from the hub's own rows and without a request of `pulls.lives`.
  One that had ended before the hub kept such rows is unknown to it and in no point.
- A request reads one stored line by its key and the stored total, and adds up nothing ([KONZEPT E-101](../KONZEPT.md#e-101)).

The page:

- The chart stands below the bars, 140 px high, as wide as its card and drawn by the shared chart ([ADR-3670](3670-every-chart-spans-its-card.md), [ADR-3757](3757-every-chart-fills-the-full-width.md)).
  It is the compact card of the start page: below 861 px the drawing is 64 px high with its newest value beside it, and "Data table" is out of sight until it has the keyboard focus, so the page keeps the height of calm rule C2 on a phone: 2 526 px there and 1 742 px on the desktop, measured on 2027-01-01.
- It has the choice of its period (24 hours, 7 or 30 days) and no other filter of its own.
- The total and the line come from two requests, between which a pull request can open or end.
  The page reads them together and shows both at once, and reads both again where the line does not end at the total; after three tries the total stands, and in place of the line the page says why there is none and offers to read again.
- With `pulls_one_page` off the same chart stands at the top of the former landing page (section 8), without an age.
- The notes on gaps, on since when the hub counts and on how many repositories count from a day on are gone, because none of it exists any more.
- With `form=2` or without `form` the read answers as before, for a page that was open during the deployment; the job `pulls.open_history` and its tables stay (E-66).

There is no feature switch.

### 18. A release pull request is never counted as an open pull request

Amendment of 2027-01-02: a release pull request only carries on what was counted while it was open itself, so it made every total, bar and age figure larger than the work that is open.
No count of open pull requests holds one, in any repository, with or without a task; the interface is `contracts/changes/PULLS-RELEASES-NOT-COUNTED.md`.

What a release pull request is:

- Its head is a branch of the release flow and its base a later one: `develop` into `staging`, `main` or `master`, and `staging` into `main` or `master`.
- The branches decide because the hub stores them for every pull request of a core and of a covered repository; a title is free text, and the author is a person's account as often as the automation's.
- One function decides it, `agent_hub.pulls.derive.flow_release`, with `flow_release_sql` as the same rule for a statement; a test holds both to one answer.
- The stored fact `release` of ADR-1137 section 5 (the head alone) stays as it is, because the rules of reviews and merges read it.
  A merge back from `staging` into `develop` and a pull request from `develop` into a work branch have that fact and are no release here: they count.

What each place does:

- `open-counts`: the total, the count of each repository, the bars and the figures of `all` and `feature` hold no release; `figures.release` holds them alone.
- `open-list`, and `open-all` with `kind=feature` or `kind=all`, hold exactly the counted ones; `open-all` with `kind=release` is the list of the releases with its own total.
- The card and the filter "Who acts next" have no entry for the actor `release`, because only a release has it and no counted figure holds one; the key stays in the answer with 0.
- The page of one repository shows no badge "Release", because none of its rows is one.
- The chart over time counts no release at any point, also none of the past: the hub counts every point anew, and of a pull request GitHub alone names it stores whether it is a release (`hub.pull_life.release`, migration `20270102023500_pull_life_release`).
  Such a row of a hub from before says nothing about it: it counts until GitHub is asked again, which the next pass begins at once.
- The snapshots of section 8 hold no release from the deployment on.
  The ones before stay as they are (E-66), because each holds only how many pull requests were open, not which.
  No present page draws them, so none needs to say since when.
- The figures, the open list and the bars of a workgroup's links hold no link of a release, and neither does `agent-platform pr list --by-person`, which prints them.
  The list of a task's own links still names it with its state.
- The repositories page of ADR-1137 and the release overview are unchanged: they already keep the releases apart.

Limits:

- The rule does not read whether the repository has `staging`, because the hub stores no such fact for every core and covered repository.
  So `develop` straight into `main` or `master` is a release in every repository; it carries one also where `staging` exists.
- The hub stores no repository of the head, so a pull request from a branch `develop` of a fork into `main` is taken for a release.
- A link whose pull request the hub knows from the read of its name alone counts, because that read holds no branches.
- A pull request the platform created in a repository the hub cannot read counts, because its branches are not known there.
- A merge back from `staging` into `develop` names who has its work as the next actor, like every counted pull request.
  Its blocker `release` stays, because the hub does not merge it by itself.
  With the actor `release` it would be in a total and in no entry of "Who acts next".
- The guard of the open pull requests (ADR-1517 section 10) reads that actor and orders no wake while it is `person`.
  So it no longer wakes the task's session for a merge back that only a person can move on: one a person is to decide on, or whose merge is held only by a condition a person ends, such as a closed gate of the hub's merges.
  Before, the actor `release` hid that, and the session was woken for a step it cannot do.
  No merge back gets a wake it did not get before, and every other wake of it stays.
  The same holds for a pull request from `develop` into a work branch.

There is no feature switch.

## Rejected alternatives

- The first ten entries of each list on the overview (sections 9 to 12 until 2026-12-29): the same pull request stood in up to three lists of the page, each with a count of its own beside the figures.
- A table of the repositories on the overview: it repeats the total per repository, and the list page `/o/:org/pulls/repos` has search and order for it.
- Numbered pages for the list pages: the hub's lists page by cursor, so a page number would need a count and an offset the hub does not have, and a live list would move its rows between the pages.

- The setting as the reader's only list, without `core_repos.json`: it would switch off A38 coordination for every core repository the setting leaves out.
- A second reader for the setting's repositories: it would read GitHub twice for the same repositories with the same App's budget.
- The count "Open" of the repositories page: it leaves out release pull requests, pull requests into other bases and the ones a person ignores.
- The page as only the table of every repository, with exceptions to C2, C3, C14 and E-61 (this ADR until 2026-12-18): the owner decided against any exception.
- A column of GitHub's count on the repositories page instead of a page of its own: that page lists the core repositories of `core_repos.json`, not the setting's, and a second count of open pull requests beside its "Open" would be two figures of one name on one page.
- The sum of the counts computed in the web client: the page computes no figure (E-58), so the hub answers it.
- A history rebuilt from `created_at`, `closed_at` and the change feed: it would miss every pull request closed before the listing and count a reopened one as open across its closed spans.
  Superseded 2026-12-31 by section 17: the history is rebuilt from GitHub's own times, which name the pull requests closed before the listing and every closing and reopening.
- Gaps filled by the neighbours or drawn as zero: a figure the hub never counted would look like a count.
- The age filter's chart from today's old pull requests projected back, or the slots before the migration estimated from `created_at`: a pull request closed since would be missing and the figure would not be the one of that time.
  Superseded 2026-12-31 by section 17: the ones closed since are read from GitHub, and the age at a time follows from the creation, so nothing is estimated.
- The person who was responsible at each past time, where the snapshots hold one (section 17): they hold it only since their job runs and only for the repositories of that time, so the line would change its rule in the middle.
- A past without a responsible person for what ended before the hub kept it (section 17): a person's line would begin near zero and seem to rise.
- The old line up to the day a repository began to count, with a note of the step (section 17): the points before it would count another set than the filter.
- The old line while the past of a changed set is counted (section 17): it would end at another number than the total beside it.
- Matching the line and the total by the time the hub counted them (section 17): that time moves with every pass, so two answers of the same numbers would seldom match.
- One request for the figures and the line (section 17): each change of the period would read every figure of the page again, and a page opened before the deployment would ask for what its hub does not know.
- The stored fact `release` as the rule of the counts (section 18): it looks at the head alone, so a merge back into `develop` would be in no count, and a changed meaning would change the rules of reviews and merges that read it.
- Release pull requests recognized by their title or author (section 18): both change without the pull request becoming another one.
- A second figure "Older than 24 h" beside the age filter: the owner's order replaces it with the filter.
- Figures per set of workgroups a caller reads (section 13): there are as many sets as members, and a sum over them in the request is what E-101 forbids.
  Superseded 2026-12-31 by section 16: only the workgroups with an open pull request make a set, members who read the same ones share it, and the job adds it up.
- The bars of one workgroup, chosen by the tabs (section 16): they would add up to a part of the total, and pull requests without a task would be in none.
- The names of the persons of workgroups the reader does not read, so that no bar "In a workgroup you cannot read" is needed (section 16): it would tell of the work in a workgroup its members alone read.
- A total for every combination of filters (section 13): the number of figures multiplies with each filter, and a list needs no total to go on.
- A version row that every writer of the figures raises, instead of the lock around the transaction (section 13): it needs a write of the setting's row with every page, and a proof for each statement that two writers meet there.
- Figures kept by triggers at each write (section 13): the age class and the currency of a read change with time alone, and a trigger would add its work to every webhook.

## Consequences

- The reader reads every additional repository of the core organization's setting: about 3 GraphQL points per page of 100 open pull requests each minute, beside the budget of ADR-1137 section 3.
- The chart over time (section 17) adds about one point per 100 pull requests a counted repository changed within 31 days, once a day.
- An additional repository the App is not installed on shows a dash; the read error stays on its row.
- Setting the DFX organization's list is an admin's step at `/o/:org/settings/pull-overview` after the release that carries this change.
