# PULL-RECORDS-OUTSIDE-REVIEWS – the device's review read follows the records outside the core list

The concept is [pull request records](../../docs/platform/pull-request-records.md), step "All other repositories" of "Order of the work", section "Light checks, Ready and the prompts outside the core repositories".

Change of the meaning of one answer, without a new field, behind the feature switch `pull_records_all_repositories` (`src/agent_hub/features.json`, off), which acts only together with `pull_records`, and only while `records_decide` is on.
While the switch is off every answer stays exactly as it was.

## Changed

- Contract: `api/device-core-reviews.response.json`
  - Changed: the description; the shape, the keys and the reasons stay.
  - While the switch is on, a repository that is no listed coordinated core repository answers from the rows of `hub.pull_record_pull` of the device's organizations that do not list it.
  - One row answers `records` true with its number and head, and `review1` and `review2` from the review records of exactly the row's head (null at another head); every Review 2 record counts there (`counts` true).
  - Two rows answer `records` true with `pull` null.
  - No row answers `not_core`, as before; read without `number`, an organization that keeps a row of the repository answers `records` true with `pull` null.

## Hub

- Migration `20261224090002_pull_record_pull_head` adds the index `pull_record_pull_head` (`org_id`, `repo`, `head_sha`) for the read without a number.
- The statements are `agent_hub.records.outside.LISTED_IN`, `BY_NUMBER`, `BY_HEAD`, `KEPT` and `REVIEWS`, each by key or one bounded index range per organization of the device.

## Compatibility

- A runner of every version reads the answer as for a core repository, because the shape stays: the hold of the full suite and the facts of the label `ci` then follow the Review 1 record.
- A runner of this change names `review.verdict` beside the comment in its refusal of a full suite without a known head.
- No runner raise: the runner contract does not change, and the hub's `MINIMUM` stays as it is.
