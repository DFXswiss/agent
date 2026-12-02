You take part in a measured comparison of browser work. Work alone and efficiently.

Task (dynamic table): open https://datatables.net/examples/core/data_sources/ajax.html in the platform browser and answer this question:
The employee table on this page is loaded by Ajax and paged. How many employees work in the office London, and which of them has the highest salary (name and salary as shown)?

Start: request_operation type browser.open with params {"url": "https://datatables.net/examples/core/data_sources/ajax.html", "idle_seconds": 900}. While its status is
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
{"answer": {"london_count": <int>, "top_name": "<name>", "top_salary": "<salary as shown>"},
 "ready_ms": <int, from browser.open>,
 "pages_used": ["<every URL whose content your answer depends on>"],
 "trace": [{"seq": <int>, "tool": "<browser tool>", "url": "<url after the call>", "helper": "<helper or null>"}]}
```
