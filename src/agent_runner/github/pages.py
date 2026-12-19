"""One page of a GitHub list for the listing operation types (KOR-25; 03-api.md section 9, `contracts/ops/objects.json`
`result_github_list_issues`, `result_github_list_pull_requests`, `result_github_get_issue`).

The listing types read exactly **one** GitHub page per operation (`per_page`, `page`), never the whole list, so the
result stays bounded and the session pages on with `next_page`:

- `rows(answer)`: the JSON array of the answer (anything else is `upstream_error`);
- `next_page(headers, highest)`: the page number of the `Link: <...>; rel="next"` header - only the number is taken
  from the link, never its URL; a missing link, a link without a decimal `page` or a page outside 2-`highest` (the
  caller's contract range: `MAX_PAGE` for the listings, `MAX_COMMENT_DEPTH // comments_per_page` for the comment pages
  of `github.get_issue`, and `MAX_PAGE` for a guest without `READABLE`) is `None`;
- `fit(result, key)`: drops the last entries of `result[key]` while the result is larger than `RESULT_BUDGET` bytes
  of body JSON (these types carry no file contents, so their `operation.result` event holds the whole result,
  `operations.contentfree.result`), each drop sets `truncated`. This budget is not yet the bound of what a session
  reads in one answer (`pulls.RESULT_BUDGET`, 48 KiB, for `github.get_pull_request` and `github.get_issue`); a session
  that cannot read a page asks for a smaller `per_page`. Bounding the listings the same way is deferred (PR 1681).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from agent_runner.crypto.encoding import body_json
from agent_runner.github import ops
from agent_runner.github.client import GitHubResponse

RESULT_BUDGET = 200 * 1024
MAX_PAGE = 1000
_LINK_NEXT_RE = re.compile(r'<([^>]*)>\s*;\s*rel="next"')
_DEEP_PAGE_RE = re.compile(r"^[0-9]{1,6}$")
MAX_COMMENT_DEPTH = 100000
"""How deep `github.get_issue` pages into the comments of an issue: `comments_page` times `comments_per_page` at most
this (1000 pages of 100, the listings' bound, or the comment number itself for a page of one, so a note can name every
comment it cut; `checks.MAX_COMMENT_DEPTH` is the same bound of the formal checks)."""


def rows(answer: GitHubResponse) -> list[Any]:
    if not isinstance(answer.data, list):
        raise ops.invalid()
    return answer.data


def next_page(headers: httpx.Headers, highest: int = MAX_PAGE) -> int | None:
    """The page number of the `rel="next"` link, or None (module docstring); `highest` is the last page the caller's
    contract names (`MAX_PAGE` for the listings; `github.get_issue` names its comment pages by depth)."""
    match = _LINK_NEXT_RE.search(headers.get("link", ""))
    if match is None:
        return None
    values = parse_qs(urlsplit(match.group(1)).query).get("page", [])
    if len(values) != 1 or not _DEEP_PAGE_RE.fullmatch(values[0]):
        return None
    page = int(values[0])
    return page if 2 <= page <= highest else None


def fit(result: dict[str, Any], key: str) -> None:
    entries: list[Any] = result[key]
    while entries and len(body_json(result)) > RESULT_BUDGET:
        entries.pop()
        result["truncated"] = True
