<!-- when: to open the platform browser explicitly -->
- `browser.open` – open the platform browser explicitly (the first `browser_*` call does it as well; `url` and
  `idle_seconds` 60-3600 optional); it returns the open one when there is one:
  `{"type": "browser.open", "params": {"url": "https://example.com/", "idle_seconds": 900}}`
