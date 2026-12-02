# Pilot: Browser Use helpers on the platform browser

A small, reproducible pilot: selected helpers from the MIT-licensed Browser Use / browser-harness project, used by a
Claude Code session through the existing controlled platform browser (ADR-085), compared with the baseline path that
uses the `browser_*` tools alone.

## Boundaries

- Every browser action runs through the existing `browser_*` tools in the temporary browser VM: live picture,
  encryption, isolation and the `browser.action` record stay as they are. The helpers are page-side JavaScript passed
  to `browser_evaluate`; there is no CDP connection from the session, no Browser Use Cloud, no further model access
  and no change to the runner, the image or production.
- Only public pages, read-only, without sign-in.

## Contents

| File | Purpose |
|---|---|
| `helpers.js` | The helpers (`page_info`, `wait_for`, `text`, `links`, `tables`, `items`, `pager`, `downloads`) between markers. |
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
- **Success.** Every answer field equals `bench/truth.json` (strings case- and space-insensitive, lists as sets).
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
- **Record coverage:** better with helpers: every helper call is named by its header in the record, and the helper run
  of the table scenario read only visible rows, while the baseline read 47 rows from page memory that appear in no
  picture of the record.
- **Next step** (not in this pilot): offer the helpers by name (an init script of `workvm-browser` or a runner tool
  `browser_helper {name, args}`), so the model sends a few tokens instead of the code.

## Blockers and platform faults

- The first attempt failed in both arms: the browser VM came up after 643 s while the runner's capacity queue was full
  (`bench/runs-2026-12-02-attempt1.json`). The second attempt opens the browser explicitly and waits.
- Browser actions with an element `target` never worked: the runner's journal dropped the key `target` of every tool
  (the work VM machine selector of ADR-325). This pull request fixes it in `src/agent_runner/workvm/journal.py`
  with regression tests; it reaches production only after a human merge and a release.

## Build and test

```sh
python3 pilots/browser_use/build.py            # regenerate dist/
python3 pilots/browser_use/build.py --check
pip install playwright && playwright install chromium   # only for the browser tests
pytest tests/pilots -q
```
