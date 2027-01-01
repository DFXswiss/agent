"""The one next step when a GitHub connection does not reach a repository (KOR-65, rule E-29, ADR-015 addendum).

A repository-level pre-check (`precheck.repo_access`, `access.repository`) that GitHub refuses for access - `404` (the
token does not see the repository), a `403` naming an organisation's restriction of OAuth Apps or of classic personal
access tokens, or a `403` for SAML single sign-on - is not a dead end any more: `refusal(client, repo, error)` turns it
into `CheckFailed("repo_not_accessible", message, next=...)`, and the pipeline holds the operation (`github_access`,
`operations.pipeline` step 1a) and shows the task owner the step in the task's chat (ADR-628). The step
depends on what refused and on the kind of token (`client.token_kind`, from GitHub's token prefixes):

- `403` with `X-GitHub-SSO: required` (any token): `authorize_sso` with GitHub's authorisation URL from the header
  when it is exactly `<web>/orgs/<org>/sso?authorization_request=...`, else `<web>/orgs/<owner>/sso`;
- `403` naming "OAuth App access restrictions" (an OAuth App token): `approve_app` with
  `<web>/settings/connections/applications/<client id>` for the platform's OAuth App (a connection of its device
  flow), else `<web>/settings/applications` (for example the GitHub CLI's token);
- `403` naming that the organisation forbids "personal access token (classic)": `new_token` with a pre-filled
  fine-grained token for the owner (`fine_grained_url`);
- `403` "Resource not accessible by ..." (the token lacks the right, typically at the first write): as a `404`;
- a repository a company account's GitHub App is not installed on (`app.NotInstalled`, mapped by the pipeline; ADR-681
  section 2): `install_app` with `<web>/apps/<company slug>/installations/new` (`install_step`), the next step "install
  the App on the repository";
- `404` with an installation token of such an App (`client.company_app`): no step here, since GitHub minted the token for
  the repository; the App's client asks GitHub for the installation and raises `app.NotInstalled` only when GitHub names
  none (`ops.app_client`);
- `403` "Resource not accessible by integration" with such a token is no missing installation - the token was minted
  for the repository, so the installation reaches it - but a permission the token lacks: `permission_refusal` ends it
  `upstream_error` (never held: no connection step brings a permission) with its own sentence, which names what the
  token lacks of what the operation asked for when the installation does not grant it (`client.app_lacking`, the
  next step for an owner of the account: grant it), else says that the operation needs a permission the platform did
  not ask for (`PERMISSION_UNASKED`, a defect of the platform's `app.WANTED`, not of the installation);
- `404` with a GitHub App token: `connect` when the OAuth App is set up (one device flow reaches every repository),
  else `install_app` (`<web>/apps/<slug>/installations/new`) when the App's URL name is set, else `new_token`
  (`classic_url`);
- `404` with a fine-grained token: `new_token` with a pre-filled fine-grained token for the owner;
- a token step (`new_token`) becomes `connect` whenever the OAuth App is set up and the token is not its own: one
  sign-in reaches every owner, while a token for one owner would replace the connection that reaches the others;
- `404` with any other token (OAuth App, classic, unknown): `check_access` with `<web>/<owner>/<name>` - the account
  itself does not reach it (or it does not exist).

A repository GitHub redirects, because it was renamed or transferred, is no access refusal: `renamed` ends it
`repo_not_accessible` with the request to use the current name, without a next step for a person and never held.

An executor whose request GitHub refuses that way after the pre-checks passed (`ops.executor`, a `403` only: a `404`
there is the missing issue or pull request of the type) ends `repo_not_accessible` with the same sentence - the
operation is already registered, so it is not held, but the session and the person see the one step; a permission
refusal of a company account's App ends `upstream_error` with the sentence of `permission_refusal` there as well.

Every URL is built from the configured web URL and values the platform checked (`ops.REPO_RE`); nothing of GitHub's
answer is passed on except a checked SSO URL. The message is a fixed English sentence ending with the step, so a
session (and an agent reading the result) sees the same next step as the card. Any other GitHub failure is not an
access refusal and stays as before (`upstream_error`, `github_not_connected`).

The pre-filled token links: GitHub documents the URL parameters of a fine-grained token (`name`, `description`,
`target_name`, `expires_in`, permissions such as `contents=write`); a fine-grained token reaches one owner. The
classic link (`scopes`, `description`) reaches every repository of the account and is the common form tools use.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import CheckFailed

OAUTH_RESTRICTED = "oauth app access restrictions"
CLASSIC_FORBIDDEN = "personal access token (classic)"
NOT_ACCESSIBLE_BY = "resource not accessible by"
"""GitHub's `403` when the token lacks the right for the request: "... by integration" (a GitHub App without the
installation's permission) or "... by personal access token" (a token without the scope or permission)."""
NOT_BY_INTEGRATION = "resource not accessible by integration"
"""The `403` of a GitHub App token without a permission (`permission_refusal` for a company account's App)."""
TOKEN_NAME = "agent"
"""The pre-filled name of a token is `agent <owner>` (GitHub wants a name per token that is unique for the user)."""
TOKEN_DAYS = "90"
"""Pre-filled lifetime: within the token-lifetime policy organisations commonly set (`none` may be refused)."""
PUSH_TYPES = frozenset({"github.create_branch", "github.commit", "github.push"})
"""Types that write to the repository itself: without the right to push they write through the identity's fork
(`fork.route`, HOT-33); with it the pre-check also checks the connection's reach (`check_write`)."""
FINE_GRAINED_PERMISSIONS = (
    ("contents", "write"),
    ("pull_requests", "write"),
    ("issues", "write"),
    ("workflows", "write"),
    ("actions", "write"),  # the job logs and re-runs of GitHub Actions (ADR-552)
    ("metadata", "read"),
)
CLASSIC_SCOPES = "repo,workflow"

