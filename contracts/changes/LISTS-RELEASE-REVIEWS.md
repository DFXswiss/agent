# LISTS-RELEASE-REVIEWS – one read answers the reviews of a release across the organizations of a person

A list on a page that shows anything else has at most 10 entries, reads no more than these, and one link names the total and leads to the page of the list.
Until now the page of a pull request asked every organization of the person with `GET /v1/orgs/{org}/release-reviews`, drew ten of the answers and could name no total.

Additive contract change (ADR-027 section 3) without a feature switch.

## Added

- `GET /v1/me/release-reviews?repo=&number=&part=&before=&limit=` (`user`, `api/me-release-reviews.*`), read audit `read.me.release_reviews`.
- Without `part` it answers the first page of two lists, each with its total and the cursor of its next page:
  - `reviews`: per organization of the person that keeps the release pull request what `GET /v1/orgs/{org}/release-reviews` answers there, with its `org_id`;
  - `places`: the workgroups of the person's live grants for the release in all of these organizations, as `{org_id, wg_id}`, because the release action on the page needs them.
- With `part` (`reviews` or `places`) it answers `{part, <part>, total, next_before}`, a page of that list alone, continued with `before`.
- `limit` is 1 to 10, default 10.
- A total is stored and null for the moment in which a change of it waits for its count (well under a second); the cursor still says whether there is more.
- With the commit of each count the hub sends every person it counted, who keeps or kept a release, the live frame `pulls` with one of the person's organizations (until now only to the browsers of an organization); the page reads again and shows the number within one second of the change.
- A malformed value is `400 request_invalid`; an unknown `part`, and `before` without `part`, at `/part`, a malformed cursor at `/before`.

`GET /v1/orgs/{org}/release-reviews` stays as it is, for older clients and the command line.

## Decisions

- No organization keeps the release: two empty lists with total 0 and no `404`, because the page of every pull request asks and most are no release.
- The rights are those of the read of one organization: nothing of an organization the person is no member of, a task and a record only where they read its workgroup.
- `reviews` begins with the organizations where the pull request is open, then follows their ID: so the first page alone says whether the release is open.
- `places` begins with the workgroup of the bound production target, then those with another live deploy target, then follows the ID, the order `start_in` has within one organization.
- `places` is its own list, because `start_in` stands only in the entries of one page and holds at most ten of its organization.
- At most 10 entries a page, because one answer derives the state of every review on it; an answer needs at most five statements however many organizations the person has, and a sixth only to record the accesses of a support person under a release.
- No request counts a total (KONZEPT E-101): triggers mark whose totals a change moves, and the job `release.totals` counts them, as the totals of the device lists; a total is missing for a moment and never wrong.
- No timer brings a total (CONTRIBUTING E-105): the trigger wakes that job with the commit of the change, and the job waits for the moment the next counted grant ends; its pass every 60 seconds is only the safety net and logs what it finds.
- The frame after the count goes to the person, because the live channel of a page carries the frames of one organization alone, and also when the number stays as it was, because the page shows none since the change.
- The cursor is the key of the last entry, not its position, so an entry that goes between two pages hides no other one.
  An organization whose pull request closes between two pages changes its place and may come a second time; the client keeps one of each.

## Order of the releases

Hub and web part ship in one hub image, so there is no separate deployment and no fallback.

## Hub

- `agent_hub.release.review_page.across`; both reads share the statements of the reviews and of the grants.
- Migration `20270101203000_release_total`: `hub.release_total`, `hub.release_total_due` and their triggers; additive, counted by the first pass of the job `release.totals` (`agent_hub.release.totals`).
- Tests: `tests/platform/hub/release/test_release_reviews_across.py`, `test_release_totals.py`, the timing in `test_release_reviews_timing.py`.

## Fixtures

- `api/me-release-reviews.request`: `valid/basic.json`, `page.json`; `invalid/limit-11.json`, `part-unknown.json`.
- `api/me-release-reviews.response`: `valid/basic.json`, `empty.json`, `part-reviews.json`, `part-places.json`, `uncounted.json`; `invalid/missing-total.json`, `part-of-the-other-list.json`.
