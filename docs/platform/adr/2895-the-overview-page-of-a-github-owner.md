# ADR-2895: The overview page of a GitHub owner

Status: Accepted (2026-12-26), on the owner's orders of 2026-12-25.
Amended on 2026-12-27 by [ADR-3234](3234-ignored-measurements-and-tests-per-repository.md): the table of the ignored per repository, and point 11.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the page shows and counts only the owner's repositories its reader reaches, and an owner is known to a reader who reaches at least one of them; `missing.repos` counts only for admins (points 2, 3 and 11).

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: `https://agent.dfx.swiss/github/<owner>` shows the state of an owner's maintained repositories: open pull requests, branches, release pull requests with what holds them, test runs and response times.
  Two reads of the hub answer it from kept rows, to members of the organization only.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Nobody could see in one place which test runs are red or due, which entries are ignored and who repairs them, and what holds a release.
- The hub keeps the pull requests, checks and records of the core repositories ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)), their lists of test runs and response times ([ADR-2784](2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md)) and who repairs an ignored entry ([ADR-2778](2778-a-session-assigns-who-repairs-an-ignored-entry.md)).

## Decision

1. `GET /v1/orgs/{org}/github/{owner}` answers the page, `GET /v1/orgs/{org}/github/{owner}/entries` the rows behind its figures.
   Both read the hub's rows; neither asks GitHub.
2. Both need `org:member`, as every read of the core pull requests (ADR-1137 section 8).
   Everybody else gets the answer of an unknown owner, also for the name of a private repository.
3. An owner is known when the organization has a listed and coordinated repository of it whose name the hub knows.
   `missing.repos` counts the listed repositories without a known name.
4. Each open pull request counts once, by the first of: conflict, red, ready, in review, in progress.
   Release pull requests are listed apart.
5. A row of a list is judged at the time of the request by the rules of `scripts/heavy_results_check.py` and `scripts/response_times_check.py`: failed, or due when it never ran, cannot be read, has a time in the future or passed 72 hours.
   A test run is due once it is 72 hours old, a response time once it is older, as each script judges it.
   A row with a valid `ignored_until` counts as ignored and nowhere else.
   A test holds the limits of the hub and of the scripts together.
6. The page also counts the rows that become due or count again within 12 hours, so that no release turns red by surprise.
7. The figures of a repository are those of `develop`.
   What holds a release into `main` is judged on `staging`, as its gate does.
8. What holds a release is a list of typed reasons: a conflict, an unread merge state, a draft, red or running checks, a list that is not current, its red, due or wrongly ignored rows, and the items of the release gate the hub does not name itself.
   A list that is not current holds a release as that alone: its last figures are of an older file, so the gate's own item is named beside it.
   An item without a text of its own keeps its name and its state, so none is dropped.
   A gate that did not pass and names no item stands for itself with its state, beside every other reason: only the gate knows all it waits for.
   A gate the hub waits for, by its own declaration or by the organization's setting "When the hub merges" ([ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md#amendment-2026-12-27-a-release-waits-for-its-gate-by-the-setting)), counts as one that did not pass while the head has no such status: it is named as missing, or its open items stand for it where the head has some.
   The gate and its items are commit statuses; the check run of the gate's own job is none of them and is not named.
   The hub does not say whether a release review is missing: the gate counts comments on GitHub, not the release records of the hub.
9. A figure without data is null, never 0, and `missing` counts the repositories whose data is absent or not current.
   Data that is no longer current keeps its last figures, with the time and the reason beside them.
   A list says why it is not current: not read yet, GitHub does not answer for it, a newer file, a refused file or a removed one.
10. All figures and rows of one answer come from one state of the database, so a list written meanwhile never makes a count differ from its rows.
11. The page writes the date an ignored row expires itself, beside the time left, on the overview and in the lists.
    The overview shows the five ignored rows that expire first (eight until ADR-3234), five fewer than the answer holds, so that it keeps the height of a landing page (criterion C2 of 06-web.md section 12.3c).
    Each count of a repository's card links to exactly the rows of this repository and this list it counts, the ignored ones as every other.
    The counts of its pull requests link to the page of the repository with `counted_as` of `GET /v1/orgs/{org}/pulls`, which the hub answers by the same statement text as the count, so list and count never differ by their rule.
    The page counts for every member alike, so these lists also hold the pull requests the reader ignores.
12. The page shows seven figures and one card per maintained repository, as the owner approved the design on 2026-12-25; this is an exception to the six figures and, with several repositories, to the height of a landing page (criteria C14 and C2).
13. The lists behind the figures bring their next rows while scrolling, without a control, as every new list page does.
    They have no search and no order to choose, an exception to criterion C4: the approved design names the filters by repository and state, and the hub orders the rows, the worst first and the ignored ones by their expiry.
14. A read that fails, or frames in quick succession, never take away what the page shows: the last figures and rows stay, with the reason and "Read again" beside them.

## Consequences

- A figure is as old as the hub's last read of the repository, whose time the answer names.
- The page shows a release as free of reasons only as far as the hub knows; GitHub and the release gate decide.
- The hub and the scripts judge a row by the same rules in two places; the shared limits are tested, a new rule of a script needs the same change in the hub.

## Alternatives considered

- **The web computes the figures from the rows**: every client would hold the rules, and the page would load thousands of rows.
- **Stored figures**: a row becomes due by time alone, so stored figures would be wrong without a job that renews them.
- **One read for the page and the rows**: the page would grow with the lists.
