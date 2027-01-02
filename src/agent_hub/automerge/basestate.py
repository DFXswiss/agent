"""What the base changed since a finished pull request last contained it (ADR-1660 section 4, "The base is taken in").

- **Read** (`state`): right after the hub's pull reader built the facts of a head (`agent_hub.automerge.hubfacts`,
  while the merge executor is on), for a pull request the hub may merge (`STATED`), also one it does not take the base
  into (`COVERED`), a draft included, since a Ready may keep the facts of the draft (`agent_hub.automerge.readied`). It
  asks for the tip of the base, for the merge base of that tip and the head, and, where the head is behind, which files
  the base changed since that merge base.
  The merge base alone says whether the head is behind (`Known.behind`), which is what decides. `common` are those of
  the files the pull request changes as well, the old path of a rename and a removed file included: the row of an
  ordered base merge keeps them.
- **Never guessed**: GitHub cuts the files of a comparison at 300. A list that long is not used; the names, modes and
  object IDs of the directories of the pull request's own paths at both commits decide instead (`_changed`), which
  GitHub gives whole. A directory a commit does not have is an answer (null); a field that is missing, a part GitHub
  reported an error for and an entry out of form are none, nor is a directory without a file the pull request changed,
  removed or renamed there, nor a rename that does not name its old path, nor an entry that names neither its status nor
  an old path. Whatever does not read makes the state `unread`, on which nothing is merged or written.
- **The head commit**: its parents, whether GitHub verified its signature, and whether the platform's own App is its
  author (`BOT`). The hub merges no base merge of its own whose commit GitHub did not verify, and
  `agent_hub.automerge.takenin` proves one to be the hub's. GitHub's answer is fixed by the commit's SHA, so a build
  keeps it (`bare_commit`), unless GitHub could not check the signature yet (`unsettled`): that state is `unread`.
- **Kept** (`with_state`): under `KEY` in the facts of the head (`hub.core_pull_facts.facts`). Paths, SHAs and counts
  are no copy of code (E-67). Auto-merge decides nothing on it and the key of the facts leaves it out
  (`hubfacts.UNKEYED`), so a base that moves orders nothing again by itself. Facts built before the rule reached the
  pull request have none: they are built once more instead of renewed (`owed`, `hubfacts._renew`).
- **Taken** (`known`): by the merge executor alone (`agent_hub.merging.basetake`), from the hub's own row: it reads
  nothing at GitHub (KONZEPT E-93).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, LiteralString
from uuid import UUID

from agent_hub.automerge import admins, owners
from agent_hub.automerge.rules.read import is_holding
from agent_hub.coordinator.basemerge import COMPARE_FILES, changed_paths, misses_old_path
from agent_hub.dfx_app import identity
from agent_hub.operations.releases import RELEASE_BASES
from agent_hub.pulls.github_app import GitHubAppError

if TYPE_CHECKING:
    from agent_hub.automerge.hubfacts import Built

KEY = "base_state"
"""The key of the state in the facts of the head."""
SLUG = identity.load().slug
APP = (SLUG, f"{SLUG}[bot]")
"""The platform's App as the author of a pull request, in lower case (`dfx_app.json`): the parameter `app` of
`COVERED`."""
COVERED: LiteralString = (
    "((EXISTS (SELECT 1 FROM hub.core_pull_task made WHERE made.repo_id = p.repo_id AND made.number = p.number"
    " AND made.role = 'created' AND " + admins.creation_counts("made") + ")"
    " OR lower(p.author) = ANY(%(app)s::text[]) OR " + owners.AUTHOR + ")"
    " AND COALESCE((SELECT NOT lower(p.base) = ANY(rb.branches) FROM hub.org_release_branches rb"
    " WHERE rb.org_id = p.org_id), false))"
)
"""Whether the hub takes the base into the core pull request `p` (its row of `hub.core_pull`), by what the hub keeps and
no name in the code (CONTRIBUTING.md, "A rule about a repository, branch or person is a setting"; ADR-1660 section 4):

- the platform opened it: a task did (its row of the role `created`, whatever account the session acted with, so another
  account changes nothing), or the App; or its author is the confirmed account of a merge owner (`owners.AUTHOR`). The
  row counts only while it is proven to be the creation of the present pull request (`admins.creation_counts`), so a
  foreign author stays foreign when the repository was replaced under the same name;
