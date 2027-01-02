# PR-LINK-CREATOR – the creator's link of a pull request another session adopted first

Spec: `docs/platform/spec/16-ci-runners.md` section 18.6, `docs/platform/spec/03-api.md` section 6.1.

A session's `github.create_pull_request` is told to the hub twice, in either order: its involvement row
(`POST /v1/device/pr-involvement`, role `created` or `adopted`) and its link (`POST /v1/device/pr-links`).
A creation sends both at once, an adoption its row at once and its link 30 minutes later at the earliest.
Since #5454 the row of an adoption links the pull request, so the adopter may hold the link before the creator
registered anything.

- The link of an adoption is provisional: it becomes the creator's with the first of the creator's two requests that
  comes when the hub has the creator's row - the row itself, or the link after it.
  Since #5745 the same holds for the link of a session that only brought the base in (`github.merge_base`,
  `resolved_conflicts`), which came first where the creator's device could not reach the hub.
- The link of a session with a `created` row stays, also where that session adopted or worked on the pull request as
  well, and so do a person's link and one of a session without any such row.
  A `created` row counts no more where its session later adopted a pull request of another ID of GitHub under the same
  tag, which is that of a repository made anew under the name.
  This holds also where that row comes only after the adoption: it then takes no link and seals none again.
  The link request of that creation (`POST /v1/device/pr-links`) takes no link of another session either, but it still
  replaces the body of the session's own link: the hub cannot read a body, so it cannot tell the request from the
  adoption's own.
  The device's read says `adopted` all the same (PR-LINK-OPENED-AS), and that is what a runner decides by.
- The rows count under every link the hub holds of the pull request (`same.Recorded.every`), also under an epoch the
  request names no alias for.
- `POST /v1/device/pr-links` of a session whose row has not come yet, or says `adopted` for less than a day, answers
  `404 not_found` while such a link of another session holds the tag (before: `409 id_conflict` for another task and
  `replayed` for the same one).
  Every runner asks again after a `404`, and an older one takes a `409` for final.
- A session that adopted first and turns out to be the creator gets its own link sealed as created with its row, not
  only with its link.
- `POST /v1/device/pr-outcomes` of a session whose link was taken over while the report waited answers `found: false` for
  that item and changes nothing.

## Every pair of versions

Hub: **H0** before #5454 (an adoption's row links nothing), **H1** with #5454, **H2** this version.
Runner of the creator: **R0** before #5454, **R1** with #5454 (a refused link is sent again after the row), **R2** this
version.
"Row" and "link" are the creator's; the adopter of another task came first.
The result is who holds the link, and whether the creator's outcomes reach the hub.

| Hub | Runner | Row, then link | Link, then row |
| --- | --- | --- | --- |
| H2 | R0 | the row takes the link over; the link is `replayed` | `404`, asked again; the row takes over; `replayed` |
| H2 | R1 | as R0 | as R0 |
| H2 | R2 | as R0 | as R0, and the row makes the link due at once |
| H1 | R0 | as H2 | `409` is final, the outcomes are lost; repaired by the update to R2 on H2 |
| H1 | R1 | as H2 | `409`; sent again after the row, unless the row was stored before the refusal |
| H1 | R2 | as H2 | `409` before the row is asked again; the row takes over; `replayed` |
| H0 | any | the adopter has no link for 30 minutes, so the creator's is first | the same |

- The table is about a link of an adoption.
  A hub before #5745 leaves a link that another task's `github.merge_base` made first where it is: the creator's link is
  `409` there, and the next one after the update takes the link over.
- A creator later than those 30 minutes meets the adopter's own link on H0: `409`, final for every runner.
- After the update to H2 the next link of such a session takes the link over, since the hub has its row.
- R2 sends every refused link of a creation whose row the hub has once more (runner migration
  `20270102023000_creation_links_again`).
- The adopter's runner needs no change: its link of a pull request that became the creator's is `409 id_conflict` in
  another task and `replayed` in the same one, as before.
- **Deploy order: the hub before the runners** (as CI-02).
  R2 on H0 or H1 loses nothing R1 kept there, but its one more attempt of a refused link is used up.

Tests: `tests/platform/hub/contexts/test_pr_link_creator.py` (each order at the hub),
`tests/platform/runner/contexts/test_link_versions.py` (each pair).
