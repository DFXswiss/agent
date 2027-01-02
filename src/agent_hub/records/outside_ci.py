"""Whether GitHub can show a check for a head outside the core repositories at all
(docs/platform/pull-request-records.md, "The hub acts outside the core repositories"; ADR-695, addendum of 2027-01-02).

A head without any check is never green. But where GitHub can show none, because Actions is off in the repository or no
workflow of it runs for a pull request on that base, no check ever comes, and the two clean review records of exactly
that head stand in for them. That is read from GitHub (`verdict`) and never concluded from a check that has not
appeared. The read `agent_hub.records.outside_read` asks it only for an open pull request whose head has no check, and
keeps the answer as the fact `KEY` beside `checks` `none`:

- `ACTIONS_OFF`: a workflow would run, and GitHub says that Actions is off in the repository;
- `NO_WORKFLOW`: GitHub read every source below, and no workflow runs for the pull request;
- `APPLIES`: a workflow runs for it and Actions is on, so the head waits for its checks;
- `unread:<code>`: one of the reads failed or its answer does not say it, so the head waits and the hold names it.

What was not read for certain never counts as read: a partial answer, a field the answer leaves out (unlike one it
names as null), an entry out of form and a trusted guard file that did not read whole are all `unread`.

**The sources.** The workflow files (`.github/workflows/*.yml`, `*.yaml`) of the head, of the base branch and of the
default branch, one GraphQL query. Head and base both count for `pull_request` and for `push`, whose filters are judged
by the name of the head's branch: a pull request that deletes a workflow or narrows its trigger is not merged without
the check it took away. `pull_request_target` counts of the base and the default branch.
GitHub's own list of the workflows names the ones without a file (`dynamic/...`, such as the default setup of code
scanning) and the ones a person disabled, which do not run. The trusted `lifecycle.light_workflows` count
as well. Only where one of them would run is the setting of the repository read (`actions_enabled`), which needs
the permission Administration at read.

**A trigger.** `_runs` decides each event by its name, its `branches` filters and its `types`. What it does not know
counts as one that runs: an unknown event, a `paths` filter, a filter out of form, a pattern beyond literals, `*`, `**`
and `!`. A file that is no workflow in form makes the answer `unread`.

**How long it holds.** Nothing of a file is kept (KONZEPT E-67): the verdict alone stays, for `MEMO_SECONDS` in the
process and on the row, under everything it depends on (`_key`). That is enough to name a hold and to lift a draft,
never to merge: each build of such a head reads it anew (`fresh`, `agent_hub.records.outside_merge`), so the verdict a
merge stands on is as old as its build.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, LiteralString

import yaml

from agent_hub.pulls.github_app import GitHubAppError

KEY = "no_ci"
"""The fact of the read beside `checks` `none`."""
ACTIONS_OFF, NO_WORKFLOW, APPLIES = "actions_off", "no_workflow", "applies"
UNREAD = "unread:"
"""The start of the fact when GitHub did not say it; the code of the failed read follows."""
STANDS: LiteralString = (
    "((p.facts ->> 'checks') = 'none' AND (p.facts ->> 'no_ci') = ANY (ARRAY['actions_off', 'no_workflow']))"
)
"""GitHub can show no check for the head of the row `p`, so its review records stand in for them (`stands`)."""
HOLDING = frozenset({"throttled", "rate_limited"})
"""The refusals that end the reader's pass (`outside_read.HOLDING`)."""
MEMO_SECONDS = 300.0
"""How long a verdict of the same head, branch, base and light workflows is taken again without a read."""
MEMO_MAX = 500
TEXT_MAX = 500_000
"""The most characters of all workflow files of one query that are read; more is `unread:too_large`."""
LISTED = 100
"""The most workflows one page of GitHub's list names; a repository with more is `unread:workflows_cut`."""
WORKFLOWS = ".github/workflows"
_TREE: LiteralString = " { ... on Tree { entries { name type object { ... on Blob { text isTruncated } } } } }"
QUERY: LiteralString = (
    "query($owner: String!, $name: String!, $head: GitObjectID!, $base: String!, $headPath: String!,"
    " $basePath: String!, $mainPath: String!) { rateLimit { remaining resetAt }"
    " repository(owner: $owner, name: $name) { headCommit: object(oid: $head) { oid }"
    " baseRef: ref(qualifiedName: $base) { name } defaultBranchRef { name }"
    " head: object(expression: $headPath)"
    + _TREE
    + " base: object(expression: $basePath)"
    + _TREE
    + " main: object(expression: $mainPath)"
    + _TREE
    + " } }"
)
"""The workflow files of the head, the base branch and the default branch. The commit and the two branches are asked
beside them, so a directory that is not there is told from a commit GitHub does not show."""
_QUIET = frozenset(
    {
        *("workflow_dispatch", "workflow_call", "workflow_run", "repository_dispatch", "schedule", "merge_group"),
        *("issues", "issue_comment", "discussion", "discussion_comment", "label", "milestone", "release", "delete"),
        *("fork", "gollum", "public", "watch", "page_build", "registry_package", "branch_protection_rule"),
        *("check_run", "check_suite", "status", "pull_request_review", "pull_request_review_comment"),
    }
)
"""The events neither a pull request nor its push raises: a person, a time or another event does."""
_PLAIN = re.compile(r"[A-Za-z0-9._/@# *-]+")
"""The characters of a pattern this module judges. `+`, `?`, `[`, `]` and a backslash are operators of GitHub's."""
LIGHT_UNREAD = "light_unread"
"""The fact of the read, only ever true, that the trusted `lifecycle.light_workflows` are more than the ones it keeps
(`agent_hub.records.outside_read._light`)."""
_CODE = re.compile(r"[a-z][a-z0-9_]{0,40}")
_IDLE = ("dynamic/dependabot/", "dynamic/pages/")
"""GitHub's own workflows that never run for a pull request."""
PATTERNS_MAX = 200
"""The most patterns of one filter this module judges; a longer one counts as one that runs."""
PATTERN_MAX = 255
"""The longest pattern this module judges, as long as a branch can be."""
_LOADER: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
"""The parser of the files, the one of C where it is there; only its events are read (`_parsed`)."""
_RESOLVER = yaml.resolver.Resolver()
_OTHER: Any = object()
"""A scalar that is neither a text nor null."""
_KEY: Any = object()
"""The next entry of a mapping is a key."""


