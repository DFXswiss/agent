"""GitHub access is the organization's decision (ADR-1778, the owner's decisions of 2026-12-19).

Whether the hub reads or writes a repository on GitHub follows from the organization's own configuration on this hub,
never from repository code, an environment name or a host name. Every GitHub path of the hub asks this module.

- **The installation of an organization** (`Installation`): the organization-owned GitHub installation the hub holds
  for one organization. Today a hub holds at most one: the App of `AGENT_HUB_GITHUB_APP_*` (ADR-1137 section 2),
  installed for the organization `AGENT_HUB_CORE_REPOS_ORG` (ADR-1137 section 1). `installation_for(org_id)` answers
  it for that organization and None for every other one: an organization without an installation on this hub gets
  nothing read or written for it, and the hub keeps running.
- **The authorized scope** (`Scope`): the repositories the organization authorized its installation for, the listed
  rows of `hub.core_repo` of that organization (its core repository list and overview setting, kept by
  `pulls.sync`). `core_repos.json` names candidates only (inventory); a repository becomes part of the scope only
  through the organization's own rows. `Scope.refresh` reads them in one keyed statement at the start of a job's pass,
  outside every request (ADR-1191), and `Scope.permits(org_id, repo)` answers from memory.
- **The scoped client** (`client_of`): an App client of the installation, built with the scope as its predicate
  (`GitHubApp(scope=...)`): a REST path `/repos/{owner}/{name}/...` or a GraphQL query whose `owner` and `name` lie
  outside the scope is refused `not_found` before a token is asked or a request is sent, so another organization's
  repository and one outside the scope look alike and nothing reveals whether it exists.
- **The provisioning record** (`admit`): a credential is bound to the environment and organization it was provisioned
  for, `AGENT_HUB_GITHUB_APP_PROVISIONED` = `<environment>:<organization ID>:<SHA-256 of the App key's public key>`.
  The start loads the credential only when the record names this hub's environment (`features.environment_of` of its
  public URL), its organization `AGENT_HUB_CORE_REPOS_ORG` and the key it holds. Without a record, with a record of
  another environment, another organization or another key, the credential is never loaded (the key is not even
  parsed for a record of another environment or organization), the hub keeps running and its start names the reason
  once (`start_line`), never a value. So a credential copied to a hub it was not provisioned for does nothing there.
- **The endpoint** (`AGENT_HUB_GITHUB_API_URL`): the GitHub API the installation lives at, `https://api.github.com`
  by default. A DEV or STG hub has its own organizations and its own installation, of a test GitHub account or of the
  GitHub double (`agent_doubles.github`) on synthetic data, or none; the code is the same in every environment.

Nothing here names an environment, a tenant or a repository: the decision is the configuration's.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from cryptography.hazmat.primitives import serialization

if TYPE_CHECKING:
    from agent_hub.pulls.github_app import AppCredentials, GitHubApp

DEFAULT_API_URL = "https://api.github.com"
NOT_FOUND = "not_found"
"""The code of every refusal of the scope: a repository outside it and one of another organization look alike."""
_PROVISIONED_RE = re.compile(
    r"(?P<environment>[a-z]{1,16}):(?P<org>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r":(?P<key>[0-9a-f]{64})"
)
_REPO_PATH_RE = re.compile(r"/repos/(?P<owner>[A-Za-z0-9][A-Za-z0-9-]{0,38})/(?P<name>[A-Za-z0-9._-]{1,100})(?:/|$)")
AUTHORIZED = (
    "SELECT lower(full_name) FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL AND full_name IS NOT NULL"
)
"""The authorized repositories of one organization: its listed core repositories (module docstring); keyed by
`org_id`, one statement per pass."""

REASONS = (
    "provisioning_missing",
    "provisioning_invalid",
    "other_environment",
    "no_organization",
    "other_organization",
    "other_key",
)
"""Why a credential set in the environment was not loaded (`Admission.reason`)."""


@dataclass(frozen=True)
class Provisioning:
    """A provisioning record (module docstring): the environment, the organization and the key it was made for."""

    environment: str
    org_id: str
    key_sha256: str


def parse_provisioning(value: str | None) -> Provisioning | None:
    """The record of `AGENT_HUB_GITHUB_APP_PROVISIONED`, None when it is absent or out of form."""
    found = None if value is None else _PROVISIONED_RE.fullmatch(value)
    if found is None:
        return None
    return Provisioning(found["environment"], found["org"], found["key"])


def key_sha256(key: Any) -> str:
    """The SHA-256 (64 lower-case hex) of the DER SubjectPublicKeyInfo of an App key's public key: names the key in a
    provisioning record without revealing it."""
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(public).hexdigest()


@dataclass(frozen=True)
class Admission:
    """What the start made of the GitHub credential variables: the credentials, or None with the reason (None as well
    when no variable is set)."""

    credentials: AppCredentials | None
    reason: str | None = None


def admit(
    environ: Mapping[str, str],
    environment: str,
    org_id: str | None,
    *,
    variables: tuple[str, ...],
    provisioned: str,
    load: Callable[[Mapping[str, str]], AppCredentials | None],
) -> Admission:
    """Load the credential only for the environment and organization it was provisioned for (module docstring).

    `variables` are the credential's variable names, `provisioned` the name of the record's variable and `load` the
    parser of the credential (`agent_hub.pulls.github_app.credentials`, which stops the start for a malformed value of
    a record that matches)."""
    if not any(environ.get(name) for name in variables):
        return Admission(None)
    record = parse_provisioning(environ.get(provisioned) or None)
    refused = _record_refusal(environ.get(provisioned) or None, record, environment, org_id)
    if refused is not None or record is None:
        return Admission(None, refused)
    found = load(environ)  # parsed only now: a record of another environment or organization never reads the key
    if found is None or key_sha256(found.key) != record.key_sha256:
        return Admission(None, "other_key")
    return Admission(found)


def _record_refusal(raw: str | None, record: Provisioning | None, environment: str, org_id: str | None) -> str | None:
    """Why the record does not admit a credential on this hub, before the key is read; None when it may."""
    if raw is None:
        return "provisioning_missing"
    if record is None:
        return "provisioning_invalid"
    if record.environment != environment:
        return "other_environment"
    if org_id is None:
        return "no_organization"
    return "other_organization" if record.org_id != org_id else None


def start_line(reason: str | None, environment: str) -> str | None:
    """The start's one line when a credential set in the environment was not loaded; never a value."""
    if reason is None:
        return None
    return f"agent-hub: github.credential_not_loaded environment={environment} reason={reason}"


