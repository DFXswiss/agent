"""What the runner reads of a repository's Git data over Git's smart HTTP protocol (ADR-370 addendum of 2026-12-26, "Git
data travels over the Git protocol"): refs, the commit graph and the listings of trees. GitHub does not count these
requests against the REST quota, and what one of them brings answers everything it tells, so nothing is asked twice.

- **Refs** (`tip`, `resolve`): `ls-refs` names the commit of a branch, a tag or `HEAD` now.
- **The commit graph** (`merge_base`, `contains`, `ahead`): the commits alone (`gitwire.COMMITS_ONLY`), with their
  trees, parents and times, in memory by repository (`quota.ResponseCache.graph`). A question the known commits do not
  answer fetches the last `DEPTHS` commits of its heads, then more, then all; it is never answered from a graph that is
  cut where the missing part could change the answer (`_common`), but for `ahead`, where it could only take away a
  commit the answer names besides the compare's, never add one it misses.
- **Commits** (`line`): their authors and messages, for the commits a rebase writes again.
- **Listings** (`listings`, `kept`): the trees of commits (`gitwire.NO_BLOBS`, one commit deep), kept in the form of
  GitHub's recursive listing without the sizes and addresses, which the Git protocol does not name, and under an address
  of their own (`TREES_QUERY`), so a reader that needs a size never gets one of these.

Every object is read under the ID its content has (`gitwire.entries`), so nothing is taken for the object that was asked
for but itself. Nothing is written to the device (KONZEPT E-96), and what is kept goes with the daemon.

`Unavailable` says that the protocol did not answer: GitHub refused it, the answer is not valid, or too large. The
caller then asks over REST as before, whose answer or refusal is the one the session sees.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote

from agent_runner import bulkio
from agent_runner.github import gitobj, gitwire, objects, quota

if TYPE_CHECKING:
    from agent_runner.github.client import GitHubClient

Graph = dict[str, quota.Commit]
"""Commits by their SHA."""


HEADS = "refs/heads/"
DEPTHS = (64, 1024, None)
"""How many commits of each history a question fetches, one after the other while it stays open; None: all."""
LISTING_QUERY = {"recursive": "1"}
"""The query of GitHub's recursive listing of a commit's tree (`merge_base.commit_listing`)."""
TREES_QUERY = {"recursive": "git"}
"""What a listing made here is kept under in place of `LISTING_QUERY`; it is never sent."""
LISTING_ENTRIES = 100_000
"""GitHub's bound of the entries of a recursive tree listing, beyond which it cuts the listing (`truncated`): a longer
one is not made here, so the caller meets GitHub's answer."""
LISTING_PATHS = 32 * 1024 * 1024
"""The most characters all paths of a listing made here have together: a few small trees, nested deep enough, name more
than the memory holds."""
REFS_LIMIT = 4 * 1024 * 1024
"""The most bytes of a listing of refs that are read."""
_HEX = re.compile(r"^[0-9a-f]{4,64}$")


class Unavailable(Exception):
    """The Git protocol did not answer (module docstring)."""


class _Open(Exception):
    """The known commits do not answer the question."""


# -- refs ------------------------------------------------------------------------------------------------------------


async def refs(github: GitHubClient, repo: str, prefixes: Sequence[str]) -> dict[str, gitwire.Ref]:
    """The refs of `repo` whose names start with one of `prefixes`, as they are now; `Unavailable` otherwise. The
    request names an object format before the repository's is known: one of SHA-256 refuses SHA-1 - `git` ends without
    an answer - and is asked again."""
    from agent_runner.github.client import GitHubError, note_kept  # noqa: PLC0415 - the client imports `objects`

    for fmt in (gitobj.SHA1, gitobj.SHA256):
        raw = bytearray()

        def write(chunk: bytes, into: bytearray = raw) -> None:
            into.extend(chunk)
            if len(into) > REFS_LIMIT:
                raise gitwire.WireInvalid("too many refs")

        try:
            with note_kept():
                await github.upload_pack(repo, gitwire.refs_request(prefixes, fmt), write, quick=True)
            return gitwire.parse_refs(bytes(raw))
        except (gitwire.FetchRefused, gitwire.WireInvalid):
            continue
        except (GitHubError, ValueError):
            break
    raise Unavailable


