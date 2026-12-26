<!-- when: to query the production logs read only -->
- `loki.query` – a read-only LogQL query of the production logs (Loki), next to `dfx.debug` for the production
  database: the platform runs it with its own read login, only in a workgroup an admin released for production logs
  and only while this session and every running session of the task run on an own model access of the first or the
  second agent program (not on DFX access or another provider).
  `query`, either
  `since_minutes` (default 60) or `start` and `end` (at most 24 h apart, at most 30 days back), `limit` (default 100),
  `direction`, `step`.
  There is no write.
  Never sign in to the log store yourself, never run `logcli` in a work VM
  and never ask for a password:
  `{"type": "loki.query", "params": {"query": "{app=\"api\"} |= \"error\"", "since_minutes": 30, "limit": 50}}`
