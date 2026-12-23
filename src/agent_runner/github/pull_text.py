"""The facts a pull request text is judged on, read at GitHub (CONTRIBUTING.md "Pull request text", ADR-702 as
amended on 2026-12-14): the binding rule of the repository, whether the pull request changes only Markdown files, and
whether it is a release pull request of the release automation.

`text_rules` judges; this module only reads, with the client its caller opened, and decides nothing itself. It is
shared by the comment gate (`text_gate`, `github.create_pull_request` and `github.update_pull_request`), the merge
(`merge`, `github.merge`), auto-merge (`automerge`, its facts and its attempt) and the central watch (`watch`, which
marks a pull request whose text changed outside the platform).

- **Rule** (`rule_at`): the `Visible summary:`, `Title:` and `Required sections:` lines of the repository's
  `CONTRIBUTING.md` (`.github/`, the root, `docs/`: GitHub's own order) at the base branch (`text_rules.repo_rule`); a
  file without the summary line, or no file, is the team rule, which requires no title prefix and no section.
  `.github/CONTRIBUTING.md` is asked only when the listing of `.github` at the same ref names it (`_named`, as the
  hub's `text_read._named`): the listing is a `200` kept by its ETag, so its repeat is a `304` GitHub does not count,
  while the `404` of a missing path is counted on every read it is sent. The rule is the same file in GitHub's
  order; a repository without `.github` answers the one counted `404` of the listing instead of that of the file, and
  a listing that fails, is no list, may be cut or has a malformed entry asks the path as before.
- **A missing path** (`contributing`, `ABSENT`; 2026-12-23): a `404` carries no `ETag`, so every read of a path the
  repository does not have (a `docs/CONTRIBUTING.md`, or the listing of a repository without `.github`) was sent and
  counted again. A daemon's client (`GitHubClient.fresh`) keeps such a `404` in its response cache, by token key,
  repository, base ref and path, and does not ask for that path again for `quota.FRESH_REPO_S` (the window GitHub's
  answer of the repository itself is kept for); the meter counts the skipped read as `fresh`. A listing that does not
  name `.github/CONTRIBUTING.md` (`_named` false) proves that path missing and is kept as its `404`, so a kept entry
  skips the listing as well. Neither a push nor a write ends it: the feed's events name no branch of a push, and every
  push of any branch would end it. Only the comment gate (`github.create_pull_request`, `github.update_pull_request`)
  skips such a path, so a `.github/CONTRIBUTING.md` newly added on the base is seen there at most one window late. The
  watch never uses a kept `404` (`kept=False`): it reads the rule only once per base tip (`watch._rule_of`), and a
  skipped path would keep the wrong rule until the base moves again. The types of `quota.UNFRESH_KINDS`
  (`github.merge`) always ask, as before. Both still keep the `404` they find, and a path either of them finds ends its
  kept `404` at once. An existing file keeps its `ETag` (a `304` is not counted). A kept entry counts the length of its
  key against the cache's bytes.
- **Markdown-only** (`markdown_only`, `compared`): the guard's own definition (`agent_cli.readme_only`): every changed
  path - and the old path of a rename or copy - ends with `.md`, and at least one path changed; a pull request without
  a changed file (a draft opened before any code) is not Markdown-only. An existing pull request: its changed files
  (`GET /pulls/{n}/files`, every page, compared with its `changed_files`); a new one: GitHub's compare of the base with
  the head branch (`GET /compare/{base}...{head}`, at most 300 files). A list GitHub may have cut is not Markdown-only,
  and neither is a pull request with 500 or more changed files (`readme_only.MAX_FILES`, the guard's ceiling;
  CONTRIBUTING.md says so too): it shows both sections, and its file list is not read (`markdown_only`, `CEILING`).
- **Existing pull requests** (`judged`, `broken_of`): judged only in a repository whose `CONTRIBUTING.md` states its
  rule (`written`); a repository under the team rule keeps it for what the platform writes, and nothing else changes
  there.
- **Release** (`release_of`): a pull request between the branches of the release path (`RELEASE_PAIRS`: `develop` ->
  `staging`, `staging` -> `main`) from the repository's own branch, opened by a bot (the release automation's
  account; `user.type` `Bot`). A session's new pull request is never one.

Every read failure is a `GitHubError` of the caller's client: the callers refuse on it (fail closed), never pass.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_cli import readme_only
from agent_runner.github import ops, pull_page, quota, text_rules
from agent_runner.github.client import GitHubClient, GitHubError, note_kept

CONTRIBUTING = (".github/CONTRIBUTING.md", "CONTRIBUTING.md", "docs/CONTRIBUTING.md")
RELEASE_PAIRS = frozenset({("develop", "staging"), ("staging", "main")})
"""Head and base of the release pull requests the release automation opens (`auto-release-pr.yaml`)."""
COMPARE_FILES = 300
"""GitHub's compare lists at most this many files: a list that long may be cut (not Markdown-only)."""
FILE_PAGES = readme_only.MAX_FILES // 100
CEILING = readme_only.MAX_FILES
"""The guard's ceiling of a file list it trusts: 500 or more changed files are not Markdown-only (CONTRIBUTING.md)."""