async def tip(github: GitHubClient, repo: str, branch: str) -> str | None:
    """The commit of `branch` now, None when there is no such branch; over REST (`GET /repos/{r}/git/ref/heads/{b}`,
    `GitHubError` as the client raises it) when the Git protocol does not answer."""
    from agent_runner.github import ops  # noqa: PLC0415 - `ops` imports the client, which imports `objects`
    from agent_runner.github.client import GitHubError  # noqa: PLC0415 - as above

    name = HEADS + branch
    try:
        found = (await refs(github, repo, [name])).get(name)
    except Unavailable:
        try:
            answer = await github.request("GET", f"/repos/{repo}/git/ref/heads/{quote(branch, safe='/')}")
        except GitHubError as error:
            if error.kind == "not_found":
                return None
            raise
        return ops.text(ops.obj(ops.obj(answer.data).get("object")).get("sha"), ops.SHA_RE)
    if found is not None:
        github.saw_commit(repo, found.sha)
    return None if found is None else found.sha


async def resolve(github: GitHubClient, repo: str, ref: str) -> str | None:
    """The commit `ref` names - `HEAD`, a branch, a tag, or the full SHA of a commit GitHub serves - or None when only
    GitHub can say: a short SHA, a name of a branch and of a tag, a name that is neither, no answer."""
    if gitobj.OID_RE.fullmatch(ref):
        return ref if await _commit(github, repo, ref) is not None else None
    if _HEX.fullmatch(ref):
        return None
    names = [ref] if ref == "HEAD" else [f"{HEADS}{ref}", f"refs/tags/{ref}", f"refs/{ref}", ref]
    try:
        listed = await refs(github, repo, names)
    except Unavailable:
        return None
    found = [listed[name] for name in names if name in listed]
    if len(found) != 1:
        return None
    sha = found[0].peeled or found[0].sha
    if (
        f"{HEADS}{ref}" in listed or await _commit(github, repo, sha) is not None
    ):  # a tag may name another object than a commit
        github.saw_commit(repo, sha)
        return sha
    return None


async def _commit(github: GitHubClient, repo: str, sha: str) -> quota.Commit | None:
    """The commit `sha` of `repo`; None when GitHub does not serve that object or it is no commit."""
    known = github.cache.graph(repo)
    if sha not in known:
        await _learn(github, repo, known, [sha], depth=1)
    return known.get(sha)


async def root(github: GitHubClient, repo: str, ref: str) -> str:
    """The tree of the commit `ref` names (`resolve`); `Unavailable` when only GitHub can say."""
    sha = await resolve(github, repo, ref)
    commit = None if sha is None else await _commit(github, repo, sha)
    if commit is None:
        raise Unavailable
    return commit.tree


# -- the commit graph ------------------------------------------------------------------------------------------------

_COMMIT_RE = re.compile(
    rf"^tree (?P<tree>{gitobj.OID})\n(?P<parents>(?:parent {gitobj.OID}\n)*)author [^\n]*\n"
    r"committer [^\n]* (?P<time>-?\d+) [+-]\d{4}(?:\n|$)"
)


def commit_of(content: bytes) -> quota.Commit | None:
    """The tree, the parents and the committer's time of a commit object; None for one of another form."""
    found = _COMMIT_RE.match(content.decode("utf-8", "replace"))
    if found is None:
        return None
    parents = tuple(line.removeprefix("parent ") for line in found["parents"].splitlines())
    return quota.Commit(found["tree"], parents, int(found["time"]))


def _commits(pack: bytes, fmt: str) -> Graph:
    entries = gitwire.entries(memoryview(pack), fmt, limit=objects.CONTENT_LIMIT)
    found = {sha: commit_of(content) for sha, kind, content in entries if kind == "commit"}
    return {sha: commit for sha, commit in found.items() if commit is not None}


