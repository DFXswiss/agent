# SUB-HISTORY – contract changes

ADR-027 section 3 (additive). Request of 2026-12-02: "net x% free" of each category and provider on "My subscriptions"
as a chart over time, at the top of the page (ADR-091 section 3c).

## API (`api/INDEX.json`, section 4.8 of 03-api.md)
| Endpoint | Right | Purpose |
|---|---|---|
| `GET /v1/me/subscriptions/history` (`subscriptions-history`) | `user` | per own subscription record and per token file of a granted organization (only the files of its devices' current snapshots: the files the page lists) the newest sample (reading and the hub's states) of each step of a span |

- New `api/subscriptions-history.request.json` (`since`, `until`, `step`) and `api/subscriptions-history.response.json`.
- `objects.json`: new `operator_subscription`, the token-file entry that `api/org-quotas.response.json` described
  inline until now (unchanged; that schema refers to it) and that a sample of the history carries.

## Audit
Action `read.me.subscriptions.history` (group `read`).
