Health route of waiting subscriptions: count only the organization's own subscriptions

## Goal
`GET /v1/health/subscriptions` (`hub/health.py`) counts only the subscriptions **owned by the organization** itself, so its admins can always clear the tile themselves.
Repository: example-org/hub-health, base `develop`.

## Why
Today the route counts everything the organization's sessions may use: its own records, members' own records released to it, and the operator's token files.
After all subscriptions of the organization were logged in again, the tile still shows "2 waiting, oldest 27 h": records of other members or operator token files that no admin of the organization can see or fix.

## Expected
- The count, the numbers per cause and blocker and the oldest `since` cover only records whose owner is the configured organization, the records the web lists to its admins as waiting.
  Members' released records and operator token files are no longer counted.
- The shape of the answer is unchanged (no names, IDs or owners).
  Where the documents or docstrings describe the old scope, update them.
- Tests: an own waiting record counts; a member's released waiting record and a waiting operator token file do not.

## Process
Follow CONTRIBUTING.md.
One pull request, it stays a draft.
You decide technical matters yourself.

## Report back
The pull request, the tests added, and what the route counts now.
