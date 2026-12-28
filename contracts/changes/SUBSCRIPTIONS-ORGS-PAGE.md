# SUBSCRIPTIONS-ORGS-PAGE – contract changes

ADR-027 section 3 (additive); ADR-796 section 13.
The subscriptions of the reader's organizations that wait for an admin (ADR-1892) are a list page of their own instead of a second list on `/subscriptions/all`.

## Web
- `enums/ui-views.json`: the pattern `/subscriptions/orgs` of the view type `settings`, the type of `/subscriptions`, so the UI health report names the page instead of counting it as `other`.
  The list of view types does not change.
- The page is a route only while `org_subscriptions` is on; otherwise its address is the not-found page.

No API, event, audit, outbox, device-state or schema change: the page reads `GET /v1/orgs/{org}/subscriptions`, which `/subscriptions/all` read before.
