# OPEN-PULLS-CALM – the open pull request overview as a calm page

Contract change of the owner's decision of 2026-12-18 on release #1560 (ADR-027 section 3; [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 4 as amended): the page `/o/:org/open-pulls` keeps C2, C3, C14 and E-61 without an exception.
Its summary needs two figures the hub computes, and its full table moves to a sub-page of its own.
No feature switch.

## Changed

- Contract: `api/pulls-open-counts.response.json`
  - Added: the required fields `total` (the sum of the counts that are not null; null while no repository has one) and `uncounted` (the number of repositories whose count is null).
  - `repos` and the meaning of `open` stay as they are.

## Added

- Contract: `enums/ui-views.json`
  - Added: the route `/o/:org/open-pulls/all` (view type `other`), the full table of every repository of the setting.

## Compatibility

- The web client of the same release reads both new fields; an older client ignores them.
- The agent tool reads the route through `api GET` and prints the answer as it is.

## Fixtures

- `api/pulls-open-counts.response/valid/basic.json` and `valid/empty.json` carry `total` and `uncounted`.
- `api/pulls-open-counts.response/invalid/missing-total.json` is new; `invalid/negative.json` and `invalid/missing-open.json` carry the new fields, so each stays invalid for its own reason only.
