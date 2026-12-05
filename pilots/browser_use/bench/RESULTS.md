# Results of the comparison (2026-12-02, DFX runner)

The first part below is the measurement recorded with the pull request (#425, helpers of commit `7cdf730`). The
section [Repetition on the merged state `9dbe455`](#repetition-on-the-merged-state-9dbe455) repeats it with the
helpers and prompts as merged; the first measurement stays as it was recorded.

Both measurements name the helper versions they ran (`<name>@<sha8>`) and the commit of their prompts. The helpers
changed again after them (review findings: no `wait_for`, robust URLs, limits and pager), so `dist/` and
`bench/prompts/` now carry newer versions; the prompts of a measurement are those of its commit
(`git show 7cdf730:pilots/browser_use/bench/prompts/…`, `git show 9dbe455:…`).

Generated with `python3 pilots/browser_use/bench.py report pilots/browser_use/bench/runs-2026-12-02.json`; the runs
file holds the session IDs, the `get_usage` rows and each run's answer and trace. One run per scenario and arm, so the
figures show a direction, not a statistic.

The runs used the prompts and helpers of commit `7cdf730` (`items@4c829c3b`, `tables@64957ffd`, `text@49b5d644`,
`wait_for@644a645f`, `downloads@ab4782ae`). The first review afterwards changed the helpers (bounded answers, `pager`
for script buttons, answers wrapped as `{links|tables|items|downloads, truncated}`), so `dist/` and `bench/prompts/`
now carry newer versions; a new run would use those.

Model of every run: `claude-opus-5-5`.

| Scenario | Arm | Success | Fields | Runtime s | VM start s | Net s | Requests | Input tok | Output tok | Cache read tok | Cache write tok | Cost USD | Browser calls | Evaluate (helper) | Pages recorded | Seq gaps |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| multipage | baseline | yes | 3/3 | 88.60 | 17.52 | 71.10 | 14 | 28 | 4351 | 630692 | 26794 | 0.35 | 19 | 10 (0) | 10/10 | 1 |
| multipage | helpers | yes | 3/3 | 213.80 | 29.99 | 183.80 | 15 | 30 | 10204 | 815022 | 40016 | 0.57 | 20 | 10 (10) | 10/10 | 2 |
| table | baseline | yes | 3/3 | 264.50 | 179.27 | 85.20 | 13 | 26 | 2306 | 617186 | 42245 | 0.38 | 6 | 2 (0) | 1/1 | 1 |
| table | helpers | yes | 3/3 | 305.60 | 135.39 | 170.20 | 26 | 52 | 9063 | 1829049 | 70381 | 0.90 | 25 | 4 (4) | 1/1 | 1 |
| download | baseline | yes | 2/2 | 159.00 | 90.34 | 68.70 | 8 | 16 | 1405 | 330409 | 20528 | 0.20 | 2 | 1 (0) | 1/2 | 1 |
| download | helpers | yes | 2/2 | 114.20 | 84.04 | 30.20 | 9 | 18 | 1974 | 419881 | 26290 | 0.25 | 3 | 1 (1) | 0/2 | 1 |

Notes on the columns:

- *Seq gaps*: seq 1 of every run is the page load of the explicit `browser.open {url}`, which the sessions did not list
  as a tool answer. The second gap of multipage/helpers is seq 21, a `browser_evaluate` whose answer was lost to a
  dropped connection.
- *Pages recorded* (download): the CSV is fetched by `browser_download`; the record keeps its URL in the entry's
  `target`, but the run trace only reports the page URL after the call, so the CSV counts as "not recorded" in both
  arms. The helper run listed the start URL `…/media-types.xhtml`, which redirects to `…/media-types`; the trace
  shows the redirected URL. Both are limits of the trace-based measure, not of the browser record.
- *Runtime* includes the browser VM start (`VM start s`, the `ready_ms` of `browser.open`); *Net s* is without it.
  The start times (17–179 s) show the load of the runner during the runs.

## What the figures say

1. **Success: equal.** Both arms answered all three scenarios correctly. The model solves these read-only tasks
   without the helpers; in all three baseline runs it read the pages with its own short `browser_evaluate` code
   (13 calls) rather than with snapshots.
2. **Model usage: the helpers cost more in this form.** Cost +63 % (multipage), +136 % (table), +30 % (download);
   output tokens 2.3–3.9× (multipage, table). The cause is the transport: a helper is a full expression of about
   1–2 KB that the model has to repeat as output in every `browser_evaluate` call, plus about 3.5 k tokens of helper
   text in the prompt. The baseline's ad-hoc expressions are a few lines. The table/helpers run is also inflated by
   two platform faults (below): of its 25 browser calls, 7 are refused actions and 8 the coordinate workaround.
3. **Runtime: no clear direction.** Net time was longer with the helpers in multipage (output tokens) and table
   (platform faults), shorter in download (30 s vs. 69 s, the `downloads` helper found the link in one call).
4. **Record coverage: better with the helpers** (derived from the traces the runs reported; the encrypted
   `browser.action` events were not read, the subagent sessions cannot read them, a person with `task:read` can check
   them in the web or with `agent-platform browser show`). The runs reported 15 helper calls; a helper expression
   starts with its header (`/*dfx-bu:<name>@<sha8>*/`, built by `build.py`, well within the 1024 characters the
   record keeps), so each of them is identifiable in its entry. The baseline's 13 ad-hoc expressions are recorded too,
   but only as code. In the table scenario the baseline read all 57 rows from the page's in-memory Ajax data, so 47 of
   the rows it used were never rendered; the helper run filtered with the search box and read the two result pages
   with `tables`, which reads rendered, visible rows only. Whether every one of those rows is also inside the
   viewport picture of an entry (960 px wide, the viewport only) was not checked.

## Conclusion for agent.dfx.swiss

- Keep the controlled path: the pilot shows that Browser Use–style helpers work entirely through `browser_evaluate`
  with live picture, encryption, isolation and record intact; no CDP from the session is needed.
- Do not ship the helpers as copy-paste expressions: their token cost outweighs the benefit for this model. The
  saving needs the helpers *by name*: a page-side library installed by `workvm-browser` (an init script of the
  persistent context) or a small runner tool `browser_helper {name, args}` that expands the built expression, so the
  model sends a few tokens and the record still carries the header. That is a change of runner and image (ADR-085
  section 5) and therefore a follow-up with its own review, not part of this pilot.
- The record-coverage rule ("read what is rendered, open every page with `browser_navigate`") is worth adopting in
  the harness rules independently of the helpers.

## Platform faults found during the runs

1. **Element targets never reached the browser** (both table runs): `src/agent_runner/workvm/journal.py` removed the
   key `target` from the arguments of every work VM *and* browser tool (the machine selector `target: vm|mac` of
   ADR-325), so `browser_click`/`type`/`select`/`hover`/`scroll`/`upload`/`download` with a `target` always failed
   with "target must be a ref of the last snapshot (e12) or a Playwright selector", and the element target was passed
   to the profile check as a machine. Fixed in #425 (`machine()`; regression tests in
   `tests/platform/runner/workvm/test_journal.py`). It reaches production only after a human merge and a release.
2. **Browser VM start under load**: attempt 1 (`runs-2026-12-02-attempt1.json`) failed in both arms because the
   browser VM came up only after 643 s (`ready_ms` 643329; ADR-085 targets 10 s) while the capacity queue was full;
   every browser call timed out first. The runs of attempt 2 open the browser explicitly and wait for it.
   A single sequential probe (operation `01a236c8-ed21-77a7-b23a-68292a4eb16e`, requested 12:44:27 UTC, one explicit
   `browser.open` of the main session while no other run of this pilot was active) came up after `ready_ms` 318977
   (5.3 min, open at about 12:49:46 UTC); once open, `browser_navigate` answered at once (`ok: true`, seq 2), and the
   browser was closed at 12:49:58 UTC. So the long wait also happens without a parallel start from this pilot and lies
   in the VM start, not in the open browser; whether parallel starts in the shared capacity queue add to it, one
   probe cannot tell.
3. One `browser_evaluate` refused by a hook before it ran, one dropped connection, and one lost browser VM
   (`vm_lost` restart) during attempt 2; all recovered by repeating the call.

## Repetition on the merged state `9dbe455`

Generated with `python3 pilots/browser_use/bench.py report pilots/browser_use/bench/runs-2026-12-02-merge-9dbe455.json`
(runs of 2026-12-02, 15:37–15:53 UTC). What is the same as above: scenarios, scoring and model (`claude-opus-5-5`).
What changed:

- **Helpers and prompts as merged.** At `9dbe455`, `build.py --check` is clean and `bench.py prompts` writes no
  change. The helpers are `downloads@70c21dc9`, `items@38e3e969`, `links@b6a59016`, `page_info@514cc745`,
  `pager@711e1efb`, `tables@d03529c3`, `text@8bca0add` and `wait_for@0daea481`.
- **Truth fetched again.** `bench.py truth` at 15:37 UTC returned `bench/truth.json` unchanged.
- **One subagent session per run.** Each prompt of `bench/prompts/` was its first instruction.
- **Strictly sequential runs.** One browser VM at a time. Every run opened the browser explicitly with `browser.open`
  and waited for the operation result.

| Scenario | Arm | Success | Fields | Runtime s | VM start s | Net s | Requests | Input tok | Output tok | Cache read tok | Cache write tok | Cost USD | Browser calls | Evaluate (helper) | Pages recorded | Seq gaps |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| multipage | baseline | yes | 3/3 | 39.30 | 2.03 | 37.30 | 7 | 14 | 4029 | 306000 | 27601 | 0.28 | 19 | 10 (0) | 10/10 | 1 |
| multipage | helpers | yes | 3/3 | 117.70 | 15.73 | 102.00 | 14 | 28 | 12932 | 790174 | 43783 | 0.64 | 20 | 10 (10) | 10/10 | 1 |
| table | baseline | yes | 3/3 | 15.30 | 3.15 | 12.10 | 4 | 8 | 798 | 158879 | 20981 | 0.15 | 1 | 1 (0) | 1/1 | 1 |
| table | helpers | yes | 3/3 | 282.50 | 212.41 | 70.10 | 24 | 48 | 7269 | 1561120 | 62894 | 0.77 | 16 | 2 (2) | 1/1 | 1 |
| download | baseline | yes | 2/2 | 165.80 | 147.86 | 17.90 | 10 | 20 | 1632 | 429127 | 21633 | 0.23 | 2 | 1 (0) | 0/2 | 1 |
| download | helpers | yes | 2/2 | 90.00 | 66.28 | 23.70 | 8 | 16 | 2245 | 392174 | 29653 | 0.27 | 3 | 1 (1) | 0/2 | 1 |

The columns mean the same as above. Seq gap 1 is the page load of `browser.open` in every run. Pages recorded 0/2 in
download has the same trace-only cause as above.

### What the repetition says

1. **Success is equal again: 6 of 6 runs are correct.**
2. **The helpers cost more, and by more than in the first measurement.**
   - Cost per scenario: +127 % (multipage), +406 % (table), +20 % (download).
   - All three runs together: 0.66 USD (baseline) against 1.68 USD (helpers), +155 %.
   - Output tokens: 3.2× (multipage), 9.1× (table), 1.4× (download).
   - The cause is the same transport cost as in the first measurement. Each `items` call repeats a helper expression
     of about 2 KB, and the helper prompt carries about 18 KB of skill and code.
   - The table baseline needed one call. It read all 57 rows from the page's DataTables data in memory, so 47 of them
     were never rendered. That makes the gap there extreme.
3. **Net time was longer with the helpers in all three scenarios:** 102 s against 37 s, 70 s against 12 s, and 24 s
   against 18 s. In the first measurement download was faster with the helpers. One run per arm cannot settle that.
4. **Record coverage is better with the helpers, as before.**
   - The runs reported 13 helper calls, each sent with its header.
   - The table helper run showed all 57 rows on screen (100 entries per page) before it read them with `tables`. The
     baseline read data that was never rendered.
   - The decrypted record confirms the markers in both measurements: 16 (first) and 13 (repetition) in the helper
     sessions, none in the baseline sessions (see "Record check" below).
5. **Browser start is separate from runtime.** The `browser.open` waits ranged from 2 s to 212 s while the workgroup
   ran many other sessions; the work VM of this verification queued at capacity position 3 at the same time. The
   runtime column contains them; *Net s* does not.

### Platform faults during the repetition

1. **Element targets were still refused** (table/helpers, seq 3–8).
   - Every `browser_type`, `browser_select` and `browser_click` with a `target` was refused, both for refs of the
     latest snapshot (`e50`, `e51`) and for CSS selectors. The error was `target must be a ref of the last snapshot
     (e12) or a Playwright selector`.
   - This is fault 1 above, which #425 fixes in `src/agent_runner/workvm/journal.py`. The fix is on `develop` from
     `9dbe455` but did not run on the runner that served these sessions, which needs a release.
   - The run worked around it with a coordinate click on the page-length select and the keys End and Enter (seq 13–15).
2. **A `tables` selector that names the table itself finds nothing** (table/helpers, seq 16).
   - `tables {"selector": "#example"}` returned no table, because the helper searched below the root element only.
   - With `{}` it worked (seq 17).
   - Fixed in `103b6ae`: the root counts when it is a table. The test is
     `test_a_selector_that_names_the_table_reads_it`, and `SKILL.md` now documents it.

### Record check: the `browser.action` events

Two independent checks of the record, both after the runs:

- **Content check of the first measurement and of the repetition.** A person with `task:read` decrypted the events of
  the six original sessions and of the six repetition sessions with `agent-platform browser show`.
- **Count check of both measurements.** The platform audit keeps one `event.append` row with `kind: browser.action`
  per recorded browser call: session, time and size of the encrypted event, not its content. These rows were counted
  with `list_audit` per session and compared with the highest `seq` of each run's trace. Seq 1 is the page load of
  `browser.open`.

**First measurement, content (`agent-platform browser show`):**

- 82 valid `browser.action` entries across all six sessions: multipage 20 (baseline) / 22 (helpers), table 7 / 26,
  download 3 / 4.
- `invalid`, `locked` and `unverified`: 0 in every session.
- 16 helper markers (`/*dfx-bu:<name>@<sha8>*/`): multipage 11, table 4, download 1. None in a baseline session.
- The traces reported 15 helper calls (multipage 10, table 4, download 1). The one extra marker is seq 21 of
  multipage/helpers (below).

**Repetition (`9dbe455`), content (`agent-platform browser show`):**

- 67 valid `browser.action` entries across the six sessions:
  - multipage: 20 (baseline) / 21 (helpers)
  - table: 2 / 17
  - download: 3 / 4
- `invalid`, `locked` and `unverified`: 0 in every session.
- 13 helper markers: multipage 10, table 2, download 1. None in a baseline session.
- The markers equal the 13 helper calls the traces reported (10 / 2 / 1).

**Both measurements, events (show) / audit rows / highest trace seq:**

| Run | Repetition (`9dbe455`) | First measurement |
|---|---|---|
| multipage baseline | 20 / 20 / 20 | 20 / 20 / 20 |
| multipage helpers | 21 / 21 / 21 | 22 / 22 / 22 (seq 21 without answer) |
| table baseline | 2 / 2 / 2 | 7 / 7 / 7 |
| table helpers | 17 / 17 / 17 | 26 / not counted / 26 |
| download baseline | 3 / 3 / 3 | 3 / 3 / 3 |
| download helpers | 4 / 4 / 4 | 4 / 4 / 4 |

- **Every browser call has its recorded event, in both measurements.** No event is missing and none is extra. Every
  audit row has `result: ok`.
- **Seq 21 of the first multipage/helpers run was recorded.**
  - Its event (11:43:37 UTC, 52634 bytes) lies between two `session.error` events (11:43:36 and 11:43:41 UTC).
  - The repeated call seq 22 has the same size, 52634 bytes. So seq 21 is the same `items` call on page 10, with its
    helper marker. It ran in the browser and was recorded, but its answer was lost with the dropped connection and did
    not reach the session.
  - That is the 16th marker. The traces count 15 because the session could not report a call without an answer.
- **Not covered.** The six sessions of the third measurement (`103b6ae`) were not decrypted. Their record is
  documented by the traces only.

## Third measurement: the corrected helpers (`103b6ae`)

The review of #425 found defects in the helpers. The follow-up #460 fixes them:

- The existing tool `browser_wait` replaces the helper `wait_for`.
- Links whose URL does not parse no longer fail `downloads`, `links` or `items`.
- Limits below 1 give the default.
- `pager` sees a control disabled on a parent and a `#` link back to the same page.
- `tables` reads a table that its selector names itself.
- `text` keeps repeated table rows and list items.

The six runs repeat the comparison with these helpers (`downloads@a5be1545`, `items@b1837b15`, `links@89861ec9`,
`page_info@514cc745`, `pager@e0b211cc`, `tables@3010b218`, `text@fc30b150`) and the prompts of commit `103b6ae`. Model,
scenarios and scoring are unchanged, and the runs were strictly sequential with an explicit `browser.open`.

Generated with `python3 pilots/browser_use/bench.py report pilots/browser_use/bench/runs-2026-12-02-fixed-103b6ae.json`
(runs of 2026-12-02, 16:59–18:27 UTC):

| Scenario | Arm | Success | Fields | Runtime s | VM start s | Net s | Requests | Input tok | Output tok | Cache read tok | Cache write tok | Cost USD | Browser calls | Evaluate (helper) | Pages recorded | Seq gaps |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| multipage | baseline | yes | 3/3 | 123.40 | 50.55 | 72.80 | 15 | 30 | 4670 | 689706 | 27453 | 0.37 | 19 | 10 (0) | 10/10 | 1 |
| multipage | helpers | yes | 3/3 | 399.60 | 284.77 | 114.80 | 22 | 44 | 14778 | 1257433 | 50379 | 0.80 | 20 | 10 (10) | 10/10 | 1 |
| table | baseline | yes | 3/3 | 471.20 | 439.25 | 32.00 | 21 | 42 | 3185 | 987132 | 34919 | 0.44 | 5 | 2 (0) | 1/1 | 1 |
| table | helpers | yes | 3/3 | 699.30 | 566.08 | 133.20 | 38 | 76 | 14220 | 2444854 | 69207 | 1.12 | 22 | 7 (6) | 1/1 | 1 |
| download | baseline | yes | 2/2 | 987.80 | 376.69 | 611.10 | 28 | 56 | 4939 | 1296812 | 27152 | 0.49 | 3 | 1 (0) | 0/2 | 1 |
| download | helpers | yes | 2/2 | 648.60 | 610.63 | 38.00 | 25 | 50 | 4388 | 1317319 | 32944 | 0.52 | 3 | 1 (1) | 0/2 | 1 |

### What the third measurement says

1. **Success is equal again: 6 of 6 runs are correct.** The fixes changed no answer.
2. **The helpers still cost more.**
   - Cost per scenario: +117 % (multipage), +157 % (table), +4 % (download). Together: 1.30 USD against 2.43 USD, +87 %.
   - Output tokens: 3.2× (multipage), 4.5× (table), 0.9× (download).
   - The cause is unchanged: every helper call repeats about 2 KB of code.
   - These figures are noisier than before. While a session waits for `browser.open`, it polls the operation every
     30 s, and each poll is a model request. The browser waits here were 51–611 s, longer than in the earlier
     measurements, so requests and cache tokens grow with the wait in both arms.
3. **Net time is shorter with the helpers only in download.**
   - multipage: 115 s against 73 s. table: 133 s against 32 s. download: 38 s against about 57 s.
   - The download baseline's net 611 s includes a failed first `browser.open` of 554 s (below); without that wait it
     is about 57 s.
4. **The corrected helpers did what the review asked.**
   - The table helper run waited for the Ajax rows with `browser_wait` (seq 3) instead of a waiting helper.
   - It then read all six table pages with `tables`, only rendered rows. It paged by screen position because every
     element `target` was still refused.
   - The table baseline again read all 57 rows from the page's memory with its own `browser_evaluate`. 47 of those rows
     were never on screen.

### Platform faults during the third measurement

1. **Element targets were still refused** in both table runs, with the same message as before. This is the
   `journal.py` fault that #425 fixes; the fix still needs a release.
2. **Every pending VM operation ended at 17:39:44 UTC with error code `timeout`.**
   - Affected: the download/baseline `browser.open` (`01a237ce-cec0-7642-9666-c09ecc2725b3`, after 554 s), both
     `test.run` checks of #460, and operations of other tasks in the workgroup (`github.bundle`,
     `test.run`).
   - At the same moment this task's work VM changed to `stopped`.
   - The download/baseline session opened the browser again (`01a237d7-7549-7808-88fb-9f548d6fd0a7`, `ready_ms` 376690)
     and finished correctly.