async def _learn(
    github: GitHubClient,
    repo: str,
    known: Graph,
    wants: Iterable[str],
    *,
    depth: int | None,
    source: str | None = None,
) -> bool:
    """Add the last `depth` commits of the histories of `wants` to `known`, the graph of `repo`; whether GitHub answered
    (`objects.received`, also for `source`)."""
    named = sorted(set(wants))
    raw = await objects.received(github, repo, named, filtered=gitwire.COMMITS_ONLY, depth=depth, source=source)
    if raw is None:
        return False
    try:
        known.update(await bulkio.run(_commits, raw, gitobj.object_format(named[0])))
    except gitwire.WireInvalid:
        return False
    learned(github, repo, {})
    return True


def learned(github: GitHubClient, repo: str, commits: Graph) -> None:
    """Add `commits` to the graph of `repo`, within the bound of all graphs."""
    github.cache.graph(repo).update(commits)
    github.cache.trim_graph(repo)


async def _asked[T](
    github: GitHubClient, repo: str, heads: Mapping[str, Sequence[str]], question: Callable[[Graph], T]
) -> T:
    """The answer of `question` from the commit graph of `repo`, fetched as far as it needs it (module docstring):
    `heads` names the commits whose histories tell it, by the repository that serves them - `repo`, or one of its fork
    network. `Unavailable` when GitHub does not give it."""
    known = github.cache.graph(repo)
    # each question gets a copy: another operation adds commits to the shared graph while the worker thread reads it,
    # and one that comes between its walk and its look for what is missing would hide that the walk was cut there
    for depth in DEPTHS:
        try:
            return await bulkio.run(question, dict(known))
        except _Open:
            if not all(
                [
                    await _learn(github, repo, known, wants, depth=depth, source=source)
                    for source, wants in heads.items()
                ]
            ):
                break
    try:
        return await bulkio.run(question, dict(known))
    except _Open:
        raise Unavailable from None


def _reached(known: Mapping[str, quota.Commit], head: str) -> set[str]:
    """`head` and every known commit its history reaches."""
    seen: set[str] = set()
    todo = [head]
    while todo:
        sha = todo.pop()
        if sha not in seen and sha in known:
            seen.add(sha)
            todo.extend(known[sha].parents)
    return seen


def _common(known: Mapping[str, quota.Commit], one: str, other: str) -> str | None:
    """The best common ancestor of two commits, None for unrelated histories; `_Open` while a commit that is not known
    could change that. A common ancestor's history is common as well, so only the parents of the commits of one side
    matter for whether there is another one, and a common ancestor is the best when it is no parent of another. Of
    several best ones the newest by its committer's time counts."""
    if one not in known or other not in known:
        raise _Open
    ours, theirs = _reached(known, one), _reached(known, other)
    common = ours & theirs
    below = {parent for sha in common for parent in known[sha].parents}
    if any(parent not in known and parent not in below for sha in ours ^ theirs for parent in known[sha].parents):
        raise _Open
    best = common - below
    if len(best) > 1 and not below <= known.keys():  # one of them may be an ancestor of another through what is missing
        raise _Open
    return max(best, key=lambda sha: (known[sha].time, sha), default=None)


async def merge_base(github: GitHubClient, repo: str, one: str, other: str, *, source: str | None = None) -> str | None:
    """The merge base of two commits of `repo` (`_common`), None when they have no common history; `Unavailable` when
    the Git protocol does not tell. `source`: the repository of the fork network that serves `one`."""
    heads = {repo: [one, other]} if source is None or source == repo else {source: [one], repo: [other]}
    return await _asked(github, repo, heads, lambda known: _common(known, one, other))


async def contains(github: GitHubClient, repo: str, head: str, commit: str) -> bool:
    """Whether `commit` is `head` or an ancestor of it; `Unavailable` when the Git protocol does not tell."""

    def question(known: Graph) -> bool:
        reached = _reached(known, head)
        if commit in reached:
            return True
        if head not in known or any(parent not in known for sha in reached for parent in known[sha].parents):
            raise _Open
        return False

    return await _asked(github, repo, {repo: [head]}, question)


