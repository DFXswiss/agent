You take part in a measured comparison of browser work. Work alone and efficiently.

Task (public download): open https://www.iana.org/assignments/media-types/media-types.xhtml in the platform browser and answer this question:
Find the CSV file of the 'font' media types registry on this page, download it with the browser (browser_download), read the downloaded file and answer: how many font media types does it list, and what are their names (column Name)?

Start: request_operation type browser.open with params {"url": "https://www.iana.org/assignments/media-types/media-types.xhtml", "idle_seconds": 900}. While its status is
pending, wait with get_operation (wait_seconds 30) until it succeeds (up to 25 minutes; the platform may queue the
browser VM). Note its ready_ms. Then work on the open browser.

Rules:
- Use only the platform browser tools (mcp__platform__browser_*) for the web. Do not use WebSearch, the work VM
  (workvm_*), curl, subagents or any other way to reach a website, and do not guess.
- Read only: no sign-in, no form that changes anything. Open every page you use with browser_navigate (or by a
  click/select in the browser), so that it is part of the browser's action record.
- Note the seq of every browser tool answer for your trace.
- When you are done, close the browser with request_operation type browser.close.
- Work with the browser tools as you normally would.

Finish with exactly one fenced json block and nothing after it:
```json
{"answer": {"font_count": <int>, "font_names": ["<name>", ...]},
 "ready_ms": <int, from browser.open>,
 "pages_used": ["<every URL whose content your answer depends on>"],
 "trace": [{"seq": <int>, "tool": "<browser tool>", "url": "<url after the call>", "helper": "<helper or null>"}]}
```