def over_ceiling(changed: object) -> bool:
    """Whether GitHub's `changed_files` reaches the ceiling (`CEILING`)."""
    return isinstance(changed, int) and not isinstance(changed, bool) and changed >= CEILING


@dataclass(frozen=True)
class Facts:
    """What a pull request text is judged on (module docstring)."""

    rule: text_rules.Rule
    markdown_only: bool
    release: bool
    many: bool = False
    """The pull request changes `CEILING` or more files: not Markdown-only (`text_rules.MANY_FILES`)."""


ABSENT = "absent "
"""The prefix of the response cache's key of a missing path (`contributing`): no request's address starts with it, so
no request is ever answered from such an entry."""


def _absent_key(client: GitHubClient, repo: str, path: str, ref: str | None) -> tuple[str, str]:
    """The response cache's key of `path` missing in `repo` at `ref`, for the client's token key."""
    return client.cache_key, f"{ABSENT}{repo.lower()}/{path}?ref={ref or ''}"


def _known_absent(client: GitHubClient, key: tuple[str, str]) -> bool:
    """Whether GitHub answered the read `404` less than `quota.FRESH_REPO_S` ago (module docstring, "A missing path");
    never for a type of `quota.UNFRESH_KINDS`."""
    if quota.CALLER.get()[0] in quota.UNFRESH_KINDS:
        return False
    found = client.cache.get(key)
    return found is not None and found.status == 404 and 0 <= client.wall() - found.at < quota.FRESH_REPO_S


def _mark(client: GitHubClient, key: tuple[str, str], status: int) -> None:
    """Keep GitHub's answer `status` of the path of `key` now; the key's text is its size in the cache's bytes."""
    client.cache.put(key, quota.Cached(status, key[1].encode(), (), None, at=client.wall()))


GITHUB_DIR = ".github"
"""The directory of the first of `CONTRIBUTING`, whose listing is read before that path is asked (`_named`)."""
LISTING_MAX = 1000
"""GitHub's contents API lists at most this many entries of a directory: a listing this long may be cut."""


async def _named(client: GitHubClient, repo: str, query: dict[str, str]) -> bool:
    """Whether `.github/CONTRIBUTING.md` is to be asked at all: the listing of `.github` at the same ref names an entry
    `CONTRIBUTING.md`, compared exactly as GitHub's contents API compares a path. Without a `.github` directory (`404`)
    the path cannot exist. Any other answer - another failure, an answer that is no listing (`.github` a file), a
    listing that may be cut, an entry that is no object or whose `name` is no string - names the file, so the path is
    asked as before. A failed listing leaves the step's note as it was (`client.note_kept`): the path's read replaces
    it, so a refused listing (a `403` or `429` with its wait) never holds the operation or turns a later refusal of the
    pre-check into the quota's message."""
    try:
        with note_kept():
            answer = await client.request("GET", f"/repos/{repo}/contents/{GITHUB_DIR}", params=query)
    except GitHubError as error:
        return error.kind != "not_found"
    listing = answer.data
    if not isinstance(listing, list) or len(listing) >= LISTING_MAX:
        return True
    if not all(isinstance(entry, dict) and isinstance(entry.get("name"), str) for entry in listing):
        return True
    name = CONTRIBUTING[0].rsplit("/", 1)[1]
    return any(entry["name"] == name for entry in listing)


