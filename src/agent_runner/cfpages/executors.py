"""Executors of `cloudflare.pages_deploy` and `cloudflare.pages_rollback` (ADR-524 sections 4 to 6; 05-runner.md
section 12.4; `<area>/executors.py:EXECUTORS`).

The device deploys itself - the token never reaches a session or a VM: the task owner's released token
(`access.token_for`, checked again here) opens on the device for this one operation.

**Deploy**: the runner packs `dir` (and `functions`) of the session's work VM (`WorkVms.pack_into`), checks the files
(`files.plan`: complete, no wrangler configuration, limits; `digest` when the session named one), reads the project
(its production branch and the current production deployment, `previous_deployment_id`: the way back), uploads the
assets Cloudflare does not hold yet, creates the deployment with branch, commit hash and commit message, waits until
Cloudflare has deployed it and runs the smoke test against the real address: a production deployment at the project's
first custom domain (else `<subdomain>`), a preview at its branch alias (else its own URL). The probe is `smoke_path`
when the session names a deployed file, else the first file (sorted, no HTML, at most `client.PROBE_LIMIT` bytes and a
path of at most `PROBE_PATH_MAX` characters) that Cloudflare did not hold before - a file only this deployment serves;
without one only `/` is checked. A failed smoke test does not
fail the operation: the deployment exists, the answer says so and names the way back.

**Rollback**: `POST .../deployments/{id}/rollback` - production serves that earlier deployment again; the smoke test
checks `/` at the real address.

Failures reach the session in plain words (E-05): files that cannot be deployed (also a directory whose pack is
larger than `manager.SYNC_LIMIT`) and Cloudflare's `400` are `params_invalid`, a directory the VM cannot pack
`not_found`; an unknown project or deployment `not_found`; a refused token (`401`, `403`) `upstream_error` naming
the token's scope - but a refused upload JWT (the asset requests; the client asks for a new one once first) is
retryable and names the upload token; a `5xx` or no answer is retryable (`upstream_error`, `timeout`) only before
the create (or rollback) request left the device, a `429` and a connection that was never made while no deployment
exists; a lost answer after it - also a successful answer without a readable deployment - says to check the project's
deployments first, as a retry could deploy twice (a runner stop during the operation: `pipeline.INTERRUPTED_ACTIONS`).
A deployment that failed
names the production deployment that still serves; one that did not finish in time says it may still go live and
names the way back. A message passes only as printable ASCII, bounded, without the token or the account ID (the
client removes the upload JWT from its own refusals; `credentials.released.scrubbed`).

**Audit**: every attempt that passed the access check writes `cloudflare.pages` through the outbox (target the token's
record), also one that ends on an error of no handled kind (`unexpected`): the operation, the owner, `kind`
(`deploy`, `rollback`), project, commit hash, deployment ID, the previous production deployment, the digest of the
files, the smoke test and the outcome - never the token or account (and not the branch: the audit chain takes no free
text, the commit names the build).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from agent_runner import bulkio
from agent_runner.cfpages import access, client, files
from agent_runner.credentials import released
from agent_runner.errors import RunnerError
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed
from agent_runner.workvm import sync
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import NOT_ENABLED, SYNC_LIMIT, WorkVms, volume_failure
from agent_runner.workvm.service import workvms_for

MAX_MESSAGE = 600
BUSY = "Cloudflare is not available right now; try again later."
SLOW = "Cloudflare did not answer in time; try again later."
BROKEN = "Cloudflare answered with something that is no Pages answer."
UNEXPECTED = "The device stopped the operation on an unexpected error ({kind})."
ROLLED_BACK = "Cloudflare carried out the rollback: production serves {deployment}; check the project's address."
TOKEN = (
    "Cloudflare refused the task owner's token; it needs the permission Cloudflare Pages: Edit of the account. The"
    " owner stores a new one with agent-platform credentials set-cloudflare-pages."
)
NO_VM = (
    "The session has no running work VM with the files. Build the app in the work VM (workvm_exec), then request the"
    " deployment again."
)
UPLOAD_TOKEN = "Cloudflare refused the upload token of the assets also after asking for a new one; try again later."
NO_DIR = (
    "The work VM could not pack {path}: name a directory below /workspace that exists and holds at most {mib} MiB"
    " in at most {entries} entries."
)
TOO_LARGE = (
    "The directory {path} in the work VM holds more than {mib} MiB or {entries} entries, the most a deployment takes"
    " from the VM; deploy a smaller build output (without source maps or build caches)."
)
AFTER = " The deployment {deployment} was created; check it before deploying again."
UNANSWERED = (
    "Cloudflare did not answer the request to {action}; it may have been carried out. Check the project's deployments"
    " before you {action} again."
)
CONNECT_FAILURES = (httpx.ConnectError, httpx.ConnectTimeout)
"""Errors that leave no request at Cloudflare: the connection was never made."""
CHANGED = "A file of the work VM changed on the device during the upload: {said} Nothing was deployed."
FAILED = (
    "Cloudflare could not deploy {deployment} (stage {stage} failed); production still serves {previous}. Fix the build"
    " and deploy again."
)
UNFINISHED = (
    "Cloudflare had not finished the deployment {deployment} after {seconds} s (stage {stage}, {status}); it may still"
    " go live. Check it, and roll back to {previous} with cloudflare.pages_rollback if it should not."
)
ASSET_STAGES = frozenset({"check_missing", "upload", "upsert"})
"""The requests made with the upload JWT, not with the owner's token."""
PROBE_PATH_MAX = 1024
"""The longest probe path the answer names: `maxLength` of `cloudflare_smoke.probe` (`contracts/ops/objects.json`), as
`smoke_path` (`operations.checks._vm_dir`)."""
NO_ADDRESS = client.Smoke(None, False, None, 0, None, None)
"""The smoke test when Cloudflare named no address at all."""


