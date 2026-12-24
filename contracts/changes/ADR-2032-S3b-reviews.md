# ADR-2032 S3b (pull request reviews and review threads in the GitHub mirror) – contract changes

ADR-027 section 3 (additive).
Producer: the hub (`agent_hub.deliveryledger.routes` with `agent_hub.ghmirror.figures`); consumer: the operator reading `GET /v1/platform/github-mirror`.

## `api/platform-github-mirror.response.json`

The figures of the mirror (`mirror`, present only while `github_mirror` is on) also name the tables and reason kinds of the reviews.
`mirror.ties` names the table `gh_review` as well, at most 8 entries (before 7); a review thread knows no tie.
`mirror.reasons` names the kinds `pull_review` and `review_thread` as well, at most 60 entries, ten kinds by six causes (before 48).
A reader of the answer before the change reads every entry it knew unchanged; the new values appear only once a delivery of `pull_request_review`, `pull_request_review_comment` or `pull_request_review_thread` was projected.
