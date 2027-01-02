"""GitHub access is the organization's decision (ADR-1778, the owner's decisions of 2026-12-19).

Whether the hub reads or writes a repository on GitHub follows from the organization's own configuration and its own
GitHub installation, never from repository code, an environment name or a host name. Every GitHub path of the hub asks
this module, with the organization it acts for.

- **The installation of an organization** (`Installation`): the organization-owned GitHub installation the hub holds for
  one organization. Today a hub reads with at most one, for the organization `AGENT_HUB_CORE_REPOS_ORG`: the
  installation that organization chose for the one App of DFX Agent (`AGENT_HUB_DFX_APP_*`, its role `reader`, ADR-1759
  section 7) with the further installations of that App it named on other GitHub accounts (ADR-2842), else the reader
  App of `AGENT_HUB_GITHUB_APP_*` (ADR-1137 section 2) with its provisioning record; the start refuses both at once.
  `installation_for(org_id)` answers the reader App's installation for that organization and None for every other one:
  an organization without an installation on this hub gets nothing read or written for it, and the hub keeps running.
- **The authorized scope** (`Scope`): the intersection of what the organization's installation reaches as GitHub
  reports it (`GET /installation/repositories`, `InstalledRepositories`, read outside every request at most every
  `INSTALLED_SECONDS`, bounded by `MAX_INSTALLED`, kept in the process) and what the organization lists (its listed
  rows of `hub.core_repo`, `AUTHORIZED`, one statement keyed by `org_id` per pass). `core_repos.json` and the merge
  mandate name candidates only (inventory): a name in them is in no scope unless the organization's installation
  reaches it and the organization lists it. Before GitHub has answered once the scope is empty.
- **The linked pull requests** (ADR-1316 D-2, `agent_hub.pulls.linked`): the hub's coordination covers every
  repository its installation reaches, so the state of a pull request the organization's own links name is read in
  any repository the installation reaches (`Scope.reaches`, `linked_client_for`), with the same token of exactly the
  reads; that client serves only that read, and every other path keeps the scope above.
- **The re-run an admin asks for** (ADR-3800): the one write outside the listed scope without a switch, in any
  repository the installation reaches (`Scope.reachable`, `agent_hub.workflowruns.outside`).
- **The organization of every call**: `Scope.permits(org_id, repo)` holds only for the installation's organization;
  every path checks the organization it acts for (the reader's row, the build rule's task, the coordinator's task,
  the merge request) before it calls, and the scoped client (`client_of`, `GitHubApp(scope=...)`) refuses a
  repository outside the scope `not_found` before a token is asked, so another organization's repository, one outside
  the scope and one that exists nowhere look alike.
- **The provisioning record** (`admit`): a credential is bound to the exact hub, organization, key and API it was
  provisioned for, `AGENT_HUB_GITHUB_APP_PROVISIONED` = `origin=<hub public origin>;org=<organization ID>;`
  `key=<SHA-256 of the key's public key>;api=<API origin>;writer=<yes|no>` (one line, fields in any order).
  The start loads the credential only when `origin` is this hub's `AGENT_HUB_PUBLIC_URL` origin, `org` its
  `AGENT_HUB_CORE_REPOS_ORG`, `api` its `AGENT_HUB_GITHUB_API_URL` (which has no default once a credential is set) and
  `key` the key it holds. No environment class decides it: a host the record does not name loads no credential. The
  record guards against a credential copied or configured by mistake; it is not signed, so it does not stop a person
  who can set the hub's environment from writing a matching record (ADR-1778 section 3).
- **The writer** (`writer=yes`): the operator's decision that the organization's own installation is the merge
  executor's token source (`InstallationTokens`) where no shared provider is configured; without it the executor's
  writer is wired only on the shared provider, whose scope is that of its own installation (`merging.jobs`), never
  this installation's.
- **The App's own webhook** (`AppHookDeliveries`, ADR-2032 S1a): the list of the deliveries of the installation's
  App's webhook with the App's JWT, for the job `deliveryledger.compare` only; no token is minted.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from cryptography.hazmat.primitives import serialization

from agent_hub.features import HEAD_READ_INSTALLATION

if TYPE_CHECKING:
    from agent_hub.pulls.github_app import AppCredentials, GitHubApp

NOT_FOUND = "not_found"
"""The code of every refusal of the scope: a repository outside it and one of another organization look alike."""
_ORIGIN_RE = re.compile(r"https?://[a-z0-9.-]+(?::[0-9]{1,5})?")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_KEY_RE = re.compile(r"[0-9a-f]{64}")
_NUMBER_RE = re.compile(r"[0-9]{1,15}")
HOOK_TIMEOUT_SECONDS = 10.0
"""The reader App's client timeout of each phase of a request (`_AppHttp`)."""
HOOK_BODY_SECONDS = HOOK_TIMEOUT_SECONDS
"""The time the body of a list answer of `AppHookDeliveries` may take from its headers on; checked after each piece."""
HOOK_PAGE_SECONDS = 4 * HOOK_TIMEOUT_SECONDS + HOOK_BODY_SECONDS + HOOK_TIMEOUT_SECONDS
"""The longest one list request of `AppHookDeliveries` lasts (60 s): pool, connect, send and headers, the body's
deadline, and the one read of a piece that began before the deadline and may take the client's timeout."""
RECORD_FIELDS = ("origin", "org", "key", "api", "writer")
_REPO_PATH_RE = re.compile(r"/repos/(?P<owner>[A-Za-z0-9][A-Za-z0-9-]{0,38})/(?P<name>[A-Za-z0-9._-]{1,100})(?:/|$)")
IN_EFFECT = (
    "(r.coordinated OR EXISTS (SELECT 1 FROM hub.core_pull_overview o CROSS JOIN LATERAL unnest(o.repos) AS s(name)"
    " WHERE o.org_id = r.org_id AND lower(s.name) = r.full_name))"
)
"""A listed row `r` of `hub.core_repo` that is in effect: one of `core_repos.json` (`coordinated`), or one the list
holds only for the organization's overview setting (ADR-1516 section 2) while that setting, as committed, still names
it. The job `pulls.sync_overview` writes the list after a save of the setting (ADR-1191 V51), so a repository the save
removes stays listed until its pass; this condition makes the removal effective at the save's commit, fail closed. The
setting never adds anything by itself: a name of it counts only for a row that is listed already."""
AUTHORIZED = (
    "SELECT lower(r.full_name) FROM hub.core_repo r WHERE r.org_id = %s AND r.unlisted_at IS NULL"
    " AND r.full_name IS NOT NULL AND " + IN_EFFECT
)
"""What one organization lists: its listed core repositories in effect (`IN_EFFECT`, module docstring); keyed by
`org_id`, one statement per pass."""
INSTALLED_SECONDS = 300.0
"""How long the repositories GitHub reports for the installation are kept before they are read again."""
INSTALLED_RETRY_SECONDS = 30.0
"""How soon a failed read of the installation's repositories is tried again."""
MAX_INSTALLED = 1000
"""The most repositories read of an installation (10 pages of 100); any beyond are in no scope (fail closed)."""