MESSAGES = {
    "connect": (
        "The GitHub connection of the owner of the task's GitHub identity does not reach {repo}. Next step for that"
        " person: connect GitHub again with full repository access (Settings, GitHub, Connect GitHub)."
    ),
    "install_app": (
        "The GitHub App is not installed for {owner}, so the connection does not reach {repo}. Next step for the"
        " owner of the task's GitHub identity: install the app for {owner} (or request it): {url}"
    ),
    "approve_app": (
        "The organisation {owner} restricts access by OAuth Apps, so the connection does not reach {repo}. Next step"
        " for the owner of the task's GitHub identity: request (or, as an owner, grant) the approval: {url}"
    ),
    "authorize_sso": (
        "The organisation {owner} requires SAML single sign-on for {repo}. Next step for the owner of the task's GitHub"
        " identity: authorise the GitHub connection for {owner}: {url}"
    ),
    "new_token": (
        "The GitHub token of the owner of the task's GitHub identity does not reach {repo}. Next step for that person:"
        " create a token that reaches {owner} and store it (Settings, GitHub, Use an existing token): {url}"
    ),
    "check_access": (
        "The GitHub account of the owner of the task's GitHub identity has no access to {repo} (or it does not exist)."
        " Next step for that person: open {url} and ask its owner for access, or connect another GitHub account."
    ),
}


PERMISSION_LACKING = (
    "The GitHub App {slug} is installed for {owner}, but its installation does not grant {lacking}, which this"
    " operation needs, so GitHub refused the request to {repo} (Resource not accessible by integration). Next step for"
    " the owner of the task's GitHub identity: let an owner of {owner} grant the app {lacking} in the app's"
    " installation settings and accept the changed permissions."
)
PERMISSION_UNASKED = (
    "The GitHub App {slug} is installed for {owner}, but GitHub refused the request to {repo} for a permission its"
    " token for this operation lacks (Resource not accessible by integration). The installation grants every"
    " permission the platform asked for, so the platform asks too few for this operation: no step of the owner of the"
    " task's GitHub identity changes that; report the operation to the platform's maintainers."
)
RENAMED = (
    "GitHub answers that {repo} was renamed or transferred, so the platform does not reach it under this name. This is"
    " no missing access and no missing installation: request the operation again with the repository's current name"
    " (github.list_repositories lists the names the connection reaches)."
)


