# PR-LINKS – contract changes (the hub serves the outcome and the links of pull requests)

Decision: rule E-58 of the concept, `KONZEPT.md#e-58` (every business figure, state or rule is computed once by the hub
and served on a route; the web client and `agent-platform` only show it), area M10 of
`docs/platform/frontend-logic-inventory.md`, ADR-084 section 2.
What became of a linked pull request was stored on the
hub since HOT-53 (`hub.pr_link.outcome`, `outcome_at`, migration `0058_task_completion`) but not served, so both
clients asked a device for the state of a pull request the hub already knew as merged or closed; and the situation
view read every link of a workgroup to filter out the links of each task.

## API (`api/objects.json`)
- `pr_link_row` adds two required fields, read from the stored link (nothing new is stored, no migration):
  - `outcome`: `merged` or `closed` as the device that registered the link reported it (`POST /v1/device/pr-outcomes`);
    null while the pull request is open or nothing was reported, and for a person's link (no device reports it);
  - `outcome_at`: GitHub's time of the outcome; null exactly when `outcome` is null.
  - A merge the hub booked from the conflict watch before the device reported it (ADR-608, HOT-53) carries the hub's time of the read as `outcome_at` until the device's report brings GitHub's time.
    The same two fields are in every other form of a link: `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`,
    `GET /v1/device/pr-links/{wg}/{epoch}/{tag}`, the `link` of `POST /v1/workgroups/{wg}/pr-links` and of
    `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`.
    A device's link has both null or both set (`merged`/`closed` with a time); a person's link has both null (no device
    reports its outcome).
- `task_row` adds the required `pr_links` (the number of the task's links) and `pr_open` (the number of those without
  an outcome), integers of at least 0, in every task row: the task read and lists, the main agents, the attention rows
  and the `task` frame.
  Every change of a task's links (a new, replacing or removed link, an outcome) sends the task's
  `task` frame, so the counts stay current; before, only a task with a "no PR" mark got that frame.

## Fixtures
- `api/workgroup-pr-links.response/valid/outcomes.json`: the links of one task - merged, closed, open and a person's -
  with written-out outcomes, sealed under the `workgroup_key` of `contracts/vectors/context.json`.
  The one
  fixture the hub (`tests/platform/hub/contexts/test_pr_links.py`, which produces it), the web client
  (`web/tests/ui/pull-outcomes.test.tsx`, which renders it) and the tool (`tests/platform/tool/test_pulls.py`, which
  prints it) check.
  `api/task-get.response/valid/pr-links.json` carries the task row of that task with its counts.
- The old form is refused: `api/workgroup-pr-links.response/invalid/without-outcome.json` (a row without `outcome` and
  `outcome_at`), `invalid/outcome-without-time.json`, `invalid/time-without-outcome.json`,
  `invalid/outcome-unknown.json`, `api/workgroup-pr-link.response/invalid/without-outcome.json`,
  `api/device-pr-link.response/invalid/without-outcome.json`,
  `api/workgroup-pr-involvement.response/invalid/without-outcome.json` (a `link` without the two fields), and for the
  task row
  `api/task-get.response/invalid/without-pr-counts.json` (the old form), `invalid/without-pr-open.json` and
  `invalid/pr-links-negative.json`.
  Every other fixture that holds a link or a task row carries the new fields (a link
  without an outcome, a task row with `pr_links: 0, pr_open: 0`).

## Clients
- The web client refuses a link row without the two fields (`isLinkRow`), shows a link with an outcome as merged or
  closed without asking a device (`core/pulls/view.ts` `displayOf`; "Check again" still asks one when a person wants
  the full state), and reads the links of a situation-view entry from the task (`GET .../pr-links?task=`) only when its
  row names some (`pr_links`, `ui/screens/home/PullLine.tsx`) and counts the rest from that number; the workgroup-wide
  read and its per-task filter (`ensureLinks`, `taskLinks`, `ALL_LIMIT`, `MAX_PAGES` and the filter of
  `selectTaskLinks`) are removed.
- `agent-platform` prints `outcome` and `outcome_at` with every link and reads no device state for a link with an
  outcome (`pr list`, `pr show`); `task show` prints `pr_links` and `pr_open`.

## Rollout
The hub is released before the web client, which refuses a link row without the new fields; `agent-platform` treats a
link of an older hub as one without an outcome and prints null for the task counts.
