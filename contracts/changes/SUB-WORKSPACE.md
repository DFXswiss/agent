# SUB-WORKSPACE – contract changes

ADR-027 section 3 (additive), [ADR-896](../../docs/platform/adr/896-workspace-members-see-the-use-of-the-workspace.md).
The owner's decision of 2026-12-10: "alle workspace mitglieder müssen alles aus diesem workspace sehen. alles, auch
den namen".
Every member of a workspace sees the whole use of the workspace's subscriptions, and the bar chart "Token
use per hour" counts everybody's use of the subscriptions "My subscriptions" lists, per category and provider.

## API (`api/INDEX.json`, section 4.8 of 03-api.md)

- `api/subscriptions-usage.response.json`: every entry of `subscriptions` gains the required boolean `workspace` -
  true for a subscription of another owner the caller's sessions may use through one of the caller's organizations
  (the scope of `shared`, ADR-703, ADR-788): then `people` holds every person of its use by the sessions of those
  organizations and the caller's own use, and `total` their figures (before: the caller's row only, `total` null).
  False for an own subscription and for one outside the workspace (unchanged).
  `subscriptions.maxItems` grows from
  1000 to 6200 (`usage.MAX_ANSWER`: 200 own records, the workspace up to `shared.SHARED_ANSWER` = 5000, 1000 others);
  the hub logs an answer above it (`subscriptions_usage_over_answer`) and never cuts it.
- `api/subscriptions-usage-hours.response.json`: the required `lines` (at most 3) - per line of the course "net free"
  (`category` `workspace` or `view`, `provider` `claude`) and the line `other` (the caller's own use of subscriptions
  the page does not list) one token count per hour of `hours`, in its order; `hours[].tokens` is their sum.
  The
  subscriptions counted are those the page lists, with everybody's use (ADR-896 section 6).

## Fixtures (`fixtures/api/`)

- `subscriptions-usage.response`: `workspace` added to every entry of the existing fixtures; new valid `workspace`,
  new invalid `workspace-not-boolean`.
- `subscriptions-usage-hours.response`: `lines` added to the existing fixtures (`basic` with all three lines); new
  invalid `missing-lines`, `line-category-unknown`, `line-with-person`.

## Audit

Unchanged (`read.me.subscriptions.usage`, `read.me.subscriptions.usage.hours`).

No event, outbox or device-state change.

Amended by SUB-HOURS-PROVIDER (2026-12-27): `lines` holds one line per category and provider, up to 16, with the provider of the subscriptions.
