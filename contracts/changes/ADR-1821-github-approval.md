# ADR-1821 section 7 – contract changes (the GitHub approval of a release)

ADR-027 section 3 (additive).
Decision: [ADR-1821](../../docs/platform/adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 7, amendment of 2026-12-24.

## Device requests (`requests/`)

- New kind `github.release_review` (`common.json` `request_kind`, `stored_request_kind`): the request holds the release text, the approval's signature and the approval key's point; the one final response holds the `outcome` and, once given, the GitHub login.
- `POST /v1/device-requests` never takes the kind (`400 header_invalid`); it comes only as `review` of a release approval.
- New `common.json` `release_review_outcome`: `given`, `review_not_connected`, `review_no_access`, `review_refused`, `review_stale`, `review_invalid`, `review_unreachable`, `review_facts_missing`.

## API (`api/`)

- `POST /v1/workgroups/{wg}/release-approvals` takes the optional `review`, a sealed device request envelope of the kind; only the approval that orders the merge releases it, in the same transaction.
- `POST /v1/device/requests/{id}/responses` takes the optional `outcome`, only with the final response to that kind.
- New route `POST /v1/device/requests/{id}/release-review` (`device-request-release-review.{request,response}.json`): the central executor asks whether it may write the review now; the hub answers `write`, `wait` or `ended` from its own database, with the GitHub accounts whose approval of the released commit it keeps and with `release`, the ID (SHA-256) of the approved release text.
  The central executor writes only when `release` equals the hash of the text in its sealed body.
- `release_approval_request` gains the optional `github_approval` `{state, reason, at}` (null without a `review`).
- `GET /v1/me/devices` gains the purpose and the capability `release_review`, served by central executors only that announced the feature `github.release_review`; no runner device is named, neither of the platform nor of an organization.
- A `review` sealed to any other device is refused `403 device_not_assigned`, and `409 conflict` with the reason `central_unavailable` while no valid central executor exists.
- The reason of a merge request gains `github_approval_pending` (it waits), `review_unanswered`, the failures of `release_review_outcome` and `rule_` with the type of a protection rule the hub does not know.
- An ordered request whose merge request was refused with `approvals_missing`, `review_unanswered`, one of those failures, `assessment_failed` or `checks_not_green` takes a new approval of the same text, also with a key that approved it already; it answers with the new merge request, and `github_approval` is that of the new approval.
  Before, it answered `409 conflict` with the reason `request_ordered` or `key_used`, as it still does in every other case.

An older browser sends no `review`: the approval orders the merge as before, and the merge waits up to 30 minutes for a GitHub approval given by hand.
While no central executor is online the browser sends no `review` either, and the page asks the person to approve at GitHub.
An older central executor announces no feature and is never chosen; the hub refuses a `review` addressed to it with `409 peer_outdated`.