REASONS = (
    "provisioning_missing",
    "provisioning_invalid",
    "other_origin",
    "no_organization",
    "other_organization",
    "api_missing",
    "other_api",
    "other_key",
)
"""Why a credential set in the environment was not loaded (`Admission.reason`)."""


@dataclass(frozen=True)
class Provisioning:
    """A provisioning record (module docstring)."""

    origin: str
    org_id: str
    key_sha256: str
    api: str
    writer: bool


def parse_provisioning(value: str | None) -> Provisioning | None:
    """The record of `AGENT_HUB_GITHUB_APP_PROVISIONED`, None when it is absent or out of form (every field once)."""
    if value is None:
        return None
    fields: dict[str, str] = {}
    for part in value.split(";"):
        name, sep, found = part.partition("=")
        if not sep or name in fields:
            return None
        fields[name] = found
    if tuple(sorted(fields)) != tuple(sorted(RECORD_FIELDS)):
        return None
    origin, org, key, api, writer = (fields[name] for name in RECORD_FIELDS)
    if not (_ORIGIN_RE.fullmatch(origin) and _ORIGIN_RE.fullmatch(api) and _UUID_RE.fullmatch(org)):
        return None
    if not _KEY_RE.fullmatch(key) or writer not in ("yes", "no"):
        return None
    return Provisioning(origin, org, key, api, writer == "yes")


def key_sha256(key: Any) -> str:
    """The SHA-256 (64 lower-case hex) of the DER SubjectPublicKeyInfo of an App key's public key: names the key in a
    provisioning record without revealing it."""
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(public).hexdigest()


@dataclass(frozen=True)
class Admission:
    """What the start made of the GitHub credential variables: the credentials with the record's API and writer
    decision, or None with the reason (None as well when no variable is set)."""

    credentials: AppCredentials | None
    reason: str | None = None
    api_url: str | None = None
    writer: bool = False


def admit(
    environ: Mapping[str, str],
    origin: str,
    org_id: str | None,
    api_url: str | None,
    *,
    variables: tuple[str, ...],
    provisioned: str,
    load: Callable[[Mapping[str, str]], AppCredentials | None],
) -> Admission:
    """Load the credential only on the hub, for the organization, at the API and with the key its record names (module
    docstring). `origin` is the hub's public origin, `api_url` the setting `AGENT_HUB_GITHUB_API_URL` (None unset),
    `variables` the credential's variable names, `provisioned` the record's variable and `load` the parser of the
    credential (`agent_hub.pulls.github_app.credentials`, which stops the start for a malformed value of a record
    that matches)."""
    if not any(environ.get(name) for name in variables):
        return Admission(None)
    raw = environ.get(provisioned) or None
    record = parse_provisioning(raw)
    refused = _record_refusal(raw, record, origin, org_id, api_url)
    if refused is not None or record is None:
        return Admission(None, refused)
    found = load(environ)  # parsed only now: a record of another hub, organization or API never reads the key
    if found is None or key_sha256(found.key) != record.key_sha256:
        return Admission(None, "other_key")
    return Admission(found, None, record.api, record.writer)


def _record_refusal(
    raw: str | None, record: Provisioning | None, origin: str, org_id: str | None, api_url: str | None
) -> str | None:
    """Why the record does not admit a credential on this hub, before the key is read; None when it may (the first
    failing check of `REASONS`, in their order)."""
    if record is None:
        return "provisioning_missing" if raw is None else "provisioning_invalid"
    checks = (
        ("other_origin", record.origin != origin),
        ("no_organization", org_id is None),
        ("other_organization", record.org_id != org_id),
        ("api_missing", api_url is None),
        ("other_api", record.api != api_url),
    )
    return next((reason for reason, failed in checks if failed), None)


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
    api_url: str
    writer: bool = False
    """The record's `writer=yes`: the operator decided that this installation is the merge executor's token source."""


def installation_of(config: Any) -> Installation | None:
    """The installation the configuration provisioned for its organization, None without one."""
    credentials = getattr(config, "github_app", None)
    org_id = getattr(config, "core_repos_org", None)
    api_url = getattr(config, "github_api_url", None)
    if credentials is None or org_id is None or api_url is None:
        return None
    return Installation(str(org_id), credentials, str(api_url), bool(getattr(config, "github_writer", False)))


def installation_for(config: Any, org_id: Any) -> Installation | None:
    """The installation of organization `org_id` on this hub, None for an organization without one."""
    found = installation_of(config)
    return found if found is not None and str(org_id) == found.org_id else None


@dataclass(frozen=True)
class Answer:
    """What the last asks of GitHub said about the installation's repositories, published as one value (`Scope`)."""

    installed: frozenset[str] = frozenset()
    partial: bool = False
    """The answer may lack the repositories of a further installation, as its source said with it (`Scope`, `reach`,
    ADR-2842): it is asked again as soon as a failed read, and `Seen.decides` answers for no account without a
    repository in it."""
    lacking: frozenset[str] | None = None
    """With `partial`, the accounts (in lower case) of whose repositories and rights it may hold an older word, as its
    source said with it; the empty name stands for one it does not know. None: it does not say which."""
    sure_on: float | None = None
    """The wall time before which GitHub told of nothing this answer does not know, but for the accounts of `lacking`:
    `answered_on`, or earlier where it rests on an earlier check of an installation."""
    installed_at: float | None = None
    """When GitHub last answered which repositories the installation reaches (None: never)."""
    failed_at: float | None = None
    """When the last read failed (None: the last read answered); the next is due after `INSTALLED_RETRY_SECONDS`."""
    answered_on: float | None = None
    failed_on: float | None = None
    answers: int = 0
    failures: int = 0
    ended: str | None = None
    """The account whose installation GitHub called removed or suspended at the last ask, empty where the account is not
    known (`Scope`, `ended`); None with every answer and after a failure that says nothing of it."""
    asked: int = 0
    """The number of the ask this is the result of (`Scope.refresh_installed`)."""
    facts: Mapping[str, Any] = field(default_factory=dict)
    """What the same answer said of each repository beside its name (`Scope.facts`): of one ask with `installed`, so
    the names and the facts never come from two different answers."""
    facts_on: float | None = None
    """`answered_on` of the answer that said `facts`: an earlier one where the last answer said none."""