@dataclass(frozen=True)
class Installation:
    """The organization-owned GitHub installation this hub holds for one organization (module docstring)."""

    org_id: str
    credentials: AppCredentials = field(repr=False)
    api_url: str = DEFAULT_API_URL


def installation_of(config: Any) -> Installation | None:
    """The installation the configuration provisioned for its organization, None without one."""
    credentials = getattr(config, "github_app", None)
    org_id = getattr(config, "core_repos_org", None)
    if credentials is None or org_id is None:
        return None
    return Installation(str(org_id), credentials, str(getattr(config, "github_api_url", DEFAULT_API_URL)))


def installation_for(config: Any, org_id: Any) -> Installation | None:
    """The installation of organization `org_id` on this hub, None for an organization without one."""
    found = installation_of(config)
    return found if found is not None and str(org_id) == found.org_id else None


class Scope:
    """The authorized repositories of one organization's installation, as the last pass read them (module
    docstring). Empty until the first `refresh`: nothing is permitted before the organization's rows were read."""

    def __init__(self, org_id: str) -> None:
        self.org_id = org_id
        self._repos: frozenset[str] = frozenset()

    def refresh(self, connection: Any) -> frozenset[str]:
        """Read the organization's authorized repositories (`AUTHORIZED`, one keyed statement)."""
        rows = connection.execute(AUTHORIZED, (self.org_id,)).fetchall()
        self._repos = frozenset(str(row[0]) for row in rows)
        return self._repos

    @property
    def repos(self) -> frozenset[str]:
        return self._repos

    def covers(self, repo: str) -> bool:
        """Whether `repo` (`owner/name`, any case) is in the scope."""
        return repo.lower() in self._repos

    def permits(self, org_id: Any, repo: str | None) -> bool:
        """Whether organization `org_id` may have `repo` read or written through this installation."""
        return repo is not None and str(org_id) == self.org_id and self.covers(repo)


def repo_of_path(path: str) -> str | None:
    """`owner/name` of a REST path `/repos/{owner}/{name}/...`, None for any other path."""
    found = _REPO_PATH_RE.match(path)
    return None if found is None else f"{found['owner']}/{found['name']}"


def repo_of_variables(variables: Mapping[str, Any] | None) -> str | None:
    """`owner/name` of a GraphQL query's variables `owner` and `name`, None without both."""
    owner = (variables or {}).get("owner")
    name = (variables or {}).get("name")
    return f"{owner}/{name}" if isinstance(owner, str) and isinstance(name, str) and owner and name else None


class _Process:
    """The installation and its scope of this hub process, made once from the configuration."""

    lock = threading.Lock()
    config: Any = None
    installation: Installation | None = None
    scope: Scope | None = None


def _made(config: Any) -> None:
    """Make the installation and its scope of `config` (once per configuration: a hub process has one)."""
    with _Process.lock:
        if _Process.config is config:
            return
        installation = installation_of(config)
        _Process.installation = installation
        _Process.scope = None if installation is None else Scope(installation.org_id)
        _Process.config = config


def scope_of(context: Any) -> Scope | None:
    """The scope of this hub's installation, None without one."""
    _made(context.config)
    return _Process.scope


