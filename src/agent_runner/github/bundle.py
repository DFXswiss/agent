"""`github.bundle` (HOT-58, 05-runner.md section 12.1, 03-api.md section 9): the commits of a repository as one Git
bundle in the session workspace, so a session gets a real Git repository in its work VM - head and base commit with
their history, a clean working tree, the file modes of the commit - also for a private repository, while the
credential never leaves the runner.

`github.checkout` gives a file tree without `.git` (the guest refuses `.git` paths, ATK-40), with the commit's execute
bits since HOT-62 but no Git repository;
no VM of the session has a credential and none must get one; but `agent a38 run`, which runs in the test VM of
`test.run`, needs a clean Git checkout of the head that contains the base commit (`docs/a38.md`). A bundle is one
regular file: it crosses the guest import and the mirror into a VM like any other file, and `git clone` there makes
the repository from it.

Pre-check: `GET /repos/{r}` (access; the default branch when `ref` is absent), then `ref` and the optional `base` are
resolved with `GET /repos/{r}/commits/{ref}` (`404`/`422` -> `not_found`), a full SHA GitHub named as a commit of
the repository before without a request (`objects.commit_sha`); a base of another object format than the
head (40 against 64 hex digits) is an invalid answer (`upstream_error`). The resolved SHAs are the executor's.

Executor: one fetch over Git's smart HTTP protocol, version 2, with the token of the resolved identity
(`GitHubClient.upload_pack`: to the configured web host only, never redirected): every object reachable from the head
and the base (`gitwire.fetch_request`). GitHub serves every commit reachable from a ref of the repository, the heads of
its pull requests included - so the head of a pull request from a fork, whatever the fork's name (HOT-56), comes from
the target repository itself. The answer is written to the scratch directory (the raw answer at most `LIMIT`,
`size_exceeded`), read as untrusted (`gitwire.Answer`: framing, pack header and checksum; an `ERR` of GitHub is
`not_found`, anything malformed `upstream_error`) and written as a bundle (v2 for a SHA-1 repository, v3 with
`@object-format=sha256` for a SHA-256 repository, `gitwire.bundle_header`) with the refs `refs/heads/head` (and
`refs/heads/base` when the base is another commit) and `HEAD`. A plain tar with that one file is imported into
`bundles/<owner>/<name>` with `replace=true` (lower case as `github.checkout`; the guest checks it again). Nothing of
the repository runs on the runner and the runner parses no object of GitHub's answer: `git clone` in the work
VM indexes the pack and checks every object id. The protected names a checkout leaves out
(`tarsafe.PROTECTED_SEGMENTS`) stay inside the packed bundle: the session's workspace never holds them as files, and
`workvm_sync` from the VM leaves them out.

Where the hub answered a ticket, the same fetch asks the Git mirror of the local network first (`gitmirror`, ADR-4717).
Its pack becomes a bundle only after the runner read every object of it and found everything the head and the base reach
(`gitwhole`); whatever is wrong with it leads to the fetch from GitHub above.

Result `{repo, head_sha, base_sha?, path, objects, bytes, source, mirror_fallback?}`: `path` is the bundle file in the
workspace, the last two say where the commits were read (`gitmirror.Reads.result`).
"""

from __future__ import annotations

import tarfile
from pathlib import Path
from typing import Any

from agent_runner import bulkio, sealfile
from agent_runner.github import (
    access,
    archives,
    checkout,
    gitmirror,
    gitobj,
    gitwhole,
    gitwire,
    objects,
    ops,
    snapshot,
    tarsafe,
)
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.operations.rules import branch_valid

LIMIT = archives.ARCHIVE_LIMIT
FILE = "git.bundle"
TOO_LARGE = "GitHub's answer for the repository is larger than 512 MiB."
NOT_SERVED = "GitHub does not serve this commit from the repository."
INVALID = "GitHub's answer was not a valid pack."
HEAD_REF = "refs/heads/head"
BASE_REF = "refs/heads/base"


def directory(repo: str) -> str:
    """The workspace directory of a repository's bundle: `bundles/<owner>/<name>` in lower case."""
    return f"bundles/{repo.lower()}"


async def _resolve(github: GitHubClient, repo: str, ref: str) -> str:
    try:
        return await objects.commit_sha(github, repo, ref)
    except GitHubError as error:
        if error.kind in ("not_found", "unprocessable"):
            raise CheckFailed("not_found", message="The ref does not exist in the repository.") from None
        raise


async def check(request: PrecheckRequest) -> PrecheckResult:
    repo = str(request.params["repo"])
    async with access.client(request) as github:
        info = await access.repository(github, repo)
        ref = request.params.get("ref")
        if ref is None:
            ref = info.get("default_branch")
            if not branch_valid(ref):
                raise ops.invalid()
        data: dict[str, Any] = {"head_sha": await _resolve(github, repo, str(ref))}
        base = request.params.get("base")
        if base is not None:
            data["base_sha"] = await _resolve(github, repo, str(base))
            # one repository has one object format: a base of another format is GitHub's fault (`upstream_error`)
            if gitobj.object_format(data["base_sha"]) != gitobj.object_format(data["head_sha"]):
                raise ops.invalid()
    return PrecheckResult(data=data)