async def contributing(
    client: GitHubClient, repo: str, ref: str | None, *, kept: bool = True
) -> tuple[str, str] | None:
    """The text and path of the repository's `CONTRIBUTING.md` at `ref`, None when it has none; `.github/` only when
    its listing names the file (`_named`, module docstring). With `kept`, a path GitHub answered `404` for (or whose
    listing did not name it) is not asked again while that answer is kept (module docstring, "A missing path"). Only a
    daemon's client keeps one (`GitHubClient.fresh`); a client made on its own, or a double of one, asks every time.
    The watch reads with `kept` False: it asks every path, and keeps what it finds for the comment gate."""
    query = {} if ref is None else {"ref": ref}
    keeps = getattr(client, "fresh", False) is True
    for path in CONTRIBUTING:
        absent = _absent_key(client, repo, path, ref) if keeps else None
        if kept and absent is not None and _known_absent(client, absent):
            client.count("core", quota.endpoint_of("GET", f"/repos/{repo}/contents/{path}"), "fresh")
            continue
        if path.startswith(f"{GITHUB_DIR}/") and not await _named(client, repo, query):
            if absent is not None:
                _mark(client, absent, 404)  # the listing proves the path missing
            continue
        try:
            answer = await client.request("GET", f"/repos/{repo}/contents/{path}", params=query)
        except GitHubError as error:
            if error.kind == "not_found":
                if absent is not None:
                    _mark(client, absent, 404)
                continue
            raise
        if absent is not None and client.cache.get(absent) is not None:
            _mark(client, absent, 200)  # found again: no kept `404` holds
        content = answer.data.get("content") if isinstance(answer.data, dict) else None
        if not isinstance(content, str):
            return None
        try:
            return base64.b64decode("".join(content.split())).decode("utf-8", errors="replace"), path
        except (binascii.Error, ValueError):
            return None
    return None


async def rule_at(client: GitHubClient, repo: str, ref: str | None) -> text_rules.Rule:
    """The repository's rule at `ref` (None: the default branch), else the team rule."""
    return (await rule_with_digest(client, repo, ref))[0]


NO_FILE = "none"
"""The digest of a base without a `CONTRIBUTING.md` (`rule_with_digest`)."""


async def rule_with_digest(
    client: GitHubClient, repo: str, ref: str | None, *, kept: bool = True
) -> tuple[text_rules.Rule, str]:
    """`rule_at` and a digest of what it was read from (the file's path and text, `NO_FILE` without one): equal
    digests mean the same rule, so the watch judges a kept text again only when the rule's content changed. `kept`:
    as `contributing` (the watch reads with False)."""
    found = await contributing(client, repo, ref, kept=kept)
    if found is None:
        return text_rules.TEAM, NO_FILE
    text, path = found
    digest = hashlib.sha256(f"{path}\n{text}".encode()).hexdigest()
    rule = text_rules.repo_rule(text, f"{path} of {repo} at {ref or 'the default branch'}") or text_rules.TEAM
    return rule, digest