def client_of(context: Any) -> GitHubApp | None:
    """A scoped App client of this hub's installation (module docstring), None without one: every job of the hub that
    reads GitHub takes its client here and nowhere else. Each job keeps its own (one per event loop, as before), and
    all share the installation's one scope."""
    _made(context.config)
    installation, scope = _Process.installation, _Process.scope
    if installation is None or scope is None:
        return None
    from agent_hub.pulls.github_app import GitHubApp  # noqa: PLC0415 - the client module imports the configuration

    return GitHubApp(installation.credentials, api_url=installation.api_url, scope=scope.covers)


def refresh(context: Any, connection: Any) -> Scope | None:
    """Read the scope again at the start of a pass (one keyed statement); None without an installation."""
    found = scope_of(context)
    if found is not None:
        found.refresh(connection)
    return found


TOKEN_RENEW_SECONDS = 1800
"""A token of the installation is used for at most half of GitHub's hour."""
WRITES = {"contents": "write", "pull_requests": "write"}
"""The installation permissions without which the executor's writer is not wired (`InstallationTokens.writes`)."""


class InstallationTokens:
    """The merge executor's token source (`merging.policy.TokenSource`) from the organization's own installation
    (ADR-1778): a token narrowed to exactly one repository of the scope and exactly the asked permissions, exchanged
    with the App's JWT at the installation's endpoint, never installation-wide. A repository outside the scope is
    refused `repository_refused` before anything is sent; a refusal of GitHub (or the double) is `scope_refused`, no
    answer `unreachable`. `writes` asks the installation once whether it holds `WRITES`: a read-only installation
    (the PRD reader App) wires no writer, so nothing changes there; a DEV or STG organization's installation on the
    GitHub double (`agent_doubles.github.hubseed`) does. Used in the executor's job only, never in a request."""

    def __init__(
        self,
        installation: Installation,
        scope: Scope,
        *,
        transport: Any = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        import httpx  # noqa: PLC0415 - the client library of the hub's GitHub calls

        self._installation = installation
        self._scope = scope
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens: dict[tuple[str, tuple[tuple[str, str], ...]], tuple[str, float]] = {}
        self._client = httpx.Client(
            base_url=installation.api_url,
            timeout=10.0,
            transport=transport,
            follow_redirects=False,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "agent-hub-tokens"},
        )

    def __repr__(self) -> str:
        return f"InstallationTokens(org={self._installation.org_id})"

    def _jwt(self) -> str:
        from agent_hub.pulls.github_app import app_jwt  # noqa: PLC0415 - the client module imports the configuration

        return app_jwt(self._installation.credentials, self._clock())

    def writes(self) -> bool:
        """Whether the installation holds `WRITES`; False when it does not or does not answer."""
        import httpx  # noqa: PLC0415

        path = f"/app/installations/{self._installation.credentials.installation_id}"
        try:
            answer = self._client.get(path, headers={"Authorization": f"Bearer {self._jwt()}"})
        except httpx.HTTPError:
            return False
        found = answer.json() if answer.status_code == 200 else {}
        permissions = found.get("permissions") if isinstance(found, dict) else None
        return isinstance(permissions, dict) and all(permissions.get(key) == level for key, level in WRITES.items())

    def token(self, repo: str, permissions: Mapping[str, str]) -> str:
        import httpx  # noqa: PLC0415

        from agent_hub.merging.policy import TokenUnavailable  # noqa: PLC0415 - the executor's seam

        if not self._scope.covers(repo):
            raise TokenUnavailable("repository_refused")
        key = (repo.lower(), tuple(sorted(permissions.items())))
        now = self._clock()
        with self._lock:
            kept = self._tokens.get(key)
            if kept is not None and kept[1] > now:
                return kept[0]
        path = f"/app/installations/{self._installation.credentials.installation_id}/access_tokens"
        body = {"repositories": [repo.split("/", 1)[1]], "permissions": dict(permissions)}
        try:
            answer = self._client.post(path, json=body, headers={"Authorization": f"Bearer {self._jwt()}"})
        except httpx.HTTPError:
            raise TokenUnavailable("unreachable") from None
        found = answer.json() if answer.status_code == 201 else {}
        token = found.get("token") if isinstance(found, dict) else None
        if not isinstance(token, str) or not token:
            raise TokenUnavailable("scope_refused")
        with self._lock:
            self._tokens[key] = (token, now + TOKEN_RENEW_SECONDS)
        return token

    def drop(self, repo: str, permissions: Mapping[str, str], token: str) -> None:
        key = (repo.lower(), tuple(sorted(permissions.items())))
        with self._lock:
            if self._tokens.get(key, ("", 0.0))[0] == token:
                del self._tokens[key]

    def close(self) -> None:
        """Close the connections (a source that is not wired, and a hub's stop)."""
        self._client.close()


def reset() -> None:
    """Forget the process's installation (tests, and a hub's stop)."""
    with _Process.lock:
        _Process.config = None
        _Process.installation = None
        _Process.scope = None
