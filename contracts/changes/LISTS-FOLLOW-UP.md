# LISTS-FOLLOW-UP – the two stored lists count nothing while the hub answers

Additive contract change (ADR-027 section 3) without a feature switch, after `LISTS-ELSEWHERE.md` and `LISTS-TOOK-PART-STORED.md`.

## Added
- `sort` of `GET /v1/me/attention/organizations` (`api/me-attention-organizations.request.json`): `newest`, the order without it, or `tasks`, the most tasks first and the newest organization first among equals.
  `before` continues only the order it came from; any other value of `sort` is `400 request_invalid` at `/sort`.

## Changed
- `of=done` of this route answers stored numbers (KONZEPT E-101).
  The first request with a start of the day (`since`) answers an empty `rows` and `total` null, as while a change of rights waits for its count; the frame `attention_orgs` follows with the count.
- Without `since` the day of `of=done` begins at the full hour 24 hours ago, no longer exactly 24 hours ago.
- The frame `attention_orgs` also comes when the hub counted such a start for the first time.
  It is sent by the transaction of the count, so none is lost when the process stops right after the commit.
- `total` of `GET` and `POST /v1/me/pr-involvement` for several tags with tasks is the stored number when devices named exactly these tags as one pull request (`aliases`, `PR-LINK-SAME.md`), however large it is.
  For any other tags, such as those of several workgroups, it is null; the pages hold every task once in the same order, without the bound of 1000 pairs.

## Hub
- Migration `20270102100010_pr_same_part`: the tags named as one pull request, and their tasks with order and number, kept by triggers at the commit of every change.
- Migration `20270102100020_attention_org_done`: the starts a person's browsers named and the numbers since each, counted by the job `attention.organizations`.

## Compatibility
- An older client works with a newer hub: it reads `total` null already, and reads again on the frame.
- A newer client with an older hub: the hub refuses `sort`; the web client ships with its hub.

## Fixtures
- `me-attention-organizations.request`: `most-tasks` and `sort-unknown`.