def _part(pull: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    """An object of the answer (`head`, `base`, `user`, a head's `repo`), empty when GitHub names none."""
    found = pull.get(key)
    return found if isinstance(found, dict) else {}


def _same_repo(pull: Mapping[str, Any], repo: str) -> bool:
    name = _part(_part(pull, "head"), "repo").get("full_name")
    return isinstance(name, str) and name.lower() == repo.lower()


def release_of(pull: Mapping[str, Any], repo: str) -> bool:
    """A release pull request of the release automation (module docstring); an answer that does not name the branches,
    the head's repository or a bot as its author is none."""
    head, base = _part(pull, "head").get("ref"), _part(pull, "base").get("ref")
    user = pull.get("user")
    bot = isinstance(user, dict) and user.get("type") == "Bot"
    return (head, base) in RELEASE_PAIRS and _same_repo(pull, repo) and bot


async def markdown_only(client: GitHubClient, repo: str, number: int, changed: object) -> bool:
    """Whether the existing pull request changes only Markdown files (module docstring). A pull request whose
    `changed_files` is not a count or reaches the guard's ceiling (`readme_only.MAX_FILES`) is not Markdown-only
    without a read (its list would be cut), and a list that reaches the page cap (`FILE_PAGES`; the client raises
    `invalid_response` without a status for it) is cut, not a read failure: neither holds back a merge or an update
    of such a pull request (Review 2 of #1142)."""
    if not isinstance(changed, int) or isinstance(changed, bool) or over_ceiling(changed):
        return False
    try:
        files = await client.items(f"/repos/{repo}/pulls/{number}/files", max_pages=FILE_PAGES)
    except GitHubError as error:
        if error.kind == "invalid_response" and error.status is None:
            return False  # more pages than `changed_files` said: the list is cut
        raise
    entries = [ops.obj(item) for item in files]
    cut = len(entries) < changed
    return readme_only.github_is_markdown_only(entries, truncated=cut or len(entries) >= readme_only.MAX_FILES)


async def compared(client: GitHubClient, repo: str, base: str, head: str) -> bool:
    """Whether a new pull request of `head` onto `base` changes only Markdown files: GitHub's compare of the branches
    (`head` may name a fork, `owner:branch`)."""
    answer = await client.request("GET", f"/repos/{repo}/compare/{base}...{head}")
    found = ops.obj(answer.data).get("files")
    if not isinstance(found, list):
        return False  # no file list: nothing proves Markdown-only
    entries = [ops.obj(item) for item in found]
    return readme_only.github_is_markdown_only(entries, truncated=len(entries) >= COMPARE_FILES)


async def facts_of(
    client: GitHubClient, repo: str, number: int, pull: Mapping[str, Any], *, rule: text_rules.Rule | None = None
) -> Facts:
    """The facts of an existing pull request (`GET /pulls/{n}` as `pull`); the changed files only when the rule
    requires sections (a `GitHubError` when anything does not read). `rule`: the rule of its base, read already (the
    watch reads it once per base, `watch._rule_of`); read here otherwise."""
    if rule is None:
        base = _part(pull, "base").get("ref")
        rule = await rule_at(client, repo, base if isinstance(base, str) and base else None)
    release = release_of(pull, repo)
    docs = False
    if rule.sections and not release:
        docs = await markdown_only(client, repo, number, pull.get("changed_files"))
    return Facts(rule, docs, release, over_ceiling(pull.get("changed_files")))


def written(facts: Facts) -> bool:
    """Whether the repository states its rule of the pull request text in its `CONTRIBUTING.md`: only then do the
    merge, auto-merge and the watch judge an existing pull request (`judged`); the team rule binds only what the
    platform writes (`text_gate`)."""
    return facts.rule is not text_rules.TEAM


def judged(pull: Mapping[str, Any], facts: Facts) -> list[text_rules.Broken]:
    """The broken rules of an existing pull request's title and text (`text_rules.pull_request`); none in a repository
    that states no rule (`written`)."""
    if not written(facts):
        return []
    title, body = pull.get("title"), pull.get("body")
    return text_rules.pull_request(
        title if isinstance(title, str) else "",
        body if isinstance(body, str) else "",
        facts.rule,
        markdown_only=facts.markdown_only,
        release=facts.release,
        many=facts.many,
        page_line=pull_page.published(),
    )


async def broken_of(client: GitHubClient, repo: str, number: int) -> list[text_rules.Broken]:
    """The broken rules of the pull request's current title and text, read now (`GitHubError` when it does not
    read): the check of `github.merge` and of auto-merge."""
    pull = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    return judged(pull, await facts_of(client, repo, number, pull))


MERGE_LEAD = (
    "The title or text of the pull request breaks the binding rule of its repository (CONTRIBUTING.md, Pull request"
    " text); fix it with github.update_pull_request before the merge. "
)
"""What a refused merge says before the broken rules (`text_rules.message`)."""


def merge_message(broken: list[text_rules.Broken]) -> str:
    return text_rules.message(broken, lead=MERGE_LEAD)
