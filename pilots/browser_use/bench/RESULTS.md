# Results of the comparison (2026-12-02, DFX runner)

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
   to the profile check as a machine. Fixed in this pull request (`machine()`; regression tests in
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