class _Map(dict[str, Any]):
    """A mapping of a workflow file. It is `sound` unless a key is no text, comes twice or is the merge key `<<`, which
    GitHub takes in no workflow; what such a mapping says is not known."""

    sound = True

    def key(self, name: object) -> str:
        """The key to keep the next value under."""
        if not isinstance(name, str) or name == "<<" or name in self:
            self.sound = False
        return name if isinstance(name, str) else ""


class Unread(Exception):
    """GitHub did not say it; `code` names why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def stands(facts: object) -> bool:
    """`STANDS` of the facts of a read."""
    if not isinstance(facts, Mapping) or facts.get("checks") != "none":
        return False
    return facts.get(KEY) in (ACTIONS_OFF, NO_WORKFLOW)


def _listed(value: object) -> list[str] | None:
    """A filter of a trigger: one text or a list of texts; None for anything else."""
    found = [value] if isinstance(value, str) else value
    return found if isinstance(found, list) and all(isinstance(item, str) for item in found) else None


def _matches(patterns: list[str], name: str) -> bool | None:
    """Whether GitHub's branch filter `patterns` takes `name`: the last pattern that fits decides, `!` takes it out.
    None for a pattern this module does not judge: an operator beyond `*` and `**`, `**/`, which also stands for no part
    at all, a list that only takes out, and more or longer ones than `PATTERNS_MAX` and `PATTERN_MAX`."""
    if len(patterns) > PATTERNS_MAX or max(map(len, patterns)) > PATTERN_MAX:
        return None
    if all(pattern.startswith("!") for pattern in patterns):
        return None
    taken = False
    for pattern in patterns:
        out = pattern.startswith("!")
        text = pattern.removeprefix("!")
        stars = re.findall(r"\*+", text)
        if _PLAIN.fullmatch(text) is None or len(stars) > 2 or "**/" in text or not {"*", "**"}.issuperset(stars):
            return None
        # `*` stays within a part of the name, `**` does not
        form = "".join(
            ("[^/]*" if part == "*" else ".*") if part.startswith("*") else re.escape(part)
            for part in re.split(r"(\*+)", text)
        )
        if re.fullmatch(form, name) is not None:
            taken = not out
    return taken


def _branch_runs(config: Mapping[Any, Any], name: str | None) -> bool:
    """Whether the filters `branches` and `branches-ignore` of a trigger let it run for the branch `name`; also when
    they cannot be judged: out of form, empty, both at once, or `!` in `branches-ignore`."""
    given = [key for key in ("branches", "branches-ignore") if key in config]
    patterns = _listed(config[given[0]]) if len(given) == 1 else None
    if not patterns or name is None:
        return True
    ignored = given == ["branches-ignore"]
    if ignored and any(pattern.startswith("!") for pattern in patterns):
        return True
    found = _matches(patterns, name)
    return True if found is None else found is not ignored


def _runs(event: str, config: object, *, base: str, head_ref: str | None) -> bool:
    """Whether the trigger `event` with its `config` runs for a pull request from `head_ref` into `base`."""
    if event in _QUIET:
        return False
    if not isinstance(config, _Map) or not config.sound:
        return True
    if event in ("pull_request", "pull_request_target"):
        types = _listed(config.get("types"))
        return (types is None or set(types) != {"closed"}) and _branch_runs(config, base)
    if event == "push":
        tags = "tags" in config or "tags-ignore" in config
        if tags and not ("branches" in config or "branches-ignore" in config):
            return False
        return _branch_runs(config, head_ref)
    return True


def _scalar(event: yaml.ScalarEvent) -> Any:
    """The text of a scalar YAML takes as one, None for a null and `_OTHER` for a number, a date and the like."""
    tag = event.tag
    if tag is None or tag == "!":
        tag = _RESOLVER.resolve(yaml.ScalarNode, event.value, event.implicit)
    if tag == "tag:yaml.org,2002:str":
        return event.value
    return None if tag == "tag:yaml.org,2002:null" else _OTHER


def _parsed(text: str) -> Any:
    """The one document of a YAML file as `_Map`, lists and `_scalar`s, from the parser's events alone. Nothing is
    constructed or unfolded: an alias is the value it names, not a copy, and a merge key stays a key. So neither the
    time nor the memory grows beyond the length of the text, and no value of it can fail (`yaml.load` does both)."""
    anchors: dict[str | None, Any] = {}
    root: list[Any] = []
    holders: list[list[Any] | _Map] = [root]
    keys: list[Any] = [_KEY]
    for event in yaml.parse(text, Loader=_LOADER):
        if isinstance(event, (yaml.SequenceEndEvent, yaml.MappingEndEvent)):
            holders.pop()
            keys.pop()
            continue
        if isinstance(event, yaml.AliasEvent):
            value = anchors[event.anchor]
        elif isinstance(event, yaml.ScalarEvent):
            value = _scalar(event)
        elif isinstance(event, (yaml.SequenceStartEvent, yaml.MappingStartEvent)):
            value = [] if isinstance(event, yaml.SequenceStartEvent) else _Map()
        else:  # the stream and the document
            continue
        if event.anchor is not None:
            anchors[event.anchor] = value
        holder = holders[-1]
        if isinstance(holder, list):
            holder.append(value)
        elif keys[-1] is _KEY:
            # YAML takes a bare `on` as true, so a key is its text
            keys[-1] = holder.key(event.value if isinstance(event, yaml.ScalarEvent) else value)
        else:
            holder[keys[-1]] = value
            keys[-1] = _KEY
        if isinstance(event, yaml.CollectionStartEvent):
            holders.append(value)
            keys.append(_KEY)
    [document] = root
    return document


def _triggers(text: str) -> dict[str, Any]:
    """The events of a workflow file with their filters; `Unread` for a file that is no workflow in form."""
    try:
        found = _parsed(text)
    except Exception:  # whatever a file makes the parser raise, it says nothing of this file and ends no read
        raise Unread("workflow_invalid") from None
    on = found.get("on") if isinstance(found, _Map) and found.sound else None
    if isinstance(on, _Map) and on.sound and on:
        return on
    events = _listed(on)
    if not events:
        raise Unread("workflow_invalid")
    return dict.fromkeys(events)


def _files(tree: object) -> dict[str, str]:
    """The workflow files of a directory GitHub named, by path; none without the directory."""
    if tree is None:
        return {}
    entries = tree.get("entries") if isinstance(tree, Mapping) else None
    if not isinstance(entries, list):
        raise Unread("workflows_unread")
    found: dict[str, str] = {}
    for entry in entries:
        name, kind = (entry.get("name"), entry.get("type")) if isinstance(entry, Mapping) else (None, None)
        if not isinstance(name, str) or not isinstance(kind, str):
            raise Unread("workflows_unread")
        if kind != "blob" or not name.endswith((".yml", ".yaml")):
            continue
        blob = entry.get("object")
        text = blob.get("text") if isinstance(blob, Mapping) else None
        if not isinstance(text, str) or blob.get("isTruncated") is not False:
            raise Unread("workflows_unread")
        found[f"{WORKFLOWS}/{name}"] = text
    return found


def applying(repository: object, *, base: str, head_ref: str | None) -> set[str]:
    """The paths of the workflow files of `repository` (`QUERY`) that run for the pull request (module docstring, "The
    sources"); `Unread` when the answer does not say it. A directory GitHub names as null is not there; one the answer
    leaves out was not read."""
    named = repository if isinstance(repository, Mapping) else {}
    beside = (("headCommit", "oid"), ("baseRef", "name"), ("defaultBranchRef", "name"))
    if not all(isinstance(named.get(key), Mapping) and isinstance(named[key].get(text), str) for key, text in beside):
        raise Unread("workflows_unread")
    if not {"head", "base", "main"} <= named.keys():
        raise Unread("workflows_unread")
    trees = {key: _files(named[key]) for key in ("head", "base", "main")}
    if sum(len(text) for files in trees.values() for text in files.values()) > TEXT_MAX:
        raise Unread("too_large")
    found: set[str] = set()
    for source, files in trees.items():
        for path, text in files.items():
            for event, config in _triggers(text).items():
                # head and base count alike; `pull_request_target` runs from the base or the default branch instead
                left_out = "head" if event == "pull_request_target" else "main"
                if source != left_out and _runs(event, config, base=base, head_ref=head_ref):
                    found.add(path)
    return found


def _code(error: GitHubAppError) -> str:
    """The code of a refused read, the provider's own where it names one (`dfx_app <code>`)."""
    message = error.message or ""
    code = message.removeprefix("dfx_app ") if message.startswith("dfx_app ") else error.code
    return code if _CODE.fullmatch(code) else "failed"


async def _trees(client: Any, repo: str, facts: Mapping[str, Any]) -> set[str]:
    owner, _, name = repo.partition("/")
    base, head = str(facts["base_ref"]), str(facts["head_sha"])
    branch = f"refs/heads/{base}"
    variables = {
        "owner": owner,
        "name": name,
        "head": head,
        "base": branch,
        "headPath": f"{head}:{WORKFLOWS}",
        "basePath": f"{branch}:{WORKFLOWS}",
        "mainPath": f"HEAD:{WORKFLOWS}",
    }
    answer = await client.graphql(QUERY, variables)
    if answer.issues:
        raise Unread("workflows_unread")
    repository = answer.data.get("repository")
    found = applying(repository, base=base, head_ref=facts.get("head_ref"))
    if repository["headCommit"]["oid"] != head:
        raise Unread("workflows_unread")
    return found


async def _states(client: Any, repo: str) -> dict[str, str]:
    """GitHub's own list of the workflows of `repo`, path to state; of a path it names twice the state that runs."""
    data = (await client.rest(f"/repos/{repo}/actions/workflows", {"per_page": LISTED})).data
    listed = data.get("workflows") if isinstance(data, Mapping) else None
    if not isinstance(listed, list):
        raise Unread("workflows_unread")
    if data.get("total_count") != len(listed):
        raise Unread("workflows_cut")
    found: dict[str, str] = {}
    for flow in listed:
        path, state = (flow.get("path"), flow.get("state")) if isinstance(flow, Mapping) else (None, None)
        if not isinstance(path, str) or not isinstance(state, str):
            raise Unread("workflows_unread")
        if path not in found or found[path].startswith("disabled"):
            found[path] = state
    return found


async def _would_run(client: Any, repo: str, facts: Mapping[str, Any]) -> bool:
    """Whether a workflow would run for the pull request while Actions is on."""
    files = await _trees(client, repo, facts)
    light = facts.get("light_workflows")
    if light:
        return True
    if not isinstance(light, list) or facts.get(LIGHT_UNREAD) is True or not isinstance(facts.get("guard_file"), bool):
        raise Unread(LIGHT_UNREAD)  # the trusted file did not read, or not all of its light workflows
    states = await _states(client, repo)
    own = {path for path in files if not states.get(path, "active").startswith("disabled")}
    github = {
        path
        for path, state in states.items()
        if path.startswith("dynamic/") and not path.startswith(_IDLE) and not state.startswith("disabled")
    }
    return bool(own or github)


async def _asked(client: Any, repo: str, facts: Mapping[str, Any]) -> str:
    """`verdict` of one head, read from GitHub. Where the workflows do not read, Actions that is off still says it."""
    missing: Unread | None = None
    try:
        if not await _would_run(client, repo, facts):
            return NO_WORKFLOW
    except Unread as unread:
        missing = unread
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise
        missing = Unread(_code(error))
    enabled = getattr(client, "actions_enabled", None)
    if enabled is None:  # the reader App's client has no such permission
        raise Unread("permission_missing")
    if not await enabled(repo):
        return ACTIONS_OFF
    if missing is not None:
        raise missing
    return APPLIES


Key = tuple[str, ...]


def _key(repo: str, facts: Mapping[str, Any]) -> Key:
    """Everything the verdict of a head depends on beside GitHub's answers, each in a form that tells a missing value
    from every other: two pull requests share a verdict only where all of it is the same. The filters of `push` are
    judged by the head's branch, so two branches at one commit share none."""
    names = ("head_sha", "base_ref", "head_ref", "light_workflows", LIGHT_UNREAD, "guard_file")
    return (repo.lower(), *(repr(facts.get(name)) for name in names))


class Memo:
    """The verdicts of the last `MEMO_SECONDS` in this process, by everything they depend on (`_key`)."""

    def __init__(self) -> None:
        self.kept: dict[Key, tuple[datetime, str]] = {}

    def get(self, key: Key, now: datetime) -> str | None:
        found = self.kept.get(key)
        return found[1] if found is not None and found[0] > now - timedelta(seconds=MEMO_SECONDS) else None

    def keep(self, key: Key, now: datetime, verdict: str) -> None:
        if len(self.kept) >= MEMO_MAX:
            self.kept.clear()
        self.kept[key] = (now, verdict)

    def drop(self, key: Key) -> None:
        self.kept.pop(key, None)


MEMO = Memo()
"""The verdicts of this process (tests make their own)."""


async def verdict(
    client: Any, repo: str, facts: Mapping[str, Any], now: datetime, memo: Memo = MEMO, *, fresh: bool = False
) -> str:
    """The fact `KEY` of the head of `facts` (module docstring). A rate limit is raised and ends the reader's pass; any
    other failed read is `unread:<code>` and is asked again with the next read. `fresh` takes no kept verdict and ends
    the one there is, so a read that fails leaves none behind."""
    if not isinstance(facts.get("base_ref"), str):
        return UNREAD + "base_unread"
    key = _key(repo, facts)
    if fresh:
        memo.drop(key)
    known = memo.get(key, now)
    if known is not None:
        return known
    try:
        found = await _asked(client, repo, facts)
    except Unread as unread:
        return UNREAD + unread.code
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise
        return UNREAD + _code(error)
    memo.keep(key, now, found)
    return found
