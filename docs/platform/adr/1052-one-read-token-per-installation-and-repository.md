# ADR-1052: GitHub quota - one read token per installation and repository, GraphQL for brief reads

Status: Accepted (2026-12-12).
Amends [ADR-681](681-github-app-company-identity.md) section 2 (a token narrowed to
exactly the permissions of its operation type's endpoints stays so for the operation's writes; its reads go with the
read token of section 1) and [ADR-809](809-github-quota-installation-cache-inline-merges-graphql-rounds.md) section 1 (its rejected alternative
"sharing an App's answers across permission sets" is taken in the form of one read token) and section 3 (the round
asks its query again while GitHub computes `mergeable`).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-62](../KONZEPT.md#e-62)
- Deviates from DESIGN.md: no
- Summary: Every client of the organization's GitHub App reads a repository with one read token of its installation and repository - every read permission an operation type uses, nothing written - so all operation types share one key of kept answers, one `ETag` per answer and one fresh window; a brief `github.get_pull_request` reads the pull request and its head's checks with one GraphQL query;
  the conflict watch's round asks its query again while GitHub computes `mergeable`; the A38 guard's reads of a file at a commit and of a compare of two commits come from the immutable cache.
  The load figure of ten tasks through the App: 899 counted `core` requests in 20 minutes before, 372 after.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-12 about 1 343 GitHub operations an hour of about 55 tasks used up the `core` quota of the App's
installation (at least 6 750 an hour) within 35 minutes: every GitHub step of every task waited for the reset.
The
former personal token had one key of kept answers for everything; ADR-809 keyed an App's answers by installation,
repository **and permission set**, and every operation type asks for its own permission set (`app.WANTED`).
So each
operation type kept its own answers, `ETag`s and fresh windows of the same repository, and each hourly renewal of each
type's token made the first conditional read of every answer a counted `200` again.

## Decision

### 1. One read token per installation and repository

`app.AppTokens.reader` mints, next to the operation's own token, the read token of the scope's repository: operation
type `app.READER_TYPE`, permissions `app.READER` - every repository permission an operation type reads with
(`app.READ_ALL`: the names of `WANTED`, `BRIEF`, `TEXT`, `REVIEW` and `ACTIONS_HEAD`, `app.shared`) at `read`, narrowed
to what the installation grants.
Left out are the write-only `workflows`, every organization permission
(`organization_*`, `app.ORGANIZATION`: `repositories: [<name>]` of a mint does not narrow it, so it would reach the
whole organization) and `actions_variables` (`app.OWN_READS`: only `github.approval_gate` reads Actions variables, the
shared reads never need them).
`github.approval_gate`, which asks for both, reads with its own token as before.
`ops.app_client` hands it to the client (`GitHubClient.read_with`): every `GET`, every
GraphQL query (`graphql_read`) and every download goes with the read token and keeps its answers under its key; every
write, every GraphQL mutation and the Git fetch go with the operation's own token, which is exactly as narrow as
before.
A `401` drops both tokens.
A scope without a repository, or one that would read a permission outside
`READ_ALL`, keeps reading with its own token.

The repository's answer of an App is fresh whatever its `permissions.push` says (`quota.keeps` with `app`): an App
writes what its installation grants, never by that answer (`fork.app_writes_itself`), and the read token holds no
`contents: write`.
Amended on 2026-12-23 (#2272): an App's answer of an empty repository (`size` no int above 0) is never fresh, because the first branch pushed becomes its default branch.

**Security.**
ADR-809 rejected sharing answers across permission sets because GitHub's answer may depend on what the
token may do.
The read token keeps that rule: every read token of one key holds exactly the same permissions on exactly
the same repository, so an answer only ever reaches a token GitHub would give it to.
What changes is what an operation
may read: any repository read permission the installation grants and some other operation type uses.
That is no new reach: the
daemon holds the App's private key and mints a token of any of these permission sets for any operation type of the
repository anyway, and every executor reads only the endpoints of its own path.
What stays narrow is what matters for
a mistake or an injected instruction: the read token writes nothing at all, it holds only repository permissions and
reaches one repository only - nothing of the organization, not even its Actions variables - and a write of an operation
never gains a permission.

### 2. A brief pull request with one GraphQL query

`pullquery.brief` reads the pull request (`number`, `title`, `state`, `isDraft`, `url`, `mergeable`,
`mergeStateStatus`, the refs of head and base) and its head commit's check suites with the newest run of every name
(`filterBy: {checkType: LATEST}`, REST's `filter=latest`) and status contexts with one query (`query BriefPull`) on
the `graphql` budget, asked again after 1 s and 2 s while `mergeable` is unknown, as REST reads it again.
The answer
is the same as from REST: the pull request in REST's form, the checks judged by `merge.checks_state`.
REST stays the
fallback: a query that fails or answers outside the form leaves the whole read to REST; an error at a part of the
answer (a token without `checks` or `statuses`), another head commit, more than one page of suites, runs or status
contexts, or a state word outside GitHub's documented ones leaves the checks to REST.
Amended on 2026-12-23 by [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) (#2299): the query, and its REST fallback, are asked once per operation, and a `mergeable` GitHub still computes is answered `null` without asking again.

### 3. The watch's round asks its query again while GitHub computes `mergeable`

After a move of the base the round's query (`pullbatch`) finds `mergeable` of the open pull requests `UNKNOWN`.
A caller
that reads `mergeable` (the conflict watch) no longer reads each such pull request with REST (up to three counted
requests each): the round asks its query again for the repository's unsettled open pull requests after 1 s and 2 s
(`Batch.settle`, once per repository and key), and passes on what is still unknown as `null`, as REST does after its
third read.
A failure of such a query leaves those pull requests to REST.

### 4. Files at a commit and compares of two commits never change

`quota.immutable` also names the contents of a path at a commit named by its SHA (`contents/<path>?ref=<sha>`, the
only query) and the compare of two commits named by their SHAs (`compare/<sha>...<sha>`, no query).
The A38 guard's
reads in `github.comment` (`REVIEW.md` and `CONTRIBUTING.md` at the base, the compare of base and head) and the merge
base reads of `github.merge_base` (and of the keeper and the watch until ADR-1316 P9a) of the same two commits are
answered from the cache without a request.

### 5. The CI controller's list of open pull requests with GraphQL

The CI controller (`agent_runner.ci`) uses the same App installation and polls every configured repository every
`poll_seconds` (60 s): the open pull requests (one REST page per hundred, up to ten), the newest 100 comments of the
repository (`orders`), `.agent/ci.json` of the base per followed head, the migration gate's reads, and the comments of
a held head at most once per poll (`first_review`).
Every `GET` already goes with `If-None-Match` (`AppGitHub.cache`),
so only a changed answer is counted - but in an active repository the list of open pull requests changes between
almost every two polls.
`open_pulls` now reads it with one GraphQL query per hundred (`open_pulls_query`, `query
CiOpenPulls`, newest first as REST lists them) on the `graphql` budget, with REST's pages as the fallback (any failure
or error, an answer outside the form, a pull request with more than one page of labels).
The answers of an
installation's tokens are kept under one key of the installation (`quota.installation_key`), so the objects named by
their SHA and the guard's reads of section 4 outlive the hourly token.
The comments of `orders` stay REST: GraphQL has
no list of a repository's newest issue comments.

### 6. A query with a REST fallback never waits for the `graphql` budget

The queries of sections 2, 3 and 5 go through `GitHubClient.graphql_try`.
While the account's `graphql` budget is used
up - its gate blocked, or GitHub answers that it is - the query fails `rate_limited` at once, without the wait of up to
`RATE_WAIT_MAX_S` (60 s) a request otherwise sleeps before it is sent, and the caller reads with REST now.
A failed
query leaves the running step's note (`quota.Note`: `seconds`, `transient`) as it was before the query: the wait for
the `graphql` reset belongs to a request the REST fallback replaces, so when that fallback then fails with a retryable
error of its own (a `502`) the pipeline retries after its delays (2, 8, 30 s) instead of holding the operation as
`github_quota` until the `graphql` reset.
A refusal of REST itself still notes its own wait.

## Load figure

`test_quota_app_reads.py::test_the_requests_of_each_operation_type_before_and_after` against the GitHub double: ten
tasks through the App for 20 minutes, one step a minute; each task asks for its pull request (brief) and its head's
checks, every third step it lists the reviews and posts an A38 review comment (the guard's reads); the watch's round
reads every pull request at the start of each step; CI adds a check run to every head each step and the base moves
every two minutes; the tokens are renewed inside the window.
"Before" runs the same code with the paths before this
decision.
Counted `core` requests (neither `304` nor the App's own JWT requests) and GraphQL points are in the pull
request.

## Rejected alternatives

- **One cache key across permission sets without a read token**: an answer could reach a token GitHub would answer
  otherwise (ADR-809 section 1).
- **`github.get_checks` with GraphQL**: its answer lists the check runs and statuses; GitHub documents no order for
  either list in REST or GraphQL, so the same answer cannot be guaranteed.
  Its reads share the read token's fresh
  windows and `ETag`s with every other operation type (section 1).
