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

## Why expressions with a header

The runner records each `browser_evaluate` call as one `browser.action` entry, but keeps only the first 1024
characters of the expression (`EVENT_TEXT_LIMIT`) and not its result. A helper expression therefore starts with
`/*dfx-bu:<name>@<sha8>*/`: the record names the helper and the exact code version (`sha8` of the built template)
even though the body is cut. The helpers never fetch or navigate, so every page whose content is used was opened with
`browser_navigate` and has its own entry with URL and picture.

## Build and test

```sh
python3 pilots/browser_use/build.py            # regenerate dist/
python3 pilots/browser_use/build.py --check
pip install playwright && playwright install chromium   # only for the browser tests
pytest tests/pilots -q
```