def _message(text: str | None, secrets: tuple[str, ...]) -> str:
    return released.scrubbed(text, secrets, MAX_MESSAGE)


def failure(  # noqa: PLR0911 - one return per kind of refusal
    refused: client.Refused,
    secrets: tuple[str, ...],
    *,
    created: str | None = None,
    sent: str | None = None,
) -> OperationFailed:
    """The failure of a refusal (module docstring); `created` names a deployment that exists already, `sent` the
    action whose request left the device (`deploy`, `roll back`) - a `5xx` or a successful answer without a readable
    deployment then may hide an action Cloudflare carried out, so nothing is retried; a `429` was not carried out."""
    said = _message(refused.message, secrets)
    after = AFTER.format(deployment=created) if created else ""
    if sent and not created and refused.status < 400:
        return OperationFailed("upstream_error", message=UNANSWERED.format(action=sent))
    if refused.status == 429:
        return OperationFailed("upstream_error", retryable=created is None, message=BUSY + after)
    if refused.status >= 500:
        if sent and not created:
            return OperationFailed("upstream_error", message=UNANSWERED.format(action=sent))
        return OperationFailed("upstream_error", retryable=created is None, message=BUSY + after)
    if refused.status in (401, 403) and refused.stage in ASSET_STAGES:
        return OperationFailed("upstream_error", retryable=True, message=UPLOAD_TOKEN)
    if refused.status in (401, 403):
        return OperationFailed("upstream_error", message=TOKEN + after)
    if refused.status == 404 and refused.stage in ("project", "upload_token"):
        return OperationFailed("not_found", message="Cloudflare knows no such Pages project in the owner's account.")
    if refused.status == 404 and refused.stage == "rollback":
        return OperationFailed("not_found", message="Cloudflare knows no such deployment of the project.")
    if refused.status == 400:
        text = f"Cloudflare refused it: {said.rstrip('.')}." if said else "Cloudflare refused it."
        return OperationFailed("params_invalid", message=text + after)
    return OperationFailed("upstream_error", message=BROKEN + after)


def _address(project: client.Project, deployment: client.Deployment, production: bool) -> str | None:
    """The real address of the smoke test (module docstring)."""
    if production:
        custom = [domain for domain in project.domains if not domain.endswith(".pages.dev")]
        if custom:
            return f"https://{custom[0]}"
        if project.subdomain:
            return f"https://{project.subdomain}"
    elif deployment.aliases:
        return deployment.aliases[0]
    return deployment.url


