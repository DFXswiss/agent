"""Whether the hub may merge a pull request that changes rules documents (ADR-4767).

The rules documents of a repository are the files `agent_hub.automerge.rules.paths.rules_document` names. Two conditions
follow from the changed files of a head (the kept fact `RULES_FILES`):

- `MIXED` (`rules_mixed`): rules documents change together with other files. Nothing lifts it. A head whose files the
  hub does not know - it has not read the list whole - is held as strictly, and the reason is then `UNREAD`
  (`files_unread`, `conditions.FILES_UNREAD`): nobody knows that it changes a rules document.
- `RELEASE` (`rules_release`): rules documents change alone and no admin of the repository ("Who") released exactly this
  pull request at exactly this head. Only a row of `hub.rules_release` lifts it, which `agent_hub.personacts.rules`
  writes: no grant, order, mode, setting, class or owner.

**Who** is an admin of the repository here (ADR-4767, addendum of 2027-01-02), either one enough:

- an active admin, on the platform, of the organization the repository belongs to (`by_org_admin`); no GitHub account is
  needed. That an organization lists a repository (`hub.core_repo`) proves nothing. It belongs to the one whose own
  GitHub installation reaches it, as GitHub last answered the hub itself (`hub.installation_reach`, which only the
  synchronizer writes, `agent_hub.pulls.linked.keep_installed`);
- a person whose confirmed GitHub account has GitHub's right `admin` in the repository.

**What a release lifts** (`LIFTED`, `conditions.released`): besides its own condition `not_admin` and `not_eligible`, as
a merge order does, for exactly its pull request and head. Whose pull request it is and what class it has say nothing
once an admin of the repository decided on exactly this change. Every other condition holds as before: both reviews, the
checks, a protected path, a hold, a workgroup that is switched off. The hub's own selections let such a pull request
through as one under a merge order (`hubdecide.BY_ADMIN`, `prflow.ready`).

**What a release counts for** (`CORE`): the repository, the number, the head and the base it was given for, while the
role it was given with still holds. A row without an account rests on the role in the organization, which every read
asks anew together with the reach of the installation. A row with an account rests on GitHub's right `admin` as the hub
last read it (`hub.github_right`; a right that became too old is marked `expired_at` by the job `personacts.settle` and
counts no more). A new head has no release, also one that only takes the base in, since a release is a statement about
exactly the content that was seen. Every push the hub saw ends it for good: a head that comes back to the released
commit has none either, because the release counts only while the hub has seen the head move as often as when it was
given (`HEAD_MOVES`, `hub.rules_release_scope`). A pull request moved to another base has none there.

The reach has no age limit, as for the re-run an admin of the organization asks for (ADR-3800): a failed ask keeps
GitHub's last answer, and the hub writes the merge itself through that very installation, so one that is gone merges
nothing.

**Where it is asked.** Every decision on the kept facts reads `CORE` in its own statement (`holds.FACTS`,
`agent_hub.automerge.conditions`), and the merge executor asks `held` once more, on its own and last before the write,
whatever the assessment said (`agent_hub.merging.executor`).

**Not asked**: a release pull request of the release automation (the kept fact `AUTOMATION`): its account (`AUTHOR`)
opened it from the repository's own branch, and it goes from one branch of the repository's release path into the next
(`PAIRS`). It carries what was merged into the integration branch before, each change under these rules. One that a
person or a session of the platform opened on the same pair - a session's author is a bot too, the platform's App -, and
one whose facts do not say so, is asked like every other.

**Outside the core repositories** the hub reads nobody's right in advance, so no release is possible there: such a pull
request waits for a person who merges it with their own account (ADR-3726).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.automerge.conditions import FILES_UNREAD as UNREAD
from agent_hub.automerge.rules.paths import RULES_MIXED, RULES_NONE, RULES_ONLY
from agent_hub.automerge.rules.pull_text import RELEASE_PAIRS, release_of
from agent_hub.mergepolicy.profile import profile_of
from agent_hub.personacts.rights import MAX_AGE

Connection = psycopg.Connection[Any]
MIXED, RELEASE = "rules_mixed", "rules_release"
"""The two conditions and reasons (`agent_hub.automerge.conditions`)."""
REASONS = (MIXED, RELEASE)
HELD = (*REASONS, UNREAD)
"""What `held` answers: one of the two conditions, or that the changed files are not known."""
LIFTED = ("not_admin", "not_eligible")
"""The other conditions the release of exactly the head lifts (module docstring, `conditions.released`)."""
RULES_FILES = "rules_files"
"""The kept fact with what the changed files are of rules documents (`rules.paths.rules_files`)."""
RELEASED = "rules_released"
"""The fact that an admin released exactly this head, read by the deciding statement (`CORE`)."""
AUTOMATION = "release_automation"
"""The kept fact that the release automation opened the pull request on a pair of `PAIRS` (`release_automation`)."""
AUTHOR = "github-actions[bot]"
"""The login of the release automation (ADR-758): `auto-release-pr.yaml` opens the release pull requests with the
workflow token. It is the `AUTOMATION` of `.github/workflows/platform-release-source.yml`, which fails a release pull
request of any other author."""
PAIRS = RELEASE_PAIRS | {("develop", "main")}
"""The branch pairs `docs/a38.md` ("Rules documents") exempts, each only where it lies on the repository's release path:
the last one only without a `staging`."""

HEAD_MOVES: LiteralString = (
    "(SELECT count(*) FROM hub.core_pull_change mv WHERE mv.repo_id = p.repo_id AND mv.number = p.number"
    " AND mv.kind = 'head')"
)
"""How many times the hub has seen the head of the core pull request `p` move: its `head` rows in the reader's change
feed, which are written with every new head (`pulls.handoff`, `pulls.store`) and never deleted, by the partial index
`core_pull_change_head`. A count and no time, so no clock decides whether a push came after the release."""


def by_org_admin(person: LiteralString, repo: LiteralString) -> LiteralString:
    """The SQL condition that `person` is an active admin, on the platform, of the organization the repository row
    `repo` (an ID of `hub.core_repo`) belongs to (module docstring, "Who"). Each row is read by its key; `OFFSET 0` as
    in `CORE`."""
    return (
        "EXISTS (SELECT 1 FROM hub.core_repo ro JOIN hub.org_member rm ON rm.org_id = ro.org_id"
        " AND rm.principal_id = " + person + " AND rm.kind = 'user' AND rm.role = 'admin' AND rm.removed_seq IS NULL"
        " JOIN hub.installation_reach ri ON ri.org_id = ro.org_id AND ro.full_name = ANY(ri.repos)"
        " WHERE ro.id = " + repo + " OFFSET 0)"
    )


def _of_head(young: LiteralString = "") -> LiteralString:
    """The releases of the head of `p` that count; `young` is one more condition on the right `rg` read at GitHub."""
    return (
        "SELECT 1 FROM hub.rules_release rl JOIN hub.rules_release_scope rs ON rs.release_id = rl.id"
        " AND rs.base = p.base WHERE rl.repo_id = p.repo_id AND rl.number = p.number"
        " AND rl.head_sha = p.head_sha AND rs.head_moves = " + HEAD_MOVES + " AND (EXISTS (SELECT 1"
        " FROM hub.github_right rg WHERE rg.repo_id = rl.repo_id"
        " AND rg.account_id = rl.account_id AND rg.role = 'admin' AND rg.expired_at IS NULL" + young + " OFFSET 0)"
        " OR (rl.account_id IS NULL AND " + by_org_admin("rl.person_id", "rl.repo_id") + "))"
    )


CORE: LiteralString = "EXISTS (" + _of_head() + " OFFSET 0)"
"""`RELEASED` of the core pull request `p` (its row of `hub.core_pull`, or one with its `repo_id`, `number`, `head_sha`
and `base`): the releases of its head by the unique key of `hub.rules_release`, each with its scope and its right by
their primary keys; the head's moves are counted only where there is such a release. `OFFSET 0` keeps the planner from
one hashed read of every release (`unlinked.head_asked`)."""
_HELD: LiteralString = (
    "SELECT f.facts ->> 'rules_files', COALESCE(f.facts ->> 'release_automation' = 'true', false),"
    " EXISTS (" + _of_head(" AND rg.read_at >= %(since)s") + ")"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha"
    " AND f.base_ref = p.base WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL"
    " AND r.coordinated AND p.head_sha = %(head)s AND p.base = %(base)s"
)
"""The kept facts of exactly the head and base of a merge, each row by its key."""
_HELD_OUTSIDE: LiteralString = (
    "SELECT p.merge_facts ->> 'rules_files', false, false FROM hub.pull_record_pull p WHERE p.org_id = %(org)s"
    " AND p.repo = %(repo)s AND p.number = %(number)s AND p.merge_head = %(head)s AND p.merge_base = %(base)s"
    " AND p.merge_facts IS NOT NULL"
)
"""The same of a pull request outside the core repositories, by `pull_record_pull_key`."""


def release_automation(
    pull: Mapping[str, Any], repo: str, config: Mapping[str, Any] | None, default_branch: str
) -> bool:
    """The fact `AUTOMATION` of GitHub's answer `pull`: the account `AUTHOR` opened it from the repository's own branch
    on a pair of `PAIRS` that the repository's trusted configuration names as its release path (`mergepolicy.profile`).
    A configuration that did not read names none. The rule on the text takes any bot (`pull_text.release_of`), which is
    too wide here: the platform opens the pull requests of its sessions as a bot as well."""
    user = pull.get("user")
    author = user.get("login") if isinstance(user, Mapping) else None
    path = profile_of(config, default_branch, guard_removed=False).path
    return author == AUTHOR and release_of(pull, repo, PAIRS & frozenset(path))


def held(
    connection: Connection,
    *,
    org: UUID,
    repo: str,
    number: int,
    head: str,
    base: str,
    now: datetime,
    outside: bool = False,
) -> str | None:
    """Which of `HELD` keeps the merge of exactly `head` into `base` from being written now, None when neither does
    (module docstring): the executor's own check, whose right is judged by its age at `now`, whether the job that marks
    it runs or not. A build that does not name the fact holds as `UNREAD`. Without kept facts of exactly this head and
    base it says nothing: the executor writes no merge without the build it assessed (`executor._facts_moved`)."""
    params = {"org": org, "repo": repo, "number": number, "head": head, "base": base, "since": now - MAX_AGE}
    row = connection.execute(_HELD_OUTSIDE if outside else _HELD, params).fetchone()
    if row is None:
        return None
    files, automation, released = row
    if automation is True or files == RULES_NONE:
        return None
    if files != RULES_ONLY:
        return MIXED if files == RULES_MIXED else UNREAD
    return None if released is True else RELEASE