- its base is no release branch of the organization (`hub.org_release_branches`; without that row every branch is one).
  `staging` and `main` are none of the hub's in any case (`merging.is_release`, `basetake.applies`).

Into every other one the hub writes nothing: behind its base it is not merged either (`basetake.judge`). The keys
`core_pull_task_created`, those of `admins.creation_counts` and `owners.AUTHOR` and the primary key of the setting."""
STATED: LiteralString = (
    "(NOT lower(p.base) = ANY(%(release)s::text[])"
    " AND EXISTS (SELECT 1 FROM hub.core_repo c WHERE c.id = p.repo_id AND c.coordinated))"
)
"""Whether the hub keeps the state of the core pull request `p`: one of a coordinated repository into a base its own
paths may merge into (`release`: `RELEASE_BASES`), whoever opened it."""
_ONE: LiteralString = "SELECT " + STATED + " FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
_OWED: LiteralString = (
    "SELECT CASE WHEN f.facts -> '" + KEY + "' IS NULL THEN " + STATED + " ELSE false END FROM hub.core_pull p"
    " JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
)
"""The rule reaches the pull request, but its kept facts are of a build from before it did, so they have no state. The
unique keys of both rows, and that of the repository only for facts without a state."""
KEPT = 20
"""The common paths kept and named at most; `total` counts all."""
PATHS = 300
"""The pull request's own paths kept at most; one with more keeps none."""
DIRECTORIES = 20
"""The directories one GraphQL request asks for, at two commits each."""
BOT = re.compile(rf"[0-9]+\+{re.escape(SLUG)}\[bot\]@users\.noreply\.github\.com")
"""The author's address of a commit GitHub makes for the platform's App (`dfx_app.json`)."""
UNCHECKED = frozenset({"gpgverify_error", "gpgverify_unavailable"})
"""GitHub's reasons for a signature it could not check when asked: the next answer may say another word."""
_OBJECT = "object(expression: $%s) { ... on Tree { entries { name mode oid } } }"


class Unread(Exception):
    """An answer that does not say what the base changed."""


@dataclass(frozen=True)
class Known:
    """The kept state of a head (module docstring); `paths` None where the pull request has more than `PATHS`."""

    tip: str
    merge_base: str
    common: tuple[str, ...]
    total: int
    paths: frozenset[str] | None
    parents: tuple[str, ...]
    verified: bool
    by_app: bool = False

    @property
    def behind(self) -> bool:
        """The base has a commit the head does not contain, whatever it changed: no light check of the head saw it."""
        return self.merge_base != self.tip


def _part(found: object, name: str) -> Mapping[str, Any]:
    """The object `name` of an answer, empty for none."""
    value = found.get(name) if isinstance(found, Mapping) else None
    return value if isinstance(value, Mapping) else {}


def bare_commit(value: Mapping[str, Any]) -> dict[str, Any]:
    """What a build keeps of GitHub's answer of a git commit (`hubfacts._bare`): no message, name, signature or code."""
    parents, signed = value.get("parents"), _part(value, "verification")
    return {
        "sha": value.get("sha"),
        "parents": [{"sha": each.get("sha") if isinstance(each, Mapping) else None} for each in parents]
        if isinstance(parents, list)
        else None,
        "author": {"email": _part(value, "author").get("email")},
        "verification": {"verified": signed.get("verified"), "reason": signed.get("reason")},
    }


def unsettled(commit: object) -> bool:
    """Whether GitHub's answer of a git commit does not say yet if its signature is valid (`UNCHECKED`)."""
    return _part(commit, "verification").get("reason") in UNCHECKED


def stated(connection: Any, repo_id: UUID, number: int) -> bool:
    """Whether the hub keeps the state of this pull request now (`STATED`), by its unique key."""
    found = connection.execute(_ONE, {"repo": repo_id, "number": number, "release": list(RELEASE_BASES)}).fetchone()
    return found is not None and found[0] is True


def _sha(value: object) -> str:
    """A text that is there: a SHA or a name."""
    if not isinstance(value, str) or not value:
        raise Unread
    return value