def renamed(error: GitHubError) -> CheckFailed | None:
    """`repo_not_accessible` for a repository GitHub redirects (`GitHubError.moved`), whatever the token; None for any
    other failure. It has no next step for a person, so it is never held: the session asks again with the new name. The
    runner does not follow the redirect, since the workgroup's list and the hub's rules go by the name."""
    if error.moved is None:
        return None
    return CheckFailed("repo_not_accessible", message=RENAMED.format(repo=error.moved))


def permission_refusal(client: GitHubClient, repo: str, error: GitHubError) -> CheckFailed | None:
    """`upstream_error` with the sentence of a permission a company account's App token lacks (module docstring) for a
    `403` "Resource not accessible by integration" with such a token; None for any other refusal or token."""
    if client.company_app is None or error.kind != "forbidden" or NOT_BY_INTEGRATION not in error.message.lower():
        return None
    owner = repo.split("/", 1)[0]
    found = ", ".join(client.app_lacking)
    text = (PERMISSION_LACKING if found else PERMISSION_UNASKED).format(
        slug=client.company_app, owner=owner, repo=repo, lacking=found
    )
    return CheckFailed("upstream_error", message=text[:1024])


def _token_name(owner: str) -> str:
    return f"{TOKEN_NAME} {owner}"[:40]


def fine_grained_url(web_url: str, owner: str) -> str:
    query = [
        ("name", _token_name(owner)),
        ("target_name", owner),
        ("expires_in", TOKEN_DAYS),
        *FINE_GRAINED_PERMISSIONS,
    ]
    return f"{web_url}/settings/personal-access-tokens/new?{urlencode(query)}"


def classic_url(web_url: str, owner: str) -> str:
    query = [("scopes", CLASSIC_SCOPES), ("description", _token_name(owner))]
    return f"{web_url}/settings/tokens/new?{urlencode(query)}"


def _token_step(client: GitHubClient, owner: str, url: str) -> dict[str, str]:
    """`connect` when the OAuth App is set up and the token is not its own (one sign-in reaches every owner and is
    not touched by an organisation's ban of classic tokens; a token for one owner would replace the connection that
    reaches the others), else `new_token` with `url`."""
    if client.oauth_client_id is not None and client.token_kind != "oauth_app":
        return {"action": "connect", "owner": owner}
    return {"action": "new_token", "owner": owner, "url": url}


def _approval_url(client: GitHubClient) -> str:
    if client.source == "device_flow" and client.oauth_client_id is not None:
        return f"{client.web_url}/settings/connections/applications/{client.oauth_client_id}"
    return f"{client.web_url}/settings/applications"


def install_step(web_url: str, slug: str, repo: str) -> dict[str, str]:
    """`install_app` for the GitHub App of a company account (ADR-681 section 2): the App `slug` is not installed on
    `repo` (or its installation does not reach it), and installing it there is the next step. A permission the
    installation lacks is no such step (`permission_refusal`)."""
    return {"action": "install_app", "owner": repo.split("/", 1)[0], "url": f"{web_url}/apps/{slug}/installations/new"}


def _missing(client: GitHubClient, repo: str, owner: str) -> dict[str, str]:
    """The step for a repository the token does not see (`404`)."""
    web = client.web_url
    if client.token_kind == "github_app":
        if client.oauth_client_id is None and client.app_slug is not None:
            return {"action": "install_app", "owner": owner, "url": f"{web}/apps/{client.app_slug}/installations/new"}
        return _token_step(client, owner, classic_url(web, owner))
    if client.token_kind == "fine_grained":
        return _token_step(client, owner, fine_grained_url(web, owner))
    return {"action": "check_access", "owner": owner, "url": f"{web}/{repo}"}