async def ahead(github: GitHubClient, repo: str, head: str, base: str) -> dict[str, tuple[str, ...]]:
    """The commits `head` reaches over all parents that `base` does not, each with its parents - what GitHub's compare
    `base...head` lists (`push.boundaries`, ADR-695 addendum of 2026-12-29); `Unavailable` when the Git protocol does
    not tell. Complete or nothing: the answer stands only when both commits and every parent of every commit it names
    are known, so no commit ahead of `base` is ever missing; while one is not, the graph is fetched deeper. A commit the
    known graph cannot place below `base` (its way there lies in history not fetched) counts as ahead: the answer may
    name more than the compare, never fewer."""

    def question(known: Graph) -> dict[str, tuple[str, ...]]:
        if head not in known or base not in known:
            raise _Open
        found = {sha: known[sha].parents for sha in _reached(known, head) - _reached(known, base)}
        if any(parent not in known for parents in found.values() for parent in parents):
            raise _Open
        return found

    return await _asked(github, repo, {repo: [head, base]}, question)


@dataclass(frozen=True)
class Told:
    """What a commit object says besides the graph: its author with the time, and its message without the line ends at
    its end, the form `rebase` gives a message of the REST API as well."""

    commit: quota.Commit
    author: tuple[str, str, int]
    message: str


_AUTHOR_RE = re.compile(r"^author (?P<name>[^<\n]*) <(?P<email>[^>\n]*)> (?P<time>-?\d+) [+-]\d{4}$", re.MULTILINE)


def told_of(content: bytes) -> Told | None:
    """A commit object as `Told`; None for one of another form or in another text encoding than UTF-8."""
    head, _, message = content.partition(b"\n\n")
    commit = commit_of(content)
    try:
        author = _AUTHOR_RE.search(head.decode("utf-8"))
        text = message.decode("utf-8")
    except ValueError:
        return None
    if commit is None or author is None or b"\nencoding " in head:
        return None
    return Told(commit, (author["name"], author["email"], int(author["time"])), text.rstrip("\n"))


async def line(github: GitHubClient, repo: str, head: str, number: int) -> dict[str, Told]:
    """The last `number` commits of the history of `head` by their SHA; `Unavailable` when the Git protocol does not
    give them."""
    raw = await objects.received(github, repo, [head], filtered=gitwire.COMMITS_ONLY, depth=number)
    if raw is None:
        raise Unavailable
    try:
        return await bulkio.run(_told, raw, gitobj.object_format(head))
    except gitwire.WireInvalid:
        raise Unavailable from None


def _told(pack: bytes, fmt: str) -> dict[str, Told]:
    entries = gitwire.entries(memoryview(pack), fmt, limit=objects.CONTENT_LIMIT)
    found = {sha: told_of(content) for sha, kind, content in entries if kind == "commit"}
    return {sha: told for sha, told in found.items() if told is not None}


# -- listings --------------------------------------------------------------------------------------------------------


def listing_path(repo: str, commit: str) -> str:
    """The address of a commit's recursive listing (with `LISTING_QUERY`)."""
    return f"/repos/{repo}/git/trees/{commit}"


def _walk(trees: Mapping[str, bytes], root: str, fmt: str) -> list[dict[str, str]]:
    """The entries of a recursive listing of the tree `root`, every tree before its entries; `KeyError` for a tree that
    did not come, `ValueError` for one of another form or a listing beyond `LISTING_ENTRIES` or `LISTING_PATHS`."""
    found: list[dict[str, str]] = []
    length = 0
    todo = [("", iter(gitobj.tree_entries(trees[root], fmt)))]
    while todo:
        prefix, entries = todo[-1]
        entry = next(entries, None)
        if entry is None:
            todo.pop()
            continue
        mode, name, sha = entry
        listed = gitobj.LISTED_TREE_MODE if mode == gitobj.TREE_MODE else mode
        found.append({"path": prefix + name, "mode": listed, "type": gitobj.listed_type(mode), "sha": sha})
        length += len(prefix) + len(name)
        if len(found) > LISTING_ENTRIES or length > LISTING_PATHS:
            raise ValueError("too many entries")
        if mode == gitobj.TREE_MODE:
            todo.append((f"{prefix}{name}/", iter(gitobj.tree_entries(trees[sha], fmt))))
    return found


