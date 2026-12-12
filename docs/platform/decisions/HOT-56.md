# HOT-56 – decisions (the fork is found by the fork relation, not by its name)

Observed: an identity with read access to a private repository of an organisation had a fork of it under another
name than the repository's. `github.create_branch`
and `github.commit` for the repository, and `github.create_pull_request` with a bare branch name as `head`, were refused
in the pre-check with `upstream_error` and "The repository could not be checked at GitHub."
Reads of the repository
worked.
The session could not tell the cause from the message and finally wrote to the fork directly.

Cause: `fork.find` (HOT-33) asked `GET /repos/{login}/{name}` first, with `name` the repository's name, and went on to the
repository's fork list only when that answered `404`.
GitHub answers the old name of a renamed repository with `301
Moved Permanently`.
The runner's client never follows redirects and classifies the answer as `invalid_response`, which
`find` passed on; the pre-check (`precheck.repo_access`, `access.client`) turned it into the general sentence above.
So the fork was looked for by its name after all, and a renamed fork stopped every write through it.
With the
repository itself readable and GitHub's quota not used up (other tasks wrote at the same time), the other paths to that
sentence are a `409`, `410` or `422` or a body that is no repository from the same request; a `403` or `404` while
reading the fork the list names ended as `repo_not_accessible` for the repository, which named neither the fork nor
the cause either.

1. **The fork relation decides.**
   The request by name stays, as a shortcut for the common case (one request), and is
   taken only when it answers a fork whose `parent` is the repository.
   Every other answer that is no transient failure
   - `404`, a redirect, a refusal, a repository that is no fork of it, a body that is no repository - leads to the
     repository's fork list (`GET /repos/{repo}/forks`) and the fork owned by the identity there, whatever its name.
     This
     covers branch, commit and push (`fork.route`) and opening a pull request (`fork.pull_route`).
     Changing a pull
     request and comments go to the repository itself, which an identity with read access may do; they need no fork.
2. **Signing is unchanged.**
   The commit through the fork is the same executor as a commit to the repository; only the
   target repository differs.
   The test signs it with the account's key and the double verifies it at GitHub's rules.
   A commit made outside the platform, as in the observed case, is not signed by the platform.
3. **Messages name the cause and the next step.**
   A fork the list names but the connection cannot read is
   `repo_read_only` naming that fork and the step (give the connection access to it).
   A request of the search that
   GitHub answers otherwise than expected is `upstream_error` naming the request, GitHub's status and the step
   (request again; if it fails the same way, check the repository's forks and report the message).
   Transient failures
   (network, `5xx`, rate limits, which the pipeline holds for GitHub's quota, HOT-52), `401` and an organisation's SSO
   requirement keep their own handling.
   No new error code, so no contract change.
4. **Double.**
   Repositories may carry `former_names`, and `World.rename` renames one later: a request to a former name
   answers `301` (`307` for other methods than `GET`) with `Location` `<api>/repositories/<id>`, when the token reaches
   the repository, as GitHub does.
5. **Not changed.**
   `github.create_pull_request` keeps taking `head` as a branch name only (`<owner>:<branch>` is refused
   by the contract): the platform finds the fork itself, so the session never names it.
