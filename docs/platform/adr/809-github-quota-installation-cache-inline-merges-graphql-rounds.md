# ADR-809: GitHub quota - an App's answers by installation, inline merges, GraphQL rounds

Status: Accepted (2026-12-08); amended by [ADR-1052](1052-one-read-token-per-installation-and-repository.md)
(2026-12-12): every client of an App reads one repository with one read token of its installation and repository, so
all operation types share one key of kept answers (section 1), and the round asks its query again while GitHub
computes `mergeable` (section 3).
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper is gone, so its merge commit (`keeper.merge_commit`, section 2) and its reads (`keeper.read`, `keeper.run_once`, section 3) no longer exist;
the GraphQL round of section 3 is the conflict watch's alone (`watch.run_once`), and `github.rebase` keeps the inline texts of section 2.

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-62](../KONZEPT.md#e-62)
- Deviates from DESIGN.md: no
- Summary: Carries out follow-ups 3, 4 and 5 of ADR-798.
  The kept answers of a GitHub App's installation tokens are keyed by the App, the installation, the repository and the permission set instead of the hourly token; the branch keeper's merge commit and `github.rebase` write merged texts inline in the tree, as `github.commit` does since ADR-798;
  and the keeper's and the conflict watch's rounds read their pull requests and the tips of their branches with one GraphQL query per repository and key, on GitHub's separate `graphql` budget, with REST as the fallback.
  Against the GitHub double the load of ADR-798 through the App - ten tasks waiting for CI for 20 minutes, with the keeper's rounds - costs 511 counted `core` requests instead of 741, and 10 GraphQL points.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-08: „GitHub-Limit darf nicht ein problem sein, suche dafür eine robuste lösung! denke gross und
grundsätzlich".
[ADR-798](798-github-limit-never-holds-up-work.md) measured the consumers of the `core` quota, made a
commit of text files cost two writes, scheduled every request by lane and kept answers fresh; it named the next steps
as follow-ups.
This decision carries out three of them:

- **Follow-up 3.**
  Kept answers were keyed by the token's digest (ADR-370 section 2).
  The organization's GitHub App
  (ADR-681, ADR-798 section 7) acts through installation tokens narrowed per operation to one repository and a
  permission set; GitHub renews such a token every hour, and the daemon mints a new one after a `401`.
  Every new token
  started with an empty cache: the objects named by their SHA were read again, the fresh windows of ADR-798 section 4
  started empty, reads on their way were not joined across the old and the new token, and every kept archive was
  downloaded again - every hour, for every repository and permission set.
- **Follow-up 4.**
  `github.commit` wrote texts inline in `POST /git/trees` since ADR-798 section 2; the keeper's merge
  commit and `github.rebase` still posted every merged text as a blob of its own first - N + 2 writes for a merge of N
  texts.
- **Follow-up 5.**
  The keeper and the central conflict watch (ADR-608) read every pull request they hold once per tick,
  each on its own: the pull request (`GET /pulls/{n}`, read again after 1 s and 2 s while GitHub computes `mergeable`)
  and the tips of its base and head (`GET /git/ref/heads/{b}`).
  ADR-370 made reads of unchanged things free (`304`),
  but in an active repository the base moves with every merge, and then every pull request of that base costs its
  reads on `core` again.

Follow-ups 1 (webhooks into the hub) and 2 (the DFX App's installation, the owner's checklist) are tasks of their own;
follow-up 6 (the production split by endpoint) follows the release of ADR-798.

## Decision

### 1. An App's kept answers by installation, repository and permission set

`quota.installation_key(app_id, installation, repository, permissions)` is the key of the kept answers of every
installation token that the daemon mints for the same App, installation, repository (the name without owner, compared
in lower case; none for a use without a repository) and permission set - exactly the key under which `app.AppTokens`
keeps the token itself.
`AppTokens.grant` names it in `Grant.cache_key`, `ops.app_client` and
`ops.app_installation_lists` open their clients with it (`GitHubSettings.client(..., cache_key=...)`), and the
response cache, the reads on their way (`quota.Flights`) and the kept archives (`archives`) use it as they used the
token's digest.
A token's digest is 64 hexadecimal digits, the installation key starts with `installation:`, so the two
never meet.

This keeps the rule of ADR-370 section 2 - an answer is only given to a credential GitHub would give it to: every token
of one key reaches exactly the same repository with exactly the same permissions.
A permission set that differs (another
operation type, a widening for workflows) is another key; a repository the installation no longer reaches makes the
mint fail (`app.NotInstalled`) before any kept answer is given; a `401` drops only the token.
Personal tokens stay keyed
by their digest.

What carries over to the next token is what needs no request: objects named by their SHA (`cached`), answers within
their fresh window (`fresh`), reads on their way (`coalesced`) and kept archives.
A conditional read does not carry
over: GitHub's `ETag` follows the `Authorization` header (`Vary: Accept, Authorization`), so the new token's first
read with the old `ETag` is a counted `200`, which keeps the new `ETag` for its later reads.
The GitHub double does the
same (`etag` digests the credential with the body).

### 2. Inline texts for the keeper's merge commit and for `github.rebase`

`commit.upload_tree` is the upload of ADR-798 section 2, shared by three callers: every new text (UTF-8 without a NUL
byte) goes inline in `POST /git/trees`, up to `commit.INLINE_BYTES` (2 MiB) together, decided per path; every other new
content is posted as a blob first, each content once; when GitHub refuses the tree with inline texts (a retryable
failure aside) or builds another tree than the caller computed, the texts are posted as blobs and the tree is built
again from the SHAs.
`github.commit` uses it as before; the keeper's merge commit (`keeper.merge_commit`) and every
replayed commit of `github.rebase` use it now.
A merge or a replayed commit of text files costs a tree and a commit
whatever the number of texts.
The rebase checks GitHub's tree before it writes the commit (before: after), so a tree
GitHub builds otherwise leaves no commit behind.

### 3. GraphQL batch reads of the background rounds, REST as the fallback

`pullbatch` (module docstring): `keeper.run_once` and `watch.run_once` name the pull requests of their round
(`Batch.want`) and run the round inside `pullbatch.running`.
The first read of a repository in the round
(`pulls.read_pull`, `merge_base._tip`) sends one GraphQL query (`query BackgroundPulls`, at most 50 pull requests per
query) for every wanted pull request of that repository: state, merged, mergeable, the head's branch, commit and
repository, the base's branch and commit, and the tips of both branches.
Every other read of the round about that
repository is answered from it (the meter counts it as `batched`).

- **Budget.**
  GitHub counts the query against `graphql` (one point for such a query), not `core`.
  `GitHubClient.graphql_read` sends it as what it is - a read: in the lane of its type of work (`keeper`: background,
  held below 30 % of the `graphql` budget like every background read), never marking the step as writing and never
  ending a repository's fresh answers.
- **Who gets an answer.**
  Per round, by the client's key (`cache_key`, section 1) and the repository: only a client of
  the same key gets it.
  A write of the daemon to the repository after the query ends the round's answers for it.
- **REST stays the fallback.**
  No round, a failed query (any refusal, the scheduler's included, or an answer outside
  the form), a repository or a pull request GitHub answers with an error or `null`, a branch that is not the base or
  head of a wanted pull request, or an open pull request whose `mergeable` GitHub has not settled for a caller that reads
  it: the caller reads with REST exactly as before.
- **What the keeper reads.**
  The keeper's read of a pull request (`keeper.read`) does not use `mergeable`; it no longer
  reads the pull request again while GitHub computes it (`pulls.read_pull(..., settled=False)`), with REST as well.
- **Checks and reviews.**
  The rounds of the keeper and the watch read neither checks nor reviews, so the query reads
  none: it reads exactly what the rounds read.
  A background reader that needs them adds them to `pullbatch.FIELDS`;
  the checks a session waits for are follow-up 1's (webhooks).

The GitHub double answers this query (`agent_doubles.github.server`, `_background_pulls`) and counts GraphQL against
its own `graphql` budget, as GitHub does.

## Load figure

`test_adr809_quota.py::test_ten_tasks_waiting_for_ci_through_the_app_cost_less_with_adr_809` against the GitHub double,
the load of ADR-798 through the App: ten sessions poll the checks of their own head every 20 s for 20 minutes (the
repository, the check runs, the status; CI changes every head between two polls), another task pushes to the base every
2 minutes, and the keeper's round (every 120 s) reads the ten pull requests as a round does that finds nothing to do
(the tips of base and head, the pull request and its merge base when one moved).
The installation tokens are 50 minutes
old when the 20 minutes start, so GitHub renews them inside the window.
"Before" runs the same code with the paths of
before this decision: answers keyed by token, the rounds' reads with REST only, the keeper's read of a pull request
read again while `mergeable` is computed.
Counted requests in the 20 minutes (the double's journal; neither `304` nor
the App's own JWT requests):

| Endpoint | Before | After |
|---|---:|---:|
| `GET /repos/{r}/commits/*/check-runs` (sessions) | 210 | 200 |
| `GET /repos/{r}/commits/*/status` (sessions) | 210 | 200 |
| `GET /repos/{r}` (pre-checks) | 11 | 11 |
| `GET /repos/{r}/pulls/*` (keeper) | 200 | 0 |
| `GET /repos/{r}/git/ref/heads/*` (keeper) | 10 | 0 |
| `GET /repos/{r}/compare/*` (keeper, merge base after a move of the base) | 100 | 100 |
| **`core`, all** | **741** | **511** |
| `POST /graphql` (`graphql` budget, one per round) | 0 | 10 |

Per hour: about 2 220 `core` requests before, 1 530 after, and 30 GraphQL points of 5 000 for the keeper's rounds; the
conflict watch's rounds (not part of this load) add one point per tick, repository and key as well, about 60 together.
Of the 230 requests saved, 210 are the keeper's reads of section 3; the 20 of section 1 are check reads within their
fresh window across the renewal of the tokens (the conditional reads of the new tokens, the repository's among them,
are counted in both columns).
Section 1 saves more where a renewal meets objects named by their SHA and archives:
merges, rebases, checkouts and bundles, which this load does not run.
The 400 check reads that
remain are the sessions' own polls while CI runs: ADR-798 section 6 (follow-up 1, webhooks) removes them.
The
merge-base reads remain because a merge base is not part of GitHub's GraphQL schema; they are the keeper's actual work
after a move of the base.

The writes of section 2, from the code paths and the journals of `test_adr809_quota.py` and `test_rebase.py`: the
keeper's merge commit of N merged texts N + 2 writes (N blobs, tree, commit) before, 2 after, plus the ref update; each
replayed commit of `github.rebase` with M merged texts M + 2 before, 2 after.

## Rejected alternatives

- **Sharing an App's answers across permission sets** (one key per installation and repository): GitHub's answer may
  depend on what the token may do (the repository's `permissions`, the fields of a pull request a token without
  `contents` sees), so an answer could reach a token that would get another one.
  One key per permission set is what
  the tokens themselves are keyed by.
- **GraphQL for the sessions' check reads**: they are one head each and change between two polls; a query saves
  nothing a webhook does not save better (follow-up 1).
- **The merge base in the GraphQL query** (`Ref.compare`): GitHub's `Comparison` names ahead and behind counts but no
  merge base commit, which the keeper's merge needs; the REST compare stays for that read.
- **Keeping the REST read of the keeper's pull request while `mergeable` is computed**: the keeper never reads
  `mergeable`; the re-reads cost up to two counted requests per pull request and move of the base.

## Consequences

- The App's installation tokens find what the tokens before them kept without a request (objects named by their SHA,
  fresh answers, archives); only their first conditional reads are counted again, because GitHub's `ETag` follows the
  token.
- A merge or rebase of text files costs a fixed number of writes.
- The keeper's rounds read their pull requests on the `graphql` budget: one point per repository and round instead of
  one to three counted `core` requests per pull request whenever the base moved.
  The watch reads `mergeable`: in its
  first round after a move GitHub has not computed it yet, so that round reads the pull requests with REST as before
  (plus the one point); its other rounds, and every read of a pull request whose answer changed for another reason,
  come from the query.
- Follow-ups 3, 4 and 5 of ADR-798 are done; ADR-798's follow-ups 1, 2 and 6 stay open.
