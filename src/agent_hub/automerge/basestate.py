"""What the base changed since a finished pull request last contained it (ADR-1660 section 4, "The base is taken in").

- **Read** (`state`): right after the hub's pull reader built the facts of a head (`agent_hub.automerge.hubfacts`,
  while the merge executor is on), for a pull request the hub takes the base into (`covers`), a draft included, since a
  Ready may keep the facts of the draft (`agent_hub.automerge.readied`). It asks for the tip of the base, for the merge
  base of that tip and the head, and, where the head is behind, which files the base changed since that merge base.
  `common` are those of them the pull request changes as well, the old path of a
  rename and a removed file included: its light checks never saw their present state.
- **Never guessed**: GitHub cuts the files of a comparison at 300. A list that long is not used; the names, modes and
  object IDs of the directories of the pull request's own paths at both commits decide instead (`_changed`), which
  GitHub gives whole. Whatever does not read makes the state `unread`, on which nothing is merged or written.
- **The head commit**: its parents, and whether GitHub verified its signature. The hub merges no base merge of its own
  whose commit GitHub did not verify.
- **Kept** (`with_state`): under `KEY` in the facts of the head (`hub.core_pull_facts.facts`). Paths, SHAs and counts are
  no copy of code (E-67). Auto-merge decides nothing on it and the key of the facts leaves it out
  (`hubfacts.UNKEYED`), so a base that moves orders nothing again by itself.
- **Taken** (`known`): by the merge executor alone (`agent_hub.merging.basetake`), from the hub's own row: it reads
  nothing at GitHub (KONZEPT E-93).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from agent_hub.automerge.rules.read import is_holding
from agent_hub.coordinator.basemerge import changed_paths
from agent_hub.pulls.github_app import GitHubAppError

if TYPE_CHECKING:
    from agent_hub.automerge.hubfacts import Built

KEY = "base_state"
"""The key of the state in the facts of the head."""
AUTHORS = frozenset({"taprootfreakai", "dfx-agent", "dfx-agent[bot]"})
"""The accounts, in lower case, whose pull requests the hub takes the base into; every other author keeps the rule of
before (ADR-1660 section 4)."""
RELEASE = frozenset({"staging", "main", "master"})
"""The bases whose pull requests the hub never writes to: releases."""
KEPT = 20
"""The common paths kept and named at most; `total` counts all."""
PATHS = 300
"""The pull request's own paths kept at most; one with more keeps none, and shares its place with every other."""
DIRECTORIES = 20
"""The directories one GraphQL request asks for, at two commits each."""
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


def covers(author: object, base_ref: str) -> bool:
    """Whether the hub takes this base into pull requests of this author."""
    return isinstance(author, str) and author.lower() in AUTHORS and base_ref not in RELEASE


def _sha(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise Unread
    return value


def _object(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise Unread
    return value


def _directory(path: str) -> str:
    return path.rpartition("/")[0]


def _entries(found: object) -> dict[str, tuple[Any, Any]]:
    """The names of a directory with their modes and object IDs; empty where the commit has no such directory."""
    if found is None:
        return {}
    entries = _object(found).get("entries", [])
    if not isinstance(entries, list):
        raise Unread
    return {str(_object(each).get("name")): (_object(each).get("mode"), _object(each).get("oid")) for each in entries}


async def _changed(read: Any, repo: str, paths: Iterable[str], old: str, new: str) -> set[str]:
    """Which of `paths` differ between two commits, by the entries of their directories (module docstring)."""
    app = getattr(read, "app", None)
    if app is None:
        raise Unread
    owner, _, name = repo.partition("/")
    wanted = sorted(set(paths))
    directories = sorted({_directory(path) for path in wanted})
    before: dict[str, dict[str, tuple[Any, Any]]] = {}
    after: dict[str, dict[str, tuple[Any, Any]]] = {}
    for start in range(0, len(directories), DIRECTORIES):
        part = directories[start : start + DIRECTORIES]
        variables: dict[str, Any] = {"owner": owner, "name": name, "old": old, "new": new}
        fields = ["old: object(expression: $old) { oid }", "new: object(expression: $new) { oid }"]
        for index, directory in enumerate(part):
            for side, commit in (("a", old), ("b", new)):
                variables[f"{side}{index}"] = f"{commit}:{directory}"
                fields.append(f"{side}{index}: {_OBJECT % f'{side}{index}'}")
        declared = ", ".join(f"${key}: String!" for key in variables)
        query = f"query({declared}) {{ repository(owner: $owner, name: $name) {{ {' '.join(fields)} }} }}"
        answer = _object(_object((await app.graphql(query, variables)).data).get("repository"))
        # an expression GitHub cannot resolve answers null, also for a commit it does not know: both must be there
        if _object(answer.get("old")).get("oid") != old or _object(answer.get("new")).get("oid") != new:
            raise Unread
        for index, directory in enumerate(part):
            before[directory] = _entries(answer.get(f"a{index}"))
            after[directory] = _entries(answer.get(f"b{index}"))
    return {
        path
        for path in wanted
        if before[_directory(path)].get(path.rpartition("/")[2]) != after[_directory(path)].get(path.rpartition("/")[2])
    }


async def _common(read: Any, repo: str, paths: Iterable[str], merge_base: str, tip: str) -> list[str]:
    """The paths of the pull request the base changed from `merge_base` to `tip`."""
    if merge_base == tip:
        return []
    theirs = changed_paths(await read.get(f"/repos/{repo}/compare/{merge_base}...{tip}"))
    if theirs is None:
        theirs = frozenset(await _changed(read, repo, paths, merge_base, tip))
    return sorted(set(paths) & theirs)


async def state(read: Any, repo: str, number: int, head: str, base_ref: str) -> dict[str, Any] | None:
    """The state of the head under `KEY` (module docstring), `{"unread": true}` where it does not read; None for a pull
    request the hub does not take the base into."""
    from agent_hub.automerge import hubfacts  # noqa: PLC0415 - it imports this module

    try:
        pull = _object(await read.get(f"/repos/{repo}/pulls/{number}"))
        if not covers(_object(pull.get("user") or {}).get("login"), base_ref):
            return None
        tip = _sha(await hubfacts._tip(read, repo, base_ref))
        paths = hubfacts.paths_of(await hubfacts.changed_files(read, repo, number, pull.get("changed_files")))
        if paths is None:
            raise Unread
        compared = _object(await read.get(f"/repos/{repo}/compare/{tip}...{head}"))
        merge_base = _sha(_object(compared.get("merge_base_commit")).get("sha"))
        common = await _common(read, repo, paths, merge_base, tip)
        commit = _object(await read.get(f"/repos/{repo}/git/commits/{head}"))
        parents = commit.get("parents")
        if commit.get("sha") != head or not isinstance(parents, list):
            raise Unread
        own = sorted(set(paths))
        return {
            "tip": tip,
            "merge_base": merge_base,
            "common": common[:KEPT],
            "total": len(common),
            "paths": own if len(own) <= PATHS else None,
            "parents": [_sha(_object(each).get("sha")) for each in parents],
            "verified": _object(commit.get("verification") or {}).get("verified") is True,
        }
    except Unread:
        return {"unread": True}
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return {"unread": True}


async def with_state(read: Any, repo: str, number: int, built: Built) -> Built:
    """The build with the state of its head under `KEY`; unchanged for a pull request the hub does not take the base
    into."""
    found = await state(read, repo, number, built.head_sha, built.base_ref)
    return built if found is None else replace(built, facts={**built.facts, KEY: found})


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
    return Known(tip, merge_base, tuple(common), total, own, tuple(parents), found.get("verified") is True)