def _object(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise Unread
    return value


def _directory(path: str) -> str:
    return path.rpartition("/")[0]


def _entries(answer: Mapping[str, Any], alias: str) -> dict[str, tuple[int, str]]:
    """The names of a directory with their modes and object IDs; empty where the commit has no such directory, which
    GitHub answers with null. A missing field, an object that is no directory and an entry out of form say nothing."""
    if alias not in answer:
        raise Unread
    if answer[alias] is None:
        return {}
    entries = _object(answer[alias]).get("entries")
    if not isinstance(entries, list):
        raise Unread
    found: dict[str, tuple[int, str]] = {}
    for each in entries:
        entry = _object(each)
        mode = entry.get("mode")
        if type(mode) is not int:
            raise Unread
        found[_sha(entry.get("name"))] = (mode, _sha(entry.get("oid")))
    return found


def _named(files: Iterable[Mapping[str, Any]]) -> bool:
    """Whether every entry of a list of changed files names its file, and a rename its old path as well: an entry that
    does not say what happened to its file may be one (`misses_old_path`)."""
    return all(isinstance(name := item.get("filename"), str) and name and not misses_old_path(item) for item in files)


def _held_before(files: Iterable[Mapping[str, Any]]) -> set[str]:
    """The paths of the pull request's own list that its merge base has for certain: those it changed, removed or
    renamed."""
    of = {"modified": "filename", "changed": "filename", "removed": "filename", "renamed": "previous_filename"}
    return {str(item[key]) for item in files if (key := of.get(str(item.get("status")))) is not None}


async def _changed(read: Any, repo: str, paths: Iterable[str], old: str, new: str, *, held: set[str]) -> set[str]:
    """Which of `paths` differ between two commits, by the entries of their directories (module docstring). `held` are
    those `old` has for certain: an answer without one of them left it out."""
    app = getattr(read, "app", None)
    if app is None:
        raise Unread
    owner, _, name = repo.partition("/")
    wanted = sorted(set(paths))
    directories = sorted({_directory(path) for path in wanted})
    before: dict[str, dict[str, tuple[int, str]]] = {}
    after: dict[str, dict[str, tuple[int, str]]] = {}
    for start in range(0, len(directories), DIRECTORIES):
        part = directories[start : start + DIRECTORIES]
        variables: dict[str, Any] = {"owner": owner, "name": name, "old": old, "new": new}
        fields = ["old: object(expression: $old) { oid }", "new: object(expression: $new) { oid }"]
        for index, directory in enumerate(part):
            for side, commit in (("a", old), ("b", new)):
                variables[f"{side}{index}"] = f"{commit}:{directory}"
                fields.append(f"{side}{index}: {_OBJECT % f'{side}{index}'}")
        declared = ", ".join(f"${key}: String!" for key in variables)
        asked = f"repository(owner: $owner, name: $name) {{ {' '.join(fields)} }}"
        query = f"query({declared}) {{ rateLimit {{ remaining resetAt }} {asked} }}"
        given = await app.graphql(query, variables)
        if given.issues:  # a part GitHub failed at is null as well, as a directory that is not there
            raise Unread
        answer = _object(_object(given.data).get("repository"))
        # an expression GitHub cannot resolve answers null, also for a commit it does not know: both must be there
        if _object(answer.get("old")).get("oid") != old or _object(answer.get("new")).get("oid") != new:
            raise Unread
        for index, directory in enumerate(part):
            before[directory] = _entries(answer, f"a{index}")
            after[directory] = _entries(answer, f"b{index}")
    if any(path.rpartition("/")[2] not in before[_directory(path)] for path in held):
        raise Unread
    return {
        path
        for path in wanted
        if before[_directory(path)].get(path.rpartition("/")[2]) != after[_directory(path)].get(path.rpartition("/")[2])
    }


async def _common(
    read: Any, repo: str, files: Iterable[Mapping[str, Any]], paths: Iterable[str], merge_base: str, *, tip: str
) -> list[str]:
    """The `paths` of the pull request's `files` the base changed from `merge_base` to `tip`."""
    if merge_base == tip:
        return []
    compared = _object(await read.get(f"/repos/{repo}/compare/{merge_base}...{tip}"))
    listed = compared.get("files")
    if isinstance(listed, list) and len(listed) >= COMPARE_FILES:
        theirs = frozenset(await _changed(read, repo, paths, merge_base, tip, held=_held_before(files)))
    else:
        found = changed_paths(compared)
        if found is None:
            raise Unread
        theirs = found
    return sorted(set(paths) & theirs)


async def state(read: Any, repo: str, number: int, head: str, base_ref: str) -> dict[str, Any]:
    """The state of the head under `KEY` (module docstring), `{"unread": true}` where it does not read."""
    from agent_hub.automerge import hubfacts  # noqa: PLC0415 - it imports this module

    try:
        pull = _object(await read.get(f"/repos/{repo}/pulls/{number}"))
        tip = _sha(await hubfacts._tip(read, repo, base_ref))
        files = await hubfacts.changed_files(read, repo, number, pull.get("changed_files"))
        paths = hubfacts.paths_of(files)
        if files is None or paths is None or not _named(files):
            raise Unread
        compared = _object(await read.get(f"/repos/{repo}/compare/{tip}...{head}"))
        merge_base = _sha(_object(compared.get("merge_base_commit")).get("sha"))
        common = await _common(read, repo, files, paths, merge_base, tip=tip)
        commit = _object(await read.get(f"/repos/{repo}/git/commits/{head}"))
        parents = commit.get("parents")
        if commit.get("sha") != head or not isinstance(parents, list) or unsettled(commit):
            raise Unread
        own, author = sorted(set(paths)), _part(commit, "author").get("email")
        return {
            "tip": tip,
            "merge_base": merge_base,
            "common": common[:KEPT],
            "total": len(common),
            "paths": own if len(own) <= PATHS else None,
            "parents": [_sha(_object(each).get("sha")) for each in parents],
            "verified": _part(commit, "verification").get("verified") is True,
            "by_app": isinstance(author, str) and BOT.fullmatch(author) is not None,
        }
    except Unread:
        return {"unread": True}
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return {"unread": True}


async def with_state(context: Any, read: Any, pull: Any, built: Built) -> Built:
    """The build with the state of its head under `KEY`; unchanged, and no read of GitHub, for a pull request no path of
    the hub's own merges (`STATED`). `pull` is the reader's row of it (`hubfacts.Pull`)."""
    with context.pool.connection() as connection:
        if not stated(connection, pull.repo_id, pull.number):
            return built
    found = await state(read, pull.full_name, pull.number, built.head_sha, built.base_ref)
    return replace(built, facts={**built.facts, KEY: found})


def owed(connection: Any, repo_id: UUID, number: int) -> bool:
    """Whether the kept facts of the pull request lack a state the rule asks for by now (`_OWED`)."""
    found = connection.execute(_OWED, {"repo": repo_id, "number": number, "release": list(RELEASE_BASES)}).fetchone()
    return found is not None and found[0] is True


def unread(facts: Mapping[str, Any]) -> bool:
    """Whether the state of a build did not read: such facts are never renewed without a build (`hubfacts._build_one`),
    so the next look reads GitHub again."""
    found = facts.get(KEY)
    return isinstance(found, dict) and found.get("unread") is True


def known(found: object) -> Known | None:
    """The kept state as the executor reads it, None for none, one `unread` or one out of form."""
    if not isinstance(found, dict) or found.get("unread") is True:
        return None
    tip, merge_base, total = found.get("tip"), found.get("merge_base"), found.get("total")
    common, paths, parents = found.get("common"), found.get("paths"), found.get("parents")
    lists = (common, parents, [] if paths is None else paths)
    if not all(isinstance(each, list) and all(isinstance(item, str) for item in each) for each in lists):
        return None
    if not isinstance(tip, str) or not isinstance(merge_base, str) or type(total) is not int:
        return None
    if not isinstance(common, list) or not isinstance(parents, list) or bool(common) != (total > 0):
        return None
    own = frozenset(paths) if isinstance(paths, list) else None
    said = {name: found.get(name) is True for name in ("verified", "by_app")}
    return Known(tip, merge_base, tuple(common), total, own, tuple(parents), **said)