def lost(error: httpx.HTTPError, *, created: str | None = None, sent: str | None = None) -> OperationFailed:
    """The failure of a request without an answer: retryable only while nothing can have changed at Cloudflare -
    before the request of `sent` left the device, or when its connection was never made; `created` names a
    deployment that exists already."""
    unanswered = sent is not None and not isinstance(error, CONNECT_FAILURES)
    code = "timeout" if isinstance(error, httpx.TimeoutException) else "upstream_error"
    if created:
        return OperationFailed(code, message=(SLOW if code == "timeout" else BUSY) + AFTER.format(deployment=created))
    if unanswered:
        return OperationFailed(code, message=UNANSWERED.format(action=sent))
    return OperationFailed(code, retryable=True, message=SLOW if code == "timeout" else BUSY)


def unexpected(
    error: Exception, *, created: str | None = None, sent: str | None = None, served: str | None = None
) -> OperationFailed:
    """The failure of any other error after the access check, so the audit row is still written (ADR-524 section 6):
    never retried; it names the error's kind, never its text (which may hold a secret), and, like `lost`, the
    deployment that exists (`created`), the one production serves after a rollback Cloudflare answered (`served`) or
    the advice to check the deployments once the request left the device (`sent`)."""
    said = UNEXPECTED.format(kind=type(error).__name__)
    if served:
        return OperationFailed("upstream_error", message=f"{said} {ROLLED_BACK.format(deployment=served)}")
    if created:
        return OperationFailed("upstream_error", message=said + AFTER.format(deployment=created))
    if sent:
        return OperationFailed("upstream_error", message=f"{said} {UNANSWERED.format(action=sent)}")
    return OperationFailed("upstream_error", message=said)


def _named_probe(plan: files.Plan, smoke_path: str | None) -> files.Asset | None:
    """The deployed file the session names as the probe, checked before anything is uploaded."""
    if smoke_path is None:
        return None
    asset = {asset.path: asset for asset in plan.assets}.get(smoke_path)
    if asset is None:
        raise OperationFailed("params_invalid", message=f"smoke_path {smoke_path} is no deployed file of dir.")
    if asset.size > client.PROBE_LIMIT:
        raise OperationFailed(
            "params_invalid", message=f"smoke_path {smoke_path} has {asset.size} bytes; the smoke test reads 5 MiB."
        )
    return asset


def _probe(plan: files.Plan, missing: set[str], named: files.Asset | None) -> tuple[str, str] | None:
    """The probe of the smoke test (module docstring); a file whose path the answer cannot name (`smoke.probe`, at
    most `PROBE_PATH_MAX` characters) is never chosen."""
    if named is not None:
        return named.path, named.sha256
    for asset in plan.assets:
        if (
            asset.key in missing
            and asset.size <= client.PROBE_LIMIT
            and len(asset.path) <= PROBE_PATH_MAX
            and files.extension(asset.path).lower() not in ("html", "htm")
        ):
            return asset.path, asset.sha256
    return None


