<!-- when: to query the production logs read only -->
- `loki.query` – a LogQL query of the production logs (topic `production-data`).
  Name `since_minutes` (60 without it), or `start` and `end`, at most 24 hours apart and at most 30 days back:
  `{"type": "loki.query", "params": {"query": "{app=\"api\"} |= \"error\"", "since_minutes": 30, "limit": 50}}`
