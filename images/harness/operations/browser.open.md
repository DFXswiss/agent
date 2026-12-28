<!-- when: to open the platform browser explicitly -->
- `browser.open` – open the platform browser with an `idle_seconds` of your own; otherwise the first `browser_*` call
  opens it, and one that is open is returned as it is:
  `{"type": "browser.open", "params": {"url": "https://example.com/", "idle_seconds": 900}}`
