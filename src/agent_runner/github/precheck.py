"""Pre-checks of the GitHub operation types (03-api.md section 9 "Repository-level checks", 05-runner.md section 12
step 3; RUN-07's registry hook `<area>/op_prechecks.py:PRECHECKS`, ADR-041).

They run after the formal checks and before the dedupe tag and the registration. Every pre-check of a `github.*` type
except `github.request_connection` runs after the resolution of the identity the operation acts with for its task
(`identity.resolved`, KOR-47, ADR-078 section 3; the task owner's records, `credentials.acting`, ADR-636) and uses that
identity's token:

- `connection(request)`: the resolved identity opens on this device and holds a token (`github_not_connected`
  otherwise). `github.list_repositories` uses only this; its pre-check data carries the workgroup's allow-list for the
  executor (`allowed`) and whether it restricts at all (`restricted`; false without a list: then every repository is
  allowed, KOR-30).
- `verified_connection(request)` (`github.request_connection`, KOR-25): the task owner's **own** connection (the
  primary record, `ops.actor_client`): `GET /user` with its token, so a revoked token is not answered with its login: no
  record -> `github_not_connected` (held) while the connection may still reach this device, else `identity_unavailable`
  at once (`identity.waiting_helps`, `identity.NOT_READER`); a record not released to the workgroup ->
  `identity_unavailable` at once with the remedy (`identity.not_released`, ADR-636: only the owner's release helps);
  `401` -> `github_not_connected` (the runner holds the operation and the owner is asked to connect again), an account
  other than the record's `user_id` -> `identity_unavailable`, any other failure -> `upstream_error`. Its data names
  that record (`github_identity`) and the owner (`acting_user`).
- `repo_access(request)` (every type with `repo`): additionally `GET /repos/{repo}` with the resolved identity's
  token: an access refusal (`404`, SAML single sign-on, an organisation's restriction of OAuth Apps or classic tokens)
  -> `repo_not_accessible` with the one next step (`reach.refusal`, KOR-65: the pipeline holds the operation and asks
  the owner of the task's GitHub identity to take that step), a renamed repository -> `repo_not_accessible` at once
  (`reach.renamed`), `401` -> `github_not_connected`; any other failure ->
  `upstream_error` (`access_failed`: a failure of the moment, `GitHubError.retryable`, marks the step's note
  transient, so the pipeline holds the operation as `github_unavailable` and checks it again, HOT-52; only a lasting
  failure is refused, and the session may request it again). Types that write to the repository go
  where the identity may write (`fork.route`, HOT-33): the repository itself (with the connection's reach,
  `reach.check_write`), or the identity's fork when it may only read the repository (the data's `fork`), or
  `repo_read_only` at once when no fork can be used. The types that may write labels (`LABEL_TYPES`) also get
  `may_label` from the answer's `permissions` (`labeller.may_label_of`): whether the identity may label, so the
  executor knows without a read of its own whether the company App writes the label (`labeller.labeller`).
  `github.create_pull_request` opens a pull request from that fork when the identity may only read the repository
  and its fork holds the head (`fork.pull_route`), unless the hub knows the head in the repository itself. Before
  either way through a fork the repository itself is taken while the hub names an account that writes it
  (`branch_home.writes_here`, HOT-33 addendum of 2026-12-31), and the changes of a pull request that account opened are
  made with it (`branch_home.changes_here`).

RUN-10 registers its own pre-checks for `github.checkout`, `github.commit` and `github.push` (the registry allows one
per type) and calls `repo_access` first, so every `github.*` type gets the same connection and access checks.
"""

from __future__ import annotations

from agent_runner.credentials import acting
from agent_runner.github import branch_home, fork, identity, labeller, ops, quota, reach
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult

ACCESS_FAILED = "The repository could not be checked at GitHub."


def access_failed(error: GitHubError) -> CheckFailed:
    """`upstream_error` with `ACCESS_FAILED`, for these pre-checks and `access.client` (the pre-checks of
    `github.checkout`, `github.commit`, `github.push` and the others built on it); a failure of the moment
    (`GitHubError.retryable`: GitHub unreachable or its server error, or the hub that could not hand the identity's
    token, `ops.identity_body`) also marks the step's note transient
    (`quota.unavailable`), so the pipeline holds the operation (`github_unavailable`) and checks it again by itself
    instead of refusing it (HOT-52). Test (a) of 2026-12-23, gap 12: five `github.commit` were refused with this
    message while reads worked, and the session had to repeat them until one went through."""
    if error.retryable:
        quota.unavailable()
    return CheckFailed("upstream_error", message=ACCESS_FAILED)


