# ADR-2200: Page the subscription summary

Status: Proposed (2026-12-23), for the owner's decision between the options of section 1 of the decision.
If option 2 is accepted, it amends [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md) section 2 l and its consequences (every usable subscription is still shown, but across pages, not in one answer) and [ADR-091](091-subscriptions-at-a-glance.md) section 3e (the totals, the preview and the course are prepared by the hub, the rows come page by page).

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-30](../KONZEPT.md#e-30), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: `GET /v1/me/subscriptions/summary` takes 437-611 ms and answers 10.4 MB at the product's bound, above the 100 ms of ADR-1191 and the 8 MiB the signed clients accept.
  This proposal pages it: a background job prepares per caller the totals, sections, preview, course and ranks, and the request reads them plus one bounded page of about 100 subscriptions, which the web and the agent tool follow with a cursor.

(Numbered after its pull request, `adr/README.md`.)

## Context

The follow-up of #2028, which prepares the course of the summary in a background job (`subscriptions.prepare_courses`), so the request reads stored parts per row instead of every sample.

The rule of the owner ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md), rule E-87): every API call of the hub answers within 100 ms, every single request, as ADR-1191 section 2 measures it.
Work that needs longer moves out of the request path and its status is exposed through the Agent API (ADR-1191 section 4); a timeout, an error response or a raised bound is no repair.
ADR-1191 section 4 names "a page" as one allowed rebuild of a list, and forbids cutting what an answer contains below what the caller needs.
The frontend reads only the Agent API.

What the summary holds today (`agent_hub.subscriptions.summary`, `contracts/api/subscriptions-summary.response.json`):

- Per variant (`general`, `fable`): `subscriptions` (every row with its figure, factors and state), `orders` (the rank of every row in "least free" and "usable again"), `sections` and `groups` (the totals per category and provider), `preview` and `ahead` (the outlook per line), `history` (the course per line, with `since`, `until`, `step`).
- Once: `owner_requests` (the keys of the rows that ask the caller to act), `urgency_holds`.
- The rows: every own record of the caller (at most 200, `records.MAX_SUBSCRIPTIONS`), for the operator up to about 1,000 token files of the granted organizations, and every subscription of another owner the caller's sessions may use (`shared.usable_by`, ADR-788 section 2 l: never cut).
- The request computes every figure from the rows it reads; the client sends `names`, the keys of its sealed record names, so a record named like a token file folds with it, and the hub's verdict of each record is read at the request (`agent_hub.subscriptions.verdict`).
- `shared.SHARED_ANSWER` = 5,000 is the contracts' bound on subscriptions of other owners, "reported when exceeded, never cut"; ADR-788 assumed about 1.1 KB per item of the summary.

Measured for #2028 on a one-core VM, the whole request, warm and cold:

| Scene | Warm | Cold |
| --- | --- | --- |
| 200 own subscriptions | 19-54 ms | 50-59 ms |
| 200 own and 1,000 token files | 104-212 ms | 143-200 ms |
| 200 own, 5,000 shared, 1,000 token files | 437-611 ms | 489-577 ms |

- At the bound, rows, readings, totals and JSON alone take 0.44-0.52 s, the course 60-80 ms; about 70-85 µs per row.
- The answer at the bound is 10.4 MB, above the 8 MiB the signed clients accept.
- The real cost is about 1.7 KB per row, not the 1.1 KB `shared.py` assumes: 8 MiB carries about 4,900 rows, so with 200 own records and 1,000 token files only about 3,700 shared ones, not 5,000.
- So the summary already breaks the rule at 200 own records and 1,000 token files, without any shared subscription, and the product's bound breaks both the rule and the transfer limit.

No preparation of the whole answer fixes the bytes: 10.4 MB cannot be read and sent within 100 ms (at 1 Gbit/s the transfer alone takes about 84 ms), and it stays above 8 MiB.

## Decision

### 1. The options

