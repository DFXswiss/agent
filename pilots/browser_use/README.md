# Pilot: Browser Use helpers on the platform browser

A small, reproducible pilot: selected helpers from the MIT-licensed Browser Use / browser-harness project, used by a
Claude Code session through the existing controlled platform browser (ADR-085), compared with the baseline path that
uses the `browser_*` tools alone.

## Boundaries

- Every browser action runs through the existing `browser_*` tools in the temporary browser VM: live picture,
  encryption, isolation and the `browser.action` record stay as they are. The helpers are page-side JavaScript passed
  to `browser_evaluate`; there is no CDP connection from the session, no Browser Use Cloud, no further model access
  and no change to the browser image (`workvm-browser`).
- The pilot itself needs no runner change. Its first pull request, #425, fixed one runner fault the pilot found
  (`src/agent_runner/workvm/journal.py`, see "Blockers and platform faults"); like everything here it reaches
  production only after a human merge and a release. The follow-up #460 changes no runner or image code.
- Only public pages, read-only, without sign-in.

## Reused and new

| What | Where | Reused or new |
|---|---|---|
| `browser_evaluate` (one expression, JSON answer ≤ 24000 characters) | `images/workvm/files/usr/local/bin/workvm-browser:51`, `:672-679`; ADR-085 section 3 | reused, unchanged |
| `browser_navigate`, `browser_download`, `browser_click`, `browser_select`, `browser_type` | ADR-085 section 3; `images/workvm/files/usr/local/bin/workvm-browser:565`, `:723`, `:582`, `:629`, `:600`; record in `src/agent_runner/workvm/browser.py:162-178` | reused, unchanged |
| `browser_wait` (wait for a text, a URL or a time) | ADR-085 section 3; `images/workvm/files/usr/local/bin/workvm-browser:655`; record in `src/agent_runner/workvm/browser.py:183` | reused, unchanged: the only way the helpers wait for a page state; there is no waiting helper (follow-up of #425, #460) |
| The record keeps 1024 characters of the expression | `src/agent_runner/workvm/browser.py:95` (`EVENT_TEXT_LIMIT`), `:158-188` (`describe`) | reused; the header `/*dfx-bu:<name>@<sha8>*/` is new and fits into it |
| `page_info` fields | browser-harness `src/browser_harness/helpers.py:207-231` | adapted (MIT, `THIRD_PARTY.md`) |
| Visibility test of `shown` | browser-harness `src/browser_harness/helpers.py:603-631` (`wait_for_element`) | adapted (MIT, `THIRD_PARTY.md`) |
| Shared `clip`, `shown`, `root`, `limit`, `count`, `url`, `fit` | `pilots/browser_use/helpers.js:20-91` (`count` `:54-62`, `url` `:64-74`) | new (`shown` adapted, above) |
| `page_info` | `pilots/browser_use/helpers.js:93-103` | adapted (above) |
| `text`, `links`, `tables`, `items`, `pager`, `downloads` | `pilots/browser_use/helpers.js:105-146`, `:148-174`, `:176-223`, `:225-258`, `:260-291`, `:293-319` | new |
| Expression builder with record header (`_compact`, `_opening`, `parse`, `load`, `render`, `identify`, `catalog`, `markdown`, `outputs`, `main`) | `pilots/browser_use/build.py:55`, `:70`, `:85`, `:119`, `:134`, `:147`, `:153`, `:164`, `:176`, `:183` | new |
| Comparison: public fetch, scenarios, truth, prompts, scoring, coverage, report | `pilots/browser_use/bench.py:43`, `:59`, `:100-146`, `:192-220`, `:223-333`, `:263`, `:345`; data in `bench/` | new |
| Test dependency `playwright>=1.65` (Chromium for the helper tests) | `pyproject.toml:31` (extra `test`) | new |
| Tests of the review fixes (#460, #483): no waiting helper, `shown` fallback, limits (also booleans and other non-numbers), unparsable links, a selector that names the table, repeated rows, a script or mail link as pager; fixtures `/pager-parent`, `/pager-script`, `/pager-rel-disabled`, `/broken`, `/repeat`; `CI` makes a missing Chromium fail | `tests/pilots/test_browser_use_helpers.py:204`, `:209`, `:216`, `:231`, `:243`, `:248`; fixtures `:128-140`; pager cases `:409-421`; coverage calls `:490-499`; `launch` `:147` | new |
| Machine `target` only for work VM tools (`machine` and its two callers) | `src/agent_runner/workvm/journal.py:373-379`, `:325-330`, `:404` | fix of existing code |

## Contents

| File | Purpose |
|---|---|
| `helpers.js` | The helpers (`page_info`, `text`, `links`, `tables`, `items`, `pager`, `downloads`) between markers. |
| `build.py` | Builds one `browser_evaluate` expression per helper with the record header `/*dfx-bu:<name>@<sha8>*/`. |
| `dist/` | The built expressions (`helpers.json`, `HELPERS.md`); `build.py --check` proves they match `helpers.js`. |
| `SKILL.md` | The instructions a session follows to use the helpers. |
| `THIRD_PARTY.md` | Origin and MIT license of the adapted code. |
| `bench.py` | The comparison: scenarios, prompts of both arms, ground truth, scoring, coverage and the report. |
| `bench/prompts/` | The exact prompts the runs are started with (`bench.py prompts`). |
| `bench/truth.json` | The ground truth taken from the public sources (`bench.py truth`). |
| `bench/runs-*.json`, `bench/RESULTS.md` | Recorded runs and their report (`bench.py report`). |

## Why expressions with a header

The runner records each `browser_evaluate` call as one `browser.action` entry, but keeps only the first 1024
characters of the expression (`EVENT_TEXT_LIMIT`) and not its result. A helper expression therefore starts with
`/*dfx-bu:<name>@<sha8>*/`: the record names the helper and the exact code version (`sha8` of the built template)
even though the body is cut. The helpers never fetch or navigate, so every page whose content is used was opened with
`browser_navigate` and has its own entry with URL and picture.

## The comparison

Three public, read-only scenarios, each run once per arm with the same model (`claude-opus-5-5`), every run in a
fresh subagent session of the platform with its own platform browser:

| Scenario | Start page | Question (abridged) |
|---|---|---|
| `multipage` | quotes.toscrape.com | Follow all pages: total quotes, Einstein quotes, pages he appears on. |
| `table` | datatables.net Ajax example | Ajax-loaded, paged table: London employees, highest salary among them. |
| `download` | IANA media types registry | Download the `font` registry CSV with `browser_download` and read it. |

- **Arms.** `baseline`: the `browser_*` tools as usual (snapshots, ad-hoc `browser_evaluate` allowed). `helpers`: the
  same tools plus `SKILL.md` and the built expressions in the prompt. Everything else in the prompt is identical
  (`bench/prompts/`).
- **Success.** Every answer field equals the ground truth (strings case- and space-insensitive, lists as sets).
  `bench.py report` scores against the `truth` stored in the runs file, a copy of `bench/truth.json` taken when the
  runs were made, so an old runs file keeps its score when the public sources change; `bench.py truth` fetches it
  again for a new runs file.
- **Runtime.** From the session's creation to the end of its turn (platform `get_usage` `created_at`, subagent
  `finished_at`); it includes the browser VM start.
- **Model usage.** The platform's `get_usage` row of the session: requests, input/output/cache tokens, cost. The
  helper arm's longer prompt is part of its cost.
- **Record coverage.** From the trace each run reports (`seq` of every tool answer = the `browser.action` key):
  pages used for the answer that have a recorded browser call with that URL, seq gaps (calls not reported), and
  `browser_evaluate` calls that name a helper (identifiable in the record by the header). Reading the encrypted
  `browser.action` events themselves needs `task:read` in the web or `agent-platform browser show`; the subagent
  sessions of this pilot cannot read them.

Reproduce: `python3 pilots/browser_use/bench.py prompts`, start one subagent per prompt with the same `model_id`,
put each final text, `finished_at` and `get_usage` row into a runs file (see `bench/runs-*.json`) and run
`python3 pilots/browser_use/bench.py report <runs file>`.

## Results (2026-12-02)

Full table, notes and conclusion: [`bench/RESULTS.md`](bench/RESULTS.md). In short, on the DFX runner with
`claude-opus-5-5`:

- **Success:** 6 of 6 runs correct, both arms.
- **Model usage:** the helper arm cost 30–136 % more, because each helper is an expression of 1–2 KB that the model
  repeats as output in every `browser_evaluate` call (output tokens 2.3–3.9× in multipage and table).
- **Runtime:** no clear direction (download faster with helpers, multipage and table slower; table/helpers was hit by
  two platform faults).
- **Record coverage** (from the traces the runs reported, not from reading the record): better with helpers. Every
  helper expression starts with its header, so each of the 15 reported helper calls is identifiable in its
  `browser.action` entry; the helper run of the table scenario read only rendered rows, while the baseline read 47
  rows from the page's in-memory data that were never rendered.
- **Next step** (not in this pilot): offer the helpers by name (an init script of `workvm-browser` or a runner tool
  `browser_helper {name, args}`), so the model sends a few tokens instead of the code.
- **Repetition on the merged state `9dbe455`** (`bench/runs-2026-12-02-merge-9dbe455.json`):
  - The helpers and prompts were the merged ones, and the runs were strictly sequential.
  - Success: 6 of 6 runs correct again.
  - Cost of the helper arm: +20 to +406 % (total +155 %). Net time was longer in all three scenarios.
  - Element targets were still refused, because the `journal.py` fix needs a release.
  - Decision: the copy-paste helpers are not taken into production (see `bench/RESULTS.md`).
- **Third measurement with the corrected helpers** (`bench/runs-2026-12-02-fixed-103b6ae.json`, review findings fixed,
  no `wait_for`): 6 of 6 runs correct again; the helper arm cost +4 to +157 % (total +87 %); its net time
  was shorter only in download (38 s against about 57 s) and longer in multipage and table. The decision stands.

## Blockers and platform faults

- The first attempt failed in both arms: the browser VM came up after 643 s while the runner's capacity queue was full
  (`bench/runs-2026-12-02-attempt1.json`). The second attempt opens the browser explicitly and waits.
- Browser actions with an element `target` never worked: the runner's journal dropped the key `target` of every tool
  (the work VM machine selector of ADR-325). #425 fixes it in `src/agent_runner/workvm/journal.py` with regression
  tests (merged in `9dbe455`); it reaches production only after a release, so the later runs still saw the fault.

## Build and test

```sh
python3 pilots/browser_use/build.py            # regenerate dist/
python3 pilots/browser_use/build.py --check
pip install -e ".[test]"                       # includes playwright
playwright install chromium                     # or a Chrome/Chromium on the PATH
pytest tests/pilots -q
```

`tests/pilots/test_browser_use_helpers.py` runs every helper in Chromium against local fixture pages, checks that
every answer stays within the `browser_evaluate` limit, and measures V8 block coverage of the helper code
(`test_every_block_of_every_helper_runs` fails for any block that never ran). Without a Chromium the browser tests are
skipped locally, but fail where the variable `CI` is set (GitHub Actions sets it), so the coverage gate cannot pass
there without running; GitHub's Ubuntu runners have Google Chrome, which the tests use when Playwright's own Chromium
is missing.
