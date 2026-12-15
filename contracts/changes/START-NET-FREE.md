# START-NET-FREE – the net free figure of DFX Workspace on the start page

Additive contract change (ADR-027 section 3): a new feature switch of the hub, `start_net_free`.
While it is on, the start page of the web client (`/o/:org`) shows the net free figure of the subscription "DFX Workspace" and its course instead of the situation view.
Of the situation view it shows the hub's numbers per situation, without a single task, each a link to its sub-page.
The page and where the parts of the situation view are reached then: [ADR-1189](../../docs/platform/adr/1189-start-page-net-free.md), [06-web.md](../../docs/platform/spec/06-web.md) §4.0 and §5.1a.

An older client ignores the new field of `GET /v1/config`.
An older hub sends no `start_net_free`, which every client reads as off: the switch is the hub's (ADR-906 section 11), no client holds one of its own.

## The switch

- `api/config.response.json`: optional `features.start_net_free` (boolean), from `src/agent_hub/features.json` (its line per environment is the switch's only place).
- Fixtures: `valid/features-start-net-free.json`, `invalid/features-start-net-free-not-boolean.json`.
- No route, request field, answer field or sealed event kind of the hub is behind it: the page reads the routes of "My subscriptions", which answer whatever the switch.
- The page also reads the counters of the situation view (`GET /v1/me/attention/summary`), which answer whatever the switch as well.