**Option 1: keep one answer (today, after #2028).**

- Contract, web, ADR-788: unchanged.
- 100 ms: broken from about 1,200 rows on (104-212 ms), 437-611 ms at the bound.
- 8 MiB: broken at the bound (10.4 MB).
- Cost: none; it leaves a priority 1 defect open, which ADR-1191 section 6 does not allow.

**Option 2: page the summary (recommended).**

- The job prepares per caller what needs every row: totals, sections, groups, preview, course lines, `owner_requests` and the ranks of every row; the request reads a constant number of prepared rows plus one page of about 100 subscriptions, computed at the request.
- Contract change, web change, agent tool change; amends ADR-788 section 2 l (every usable subscription is shown, across pages) and ADR-091 section 3e.
- The fold of `names` and the verdicts the request makes today move into the job, or leave the totals and the course (section 2.6).
- 100 ms: held at every bound, since no request reads more than one page and the prepared figures; the job's statements each stay within 100 ms, as #2028 does for the course.
- 8 MiB: held; a page of 100 rows is about 170 KB.
- Cost: a contract version, the web's list and the agent tool follow pages, a job per caller; the totals may be as old as the last pass of the job, unless the job is triggered by changes (section 2.3).

**Option 3: prepare the whole answer per caller in the background.**

- The job computes the whole answer of today per caller and variant and stores it; the request returns the stored answer.
- Contract: unchanged in shape, plus the time of the preparation; web and ADR-788 unchanged.
- 100 ms: unlikely at the bound; reading and sending 10.4 MB takes longer than 100 ms, so it would be a large transfer that only the owner may exempt (ADR-1191 section 5).
- 8 MiB: still broken at the bound.
- Every figure, also the row's own, may be up to one pass (5 minutes) old.
- Cost: the job's computation per caller as today (about 0.5 s at the bound per pass and caller) and up to 10.4 MB stored per caller and pass.

**Option 4: cap the subscriptions shown.**

- The summary shows at most a fixed number of subscriptions of other owners.
- It contradicts the owner's decision in ADR-788 section 2 l ("never cut") and the ban of ADR-1191 section 4 on cutting an answer below what the caller needs.
- 100 ms and 8 MiB: held, with a cap chosen low enough.
- Cost: small in code; a session may run on a subscription the page does not show, which ADR-788 was written to end.

### 2. Option 2 in detail

#### 2.1 What the job prepares

A job of the hub, `subscriptions.prepare_summary`, keeps per caller and variant the parts of the answer that depend on every row:

- `sections` and `groups` with their totals, `usable`, `counted`, `unreadable`, `view_only`, `unverifiable` and `next_release`;
- `preview` (the outlook per line for 7 days, its `changes`, `milestones` and `held`) and the lines of `ahead` for the ranges of the web;
- the course lines of `history` for the four steps of the web (300, 1800, 7200 and 21600 s), summed from the parts #2028 stores per record and token file, so the request reads one prepared series per line instead of the parts of every row;
- `owner_requests` (its count and keys; only own records and token files ask, so at most 1,200 keys);
- the rank of every row in each order of "Sorted by" (`least_free`, `usable_again`, `name` as far as the hub knows names, section 2.4), as rows of a table keyed by caller, variant, order and rank.

The job writes one pass per caller at a time and names it (`prepared_at`, `pass`); the request reads the newest complete pass.
Every statement of the job reads and writes in batches that stay within 100 ms, as #2028 does for the course, and the job holds no lock a request waits for (ADR-1191 section 3).

#### 2.2 What the request does

- It reads the caller's newest pass: a constant number of rows per variant, independent of the number of subscriptions.
- It reads one page of rows in the asked order by rank (`rank > cursor`, at most `PAGE` rows by index) and computes their figures, factors and state at the request, as today: about 70-85 µs per row, about 8 ms for 100 rows.
- It reads `urgency_holds` as today.
- It never reads every row of the caller.

#### 2.3 How fresh the figures are

- The rows of a page are as fresh as today.
- The prepared figures are those of the last pass.
- A figure of a subscription changes only at a new reading, a change of the hub's state and at the resets and releases the outlook already knows (`changes`); the job stores the prepared totals as a series over these moments, so the request takes the value valid now, and a pass is needed only after a reading or a state change.
- The job is triggered by those changes for the callers whose rows they touch, and runs every 300 s as a floor; the answer names `prepared_at`, and the page shows it when it is older than one pass.

#### 2.4 The page and the cursor

- `PAGE` = 100 rows.
  - 100 rows cost about 8 ms of row work and about 170 KB, far within 100 ms and 8 MiB with the prepared parts.
  - It holds the ten least free that `/subscriptions` shows ([ADR-796](796-calm-pages.md)) on the first page.
  - `WindowedList` renders at most 200 rows of a group at once, so one or two pages fill a screen of `/subscriptions/all`.
  - A page of 1,000 rows would cost about 80 ms of row work alone and leave no room for the rest of the request.
- Request: `order` (`least_free`, `usable_again` or `name`, default `least_free`) and `cursor` (absent: the first page).
- Answer: `page` with `subscriptions` (the rows of the page in the order), `next` (the cursor of the next page, null after the last one) and `total` (the number of rows of the pass).
- The cursor is opaque to the client and holds the pass, the order, the variant and the last rank; a cursor of a pass that is no longer the newest continues on the newest pass from the same rank and says `restarted: true`, so the web reloads the list from the first page.
- The order by name: the names of the caller's own records are sealed, so the hub cannot rank them by name.
  - In the order `name` the first page holds every own record (at most 200, `MAX_SUBSCRIPTIONS`), which the client orders by name as today; the token files follow by their label and the subscriptions of other owners by their label `shared-<last eight characters of the ID>`, both of which the hub knows, 100 per page.
  - The search of `/subscriptions/all` over names stays in the client for the own records; for token files and subscriptions of other owners the request takes `match`, a part of the label, and pages the matching rows.
- `orders` of today (the ranks of every row) leaves the answer: the page is already in the order.

#### 2.5 Which fields move

| Field of today | With option 2 |
| --- | --- |
| `subscriptions` | `page.subscriptions`, one page |
| `orders` | removed; the page is in its order |
| `sections`, `groups` | prepared, read whole |
| `preview`, `ahead` | prepared, read whole |
| `history` | prepared lines, read whole |
| `owner_requests` | prepared, read whole |
| `urgency_holds` | unchanged |
| request `names` | stored per record, read by the job |
| request `order`, `cursor`, `match` | new |

#### 2.6 The fold of names and the verdicts

- Today the request folds a record named like a token file with that file by the keys the client sends in `names`, and reads each record's verdict at the request.
- The job cannot see a request's `names`, so the fold moves into the job: the client stores the keys of its records' names (`PUT /v1/me/subscriptions/name-keys`, the same keys it sends today) when a record or a name changes, and the job folds by the stored keys.
  - The hub keeps a key it already receives with every request today; whether it may keep it is the open case of PR 898 ("it needs a change of what is stored sealed") and part of the owner's decision.
- If the keys may not be stored, the fold leaves the totals and the course: a record named like a token file counts twice there until the token files end ([ADR-538](538-a-runner-is-only-hardware.md), P6), and only the page folds, by the keys of the request.
- The verdict comes from the database (`agent_hub.subscriptions.verdict`), so the job reads it as the request does today; a change of it triggers a pass (section 2.3).

#### 2.7 The web and the agent tool

- The web shows the prepared figures at once and the list page by page: `/subscriptions` reads the first page in the order `least_free`, `/subscriptions/all` follows `next` as the list is scrolled (`WindowedList`), and a change of "Sort by" or of the search starts from the first page.
- The start page ([ADR-1189](1189-start-page-net-free.md)) reads only the prepared figure and the course, no page.
- The agent tool: `subscriptions summary` follows `next` to the last page and prints every subscription as today (each request within 100 ms); `--sort` names the `order`; `subscriptions history` and the line of `subscriptions list` read only the prepared parts.
- Parity ([E-04](../KONZEPT.md#e-04)) holds: both show the same figures and the same rows.

#### 2.8 Migration of the clients

- A contract change note (`SUB-SUMMARY-PAGED`) and a new version of the answer; the hub, the web and the agent tool change in one release.
- A request without `order` and `cursor` (an older agent tool) gets the first page in the shape of today, `subscriptions` holding only that page, and the field `next`; the minimum version of the agent tool rises with that release, and the shape of today is removed in the next release.
- `shared.SHARED_ANSWER` and the log `subscriptions_shared_over_answer` no longer bound the summary; the list `GET /v1/me/subscriptions` keeps them until it is paged too (ADR-788 consequences), with the measured 1.7 KB per row in mind.

### 3. Recommendation

Option 2.
It is the only option that holds both the 100 ms of ADR-1191 and the 8 MiB of the signed clients at the product's bound without cutting what a caller may use, and it uses the forms ADR-1191 section 4 allows: a page, and figures prepared in the background.
Option 3 keeps the contract but neither holds 100 ms nor 8 MiB at the bound and needs an exemption only the owner can give; option 4 breaks the owner's decision of ADR-788; option 1 leaves a defect open.

## Consequences

- With option 2, ADR-788 section 2 l reads "every subscription the caller's sessions may use is shown, page by page"; nothing is cut.
- The code changes follow in pull requests of their own after the decision: the job and its tables, the route and its contract, the web, the agent tool, and the call inventory.
- Until then the summary stays over the bound from about 1,200 rows on, as measured above.
- The decision on storing the name keys (section 2.6) is needed with option 2.

## Alternatives considered

The options of section 1.