def next_step(client: GitHubClient, repo: str, error: GitHubError) -> dict[str, str] | None:
    """The next step of an access refusal (module docstring), or None when `error` is not one - also for a permission
    a company account's App token lacks, which no step of a connection brings (`permission_refusal`), and for a `404`
    with such a token, which alone does not say that the App is not installed (`ops.app_client` asks GitHub)."""
    owner = repo.split("/", 1)[0]
    web = client.web_url
    message = error.message.lower()
    if client.company_app is not None and (
        error.kind == "not_found" or (error.kind == "forbidden" and NOT_BY_INTEGRATION in message)
    ):
        return None
    if error.kind == "forbidden" and error.sso:
        return {"action": "authorize_sso", "owner": owner, "url": error.sso_url or f"{web}/orgs/{owner}/sso"}
    if error.kind == "forbidden" and OAUTH_RESTRICTED in message:
        return {"action": "approve_app", "owner": owner, "url": _approval_url(client)}
    if error.kind == "forbidden" and CLASSIC_FORBIDDEN in message:
        return _token_step(client, owner, fine_grained_url(web, owner))
    if error.kind == "not_found" or (error.kind == "forbidden" and NOT_ACCESSIBLE_BY in message):
        return _missing(client, repo, owner)
    return None


def message(step: Mapping[str, Any], repo: str) -> str:
    """The fixed sentence of a step (at most 1024 printable ASCII characters: the URL is cut at the contract's limit
    of a message, never in the step itself)."""
    text = MESSAGES[step["action"]].format(repo=repo, owner=step["owner"], url=step.get("url", ""))
    return text[:1024]


async def _installed(client: GitHubClient, repo: str) -> bool | None:
    """Whether an installation the GitHub App user token reaches covers `repo`; None when the token cannot list
    installations (not an App token after all)."""
    try:
        installations = await client.items("/user/installations", key="installations")
    except GitHubError as error:
        if error.kind in {"forbidden", "not_found"}:
            return None
        raise
    for installation in installations:
        found = installation.get("id") if isinstance(installation, dict) else None
        if not isinstance(found, int) or isinstance(found, bool):
            continue
        listed = await client.items(f"/user/installations/{found}/repositories", key="repositories")
        if any(isinstance(item, dict) and str(item.get("full_name", "")).lower() == repo.lower() for item in listed):
            return True
    return False


async def check_write(client: GitHubClient, repo: str) -> None:
    """The connection's reach for a write of `PUSH_TYPES` the account may push (`fork.route` calls it when
    `permissions.push` is not false; an account that may only read writes through its fork, HOT-33): a GitHub App user
    token whose installations do not cover the repository -> `repo_not_accessible` with the step of a repository the
    token does not see, held like every access refusal."""
    owner = repo.split("/", 1)[0]
    if client.token_kind == "github_app" and await _installed(client, repo) is False:
        step = _missing(client, repo, owner)
        raise CheckFailed("repo_not_accessible", message=message(step, repo), next_step=step)


def refusal(client: GitHubClient, repo: str, error: GitHubError) -> CheckFailed | None:
    """`repo_not_accessible` with the next step for an access refusal, `upstream_error` with its own sentence for a
    permission a company account's App token lacks (`permission_refusal`), else None."""
    lacking = permission_refusal(client, repo, error)
    if lacking is not None:
        return lacking
    step = next_step(client, repo, error)
    if step is None:
        return None
    return CheckFailed("repo_not_accessible", message=message(step, repo), next_step=step)


def forbidden(client: GitHubClient | None, repo: object, error: GitHubError) -> CheckFailed | None:
    """`refusal` for a `403` of a request after the repository check (a pre-check's later read, an executor's
    request), so every step names the same cause and next step as the repository check would; None for any other
    failure, a missing client or `repo` (a `404` there is the missing issue, pull request or ref of the type)."""
    if client is None or error.kind != "forbidden" or not isinstance(repo, str):
        return None
    return refusal(client, repo, error)