def refs(head: str, base: str | None) -> list[tuple[str, str]]:
    """The refs the bundle names (module docstring)."""
    named = [(head, HEAD_REF)]
    if base is not None and base != head:
        named.append((base, BASE_REF))
    return [*named, (head, "HEAD")]


def build(answer: Path, named: list[tuple[str, str]], target: Path) -> tuple[int, int]:
    """The bundle of the fetch `answer` as a plain tar with the one member `FILE` at `target`; the number of objects
    and the bundle's size. `gitwire.WireInvalid` / `FetchRefused` for an answer that is not a valid pack."""
    bundle = target.with_suffix(".bundle")
    with sealfile.open_write(bundle) as out:
        out.write(gitwire.bundle_header(named))
        with sealfile.open_read(answer) as source:
            number = gitwire.unframed(source, out, gitobj.object_format(named[0][0]))
    answer.unlink()  # at most two copies in the scratch directory at a time
    size = sealfile.plain_size(bundle)
    with (
        sealfile.open_read(bundle) as source,
        sealfile.open_write(target) as out,
        tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as archive,
    ):
        archive.addfile(tarsafe.member_info(FILE, "file", size), source)
    bundle.unlink()
    return number, size


def build_checked(answer: Path, wants: list[str], named: list[tuple[str, str]], target: Path) -> tuple[int, int]:
    """`build` of the Git mirror's `answer`, once its pack is whole for `wants` (`gitwhole`, module docstring).
    `answer` lies among the plain files of the operation: the check reads the pack where it lies. Without a free place
    for the check the mirror counts as `busy`, and GitHub is read."""
    packed = answer.with_suffix(".pack")
    try:
        with answer.open("rb") as raw, packed.open("wb") as whole:
            gitwire.unframed(raw, whole, gitobj.object_format(wants[0]))
        gitwhole.check_apart(packed, wants)
    except gitwhole.ChecksBusy:
        raise gitmirror.MirrorFailed("busy", "verification") from None
    finally:
        packed.unlink(missing_ok=True)
    return build(answer, named, target)


async def _built(
    github: GitHubClient, repo: str, named: list[tuple[str, str]], scratch: Path, mirror: gitmirror.Reads
) -> tuple[int, int]:
    """The bundle's tar `import.tar` in `scratch` (`build`), of the Git mirror's answer or else of GitHub's."""
    wants, target = [sha for sha, name in named if name != "HEAD"], scratch / "import.tar"
    body = gitwire.fetch_request(wants)
    mirrored = snapshot.repository(scratch) / "answer"
    found = await mirror.read(repo, body, mirrored, lambda: build_checked(mirrored, wants, named, target), limit=LIMIT)
    if found is not None:
        return found
    # no slot: the fetch streams, the build runs in the `bulkio` pool (review of HOT-43: nothing waits for a fixed
    # number of heavy parts)
    answer = scratch / "answer"
    async with bulkio.FileSink(answer) as sink:
        bounded = snapshot.BoundedSink(sink, LIMIT)
        await github.upload_pack(repo, body, bounded.write)
    return await bulkio.run(build, answer, named, target)


async def bundle(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    repo = str(ctx.params["repo"])
    head = ops.text(ctx.data.get("head_sha"), ops.SHA_RE)
    found = ctx.data.get("base_sha")
    base = None if found is None else ops.text(found, ops.SHA_RE)
    mirror = gitmirror.reads(ctx, github)
    await bulkio.run(snapshot.sweep, ctx.context)
    scratch = await bulkio.run(snapshot.fresh, ctx.context, ctx.operation.id, ctx.session.task_id)
    try:
        objects, size = await _built(github, repo, refs(head, base), scratch, mirror)
        await checkout.import_tar(ctx, directory(repo), scratch / "import.tar")
    except snapshot.TooLarge:
        raise OperationFailed("size_exceeded", message=TOO_LARGE) from None
    except gitwire.FetchRefused:
        raise OperationFailed("not_found", message=NOT_SERVED) from None
    except gitwire.WireInvalid:
        raise OperationFailed("upstream_error", message=INVALID) from None
    finally:
        await bulkio.run(snapshot.remove, ctx.context, ctx.operation.id)
    ctx.env.log(f"runner.github bundle operation_id={ctx.operation.id} objects={objects} bytes={size}")
    result: dict[str, Any] = {"repo": repo, "head_sha": head}
    if base is not None:
        result["base_sha"] = base
    return {**result, "path": f"{directory(repo)}/{FILE}", "objects": objects, "bytes": size, **mirror.result()}


execute = ops.executor(bundle)
