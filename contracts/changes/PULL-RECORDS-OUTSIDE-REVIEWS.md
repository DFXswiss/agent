# PULL-RECORDS-OUTSIDE-REVIEWS – the device's review read follows the records outside the core list

The concept is [pull request records](../../docs/platform/pull-request-records.md), step "All other repositories" of "Order of the work", section "Light checks, Ready and the prompts outside the core repositories".

Change of the meaning of one answer, without a new field, behind the feature switch `pull_records_all_repositories` (`src/agent_hub/features.json`, off), which acts only together with `pull_records`, and only while `records_decide` is on.
While the switch is off every answer stays exactly as it was.

## Changed

- Contract: `api/device-core-reviews.response.json`
  - Changed: the description; the shape, the keys and the reasons stay.
  - While the switch is on, a repository that is no listed coordinated core repository answers from the rows of `hub.pull_record_pull` of the asking task's organization.
  - The route names no task, so that organization is known only for a device of exactly one organization; a device of several answers `not_core`, so no row of another organization decides.
  - An organization that lists the repository, also for the overview only, answers `not_core`, and none of its rows is read.
  - One row answers `records` true with its number and head, and `review1` and `review2` from the review records of exactly the row's head (null at another head); every Review 2 record counts there (`counts` true).
  - Two rows at one head, read without `number`, answer `records` true with `pull` null.
  - No row of the pull request, or read without `number` no row at the head, answers `not_core`, as before: a pull request without a row keeps the comment procedure.

## Hub

- Migration `20261224090004_pull_record_pull_head` adds the index `pull_record_pull_head` (`org_id`, `repo`, `head_sha`) for the read without a number.
- The statements are `agent_hub.records.outside.LISTED`, `BY_NUMBER`, `BY_HEAD` and `REVIEWS`, each one probe of a key or one bounded index range.

## Compatibility

- A runner of every version reads the answer as for a core repository, because the shape stays: the hold of the full suite and the facts of the label `ci` then follow the Review 1 record.
- No runner changes its behaviour or its messages while the switch is off.
- No runner raise: the runner contract does not change, and the hub's `MINIMUM` stays as it is.