def listing_body(commit: str, items: Sequence[Mapping[str, str]]) -> bytes:
    """The whole listing `items` of `commit` as it is kept (`keep_listing`)."""
    body = {"sha": commit, "tree": items, "truncated": False}
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


async def kept(github: GitHubClient, repo: str, commit: str) -> bytes | None:
    """The recursive listing of `commit` this client keeps, made here or GitHub's, without a request; None without
    one."""
    found = await github.kept(listing_path(repo, commit), TREES_QUERY)
    return await github.kept(listing_path(repo, commit), LISTING_QUERY) if found is None else found


async def keep_listing(github: GitHubClient, repo: str, commit: str, body: bytes) -> None:
    """Keep a listing made here (`listing_body`) for `kept`."""
    await github.keep(listing_path(repo, commit), TREES_QUERY, body)


def _holds(github: GitHubClient, repo: str, commit: str) -> bool:
    return any(github.holds(listing_path(repo, commit), query) for query in (TREES_QUERY, LISTING_QUERY))


def _unpacked(pack: bytes, fmt: str) -> tuple[Graph, dict[str, bytes]]:
    """The commits and the contents of the trees of a pack, by ID."""
    commits: Graph = {}
    trees = {gitobj.EMPTY_TREES[fmt]: b""}
    for sha, kind, content in gitwire.entries(memoryview(pack), fmt, limit=objects.CONTENT_LIMIT):
        _take(commits, trees, sha, kind, content)
    return commits, trees


def _listed(commits: Graph, trees: Mapping[str, bytes], sha: str) -> bytes | None:
    """The listing of the commit `sha` as it is kept (`listing_body`); None when its trees did not all come."""
    try:
        return listing_body(sha, _walk(trees, commits[sha].tree, gitobj.object_format(sha)))
    except (KeyError, ValueError):
        return None


def _take(commits: Graph, trees: dict[str, bytes], sha: str, kind: str, content: bytes) -> None:
    if kind == "tree":
        trees[sha] = content
    elif kind == "commit" and (commit := commit_of(content)) is not None:
        commits[sha] = commit


def laid_out(pack: memoryview, commit: str, *, limit: int) -> tuple[quota.Commit, list[dict[str, str]]]:
    """The commit `commit` and the entries of its recursive listing (`_walk`) from a pack that holds its trees; read
    up to the first blob when they come before the blobs, as `git` sends them. `gitwire.WireInvalid` when they are not
    all there."""
    fmt = gitobj.object_format(commit)
    commits: Graph = {}
    trees = {gitobj.EMPTY_TREES[fmt]: b""}
    tried = False
    for sha, kind, content in gitwire.entries(pack, fmt, limit=limit):
        if kind == "blob" and not tried:
            tried = True
            with suppress(KeyError, ValueError):
                return commits[commit], _walk(trees, commits[commit].tree, fmt)
        _take(commits, trees, sha, kind, content)
    try:
        return commits[commit], _walk(trees, commits[commit].tree, fmt)
    except (KeyError, ValueError):
        raise gitwire.WireInvalid("the trees of the commit are not in the pack") from None


async def listings(github: GitHubClient, repo: str, commits: Iterable[str], *, source: str | None = None) -> None:
    """Keep the recursive listings of `commits` this client does not keep yet, all of them with one fetch of their trees
    (module docstring; from `source`, the repository of the fork network that serves them, when it is not `repo`). What
    it does not bring stays for the caller's request; nothing is raised."""
    missing = sorted({sha for sha in commits if not _holds(github, repo, sha)})
    if not missing or len({len(sha) for sha in missing}) != 1:
        return
    raw = await objects.received(github, repo, missing, filtered=gitwire.NO_BLOBS, depth=1, source=source)
    if raw is None:
        return
    try:
        graph, trees = await bulkio.run(_unpacked, raw, gitobj.object_format(missing[0]))
    except gitwire.WireInvalid:
        return
    learned(github, repo, graph)
    for sha in missing:  # one after the other: the listings of a long line of commits are large, their trees are shared
        body = await bulkio.run(_listed, graph, trees, sha)
        if body is not None:
            await keep_listing(github, repo, sha, body)