3. **No capacity for a browser VM.**
   - The first download/helpers session (`01a237df-408e-70c7-bf78-f30f1fe3df07`) got no browser within its 25 minutes.
   - Its `browser.open` `01a237df-5ce7-7da6-8973-0d994867d106` failed after 15 minutes with `timeout` ("No capacity for
     a work VM became free in time"). The next one was still pending when the session stopped.
   - That session answered nothing and is not in the table. A second session ran the same prompt at 18:15, once
     capacity had returned.

## Finding: no GitHub CI run for the merged state

- **No run exists.** GitHub reports no check runs and no statuses for the merge commit `9dbe455` of #425, nor for its
  PR head `919e0f2` (`get_checks` state `none`, read 2026-12-02).
- **None can be started.** `.github/workflows/test.yml` runs only on `pull_request` and on `push` to `develop` and
  `main`. It has no `workflow_dispatch`, so no run can be started for that SHA afterwards without a new push.
- **The draft is the same.** The draft #460 also reports no checks so far, on any of its heads.
- **Evidence used instead.** The checks of `test.yml` were run in isolated work VMs of the platform on exactly these
  commits:
  - on `9dbe455`: 12007 passed, coverage 87.41 %
  - on `103b6ae`: 12011 passed, coverage 87.41 %, timing 32 passed, pilot tests 48 passed

  Every run used a clean tree of that exact commit. This is not a substitute for the required GitHub checks: they
  stay pending, and no green CI is claimed.

## Decision on the helpers

- **Do not take the copy-paste helpers into production.**
  - Three measurements on the DFX runner, the last with the corrected helpers, show the same success and a model cost
    4–406 % higher per scenario (in total +86 %, +155 % and +87 %).
  - Net time is not consistently better: shorter only in download (first and third measurement), longer in
    multipage and table in every measurement.
  - The cost lies in the transport: every call repeats the code.
- **Keep them as a pilot artifact.** That is: the helpers, the build with the record header, the comparison and the
  tests.
- **Their benefit does not need the copy-paste form.** The benefit is that the record identifies each reading call
  and that only rendered content is read. The rule "read what is rendered, open every page with `browser_navigate`"
  stays worth adopting on its own.
- **Offering them by name would be a runner and image change** (ADR-085 section 5). This verification does not
  propose one. The review findings on the helpers (URL parsing, limits, the disabled pager, a selector that names the
  table, `wait_for` against `browser_wait`) are fixed, so such a change would start from corrected helpers.
