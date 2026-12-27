"""A file or directory of a repository, read without a request GitHub counts where it can be.

`contents` reads it over the Git protocol (`gitfiles.contents`, ADR-370 addendum of 2026-12-26). The rest of this module
is the way over REST, for what that does not answer: a file or directory a repository does not have is read again
without a counted request (ADR-2032 S10, #3054).

GitHub's `404` carries no ETag, so a repeated read of an optional file that is not there - the poll of the CI
controller, the approval rule's override of an outcome round - is counted every time, while the same read of a file that
is there costs nothing (`304`). `_asked` remembers what GitHub did not find (`quota.ResponseCache.absent`) and asks
the next time for the listing of its directory instead, a conditional request that is free while the directory stays the
same. The memory alone decides nothing: a path counts as missing only while a listing GitHub gives this client now does
not name it. A listing that names it, or may be cut (`LISTING_MAX`), asks for the path itself; a directory that is
missing as well is looked up the same way in its own directory, up to the root, whose `404` says nothing about the path
(no such ref, or no access) and is asked as before.
"""

from __future__ import annotations

import httpx

from agent_runner.github import gitdata, gitfiles
from agent_runner.github.client import GitHubClient, GitHubError, GitHubResponse

LISTING_MAX = 1000
"""GitHub's contents API lists at most this many entries of a directory: a listing this long may be cut."""


async def contents(client: GitHubClient, repo: str, path: str, ref: str | None) -> GitHubResponse | None:
    """`GET /repos/{repo}/contents/{path}` at `ref` (None: the default branch), None when the path does not exist; any
    other failure is the client's `GitHubError`."""
    try:
        return GitHubResponse(200, await gitfiles.contents(client, repo, path, ref), httpx.Headers())
    except gitfiles.Missing:
        return None
    except gitdata.Unavailable:
        return await _asked(client, repo, path, ref)


async def _asked(client: GitHubClient, repo: str, path: str, ref: str | None) -> GitHubResponse | None:
    """`contents` over REST (module docstring)."""
    key = (client.cache_key, repo.lower(), path, ref)
    if client.cache.was_absent(key) and await _unlisted(client, repo, path, ref):
        return None
    target = f"/repos/{repo}/contents/{path}" if path else f"/repos/{repo}/contents"
    try:
        answer = await client.request("GET", target, params=None if ref is None else {"ref": ref})
    except GitHubError as error:
        if error.kind != "not_found":
            raise
        client.cache.saw_absent(key)
        return None
    client.cache.absent.pop(key, None)
    return answer


async def _unlisted(client: GitHubClient, repo: str, path: str, ref: str | None) -> bool:
    """Whether the listing of its directory says that `path` does not exist (module docstring)."""
    if not path:
        return False
    directory, _, name = path.rpartition("/")
    answer = await _asked(client, repo, directory, ref)
    if answer is None:
        return bool(directory)
    if not isinstance(answer.data, list) or len(answer.data) >= LISTING_MAX:
        return False
    names = [entry.get("name") if isinstance(entry, dict) else None for entry in answer.data]
    return None not in names and name not in names
