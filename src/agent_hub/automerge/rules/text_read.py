"""The fact `wording` of auto-merge, read through the backbone (ADR-1316 P5, piece 4): the hub's copy of
`agent_runner.github.automerge.text_keeps` with the reads of `agent_runner.github.pull_text` (`contributing`,
`markdown_only`, `facts_of`) over the backbone's `read.GitHubRead`; the backbone calls it as `text.wording`.

The pull request's title and text are the backbone's `pull` (`GET /repos/{repo}/pulls/{number}`), judged under the rule
of the `CONTRIBUTING.md` of its base (`pull_text.rule_with_digest`, the first of `pull_text.CONTRIBUTING` that exists)
and, where the rule requires sections and it is no release pull request, its file list (Markdown-only). The title, the
text and the file are held only while they are judged and never stored (KONZEPT E-67). The fact `wording` is true when
nothing is broken that holds a merge (`text.Broken.holds`); a read that fails or an answer out of form is false, as the
device's `text_keeps` took it, except a `read.HOLDING` code, which is re-raised. The second fact, `summary_both`, is
false when something is broken that holds Ready and never the merge, such as a missing summary block (ADR-702, amendment
of 2026-12-26). `tests/platform/hub/automerge/rules/test_text_read_parity.py` compares it with the device's
`text_keeps` on the same answers of GitHub.

Since 2026-12-22 (ahead of package S6 of ADR-2032, which later replaces this read by the mirror; inventory row H-45 of
docs/platform/github-request-inventory/hub.md) `contributing` reads the listing of `.github` at the same ref before it
asks `.github/CONTRIBUTING.md`, and asks that path only when the listing names it (`_named`); since 2026-12-23 the
device's `pull_text.contributing` reads it the same way (`pull_text._named`). Against a read that asks every path, the
rule that binds is the same file in GitHub's order, with three exact differences, the same on hub and device: a
repository without `.github` answers the one counted `404` of the listing instead of that of the file; a base that
moves between the listing and the next path may show a file just added under `.github` only at the next read (on the
hub, one build later); and a listing that fails, is no list, may be cut or has a malformed entry asks the path as
before.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from typing import Any

from agent_hub.automerge.rules import pull_text
from agent_hub.automerge.rules.read import GitHubRead, is_holding
from agent_hub.pulls.github_app import GitHubAppError

GITHUB_DIR = ".github"
"""The directory of the first of `pull_text.CONTRIBUTING`, whose listing is read before that path is asked
(`_named`)."""
LISTING_MAX = 1000
"""GitHub's contents API lists at most this many entries of a directory: a listing this long may be cut."""


async def _named(read: GitHubRead, repo: str, params: Mapping[str, str]) -> bool:
    """Whether `.github/CONTRIBUTING.md` is to be asked at all: the listing of `.github` at the same ref
    (`GET /repos/{r}/contents/.github`, conditional through the ETag cache, so a listing that did not change since the
    last read is GitHub's `304`, which counts against no budget) names an entry `CONTRIBUTING.md`, the name compared
    exactly as GitHub's contents API compares a path. Without a `.github` directory (`404`) the path cannot exist,
    and the one counted `404` is the listing's instead of the file's. Any other answer - another failure, an answer
    that is no listing, a listing that may be cut, a listing with an entry that is no object or whose `name` is no
    string - names the file, so the path is asked as before."""
    try:
        listing = await read.get(f"/repos/{repo}/contents/{GITHUB_DIR}", params)
    except GitHubAppError as error:
        return error.code != "not_found"
    if not isinstance(listing, list) or len(listing) >= LISTING_MAX:
        return True
    if not all(isinstance(entry, dict) and isinstance(entry.get("name"), str) for entry in listing):
        return True
    name = pull_text.CONTRIBUTING[0].rsplit("/", 1)[1]
    return any(entry["name"] == name for entry in listing)


async def contributing(read: GitHubRead, repo: str, ref: str | None) -> tuple[str, str] | None:
    """The text and path of the repository's `CONTRIBUTING.md` at `ref` (`pull_text.contributing`), None when it has
    none or its answer is no file. The paths are asked in GitHub's order; `.github/CONTRIBUTING.md` only when the
    listing of `.github` names it (`_named`): before, every `build_due` call with a build of a repository that keeps the
    file elsewhere began with a counted `404`, and again after `MEMO_S` (since 2026-12-22, ahead of package S6 of
    ADR-2032, which later replaces this read by the mirror)."""
    params = {} if ref is None else {"ref": ref}
    for path in pull_text.CONTRIBUTING:
        if path.startswith(f"{GITHUB_DIR}/") and not await _named(read, repo, params):
            continue
        try:
            data = await read.get(f"/repos/{repo}/contents/{path}", params)
        except GitHubAppError as error:
            if error.code == "not_found":
                continue
            raise
        content = data.get("content") if isinstance(data, dict) else None
        if not isinstance(content, str):
            return None
        try:
            return base64.b64decode("".join(content.split())).decode("utf-8", errors="replace"), path
        except (binascii.Error, ValueError):
            return None
    return None


async def files(read: GitHubRead, repo: str, number: int, changed: object) -> list[Any] | None:
    """The pull request's file list for `pull_text.markdown_only` (the device's `pull_text.markdown_only` reads it
    only for a count of changed files below the ceiling); None for a list cut at `pull_text.FILE_PAGES`."""
    if not isinstance(changed, int) or isinstance(changed, bool) or pull_text.over_ceiling(changed):
        return None
    try:
        return await read.items(f"/repos/{repo}/pulls/{number}/files", max_pages=pull_text.FILE_PAGES)
    except GitHubAppError as error:
        if error.code == "invalid_answer" and error.status is None:
            return None  # more pages than `changed_files` said: the list is cut
        raise


async def wording(read: GitHubRead, repo: str, number: int, pull: Mapping[str, Any]) -> tuple[bool, bool]:
    """Whether the pull request's title and text keep the binding rule of its repository as far as it holds a merge, and
    whether every required summary block is there (module docstring); a read that fails says nothing of the blocks."""
    try:
        base = pull_text._part(pull, "base").get("ref")
        ref = base if isinstance(base, str) and base else None
        rule, _digest = pull_text.rule_with_digest(await contributing(read, repo, ref), repo, ref)
        release = pull_text.release_of(pull, repo)
        entries = None
        if pull_text.needs_files(rule, release):
            entries = await files(read, repo, number, pull.get("changed_files"))
        broken = pull_text.judged(pull, pull_text.facts_of(pull, repo, rule, entries))
        return not any(item.holds for item in broken), all(item.holds for item in broken)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return False, True
    except pull_text.Invalid:
        return False, True
