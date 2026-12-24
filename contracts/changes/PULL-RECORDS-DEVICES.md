# PULL-RECORDS-DEVICES – the devices read the reviews from the hub

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "What follows a record instead of a comment".

Additive contract change (ADR-027 section 3) behind the feature switch `records_decide` (`src/agent_hub/features.json`, off).
While the switch is off the new route answers `{records: false, reason: switch}`, the device state names `records_decide` false, and every device decides by the comments as before.

## Added

- Contract: `common.json`
  - Added: the named format `git_sha`, a commit in a path (40 or 64 lower-case hex digits).
- Contract: `api/device-core-reviews.request.json` and `api/device-core-reviews.response.json`
  - Added: `GET /v1/device/core-reviews/{owner}/{name}/{head}?number=<n>`, right `device:wg`, read audit `read.device.core_reviews`.
  - The answer is `{records: false, reason: switch|not_core}` when the comments decide for the repository, else `{records: true, head_sha, pull, review1, review2}`.
  - `pull` is null when the hub keeps no such pull request; a run is null without a review record of that head, else `{at, defects, model, counts, clean}`.
- Contract: `api/device-state.response.json`
  - Added: `limits.records_decide`, whether the switch is on; a device reads the route while it is true and before it read its first device state since its start, never once it names the switch off.
- Contract: `audit/read.device.core_reviews.json` and the action `read.device.core_reviews` in `enums/audit-actions.json`.

## Compatibility

- A runner without the change never reads the route and decides by the comments, as before.
- A hub without the change sends no `limits.records_decide`, and the runner reads it as false.