@dataclass(frozen=True)
class Seen:
    """The scope at one moment (`Scope.seen`): every question to it is answered by the same answer of GitHub, so a
    refresh of another thread never comes between `decides` and `permits` or `reaches` of one decision."""

    org_id: str
    listed: frozenset[str]
    installed: frozenset[str]
    partial: bool
    known: bool

    def decides(self, repo: str) -> bool:
        """Whether GitHub's answer decides on `repo` (`owner/name`, any case): `known`, and not while that answer may
        lack the account of `repo` (`partial`), so no writer of the hub ends a write to a further account for good only
        because GitHub did not answer for it yet."""
        if not self.partial:
            return self.known
        owner = repo.lower().partition("/")[0]
        return any(name.partition("/")[0] == owner for name in self.installed)

    def covers(self, repo: str) -> bool:
        """`Scope.covers`."""
        name = repo.lower()
        return name in self.listed and name in self.installed

    def reaches(self, repo: str) -> bool:
        """`Scope.reaches`."""
        return repo.lower() in self.installed

    def permits(self, org_id: Any, repo: str | None) -> bool:
        """`Scope.permits`."""
        return repo is not None and str(org_id) == self.org_id and self.covers(repo)

    def permission(self, org_id: Any, repo: str) -> bool | None:
        """`permits`, or None while this answer does not decide on `repo` (`decides`): no refusal then."""
        if self.permits(org_id, repo):
            return True
        return False if self.decides(repo) else None

    def reachable(self, org_id: Any, repo: str) -> bool | None:
        """Whether the installation of organization `org_id` reaches `repo`, listed or not, or None while this answer
        does not decide on `repo` (`decides`). Only the re-run an admin of the organization asked for takes it
        (`agent_hub.workflowruns.outside`, ADR-3800); it widens neither `covers` nor `permits`."""
        if str(org_id) == self.org_id and self.reaches(repo):
            return True
        return False if self.decides(repo) else None

    def lists(self, org_id: Any, repo: str | None) -> bool:
        """`Scope.lists`."""
        return repo is not None and str(org_id) == self.org_id and repo.lower() in self.listed


