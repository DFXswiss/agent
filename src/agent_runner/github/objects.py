"""Git objects a GitHub operation asks for at most once (ADR-370 addendum of 2026-12-26; rows R-079, R-081 and R-104 of
the request inventory of ADR-2032).

An object named by its full SHA never changes, so the daemon keeps what it read of one in memory, across operations and
sessions (`quota.ResponseCache`), and brings what is missing with as few counted requests as it can:

- **Contents** (`fetch`): the missing blobs of a merge or a rebase come with one Git fetch (`GitHubClient.upload_pack`,
  protocol version 2, one `want` per blob and no history), which GitHub does not count against the REST quota, instead
  of one counted `GET /git/blobs/{sha}` each. Every content is checked against its SHA (`gitwire.blobs`) and kept as
  GitHub's REST answer of that blob, so `merge_base.blob` and every later reader takes it from there. What the fetch
  does not bring - GitHub refuses it, the answer is not valid or too large - is read over REST as before.
- **Commits** (`commit_sha`): a full SHA that GitHub named as a commit of the repository in an earlier answer
  (`commits_named`: a pull request's head and base, a branch's tip, a created commit, a comparison) names that commit,
  so resolving it needs no request. The caller has read the repository with its own identity before, and reads the
  commit's content with it afterwards: the names give no access.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Collection, Iterator, Sequence
from typing import TYPE_CHECKING
from urllib.parse import quote

from agent_runner import bulkio
from agent_runner.github import gitobj, gitwire

if TYPE_CHECKING:
    from agent_runner.github.client import GitHubClient

PACK_LIMIT = 64 * 1024 * 1024
"""The most bytes one fetch of blobs reads into memory; a larger answer is given up and read as before."""
CONTENT_LIMIT = 256 * 1024 * 1024
"""The most bytes the contents of one such fetch unpack to."""
WANTS_MAX = 1000
"""The most blobs one fetch names; more are the business of an archive (`merge_base.MAX_BLOB_READS`)."""
_NAMING = re.compile(
    r"^/repos/(?P<repo>[^/]+/[^/]+)/"
    r"(?:(?P<pulls>pulls(?:/\d+)?)|(?P<ref>git/refs?(?:/.+)?)|(?P<commit>git/commits(?:/[^/]+)?|commits/.+)"
    r"|(?P<compare>compare/.+))$"
)


class _TooLarge(Exception):
    """The fetch is larger than `PACK_LIMIT`."""


def _sha(value: object) -> Iterator[str]:
    if isinstance(value, dict) and isinstance(value.get("sha"), str) and gitobj.OID_RE.fullmatch(value["sha"]):
        yield value["sha"]


def _named(kind: str, data: object) -> Iterator[str]:
    if isinstance(data, list):
        if kind == "pulls":
            for item in data:
                yield from _named(kind, item)
        return
    if not isinstance(data, dict):
        return
    if kind == "pulls":
        yield from _sha(data.get("head"))
        yield from _sha(data.get("base"))
    elif kind == "ref":
        target = data.get("object")
        if isinstance(target, dict) and target.get("type") == "commit":
            yield from _sha(target)
    elif kind == "commit":
        yield from _sha(data)
    else:
        yield from _sha(data.get("base_commit"))
        yield from _sha(data.get("merge_base_commit"))
        commits = data.get("commits")
        for item in commits if isinstance(commits, list) else []:
            yield from _sha(item)


def commits_named(relative: str, data: object) -> tuple[str, list[str]]:
    """The repository and the commits of it GitHub's answer `data` to a request of the path `relative` names (module
    docstring); none for any other path."""
    found = _NAMING.match(relative)
    if found is None or found.lastgroup is None:
        return "", []
    return found["repo"], list(_named(found.lastgroup, data))


async def commit_sha(github: GitHubClient, repo: str, ref: str) -> str:
    """The commit `ref` - a branch, a tag, a full or a short SHA - names in `repo`: without a request when `ref` is the
    full SHA of a commit GitHub named before, else over the Git protocol (`gitdata.resolve`), and what that cannot tell
    with `GET /repos/{r}/commits/{ref}` (`GitHubError` as the client raises it)."""
    from agent_runner.github import gitdata, ops  # noqa: PLC0415 - they import the client, which imports this module

    if github.knows_commit(repo, ref):
        return ref
    told = await gitdata.resolve(github, repo, ref)
    if told is not None:
        return told
    answer = await github.request("GET", f"/repos/{repo}/commits/{quote(ref, safe='/')}")
    return ops.text(ops.obj(answer.data).get("sha"), ops.SHA_RE)


def blob_path(repo: str, sha: str) -> str:
    return f"/repos/{repo}/git/blobs/{sha}"


def commit_path(repo: str, sha: str) -> str:
    """The address of the Git commit `sha`: GitHub answers its creation with the object it gives there."""
    return f"/repos/{repo}/git/commits/{sha}"


def _answer(content: bytes, sha: str) -> bytes:
    """A blob as GitHub's REST answer of it, with the members `merge_base.blob` reads."""
    text = base64.b64encode(content).decode("ascii")
    return json.dumps({"sha": sha, "size": len(content), "content": text, "encoding": "base64"}).encode("ascii")


