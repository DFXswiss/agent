# ADR-3234: Ignored measurements and ignored tests per repository

Status: Accepted (2026-12-27), on the owner's order of 2026-12-27.
Amended on 2026-12-27 (#3421): the time of a number after a failed read (point 10), and how long one file may take (point 9).

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-87](../KONZEPT.md#e-87), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: The overview page of a GitHub owner has a table with one row per maintained repository: its name, how many of its measurements and how many of its tests are ignored.
  The hub takes the ignored rows from the lists it already holds and counts the tests skipped in the code itself, in the background.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The page ([ADR-2895](2895-the-overview-page-of-a-github-owner.md)) shows the ignored entries of all repositories together, and nobody sees which repository ignores how many.
- The hub holds the lists of test runs and response times of the core repositories with the time until which a row is ignored ([ADR-2784](2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md)).
- A test skipped by a marker in the code stands in no list, so it can stay skipped unseen and without an end.
- The request quota of the hub's GitHub App is scarce.

## Decision

1. **An ignored measurement** is a row of the list of response times whose `ignored_until` lies ahead by at most 30 days, as everywhere on the page.
   No other list of measurements of a core repository knows the state "ignored".
2. **An ignored test** is such a row of the list of test runs, or a marker in the code of a test file that always leaves a test out or takes its failure as expected.
   The marker's kind is `skip`, `todo`, `fixme` or `failing`; the last one counts because nobody enforces such a test.
3. A marker counts once, also where it stands on a group of tests: the hub reads the code and runs nothing, so it cannot know how many tests the group has.
4. A marker that depends on a condition does not count, because its test runs where the condition holds: `skipif`, `test.skip(condition, …)`, `condition ? describe : describe.skip`, a skip while the test runs, and every marker inside a branch of an `if`.
   A marker whose first argument is a variable looks like a condition and does not count either.
   A marker in a comment, a docstring or a template literal is no code and does not count.
   `agent_hub.pulls.skips` holds the forms of the JavaScript and Python runners; a test holds each of them.
5. **The branch** of the markers is `develop`, else the repository's default branch, else its first listed one.
   The lists are read on `develop` alone, as before (ADR-2784): only pull requests into `develop` renew them, so a repository without that branch keeps none.
6. **The read of the code** is the job `pulls.skips`.
   It reads a repository when the head the webhook deliveries keep in `hub.core_branch` differs from the commit read last, so nothing is polled.
   Two reads of a repository lie at least three hours apart, or one hour after a failed one, and one pass reads one repository.
   It reads only a repository in the current scope of the organization's own installation ([ADR-1778](1778-github-access-is-the-organizations-decision.md) section 1), a public one too, and checks that before every read.
   While the hub has no installation, or GitHub has not answered yet which repositories it reaches, no read begins; a repository outside the scope is not asked for, and its read counts as failed.
7. It reads the whole commit as one archive.
   A public repository's comes from GitHub's archive host without a request of the API, so it costs no quota.
   A private one costs one counted request, the link of the operation `measuring.source` ([ADR-2852](2852-the-hub-measures-develop-every-night.md) point 19): at most eight a day and repository, and 24 only when every read fails.
8. The code passes through the memory of the hub file by file and is stored nowhere ([E-67](../KONZEPT.md#e-67)).
   `hub.core_skip` keeps the path, the line and the kind of a marker, never the name of a test or a line of code.
   The read also counts the markers and keeps their number (`hub.core_skip_read.markers`), so no request counts them.
   Whether a row of a list is ignored depends on the time of the question, so the hub judges the rows it holds then, as for every other figure of the page.
9. The job rests between two files once it computed for two milliseconds, because the hub is one process and a request must not wait for it ([E-87](../KONZEPT.md#e-87)).
   No other thread of the hub runs while a pattern searches a file, so the search for comments and strings never goes back, whatever they hold, and a test file of more than 4 MiB is refused.
   The search for the markers of Python has no such bound: a long run of blanks after `pytestmark =` takes time that grows with its square.
   A read breaks off when the hub stops, so a restart does not wait for it; the next hub reads again.
10. **The table** stands in the answer of `GET /v1/orgs/{org}/github/{owner}` (`ignored_by_repo`), the repository with the most ignored entries first.
    Each number has its state and the time it was read: `current`, `running`, `waiting` (a newer state follows), `failed`, `unread`, or `none`.
    After a failed read of the repository the older number keeps the time of the last good read, never the time of the failure.
    Where a newer file waits, was refused, or GitHub fails on the list's file alone, the number has the time its rows were taken over.
    Where GitHub refuses the repository, that is the start of the last complete reconciliation, or the time the file was first named when that is later.
    `none` says "none kept here": the repository has neither the list nor, for the tests, any marker.
    A repository that keeps the list and ignores nothing shows 0.
    The number of the markers waits as soon as the branch has a newer head than the one read, also where that read found none; then no number stands there, never a 0.
    The rows of a list whose file was removed count nowhere in the table and in `state=skipped`.
11. **Each number opens its entries.**
    The measurements open the list of endpoints with `state=ignored`.
    The tests open the list of test runs with the new `state=skipped`: the ignored runs of `develop` with their date, and the markers with file, line and kind.
    A marker has no date, because the code holds none.
12. The table shows the first ten rows, then "Show all {n}" to a list page of its own, `/github/:owner/ignored/repositories` (amended on 2026-12-27, see below).
    The overview shows five ignored entries below it instead of eight, so that the page keeps its height (criterion C2 of 06-web.md section 12.3c); this changes ADR-2895 point 11.
13. The table has no feature switch.
14. The number of ignored measurements also stands on the repository's card further down, beside the other states of that list.
    The owner ordered the table with exactly this number, to compare the repositories in one look, so it is no second place by mistake (ADR-642).

## Amendment of 2026-12-27: ten rows and a list page

Point 12 said that the table is a closed list of the maintained repositories and shows every row.
The number of maintained repositories has no bound, and the rule of ten entries (06-web.md section 12.4) holds for every list beside other content, so the table shows ten rows and one link with the hub's total.
The hub's answer stays as it is: it already holds every row, and the list page reads the same answer.

## Consequences

- A number is as old as the time beside it: the lists follow a merge within minutes, the markers within three hours.
- A new form of a marker needs a change of `agent_hub.pulls.skips`.
- A repository that turns private is read by a link from then on; when the App gets none, the table says that the read failed.
- A hub without an installation of its organization counts no markers, also not those of a public repository, and the table says so.

## Alternatives considered

- **Reading the test files one by one**: hundreds of requests per read, where the archive needs one or none.
- **The files a push names**: a delivery names them only up to a bound, and a lost one would leave a wrong count.
- **GitHub's code search**: it reads the default branch alone, has a tight quota and cannot tell a condition from a skip.
- **A git client in the hub**: a clone on a disk is a copy of the code (E-67).
- **A list each repository keeps itself**: every repository would need a new check before the first number is right.