class Scope:
    """The authorized repositories of one organization's installation (module docstring): what it lists (`refresh`)
    and what its installation reaches (`refresh_installed`), both as last read. Empty until both were read.
    The jobs of several threads refresh and ask one scope, so GitHub's answer is one immutable value with one
    assignment (`Answer`), and a decision that asks more than one question takes `seen` once."""

    def __init__(
        self,
        org_id: str,
        installed: Callable[[], frozenset[str] | None] | None = None,
        *,
        reach: Callable[[], tuple[Any, ...] | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        renew: Callable[[], bool] | None = None,
        ended: Callable[[], str | None] | None = None,
    ) -> None:
        self.org_id = org_id
        self._ended = ended
        """Why an ask has no answer: the account whose installation ended (`Answer.ended`)."""
        self._renew = renew
        """Verify the installations again, whatever age the verification in force has (`refresh_installed`, `anew`);
        whether GitHub said something definite."""
        self._source = installed
        self._reach = reach
        """The source of several installations (ADR-2842), asked in place of `installed`: the repositories and, in the
        same answer, whether it may lack those of a further installation; a third value, where the source gives one, is
        what the same answer said of each repository beside its name, a fourth of which accounts it may lack some,
        a fifth since when the rest is sure (`_ask`)."""
        self._clock = clock
        self._wall = wall
        self._listed: frozenset[str] = frozenset()
        self._answer = Answer()
        self._lock = threading.Lock()
        """Held only while an ask takes its number or its result is published, never during a request to GitHub."""
        self._asked = 0
        """The number of the newest ask."""

    def answered(self) -> Answer:
        """The last answer as one value, for a caller that takes more than one part of it: a refresh of another thread
        between two questions never mixes two answers."""
        return self._answer

    @property
    def answered_on(self) -> float | None:
        """The wall time (seconds since the epoch) at which the ask of GitHub's last answer on the installation's
        repositories began, the time the synchronizer keeps with it (`agent_hub.pulls.linked.keep_installed`): what
        GitHub said of an installation after it is never older than the answer. None before the first."""
        return self._answer.answered_on

    @property
    def failed_on(self) -> float | None:
        """The wall time of the newest failed ask after that answer (None: the last ask answered)."""
        return self._answer.failed_on

    @property
    def answers(self) -> int:
        """How often GitHub answered which repositories the installation reaches (the synchronizer keeps each new
        answer in `hub.installation_reach`, `agent_hub.pulls.linked.keep_installed`)."""
        return self._answer.answers

    @property
    def failures(self) -> int:
        """How often that ask failed."""
        return self._answer.failures

    def refresh(self, connection: Any) -> frozenset[str]:
        """Read what the organization lists (`AUTHORIZED`, one keyed statement); the scope after it."""
        rows = connection.execute(AUTHORIZED, (self.org_id,)).fetchall()
        self._listed = frozenset(str(row[0]) for row in rows)
        return self.repos

    def seen(self) -> Seen:
        """The scope at this moment, for a decision that asks it more than one question; from memory only."""
        answer = self._answer
        return Seen(self.org_id, self._listed, answer.installed, answer.partial, answer.installed_at is not None)

    def facts(self) -> Mapping[str, Any]:
        """What GitHub's answer said of each reached repository beside its name (`InstalledRepositories.answer`), from
        memory: the facts of the very answer whose names the scope holds (`_publish`), never those of an ask that ended
        later but began earlier. Empty before the first answer and with a source that says none."""
        return self._answer.facts

    def _due(self, now: float) -> bool:
        last = self._answer
        if last.failed_at is not None:
            return now - last.failed_at >= INSTALLED_RETRY_SECONDS
        kept = INSTALLED_RETRY_SECONDS if last.partial else INSTALLED_SECONDS
        return last.installed_at is None or now - last.installed_at >= kept

    def _ask(self) -> tuple[tuple[frozenset[str], bool], dict[str, Any]] | None:
        """The source's answer: the repositories and whether it may lack some, and what else it says (`_publish`): what
        the same answer said of each beside its name, of which accounts it may lack some, and since when it is sure;
        None for no answer."""
        if self._reach is not None:
            reached = self._reach()
            if reached is None:
                return None
            # the one answer of the shared App carries the facts of its names (`DfxAppProvider.reach_answer`)
            return (reached[0], reached[1]), dict(zip(("facts", "lacking", "sure"), reached[2:], strict=False))
        whole = getattr(self._source, "answer", None)
        if whole is not None:  # the names with their facts, of one ask (`InstalledRepositories.answer`)
            answered = whole()
            return None if answered is None else ((answered[0], False), {"facts": answered[1]})
        found = None if self._source is None else self._source()
        return None if found is None else ((found, False), {})

    def refresh_installed(self, *, anew: bool = False) -> bool:
        """Ask GitHub again which repositories the installation reaches when due (never inside a request or a
        transaction): `INSTALLED_SECONDS` after its last answer, `INSTALLED_RETRY_SECONDS` after one that may lack
        repositories (`Answer.partial`) and after a failed read, which
        keeps the last answer and is no answer (`known` stays as it was). When two threads ask at once, the result of
        the ask that began later counts, whichever ends first, for the names and for the facts alike: both are put in
        place together (`_publish`), and a result that is dropped or failed changes neither.

        With `anew`, because GitHub told of a change of an installation, it asks at once, after the installations were
        verified again (`renew`): the permissions in force may be older than the change. False only when GitHub gave no
        definite answer to that, so the caller asks anew at its next pass; that the installation is removed or suspended
        is one (`Answer.ended`), and the names and facts of the last answer stay as after a failure. Once the renewal
        says so, nothing more is asked: a failure of GitHub right behind it would take that word back (Review 2 of
        #5708)."""
        sourced = self._source is not None or self._reach is not None
        verified = not anew or self._renew is None or self._renew()
        now = self._clock()
        ended = self._ended() if sourced and anew and verified and self._ended is not None else None
        if ended is not None:
            self._publish(self._number(), now, None, ended=ended)
            return True
        if sourced and (anew or self._due(now)):
            asked, began = self._number(), self._wall()
            found = self._ask()
            if found is None:
                ended = None if self._ended is None else self._ended()
                self._publish(asked, now, None, ended=ended)
                return verified and (not anew or ended is not None)
            self._publish(asked, now, found[0], began=began, **found[1])
        return verified

    def _number(self) -> int:
        """The number of an ask that begins now."""
        with self._lock:
            self._asked += 1
            return self._asked

    def _publish(
        self,
        asked: int,
        now: float,
        found: tuple[frozenset[str], bool] | None,
        *,
        lacking: frozenset[str] | None = None,
        sure: float | None = None,
        began: float | None = None,
        facts: Mapping[str, Any] | None = None,
        ended: str | None = None,
    ) -> None:
        """Put the result of ask number `asked`, begun at `now`, in place of the last one (None: a failed ask, which
        keeps GitHub's last answer); a result that comes after the one of a later ask is dropped. `facts` are what the
        same answer said of each repository beside its name: they take their place in the same assignment as the names,
        under the same check of the ask's number, so a dropped or failed result changes neither. None is an answer that
        says none, which keeps the facts there are. `lacking` and `sure` belong to the answer (`Answer.lacking`,
        `Answer.sure_on`).
        `began` is the wall time the ask began, that of an answer (`answered_on`), now where none is named; a failed ask
        takes the time it ended (`failed_on`)."""
        wall = self._wall()
        with self._lock:
            last = self._answer
            if asked < last.asked:
                return
            if found is None:
                failures = last.failures + 1
                self._answer = replace(last, failed_at=now, failed_on=wall, failures=failures, ended=ended, asked=asked)
                return
            began = wall if began is None else began
            self._answer = Answer(
                installed=found[0],
                partial=found[1],
                lacking=lacking,
                sure_on=began if sure is None else min(began, sure),
                installed_at=now,
                answered_on=began,
                answers=last.answers + 1,
                failures=last.failures,
                asked=asked,
                facts=last.facts if facts is None else facts,
                facts_on=last.facts_on if facts is None else began,
            )

    def set_installed(self, repos: frozenset[str]) -> None:
        """Take the installation's repositories as read elsewhere (a caller that read them itself, and tests)."""
        self._publish(self._number(), self._clock(), (frozenset(repo.lower() for repo in repos), False))

    @property
    def known(self) -> bool:
        """Whether GitHub has answered at least once which repositories the installation reaches: before that a
        repository outside the scope is unknown, not refused (the merge writer then waits instead of ending a
        request, ADR-1778)."""
        return self._answer.installed_at is not None

    def decides(self, repo: str) -> bool:
        """Whether GitHub's answer decides on `repo` (`Seen.decides`). A caller that also asks `permits` or `reaches`
        takes `seen` or `permission`: between two questions to the scope itself another answer may arrive."""
        return self.seen().decides(repo)

    def permission(self, org_id: Any, repo: str) -> bool | None:
        """`permits`, or None while GitHub's answer does not decide on `repo`, both of one answer (`Seen`)."""
        return self.seen().permission(org_id, repo)

    def reachable(self, org_id: Any, repo: str) -> bool | None:
        """`Seen.reachable` of the scope at this moment."""
        return self.seen().reachable(org_id, repo)

    @property
    def repos(self) -> frozenset[str]:
        return self._listed & self._answer.installed

    def covers(self, repo: str) -> bool:
        """Whether `repo` (`owner/name`, any case) is in the scope."""
        return self.seen().covers(repo)

    @property
    def installed(self) -> frozenset[str]:
        """What the installation reaches as GitHub last answered (`owner/name` in lower case; empty before its first
        answer): the repositories of ADR-1316 D-2, whose linked pull requests the hub names and reads
        (`agent_hub.pulls.linked`), never a grant of anything else."""
        return self._answer.installed

    def reaches(self, repo: str) -> bool:
        """Whether the installation reaches `repo` (`owner/name`, any case) as GitHub last reported it, listed or not:
        only the hub's read and Ready of the pull requests outside the core repositories take it
        (`agent_hub.records.outside_read`, switch `pull_records_outside_hub`), the read of linked pull requests
        (ADR-1316 D-2, `linked_client_for`), which reads only their state, the read of a pull request a person named
        for an act of their own (`agent_hub.personacts.jobs`, ADR-3819), and `reachable` (ADR-3800); it widens neither
        `covers` nor `permits`, and the provider still refuses a repository outside the installation's account."""
        return self.seen().reaches(repo)

    def permits(self, org_id: Any, repo: str | None) -> bool:
        """Whether organization `org_id` may have `repo` read or written through this installation."""
        return self.seen().permits(org_id, repo)

    def lists(self, org_id: Any, repo: str | None) -> bool:
        """Whether `repo` is one organization `org_id`, this installation's own, lists (`refresh`): one side of the
        head read installation's scope (`head_reader_for`), never a grant by itself."""
        return self.seen().lists(org_id, repo)


def repo_of_path(path: str) -> str | None:
    """`owner/name` of a REST path `/repos/{owner}/{name}/...`, None for any other path."""
    found = _REPO_PATH_RE.match(path)
    return None if found is None else f"{found['owner']}/{found['name']}"


def repo_of_variables(variables: Mapping[str, Any] | None) -> str | None:
    """`owner/name` of a GraphQL query's variables `owner` and `name`, None without both."""
    owner = (variables or {}).get("owner")
    name = (variables or {}).get("name")
    return f"{owner}/{name}" if isinstance(owner, str) and isinstance(name, str) and owner and name else None


class _AppHttp:
    """A synchronous HTTP client of one installation's App at its API (`InstalledRepositories`,
    `InstallationTokens`)."""

    def __init__(
        self, installation: Installation, *, transport: Any = None, clock: Callable[[], float] = time.time
    ) -> None:
        import httpx  # noqa: PLC0415 - the client library of the hub's GitHub calls

        from agent_hub import github_calls  # noqa: PLC0415 - as the client library above

        self._installation = installation
        self._clock = clock
        self._client = github_calls.counted(  # every request counted (ADR-2032 S0); the client is as before
            httpx.Client(
                base_url=installation.api_url,
                timeout=HOOK_TIMEOUT_SECONDS,
                transport=transport,
                follow_redirects=False,
                headers={"Accept": "application/vnd.github+json", "User-Agent": "agent-hub-installation"},
            ),
            github_calls.INSTALLATION,
        )

    @property
    def meter_identity(self) -> str | None:
        """The installation as the hub's meter names it (`agent_hub.github_budgets.hub_meter`, ADR-1914 section 2a)."""
        from agent_hub.github_budgets.hub_meter import identity_of  # noqa: PLC0415 - as the client module above

        return identity_of(self._installation.credentials.installation_id)

    def _jwt(self) -> str:
        from agent_hub.pulls.github_app import app_jwt  # noqa: PLC0415 - the client module imports the configuration

        return app_jwt(self._installation.credentials, self._clock())

    def _mint(self, permissions: Mapping[str, str], repo: str | None = None) -> tuple[str, float] | None:
        """An installation token of exactly `permissions` (and, with `repo`, of exactly that one repository) with the
        time it expires, None when GitHub gives none or anything else (`_minted`): nothing of such an answer is used or
        kept, as the shared provider's own exchange requires (`dfx_app.provider`, ADR-1759 section 3)."""
        return self._exchanged(permissions, repo)[1]

    def _exchanged(
        self, permissions: Mapping[str, str], repo: str | None = None
    ) -> tuple[int, tuple[str, float] | None]:
        """`_mint` with the status of GitHub's answer to the exchange: `InstallationTokens.token` tells GitHub's `422`
        (the installation does not grant a permission asked for) from every other answer."""
        body: dict[str, Any] = {"permissions": dict(permissions)}
        if repo is not None:
            body["repositories"] = [repo.split("/", 1)[1]]
        path = f"/app/installations/{self._installation.credentials.installation_id}/access_tokens"
        from agent_hub import github_calls  # noqa: PLC0415 - as the client library of `__init__`

        answer = self._client.post(  # the App's JWT: the App's own bucket, never the installation's
            path,
            json=body,
            headers={"Authorization": f"Bearer {self._jwt()}"},
            extensions=github_calls.identified(self.app_meter_identity),
        )
        self._measure(answer, app=True)
        status = answer.status_code
        return status, _minted(answer.json() if status == 201 else None, permissions, repo, self._clock())

    @property
    def app_meter_identity(self) -> str | None:
        """The App's own bucket as the hub's meter names it (`app:<id>`): every answer to a request with its JWT."""
        from agent_hub.github_budgets.hub_meter import app_identity_of  # noqa: PLC0415 - as the client module above

        return app_identity_of(self._installation.credentials.app_id)

    def _measure(self, answer: Any, *, app: bool = False) -> None:
        """An answer of the installation's own client in the hub's meter (`hub_meter.measure`, lane `read`, ADR-1914
        section 2a): GitHub's word and a held request for GitHub's rate limit (the request itself ADR-2032 S0 counts
        under the credential the request names); with `app` (a request with the App's JWT, the mint) under the App's
        own bucket, else under the installation."""
        from agent_hub.github_budgets import hub_meter  # noqa: PLC0415 - as the client module above

        hub_meter.measure(
            self.app_meter_identity if app else self.meter_identity,
            answer.status_code,
            answer.headers,
            lane=hub_meter.READ,
            resource=hub_meter.CORE,
            now=self._clock(),
        )

    def close(self) -> None:
        """Close the connections."""
        self._client.close()


_TOKEN_RE = re.compile(r"ghs_[A-Za-z0-9_.-]{1,4092}")
"""An App installation token; a personal token (`ghp_`, `github_pat_`) or a user token is never used."""


def _minted(found: Any, permissions: Mapping[str, str], repo: str | None, now: float) -> tuple[str, float] | None:
    """The token and its expiry of GitHub's answer to an exchange, only when the answer is exactly what was asked: an
    installation token (`ghs_`), the echoed `permissions` exactly the asked ones, a valid `expires_at` more than
    `TOKEN_EXPIRY_MARGIN` after `now`, and with `repo` the selection `selected` of exactly that one repository; None
    otherwise. Every caller - the read of the installation's repositories, the writer and the reader App's client -
    takes this one rule."""
    from agent_hub.pulls.github_app import _instant  # noqa: PLC0415 - the client module imports the configuration

    if not isinstance(found, dict):
        return None
    token, until = found.get("token"), _instant(found.get("expires_at"))
    if not isinstance(token, str) or _TOKEN_RE.fullmatch(token) is None:
        return None
    if found.get("permissions") != dict(permissions) or until is None or until - TOKEN_EXPIRY_MARGIN <= now:
        # also a token with no more than the margin left is no valid answer, on every path alike (the shared
        # provider's `RENEW_MARGIN_SECONDS`)
        return None
    if repo is not None:
        repositories = found.get("repositories")
        if (
            found.get("repository_selection") != "selected"
            or not isinstance(repositories, list)
            or len(repositories) != 1
            or not isinstance(repositories[0], dict)
            or str(repositories[0].get("full_name", "")).lower() != repo.lower()
        ):
            return None
    return token, until


class InstalledRepositories(_AppHttp):
    """What the installation reaches as GitHub reports it (`GET /installation/repositories`), with a token GitHub
    reports as exactly `metadata` read (`_minted`); at most `MAX_INSTALLED` repositories. None when GitHub does not
    answer or gives any other token: nothing is read with it, and the scope stays as it was.

    `answer` gives with the names what the same answer said of each repository beside its name (`dfx_app.provider`'s
    `RepositoryFacts`, by the name in lower case), the archive flag among them: the set of covered repositories names an
    archived one by it and never reads it (`agent_hub.pulls.covered.repos`, ADR-4518). Each fact carries the time its
    ask began (`RepositoryFacts.asked_at`). The source keeps neither: the scope stores both of one ask together
    (`Scope._publish`), so two asks that end in the other order never mix the names of one with the facts of the
    other."""

    def __call__(self) -> frozenset[str] | None:
        found = self.answer()
        return None if found is None else found[0]

    def answer(self) -> tuple[frozenset[str], Mapping[str, Any]] | None:
        """The names and the facts of one ask; None for no answer."""
        import httpx  # noqa: PLC0415

        from agent_hub import github_calls  # noqa: PLC0415 - as the client library above
        from agent_hub.dfx_app.provider import _repository_facts  # noqa: PLC0415 - the provider imports this module

        began = datetime.fromtimestamp(self._clock(), UTC)
        try:
            minted = self._mint({"metadata": "read"})
            if minted is None:
                return None
            token = minted[0]
            found: set[str] = set()
            facts: dict[str, Any] = {}
            for page in range(1, MAX_INSTALLED // 100 + 1):
                answer = self._client.get(
                    "/installation/repositories",
                    params={"per_page": 100, "page": page},
                    headers={"Authorization": f"token {token}"},
                    extensions=github_calls.identified(self.meter_identity),
                )
                self._measure(answer)
                data = answer.json() if answer.status_code == 200 else None
                repos = data.get("repositories") if isinstance(data, dict) else None
                if not isinstance(repos, list):
                    return None
                for repo in repos:
                    if isinstance(repo, dict) and isinstance(repo.get("full_name"), str):
                        name = str(repo["full_name"]).lower()
                        found.add(name)
                        facts[name] = replace(_repository_facts(repo), asked_at=began)
                if len(repos) < 100:
                    break
            return frozenset(found), facts
        except (httpx.HTTPError, ValueError):
            return None


class AppHookDeliveries(_AppHttp):
    """The list of deliveries of the installation's App's own webhook, with the App's JWT, which needs no permission
    (ADR-2032 S1a, `agent_hub.deliveryledger.listing.Source`): `page` answers GitHub's status, body and `Link` header,
    `redeliver` (S1c) GitHub's status of the redelivery of one attempt and `content` one attempt with its content, sent
    the same way.
    One request lasts at most `HOOK_PAGE_SECONDS` (60 s): the client's 10 seconds for each of the pool, the connect, the
    send and the headers, the body's deadline of 10 seconds from the headers, checked after each piece and so passed by
    at most one read of the client's 10 seconds, the body bounded by `MAX_BODY_BYTES` as the shared provider reads it. A
    request that GitHub does not answer is `listing.Failed` (`unreachable`, `timeout`, counted as `no_answer` by S0's
    counter), a body too large or too slow `invalid_answer` or `timeout`. Counted as every request of this client
    (`github_calls.INSTALLATION`, resource `app`). It keeps the reading of the App's JWT limit its own answers name
    (`budget`; a reset at most `github_app.MAX_WAIT_SECONDS` ahead, as the provider bounds it) and holds itself, sending
    nothing, until the time a rate limit answer names (`throttled`): the reader's guard is never touched."""

    kind = "app"
    _remaining: int | None = None
    _reset_at: float | None = None
    _hold_until: float = 0.0

    @property
    def hook(self) -> str:
        """`app:<App ID>`: the App has one webhook."""
        return f"app:{self._installation.credentials.app_id}"

    @property
    def identity(self) -> str:
        """`app:<App ID>`: every request of this source carries the App's JWT."""
        return f"app:{self._installation.credentials.app_id}"

    def budget(self, now: float) -> int | None:
        """The points the last answer left at `now`: 0 while held, None without a reading of the current window."""
        if self._hold_until > now:
            return 0
        if self._remaining is None or self._reset_at is None or now >= self._reset_at:
            return None
        return self._remaining

    def page(self, cursor: str | None) -> tuple[int, bytes, str | None]:
        from agent_hub.deliveryledger import listing  # noqa: PLC0415 - the ledger imports this module

        params: dict[str, str | int] = {"per_page": listing.PER_PAGE}
        if cursor is not None:
            params["cursor"] = cursor
        status, body, headers = self._request("GET", listing.DELIVERIES_PATH, params)
        return status, body, headers.get("link")

    def redeliver(self, attempt_id: int) -> Any:
        """GitHub's answer (`listing.Answered`) to the redelivery of attempt `attempt_id` (`POST
        /app/hook/deliveries/{id}/attempts`, ADR-2032 S1c), with the bounds, the reading and the hold of `page`."""
        from agent_hub.deliveryledger import listing  # noqa: PLC0415 - the ledger imports this module

        status, _body, headers = self._request("POST", listing.attempts_path(attempt_id), {})
        return listing.answered(status, headers, self._clock())

    def content(self, attempt_id: int) -> Any:
        """GitHub's answer (`listing.Answered`) to the read of attempt `attempt_id` with its content and the body of
        that answer (`GET /app/hook/deliveries/{id}`, ADR-2032, amendment of 2026-12-31), sent as `page`."""
        from agent_hub.deliveryledger import listing  # noqa: PLC0415 - the ledger imports this module

        status, body, headers = self._request("GET", listing.delivery_path(attempt_id), {})
        return listing.answered(status, headers, self._clock()), body

    def address(self) -> str | None:
        """The URL the App's webhook posts to (`GET /app/hook/config`, ADR-2032 S1c), sent as `page`; None when GitHub
        names none; an answer that is not GitHub's configuration is `listing.Failed` (`invalid_answer`)."""
        import json  # noqa: PLC0415

        from agent_hub.deliveryledger import listing  # noqa: PLC0415 - the ledger imports this module

        status, body, _headers = self._request("GET", listing.CONFIG_PATH, {})
        try:
            found = json.loads(body) if status == 200 else None
        except (ValueError, RecursionError):
            found = None
        if not isinstance(found, dict):
            raise listing.Failed("invalid_answer")
        url = found.get("url")
        return url if isinstance(url, str) else None

    def _request(self, method: str, path: str, params: dict[str, str | int]) -> tuple[int, bytes, Any]:
        """One request of the ledger with the App's JWT (class docstring)."""
        import httpx  # noqa: PLC0415

        from agent_hub.deliveryledger import listing  # noqa: PLC0415 - the ledger imports this module
        from agent_hub.pulls.github_app import MAX_BODY_BYTES, _bounded, _hold_until  # noqa: PLC0415 - the bounds

        if self._hold_until > self._clock():
            raise listing.Failed("throttled")
        body = bytearray()
        try:
            with self._client.stream(
                method, path, params=params, headers={"Authorization": f"Bearer {self._jwt()}"}
            ) as answer:
                deadline = self._clock() + HOOK_BODY_SECONDS
                for chunk in answer.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BODY_BYTES:
                        raise listing.Failed("invalid_answer")
                    if self._clock() > deadline:
                        raise listing.Failed("timeout")
                status, headers = answer.status_code, answer.headers
        except httpx.TimeoutException:
            raise listing.Failed("timeout") from None
        except httpx.HTTPError:
            raise listing.Failed("unreachable") from None
        remaining, reset = headers.get("x-ratelimit-remaining", ""), headers.get("x-ratelimit-reset", "")
        if _NUMBER_RE.fullmatch(remaining) and _NUMBER_RE.fullmatch(reset):
            self._remaining, self._reset_at = int(remaining), _bounded(float(reset), self._clock())
        until = _hold_until(status, headers, bytes(body), self._clock())
        if until is not None and status in (403, 429):
            self._hold_until = until
        return status, bytes(body), headers


class _Process:
    """The installation and its scope of this hub process, made once from the configuration."""

    lock = threading.Lock()
    config: Any = None
    installation: Installation | None = None
    scope: Scope | None = None


def _provider_reach() -> tuple[Any, ...] | None:
    """What the installations of the one App of DFX Agent reach for the organization, as GitHub reports it to the
    process's provider, whether that may lack the repositories of a further one, and GitHub's facts of exactly these
    repositories, in one value of one ask (`DfxAppProvider.reach_answer`): the scope takes all of it or none
    (`Scope._publish`). None while the key has not arrived from the secrets socket or GitHub gives no answer (the scope
    stays unknown or keeps its last answer)."""
    from agent_hub.dfx_app import shared  # noqa: PLC0415 - the provider imports this module

    provider = shared.current()
    return None if provider is None else provider.reach_answer()


def _provider_renew() -> bool:
    """`DfxAppProvider.renew` of the process's provider; False while its key has not arrived."""
    from agent_hub.dfx_app import shared  # noqa: PLC0415 - the provider imports this module

    provider = shared.current()
    return provider is not None and provider.renew()


def _provider_ended() -> str | None:
    """`DfxAppProvider.ended` of the process's provider."""
    from agent_hub.dfx_app import shared  # noqa: PLC0415 - the provider imports this module

    provider = shared.current()
    return None if provider is None else provider.ended()


def _shared_reader(config: Any) -> bool:
    """Whether the hub reads through the one App of DFX Agent (`AGENT_HUB_DFX_APP_*` with its organization, ADR-1759
    section 7): the reader App of ADR-1137 is then never configured (no parallel credentials)."""
    return getattr(config, "dfx_app", None) is not None and getattr(config, "core_repos_org", None) is not None


def _made(config: Any) -> None:
    """Make the installation and its scope of `config` (once per configuration: a hub process has one): the reader
    App's installation of the provisioning record, else the installation the organization chose for the one App."""
    with _Process.lock:
        if _Process.config is config:
            return
        installation = installation_of(config)
        _Process.installation = installation
        if installation is not None:
            _Process.scope = Scope(installation.org_id, InstalledRepositories(installation))
        elif _shared_reader(config):
            _Process.scope = Scope(
                str(config.core_repos_org), reach=_provider_reach, renew=_provider_renew, ended=_provider_ended
            )
        else:
            _Process.scope = None
        _Process.config = config


def scope_for(config: Any) -> Scope | None:
    """The scope of the installation this hub reads with (`client_for`), None without one."""
    _made(config)
    return _Process.scope


def scope_of(context: Any) -> Scope | None:
    """`scope_for` of the context's configuration."""
    return scope_for(context.config)


def process_scope() -> Scope | None:
    """The scope this hub process made for its configuration (`scope_for`), from memory: for the request path, which
    gets no configuration (`agent_hub.operations.readying.outside_decision`). None before a job made it and without an
    installation."""
    return _Process.scope


def client_for(config: Any, *, outside: bool = False, parallel: bool = False) -> GitHubApp | None:
    """A scoped read client of the installation this hub reads with (module docstring), None without one: every job of
    the hub that reads GitHub takes its client here and nowhere else (`agent_hub.pulls.reader.app_of`). With the one
    App of DFX Agent it is the provider's role `reader` (`dfx_app.scoped_reader.ScopedReaderApp`, ADR-1759 section 7),
    None until the key arrived from the secrets socket, so the caller asks again at its next pass; else the reader App
    of the provisioning record at its API. Each job keeps its own (one per event loop), and all share the one scope;
    each job checks the organization it acts for with `Scope.permits` before it calls. With `outside` (only the read of
    the pull requests outside the core repositories, `agent_hub.records.outside_read`, and of those a person named for
    an act of their own, `agent_hub.personacts.outside`) the client is bound to what the
    installation reaches (`Scope.reaches`) instead of the listed scope, with the same read permissions. With `parallel`
    (only the job `pulls.ready`) its requests run beside each other whichever App it reads with
    (`dfx_app.reader_app`, "parallel")."""
    _made(config)
    scope = _Process.scope
    return None if scope is None else _client(scope.reaches if outside else scope.covers, parallel=parallel)


def linked_client_for(config: Any) -> GitHubApp | None:
    """The read client of the linked pull requests of ADR-1316 D-2 (`agent_hub.pulls.linked`): the client of
    `client_for`, of the same installation and with the same token of exactly the reads, bound to every repository the
    installation reaches (`Scope.reaches`) instead of the listed ones - D-2's coverage. Only the job `pulls.linked`
    takes it, and only to read whether a pull request a link names is open, merged or closed; None as `client_for`."""
    _made(config)
    scope = _Process.scope
    return None if scope is None else _client(scope.reaches)


def covered_client_for(config: Any) -> GitHubApp | None:
    """The read client of the covered repositories of ADR-4518 (`agent_hub.pulls.covered.reader`): as
    `linked_client_for`, bound to every repository the installation reaches (`Scope.reaches`), with the same token of
    exactly the reads. Only the jobs `pulls.covered_read` and `pulls.lives` take it, for what a list and a chart show;
    None as `client_for`."""
    _made(config)
    scope = _Process.scope
    return None if scope is None else _client(scope.reaches)


def _client(covered: Callable[[str], bool], *, parallel: bool = False) -> GitHubApp | None:
    """A read client of the process's installation bound to `covered` (`client_for`, `linked_client_for`)."""
    installation = _Process.installation
    if installation is None:
        from agent_hub.dfx_app import shared  # noqa: PLC0415 - the provider imports this module
        from agent_hub.dfx_app.scoped_reader import ScopedReaderApp  # noqa: PLC0415

        provider = shared.current()
        return None if provider is None else ScopedReaderApp(provider, covered, parallel=parallel)
    from agent_hub.pulls.github_app import READ_PERMISSIONS, GitHubApp  # noqa: PLC0415 - imports the configuration

    # a token of exactly the reads, never the installation's own permissions: also a `writer=yes` installation lends
    # the reader no token that can write, and an answer that is not exactly that is never used (`_minted`)
    return GitHubApp(
        installation.credentials, api_url=installation.api_url, scope=covered, permissions=READ_PERMISSIONS
    )


def client_of(context: Any) -> GitHubApp | None:
    """`client_for` of the context's configuration."""
    return client_for(context.config)


def head_reader_for(config: Any, kept: Any = None) -> Any:
    """The client of the head read installation the organization authorized (`dfx_app.reader_app.HeadReaderApp`,
    ADR-1778 section 9), None while the switch `head_read_installation` is off, without the one App of DFX Agent
    (the reader App of ADR-1137 has none) or before its key arrived; `kept` is returned while it is still the client of
    the process's provider. Only the central builds' head read takes it, and only for a repository its own
    organization lists (`Scope.lists`) that the installation's own scope is not already reading."""
    switches = getattr(config, "features", None)
    if switches is None or not switches.enabled(HEAD_READ_INSTALLATION) or not _shared_reader(config):
        return None
    from agent_hub.dfx_app import shared  # noqa: PLC0415 - the provider imports this module
    from agent_hub.dfx_app.reader_app import HeadReaderApp  # noqa: PLC0415

    provider = shared.current()
    if provider is None:
        return None
    if isinstance(kept, HeadReaderApp) and kept.provider is provider:
        return kept
    return HeadReaderApp(provider)


def refresh(context: Any, connection: Any) -> Scope | None:
    """Read what the organization lists again at the start of a pass (one keyed statement); None without one."""
    found = scope_of(context)
    if found is not None:
        found.refresh(connection)
    return found


TOKEN_EXPIRY_MARGIN = 300
"""A token GitHub gives with no more than this left before its `expires_at` is refused on every path (`_minted`, the
shared provider's `RENEW_MARGIN_SECONDS`), and a kept writer token is exchanged again once less than this remains."""
KEPT_SECONDS = 300.0
"""The merge executor's token source (`InstallationTokens`) hands a kept token out at most this long after its exchange
began, then exchanges it anew at the next ask, so GitHub itself judges the installation's present grant (ADR-1759
section 3, follow-up of #4357): the bound of a withdrawn permission or a suspended installation, without any request of
its own."""


@dataclass(frozen=True)
class _Kept:
    """A kept writer token: its value (never shown), when its exchange began on the monotonic clock (its age bound,
    `KEPT_SECONDS`) and the wall-clock time from which less than `TOKEN_EXPIRY_MARGIN` is left before its expiry."""

    value: str = field(repr=False)
    began: float
    expiring_at: float


class InstallationTokens(_AppHttp):
    """The merge executor's token source (`merging.policy.TokenSource`) from the organization's own installation,
    wired only where the record says `writer=yes` and no shared provider is configured (`merging.jobs.wire`): a token
    narrowed to exactly one repository of the scope and exactly the asked permissions, never installation-wide. A
    repository outside the scope is refused `repository_refused` before anything is sent; a refusal of GitHub (or the
    double), and an answer that is not exactly the asked token (`_minted`: a widened or missing permission, another or
    a further repository, a selection other than `selected`, no valid expiry or one within `TOKEN_EXPIRY_MARGIN`, no
    installation token), is
    `scope_refused` and keeps nothing; no answer is `unreachable`. GitHub's `422` to the exchange alone (the
    installation does not grant a permission asked for, as `dfx_app.provider` reads it) is `not_granted`, the one
    lasting refusal the writer acts on (`github_writer.WORKFLOWS_TOKEN_REFUSALS`); a `5xx`, a rate limit or a malformed
    answer stays `scope_refused` and is asked again. A token of `workflows: write` is never kept: it is exchanged for
    each write that asks for it, as the shared provider does (`dfx_app.provider.UNKEPT`). Used in the executor's job
    only, never in a request.

    Withdrawn permissions (finding 6 of Review 2 of #4187; Review 2 of #4357): this source asks GitHub nothing but the
    exchange, and nothing at all while nothing is asked of it - no read of the installation, also not to verify it
    (KONZEPT E-93). Every token it keeps, a write token and the token of the writer's reads alike, is handed out at most
    `KEPT_SECONDS` (300 seconds) after its exchange began, and only up to `TOKEN_EXPIRY_MARGIN` before its expiry;
    after that the next ask exchanges anew, and GitHub refuses the exchange of a permission the installation no longer
    grants (`422`, `not_granted`) and every exchange of a suspended or removed one (`scope_refused`), and keeps nothing.
    So no token is handed out later than 300 seconds after its exchange, whatever was withdrawn meanwhile; a request it
    was handed to before runs to its end. A new token is published by one rule, under the lock (`_published`, Review 2
    of #4390 and of #4420): the scope must still cover the repository, else `repository_refused`, and a token past its
    age or expiry bound at that moment is dropped and never handed out, then exchanged once more, and a second late
    answer is `unreachable`, never a loop. The age runs on the monotonic clock, so a step
    of the wall clock neither lengthens nor shortens it; the expiry GitHub names is judged on the wall clock. In the
    normal case it costs one exchange per repository and permission set per `KEPT_SECONDS` while the executor writes,
    and none while it writes nothing; inventory H-02 names what costs more."""

    def __init__(
        self,
        installation: Installation,
        scope: Scope,
        *,
        transport: Any = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(installation, transport=transport, clock=clock)
        self._monotonic = monotonic
        self._scope = scope
        self._lock = threading.Lock()
        self._tokens: dict[tuple[str, tuple[tuple[str, str], ...]], _Kept] = {}

    def __repr__(self) -> str:
        return f"InstallationTokens(org={self._installation.org_id})"

    def ready(self) -> bool:
        """Always, from memory: whether a request may be served is the scope's answer per request (`Scope.known`)."""
        return True

    def organizations(self) -> frozenset[str]:
        """The one organization whose installation this is (`policy.writable_orgs`)."""
        return frozenset({self._installation.org_id})

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        from agent_hub.merging.policy import TokenUnavailable  # noqa: PLC0415 - the executor's seam

        if str(org) != self._installation.org_id:  # another organization's request: nothing sent (ADR-1759 section 1)
            raise TokenUnavailable("identity_mismatch")
        if not self._scope.covers(repo):
            raise TokenUnavailable("repository_refused")
        key = (repo.lower(), tuple(sorted(permissions.items())))
        with self._lock:
            kept = self._tokens.get(key)
            # a kept token only less than `KEPT_SECONDS` after its exchange began and before its expiry margin
            if kept is not None and self._current(kept):
                return kept.value
            self._tokens.pop(key, None)
        for _late in range(2):  # one more exchange after a late answer, never a loop
            began = self._monotonic()
            token, until = self._exchange(repo, permissions)  # without the lock
            with self._lock:
                if self._published(key, repo, permissions, _Kept(token, began, until - TOKEN_EXPIRY_MARGIN)):
                    return token
        raise TokenUnavailable("unreachable")

    def _published(
        self, key: tuple[str, tuple[tuple[str, str], ...]], repo: str, permissions: Mapping[str, str], fresh: _Kept
    ) -> bool:
        """Under the lock, the one rule where a new token is published (Review 2 of #4420): it is handed out, and kept
        unless it carries `workflows: write`, only while the scope still covers `repo` (else `repository_refused`, no
        further exchange), less than `KEPT_SECONDS` after its exchange began and before its expiry margin (`_current`).
        A token past either deadline is dropped here, never kept or handed out (False); the caller then exchanges once
        more, without the lock. Whatever happened during the exchange - a scope change, a withdrawn permission, a wait
        for this lock, a step of the wall clock - is judged here, at the moment of publishing."""
        from agent_hub.merging.policy import TokenUnavailable  # noqa: PLC0415 - the executor's seam

        if not self._scope.covers(repo):
            raise TokenUnavailable("repository_refused")
        if not self._current(fresh):
            return False
        if permissions.get("workflows") != "write":  # never kept: GitHub judges the present grant (ADR-1759 s. 3)
            self._tokens[key] = fresh
        return True

    def _current(self, kept: _Kept) -> bool:
        """Whether a kept token may still be handed out: less than `KEPT_SECONDS` after its exchange began, on the
        monotonic clock, and more than `TOKEN_EXPIRY_MARGIN` before its expiry, on the wall clock."""
        return self._monotonic() - kept.began < KEPT_SECONDS and self._clock() < kept.expiring_at

    def _exchange(self, repo: str, permissions: Mapping[str, str]) -> tuple[str, float]:
        """One exchange for exactly `repo` and `permissions`: the token and its expiry, or `TokenUnavailable` with the
        code of the class docstring. Called without the lock."""
        import httpx  # noqa: PLC0415

        from agent_hub.merging.policy import TokenUnavailable  # noqa: PLC0415 - the executor's seam

        try:
            status, minted = self._exchanged(permissions, repo)
        except (httpx.HTTPError, ValueError):
            raise TokenUnavailable("unreachable") from None
        if status == 422:  # the installation does not grant a permission asked for: lasting (`dfx_app.provider`)
            raise TokenUnavailable("not_granted")
        if minted is None:  # no token, or not exactly the asked one (`_minted`): nothing is used or kept
            raise TokenUnavailable("scope_refused")
        return minted

    def drop(self, repo: str, permissions: Mapping[str, str], token: str, *, org: str) -> None:
        key = (repo.lower(), tuple(sorted(permissions.items())))
        with self._lock:
            kept = self._tokens.get(key)
            if kept is not None and kept.value == token:
                del self._tokens[key]


def reset() -> None:
    """Forget the process's installation (tests, and a hub's stop)."""
    with _Process.lock:
        closing = getattr(_Process.scope._source, "close", None) if _Process.scope is not None else None
        if callable(closing):
            closing()
        _Process.config = None
        _Process.installation = None
        _Process.scope = None


def refresh_installed(context: Any) -> Scope | None:
    """Ask the installation's repositories again when due (`Scope.refresh_installed`), outside every request and
    transaction; None without an installation."""
    found = scope_of(context)
    if found is not None:
        found.refresh_installed()
    return found
