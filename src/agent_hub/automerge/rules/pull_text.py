"""The facts a pull request text is judged on, without GitHub (ADR-1316 P5; the hub's copy of what
`agent_runner.github.pull_text` decides, CONTRIBUTING.md "Pull request text", ADR-702 as amended on 2026-12-14).

The hub reads what these functions need itself - the base's `CONTRIBUTING.md`, the pull request and its changed files -
and holds it only while it judges (KONZEPT E-67: no copy of code or text is stored); this module decides on what it is
given, `text` judges:

- **Rule** (`rule_with_digest`): the rule the repository's `CONTRIBUTING.md` states (`text.repo_rule`), read from the
  first of `CONTRIBUTING` that exists on the base (GitHub's own order); a file without the summary line, or no file
  (`None`), is the team rule. The digest names what it was read from (`NO_FILE` without a file): equal digests, the same
  rule.
- **Markdown-only** (`markdown_only`, `compared`): the guard's own definition (`agent_cli.readme_only`, copied as
  `github_is_markdown_only`): every changed path - and the old path of a rename or copy - ends with `.md`, and at least
  one changed; a list that may be cut, one of more than `CEILING` files, an entry without a path or status and a count
  of changed files that is no count or reaches `CEILING` are not Markdown-only, and an entry or a compare that is no
  object fails the read (`Invalid`), as the device's read fails.
- **Existing pull requests** (`written`, `judged`): judged only in a repository whose `CONTRIBUTING.md` states its rule.
- **Release** (`release_of`): a pull request between the branches of the release path (`RELEASE_PAIRS`) from the
  repository's own branch, opened by a bot.

Every function gives the original's answer for the same input
(`tests/platform/hub/automerge/rules/test_text_parity.py`).
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_hub.automerge.rules import text

CONTRIBUTING = (".github/CONTRIBUTING.md", "CONTRIBUTING.md", "docs/CONTRIBUTING.md")
"""Where GitHub looks for a repository's `CONTRIBUTING.md`, in its order: the hub reads the first that exists."""
RELEASE_PAIRS = frozenset({("develop", "staging"), ("staging", "main")})
"""Head and base of the release pull requests the release automation opens (`auto-release-pr.yaml`)."""
COMPARE_FILES = 300
"""GitHub's compare lists at most this many files: a list that long may be cut (not Markdown-only)."""
CEILING = text.MANY_FILES
"""The guard's ceiling of a file list it trusts (`agent_cli.readme_only.MAX_FILES`): 500 or more changed files are
not Markdown-only."""
FILE_PAGES = CEILING // 100
"""The pages of `GET /pulls/{n}/files` (100 each) the hub reads at most: a list that reaches them is cut."""
NO_FILE = "none"
"""The digest of a base without a `CONTRIBUTING.md` (`rule_with_digest`)."""
_CHANGED = frozenset({"added", "removed", "modified", "changed"})
_MOVED = frozenset({"renamed", "copied"})


def over_ceiling(changed: object) -> bool:
    """Whether GitHub's `changed_files` reaches the ceiling (`CEILING`)."""
    return isinstance(changed, int) and not isinstance(changed, bool) and changed >= CEILING


@dataclass(frozen=True)
class Facts:
    """What a pull request text is judged on (module docstring)."""

    rule: text.Rule
    markdown_only: bool
    release: bool
    many: bool = False
    """The pull request changes `CEILING` or more files: not Markdown-only (`text.MANY_FILES`)."""


def rule_with_digest(found: tuple[str, str] | None, repo: str, ref: str | None) -> tuple[text.Rule, str]:
    """The rule of `found` - the text and path of the repository's `CONTRIBUTING.md` at `ref`, None without one - and
    the digest of what it was read from (module docstring)."""
    if found is None:
        return text.TEAM, NO_FILE
    body, path = found
    digest = hashlib.sha256(f"{path}\n{body}".encode()).hexdigest()
    rule = text.repo_rule(body, f"{path} of {repo} at {ref or 'the default branch'}") or text.TEAM
    return rule, digest