def _read(pack: bytes, wanted: frozenset[str], fmt: str, limit: int) -> dict[str, bytes]:
    found = gitwire.blobs(pack, fmt, limit=limit)
    return {sha: _answer(content, sha) for sha, content in found.items() if sha in wanted}


async def received(
    github: GitHubClient,
    repo: str,
    wants: Sequence[str],
    *,
    filtered: str | None = None,
    depth: int | None = None,
    source: str | None = None,
    quick: bool = False,
) -> bytes | None:
    """The pack of `wants` (`_received`) from `source`, the repository of the fork network that holds them, when it is
    another one than `repo`; from `repo` when that fails: an App's token may not reach the other one, and the
    repositories of a fork network share their objects. `quick`: GitHub has little to compute for it, as for one commit
    (`GitHubClient.upload_pack`)."""
    for name in dict.fromkeys([source or repo, repo]):
        pack = await _received(github, name, wants, filtered=filtered, depth=depth, quick=quick)
        if pack is not None:
            return pack
    return None


async def _received(
    github: GitHubClient, repo: str, wants: Sequence[str], *, filtered: str | None, depth: int | None, quick: bool
) -> bytes | None:
    """The pack of one Git fetch of `wants` (`gitwire.fetch_request`), checked as a whole (`gitwire.Answer`); None when
    it fails, whatever the reason - GitHub refuses it, the answer is not valid or larger than `PACK_LIMIT` -, without a
    trace in the running step: the caller asks GitHub over REST instead."""
    from agent_runner.github.client import GitHubError, note_kept  # noqa: PLC0415 - the client imports this module

    pack = bytearray()

    def write(data: bytes) -> None:
        if len(pack) + len(data) > PACK_LIMIT:
            raise _TooLarge
        pack.extend(data)

    try:
        answer = gitwire.Answer(write, gitobj.object_format(wants[0]))
        with note_kept():
            request = gitwire.fetch_request(wants, filtered=filtered, depth=depth)
            await github.upload_pack(repo, request, answer.feed, quick=quick or depth == 1)
        answer.close()
    except (GitHubError, gitwire.WireInvalid, gitwire.FetchRefused, _TooLarge):
        return None
    return bytes(pack)


async def fetch(
    github: GitHubClient,
    repo: str,
    shas: Collection[str],
    *,
    source: str | None = None,
    limit: int = CONTENT_LIMIT,
) -> int:
    """Bring the blobs `shas` this client does not keep yet into its kept answers with one Git fetch (module
    docstring), from `source` when another repository of the fork network serves them; how many it brought. A fetch that
    fails brings none and raises nothing: the caller's REST read of a blob that is still missing meets the same GitHub
    and names the failure. So does one whose blobs unpack to more than `limit` bytes together."""
    missing = sorted({sha for sha in shas if not github.holds(blob_path(repo, sha), {})})[:WANTS_MAX]
    if not missing or len({len(sha) for sha in missing}) != 1:
        return 0
    raw = await received(github, repo, missing, source=source)
    if raw is None:
        return 0
    try:
        found = await bulkio.run(_read, raw, frozenset(missing), gitobj.object_format(missing[0]), limit)
    except gitwire.WireInvalid:
        return 0
    for sha, body in found.items():
        await github.keep(blob_path(repo, sha), {}, body)
    return len(found)
