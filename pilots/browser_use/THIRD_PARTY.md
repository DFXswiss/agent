# Third-party code in the Browser Use pilot

## browser-use/browser-harness

- Source: https://github.com/browser-use/browser-harness, commit `83bd7548823fd9fee65463014a79c35ff338ec3d`
  (2026-11-29).
- Adapted into `helpers.js` (rewritten for one `browser_evaluate` call, no CDP):
  - `page_info`: the fields of `_PAGE_INFO_JS` and `page_info` in `src/browser_harness/helpers.py` lines 207-231
    (`url`, `title`, `w`, `h`, `sx`, `sy`, `pw`, `ph`), plus `ready`.
  - `shown` (shared by the helpers): the visibility test of `wait_for_element` in `src/browser_harness/helpers.py`
    lines 603-631 (`checkVisibility({checkOpacity, checkVisibilityCSS})` with the computed-style fallback). Its
    polling was adapted as the helper `wait_for` until the follow-up of #425 removed that helper in favour of the
    existing tool `browser_wait`.
- Adopted as a pattern, not as code: small core helpers plus a SKILL.md that tells the agent when to use them
  (`SKILL.md` of browser-harness, "Core helpers stay short").
- Deliberately not taken: the CDP daemon, `cdp()`/`js()` over a websocket, `http_get` (a fetch outside the recorded
  browser), the cloud browsers and captcha solver, telemetry, `report_run`/`report_issue` feedback, recordings.

```
MIT License

Copyright (c) 2026 Browser Use

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