def _part(pull: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    """An object of the answer (`head`, `base`, `user`, a head's `repo`), empty when GitHub names none."""
    found = pull.get(key)
    return found if isinstance(found, dict) else {}


def _same_repo(pull: Mapping[str, Any], repo: str) -> bool:
    name = _part(_part(pull, "head"), "repo").get("full_name")
    return isinstance(name, str) and name.lower() == repo.lower()


def release_of(pull: Mapping[str, Any], repo: str, pairs: Collection[tuple[object, object]] = RELEASE_PAIRS) -> bool:
    """A release pull request of the release automation (module docstring) on one of `pairs`; an answer that does not
    name the branches, the head's repository or a bot as its author is none."""
    head, base = _part(pull, "head").get("ref"), _part(pull, "base").get("ref")
    user = pull.get("user")
    bot = isinstance(user, dict) and user.get("type") == "Bot"
    return (head, base) in pairs and _same_repo(pull, repo) and bot


def github_file_paths(entries: Sequence[object]) -> list[str] | None:
    """The changed paths of GitHub's file list (a rename or copy with its old path), None for an entry of another form
    (`agent_cli.readme_only.github_file_paths`)."""
    paths: list[str] = []
    for item in entries:
        if not isinstance(item, Mapping):
            return None
        status, name = item.get("status"), item.get("filename")
        if not isinstance(status, str) or not isinstance(name, str) or not name:
            return None
        if status in _CHANGED:
            paths.append(name)
            continue
        previous = item.get("previous_filename")
        if status not in _MOVED or not isinstance(previous, str) or not previous:
            return None
        paths.extend([previous, name])
    return paths


def github_is_markdown_only(entries: Sequence[object], *, truncated: bool) -> bool:
    """Every changed path ends with `.md`, and at least one changed
    (`agent_cli.readme_only.github_is_markdown_only`)."""
    if truncated or len(entries) > CEILING:
        return False
    paths = github_file_paths(entries)
    return bool(paths) and all(path.endswith(".md") for path in paths or ())


class Invalid(ValueError):
    """An answer of GitHub of another form (an entry of a file list, a compare that is no object): the read fails, as
    the device's does (`invalid_response`), and the caller refuses on it (fail closed), never passes."""


def _objects(items: Sequence[object]) -> list[dict[str, Any]]:
    """`items`, each an object; `Invalid` for any other (the device's `ops.obj`)."""
    if not all(isinstance(item, dict) for item in items):
        raise Invalid("invalid_response")
    return [item for item in items if isinstance(item, dict)]


def markdown_only(entries: Sequence[object] | None, changed: object) -> bool:
    """Whether an existing pull request changes only Markdown files (module docstring): `entries` its file list as the
    hub read it (None: cut at `FILE_PAGES`), `changed` its `changed_files`; `Invalid` for an entry of another form."""
    if not isinstance(changed, int) or isinstance(changed, bool) or over_ceiling(changed) or entries is None:
        return False
    found = _objects(entries)
    return github_is_markdown_only(found, truncated=len(found) < changed or len(found) >= CEILING)


def compared(answer: object) -> bool:
    """Whether a new pull request changes only Markdown files, from GitHub's compare of its branches (`answer`);
    `Invalid` for an answer or an entry of another form."""
    if not isinstance(answer, dict):
        raise Invalid("invalid_response")
    found = answer.get("files")
    if not isinstance(found, list):
        return False  # no file list: nothing proves Markdown-only
    entries = _objects(found)
    return github_is_markdown_only(entries, truncated=len(entries) >= COMPARE_FILES)


def facts_of(pull: Mapping[str, Any], repo: str, rule: text.Rule, entries: Sequence[object] | None) -> Facts:
    """The facts of an existing pull request (`GET /pulls/{n}` as `pull`) under the rule of its base; `entries` its
    file list, read only when the rule requires sections and it is no release pull request (`needs_files`)."""
    release = release_of(pull, repo)
    docs = needs_files(rule, release) and markdown_only(entries, pull.get("changed_files"))
    return Facts(rule, docs, release, over_ceiling(pull.get("changed_files")))


def needs_files(rule: text.Rule, release: bool) -> bool:
    """Whether the judgement needs the pull request's file list: only for a rule with sections, never for a release."""
    return rule.sections and not release


def written(facts: Facts) -> bool:
    """Whether the repository states its rule of the pull request text in its `CONTRIBUTING.md`: only then is an
    existing pull request judged (`judged`)."""
    return facts.rule is not text.TEAM


def judged(pull: Mapping[str, Any], facts: Facts) -> list[text.Broken]:
    """The broken rules of an existing pull request's title and text (`text.pull_request`); none in a repository that
    states no rule (`written`)."""
    if not written(facts):
        return []
    title, body = pull.get("title"), pull.get("body")
    return text.pull_request(
        title if isinstance(title, str) else "",
        body if isinstance(body, str) else "",
        facts.rule,
        markdown_only=facts.markdown_only,
        release=facts.release,
        many=facts.many,
        page_line=page_line_on(),
    )


def page_line_on() -> bool:
    """Whether the hub's switch `pull_page_link` is on in this process (`agent_hub.scheduler.settings`, bound at the
    hub's start): only then does the first line that is a page address count for nothing (`text.unlinked`, PR-2279);
    unbound, off."""
    from agent_hub.features import PULL_PAGE_LINK  # noqa: PLC0415 - kept beside its one use
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the scheduler area imports far beyond the rules

    known = settings.access()
    return known is not None and known.features.enabled(PULL_PAGE_LINK)


MERGE_LEAD = (
    "The title or text of the pull request breaks the binding rule of its repository (CONTRIBUTING.md, Pull request"
    " text); fix it with github.update_pull_request before the merge. "
)
"""What a refused merge says before the broken rules (`text.message`)."""


def merge_message(broken: list[text.Broken]) -> str:
    return text.message(broken, lead=MERGE_LEAD)