PULL_TYPE = branch_home.PULL_TYPE
LABEL_TYPES = frozenset({"github.comment", "github.update_pull_request"})
"""The types whose executor may write labels: their pre-check data names whether the account may label
(`labeller.MAY_LABEL`, from the `permissions` of the same `GET /repos/{r}`)."""


async def connection(request: PrecheckRequest) -> PrecheckResult:
    try:
        async with ops.identity_client(request.context, request.operation, identity.current().data()):
            pass
    except ops.NotConnected:
        raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED) from None
    except GitHubError as error:
        raise access_failed(error) from None
    return PrecheckResult()


async def verified_connection(request: PrecheckRequest) -> PrecheckResult:
    try:
        async with ops.actor_client(request.context, request.operation) as client:
            answer = await client.request("GET", "/user")
    except ops.NotReleased:
        raise identity.not_released() from None  # only the owner's release helps: not held (ADR-636)
    except ops.OwnerLeft:
        raise identity.owner_left() from None  # waiting does not bring the owner back: not held (ADR-636)
    except ops.NotConnected:
        # held only while the connection may still reach this device (`identity.waiting_helps`)
        user = acting.identity_user(request.operation)
        if user is None or await identity.waiting_helps(request.context, user):
            raise identity.not_connected() from None
        raise identity.not_reader() from None
    except GitHubError as error:
        if error.kind == "unauthorized":
            raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED) from None
        if error.sso:
            raise CheckFailed("upstream_error", message=ops.SSO_REQUIRED) from None
        raise access_failed(error) from None
    found = await identity.primary(request.context, request.operation)
    if found is None:  # the record went away in between
        raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED)
    named = answer.data.get("id") if isinstance(answer.data, dict) else None
    if not identity.same_account(named, found.account):
        raise CheckFailed("identity_unavailable", message=identity.OTHER_ACCOUNT)
    return PrecheckResult(data=found.data())


async def list_repositories(request: PrecheckRequest) -> PrecheckResult:
    await connection(request)
    settings = request.settings
    return PrecheckResult(data={"allowed": sorted(settings.repositories), "restricted": settings.restricted})


async def repo_access(request: PrecheckRequest) -> PrecheckResult:
    repo = str(request.params["repo"])
    client: GitHubClient | None = None
    data: dict[str, object] = {}
    try:
        async with ops.identity_client(request.context, request.operation, identity.current().data()) as client:
            answer = await client.request("GET", f"/repos/{repo}")
            found = ops.obj(answer.data)
            if request.operation.type in LABEL_TYPES:
                data[labeller.MAY_LABEL] = labeller.may_label_of(found)
            routed: dict[str, object] | None = None
            if request.operation.type in reach.PUSH_TYPES:
                await branch_home.writes_here(request, client, repo, found)
                routed = await fork.route(client, repo, found)
            elif request.operation.type == PULL_TYPE:
                head = str(request.params["head"])
                decided = await branch_home.writes_here(request, client, repo, found, branch=head)
                if decided != branch_home.CHOSEN:  # the hub knows the head in the repository: no fork is looked for
                    routed = await fork.pull_route(client, repo, found, head)
            elif request.operation.type in branch_home.CHANGE_TYPES:
                await branch_home.changes_here(request, client, repo, found)
            if routed is not None:
                data["fork"] = routed
    except ops.NotConnected:
        raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED) from None
    except GitHubError as error:
        refused = reach.renamed(error)
        if refused is None and client is not None:
            refused = reach.refusal(client, repo, error)
        if refused is not None:
            try:
                raise refused from None
            finally:  # no cycle with its traceback (`GitHubClient._ask`)
                del refused
        if error.kind == "unauthorized":
            raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED) from None
        raise access_failed(error) from None
    return PrecheckResult(data=data)
