# ADR-1516: An open pull request overview whose repositories are an organization's setting

Status: Proposed (2026-12-17); amends [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) sections 1 and 7 narrowly.

- [KONZEPT](../KONZEPT.md): [E-58](../KONZEPT.md#e-58), [E-61](../KONZEPT.md#e-61), [E-66](../KONZEPT.md#e-66), [E-70](../KONZEPT.md#e-70), [E-83](../KONZEPT.md#e-83), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: A page `/o/:org/open-pulls` shows one table with the columns "Repository" and "Open PRs" and nothing else.
  Its rows are the repositories of an organization's setting, which admins edit at `/o/:org/settings/pull-overview`; the hub's pull reader of ADR-1137 also reads them.
  A count is every pull request GitHub lists as open, and a dash where the hub holds no current read.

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
- A change of the setting writes the list in the transaction of the `PUT` and sends the frame `pulls`: the reader reads a new repository in its next reconciliation, within about a minute, without a code change or a deploy.
- A repository the setting drops is unlisted (`unlisted_at`); nothing is deleted.
- Only a coordinated repository takes part in A38 coordination; these read `coordinated` rows only:
  - the device's list of core repositories, the task links by operation and by title (written and read) and merge obligations;
  - the stages of merged pull requests and automatic conflict resolution;
  - the auto-merge facts the hub builds and their reasons, and the coordinator's facts and carry-over;
  - the open-pull guard of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md).
- `tests/platform/hub/pulls/test_coordinated_reads.py` fails on every statement of the hub that takes a listed `hub.core_repo` row without reading `coordinated`, except the reader's own modules, so a coordination reader added later reads it too.
- For coordination a repository with `coordinated` false is what an unlisted one was before: one moved from `core_repos.json` into the setting keeps its rows and task links (E-66), and no coordination acts on them any more.
- The reads of ADR-1137 section 7 read `coordinated` rows only as well: the summary, the list, one pull request, the change feed and the ignore list; only the counts of section 3 take the other rows.
- The job reads the setting under the lock of the list, so a change that commits while a pass waits for that lock is the one the pass writes.
- So `core_repos.json` stays the one list of A38 coordination, and the existing views stay as they are.
- The setting of any other organization lists nothing: the App reads for the core organization only.

### 3. The counts

- `GET /v1/orgs/{org}/pulls/open-counts` (`org:member`) answers, per repository of the organization's setting in its order, the number of rows of `hub.core_pull` in the state `open` of that organization's listed repository of that name.
- That number holds drafts, every author, every base, pull requests with or without a task and the ones a person ignores: it is GitHub's count of open pull requests.
- It is null - a dash on the page, never a zero - while the organization lists no such repository, its read never ran, its newest read failed, or its newest read is older than 600 seconds (twice the reconciliation interval while GitHub's bucket runs low).
- The answer is one indexed statement; its time is observed in `agent_hub_pulls_read_seconds` under the route `open_counts`.
- Isolation: the route requires membership of the organization in the path, and the statement reads only that organization's rows, so a setting of another organization that names a core repository answers a dash.

### 4. The page and its exceptions

- The page `/o/:org/open-pulls` (category "Tasks", after "Repositories") renders one `ResponsiveTable` with the columns "Repository" and "Open PRs", every repository of the setting, and nothing else.
- It reads the counts with every visit and again on every frame `pulls` of the organization, so it follows every write of the reader and every change of the setting without a reload.
- Exception to C14 of [06-web.md section 12.3c](../spec/06-web.md#123c-calm-pages): the page opens without a summary of figures and without a heading.
- Exception to C3: the table shows every repository of the setting, at most 50, without "Show all" (`C3_ACCEPTED` of `web/e2e/volume/calm.ts`).
- Exception to C2: with 50 rows the page may be higher than the bound (`C2_ACCEPTED` of the same file).
- The exceptions are recorded where the rules live: REVIEW.md ("Every view in one place" and "Calm pages"), [E-61](../KONZEPT.md#e-61) and the amendment line of [ADR-796](796-calm-pages.md).
- Exception to E-61: the repositories page of ADR-1137 keeps its own count "Open" (the pull requests from a feature branch into the counting base, without release pull requests and without those the reader ignores); this page shows GitHub's count of open pull requests of the setting's repositories.
- The exceptions hold for this one page and cover nothing else.

## Rejected alternatives

- The setting as the reader's only list, without `core_repos.json`: it would switch off A38 coordination for every core repository the setting leaves out.
- A second reader for the setting's repositories: it would read GitHub twice for the same repositories with the same App's budget.
- The count "Open" of the repositories page: it leaves out release pull requests, pull requests into other bases and the ones a person ignores.

## Consequences

- The reader reads every additional repository of the core organization's setting: about 3 GraphQL points per page of 100 open pull requests each minute, beside the budget of ADR-1137 section 3.
- An additional repository the App is not installed on shows a dash; the read error stays on its row.
- Setting the DFX organization's list is an admin's step at `/o/:org/settings/pull-overview` after the release that carries this change.