async def _audit(ctx: OperationContext, token: access.Token, detail: dict[str, Any], outcome: str) -> None:
    op, env = ctx.operation, ctx.env
    row = {
        "action": "cloudflare.pages",
        "result": "ok" if outcome == "ok" else "failed",
        "task_id": op.task_id,
        "session_id": op.session_id,
        "target_kind": "credential",
        "target_id": token.record_id,
        "detail": {"operation_id": op.id, "owner_id": token.owner_id, **detail, "result": outcome},
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", row)


async def _token(ctx: OperationContext) -> access.Token:
    try:
        return await access.token_for(ctx.context, ctx.operation, ctx.session, str(ctx.params["project"]))
    except CheckFailed as refused:
        raise OperationFailed(
            refused.code, retryable=refused.code == "hub_unreachable", message=refused.message
        ) from None


async def _pack(
    ctx: OperationContext, workvms: WorkVms, scratch: Path, name: str, *, of: str | None = None
) -> tuple[Path | None, str | None]:
    """The pack of the directory the parameter `name` names and the VM it came from, None for both without one. `of`:
    the VM of the deployment's other directory; another VM is refused, since its files are another build."""
    path = ctx.params.get(name)
    if path is None:
        return None, None
    out = scratch / f"{name}.tar"
    try:
        packed = await workvms.pack_into(ctx.session, str(path), out, of=of)
    except WorkVmError as error:
        if error.code == "workvm_not_running":
            raise OperationFailed("workvm_unavailable", message=NO_VM) from None
        if error.code == "workvm_volume_failed":  # the task volume did not open (ADR-776 section 4): nothing packed
            raise volume_failure(error) from None
        bounds = {"path": path, "mib": SYNC_LIMIT // (1024 * 1024), "entries": sync.MAX_ENTRIES}
        if error.code == sync.TOO_LARGE:
            raise OperationFailed("params_invalid", message=TOO_LARGE.format(**bounds)) from None
        # a helper of an older work image (`jobs.HELPER_VERSION` 2) answers a directory too large like a missing one
        raise OperationFailed("not_found", message=NO_DIR.format(**bounds)) from None
    return out, packed


async def _plan(ctx: OperationContext, workvms: WorkVms, scratch: Path) -> files.Plan:
    dir_tar, built_in = await _pack(ctx, workvms, scratch, "dir")
    assert dir_tar is not None  # `dir` is required
    functions_tar, _ = await _pack(ctx, workvms, scratch, "functions", of=built_in)
    try:
        found = await bulkio.run(files.plan, dir_tar, functions_tar)
    except files.Refused as refused:
        raise OperationFailed("params_invalid", message=refused.message) from None
    except RunnerError:
        raise OperationFailed("upstream_error", message="The work VM answered with a pack that is not valid.") from None
    wanted = ctx.params.get("digest")
    if wanted is not None and wanted != found.digest:
        raise OperationFailed(
            "params_invalid", message=f"The files in the work VM have the digest {found.digest}, not {wanted}."
        )
    return found


async def _upload(api: client.Api, plan: files.Plan, project: str) -> set[str]:
    """Upload what Cloudflare does not hold (module docstring of `client`); the keys that were missing. The client
    renews the upload JWT itself when it expires."""
    keys = sorted({asset.key for asset in plan.assets})
    if not keys:
        return set()
    missing = await api.missing(project, keys)
    first = {asset.key: asset for asset in reversed(plan.assets)}
    wanted = [(key, first[key].size) for key in keys if key in missing]
    for bucket in client.buckets(wanted):
        uploads = [
            client.Upload(key, first[key].content_type, await bulkio.run(files.read_asset, plan, first[key]))
            for key in bucket
        ]
        await api.upload(project, uploads)
    await api.upsert(project, keys)
    return missing


def _refuse_unsettled(deployment: client.Deployment, previous: str | None) -> None:
    """`OperationFailed` for a deployment whose stage `deploy` did not succeed: failed (production unchanged), or not
    finished in time (it may still go live)."""
    if deployment.stage == "deploy" and deployment.status == "success":
        return
    named = previous or "the previous deployment"
    if deployment.status == "failure":
        message = FAILED.format(deployment=deployment.id, stage=deployment.stage, previous=named)
    else:
        seconds = int(client.STATUS_ATTEMPTS * client.STATUS_PAUSE)
        message = UNFINISHED.format(
            deployment=deployment.id, seconds=seconds, stage=deployment.stage, status=deployment.status, previous=named
        )
    raise OperationFailed("upstream_error", message=message)


def _form(plan: files.Plan, params: Any) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    fields = {
        "manifest": client.manifest({asset.path: asset.key for asset in plan.assets}),
        "branch": str(params["branch"]),
        "commit_hash": str(params["commit_hash"]),
        "commit_message": client.commit_message(str(params["commit_message"])),
        "commit_dirty": "false",
    }
    parts: list[tuple[str, bytes]] = [
        (name, plan.specials[name]) for name in ("_headers", "_redirects") if name in plan.specials
    ]
    if plan.worker_bundle is not None:
        parts.append(("_worker.bundle", plan.worker_bundle))
        if plan.routing_config is not None:
            parts.append(("functions-filepath-routing-config.json", plan.routing_config))
        routes = plan.specials.get("_routes.json", plan.routes_generated)
        if routes is not None:
            parts.append(("_routes.json", routes))
    return fields, parts


async def deploy(ctx: OperationContext) -> dict[str, Any]:
    token = await _token(ctx)
    params = ctx.params
    project_name = str(params["project"])
    detail: dict[str, Any] = {
        "kind": "deploy",
        "project": project_name,
        "commit_hash": str(params["commit_hash"]),
        "deployment_id": None,
        "previous_deployment_id": None,
        "digest": None,
        "smoke": None,
    }
    created: str | None = None
    sent: str | None = None  # `deploy` once the create request left the device: a lost answer may hide a deployment
    try:
        workvms = _workvms(ctx)
        async with bulkio.scratch_dir(Path(workvms.deps.scratch), ctx.session.task_id) as scratch:
            plan = await _plan(ctx, workvms, scratch)
            detail["digest"] = plan.digest
            named = _named_probe(plan, params.get("smoke_path"))
            async with client.Api(token) as api:
                project = await api.project(project_name)
                detail["previous_deployment_id"] = project.canonical_id
                missing = await _upload(api, plan, project_name)
                probe = _probe(plan, missing, named)
                fields, parts = _form(plan, params)
                sent = "deploy"
                deployment = await api.deploy(project_name, fields, parts)
                created = detail["deployment_id"] = deployment.id
                deployment = await api.settled(project_name, deployment)
            _refuse_unsettled(deployment, project.canonical_id)
            production = params["branch"] == project.production_branch
            address = _address(project, deployment, production)
            smoke = await client.smoke(address, probe, ctx.operation.id) if address else NO_ADDRESS
    except client.Refused as refused:
        failed = failure(refused, (*token.secrets(),), created=created, sent=sent)
    except files.Refused as changed:
        failed = OperationFailed("upstream_error", retryable=True, message=CHANGED.format(said=changed.message))
    except httpx.HTTPError as error:
        failed = lost(error, created=created, sent=sent)
    except OperationFailed as broken:
        failed = broken
    except Exception as error:  # any other error still writes the audit row (ADR-524 section 6)
        failed = unexpected(error, created=created, sent=sent)
    else:
        detail["smoke"] = "ok" if smoke.ok else "failed"
        await _audit(ctx, token, detail, "ok")
        return {
            "project": project_name,
            "branch": str(params["branch"]),
            "environment": "production" if production else "preview",
            "deployment_id": deployment.id,
            "url": deployment.url,
            "address": address,
            "previous_deployment_id": project.canonical_id,
            "files": len(plan.assets),
            "uploaded": sum(1 for asset in plan.assets if asset.key in missing),
            "bytes": plan.bytes,
            "digest": plan.digest,
            "functions": plan.worker_bundle is not None,
            "smoke": smoke.result(),
        }
    await _audit(ctx, token, detail, failed.code)
    try:
        raise failed
    finally:
        del failed


async def rollback(ctx: OperationContext) -> dict[str, Any]:
    token = await _token(ctx)
    project_name, target = str(ctx.params["project"]), str(ctx.params["deployment_id"])
    detail: dict[str, Any] = {
        "kind": "rollback",
        "project": project_name,
        "commit_hash": None,
        "deployment_id": target,
        "previous_deployment_id": None,
        "digest": None,
        "smoke": None,
    }
    sent: str | None = None
    done: str | None = None  # the deployment production serves once Cloudflare answered the rollback
    try:
        async with client.Api(token) as api:
            project = await api.project(project_name)
            detail["previous_deployment_id"] = project.canonical_id
            sent = "roll back"
            deployment = await api.rollback(project_name, target)
            done = deployment.id
        address = _address(project, deployment, True)
        smoke = await client.smoke(address, None, ctx.operation.id) if address else NO_ADDRESS
    except client.Refused as refused:
        failed = failure(refused, (*token.secrets(),), sent=sent)
    except httpx.HTTPError as error:
        failed = lost(error, sent=sent)
    except Exception as error:  # any other error still writes the audit row (ADR-524 section 6)
        failed = unexpected(error, sent=sent, served=done)
    else:
        detail["smoke"] = "ok" if smoke.ok else "failed"
        await _audit(ctx, token, detail, "ok")
        return {
            "project": project_name,
            "deployment_id": deployment.id,
            "previous_deployment_id": project.canonical_id,
            "url": deployment.url,
            "address": address,
            "smoke": smoke.result(),
        }
    await _audit(ctx, token, detail, failed.code)
    try:
        raise failed
    finally:
        del failed


def _workvms(ctx: OperationContext) -> WorkVms:
    """The device's work VMs, which hold the files; `workvm_unavailable` on a device without them."""
    workvms = workvms_for(ctx.context)
    if workvms is None:
        raise OperationFailed("workvm_unavailable", message=NOT_ENABLED)
    return workvms


EXECUTORS: dict[str, Callable[..., Any]] = {
    "cloudflare.pages_deploy": deploy,
    "cloudflare.pages_rollback": rollback,
}
