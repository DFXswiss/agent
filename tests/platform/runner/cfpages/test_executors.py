"""U-RUN-cfpages (ADR-524 sections 3 to 6): `cloudflare.pages_deploy` and `cloudflare.pages_rollback` on the device
against a double of the Cloudflare API and of the real address.

- a session of the owner's task deploys the build of its work VM to a listed project in a released workgroup: only
  the assets Cloudflare does not hold are uploaded, the deployment carries branch, commit, the special files and the
  compiled Functions, the previous production deployment is remembered and the smoke test finds the new build live;
- a task without a release, another person's instruction, an unlisted project or a token that does not open is refused
  before anything leaves the VM or reaches Cloudflare;
- Cloudflare's refusals reach the session in plain words, retryable only before the create request left the device
  (a `429` and a connection never made always);
- the rollback lets production serve an earlier deployment again;
- the audit row `cloudflare.pages` names who, project, commit and deployments, never the token or the account;
- the token, the account ID and the upload JWT appear in no answer, audit row or log line.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_runner.cfpages import access, client, executors, files
from agent_runner.cfpages.executors import deploy, rollback
from agent_runner.cfpages.op_prechecks import PRECHECKS
from agent_runner.credentials import acting
from agent_runner.errors import RunnerError
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed, PrecheckRequest
from agent_runner.operations.settings import DEFAULTS
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm.manager import VOLUME_FAILED
from tests.platform.runner.credentials.kit import ALICE, BOB, Env, kit_env, pid
from tests.platform.runner.mail.kit import OpEnv

from .kit import (
    ACCOUNT,
    BUILD,
    BUNDLE,
    COMMIT,
    DEPLOYMENT,
    DOMAIN,
    FUNCTIONS,
    JWT,
    JWT_EXP,
    ORG,
    OTHER_WG,
    PREVIOUS,
    PROJECT,
    TOKEN,
    WG,
    Cloudflare,
    WorkVmsDouble,
    forget,
    key_of,
    store,
    token_body,
)

Body = Callable[[Env, Cloudflare, OpEnv, WorkVmsDouble], Awaitable[None]]
PARAMS: dict[str, Any] = {
    "project": PROJECT,
    "branch": "main",
    "commit_hash": COMMIT,
    "commit_message": "Release 1.2.3: the new build.",
    "dir": "deploy/build",
    "functions": "deploy/functions",
}
ROLLBACK = {"project": PROJECT, "deployment_id": PREVIOUS}
SECRETS = (TOKEN, ACCOUNT, JWT)


def run(dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: Body) -> None:
    api = Cloudflare(site={"index.html": BUILD["index.html"], **{p: c for p, c in BUILD.items() if "/" in p}})
    monkeypatch.setattr(client, "transport", api.transport())
    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(client, "sleep", pause)
    workvms = WorkVmsDouble(scratch=tmp_path, dirs={"deploy/build": dict(BUILD), "deploy/functions": dict(FUNCTIONS)})
    monkeypatch.setattr(executors, "workvms_for", lambda _context: workvms)

    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck()
            await env.add_ck(BOB)
            await body(env, api, OpEnv(env), workvms)

    asyncio.run(main())


def session(wg: str = WG, owner: str | None = ALICE) -> LocalSession:
    return cast(
        LocalSession,
        SimpleNamespace(id=pid("session/one"), task_id=pid("task/one"), org_id=ORG, wg_id=wg, owner_id=owner, depth=0),
    )


def operation(actor: str | None = ALICE, wg: str = WG) -> Any:
    return SimpleNamespace(
        id="0193002d-0000-7000-8000-0000000000b3",
        task_id=pid("task/one"),
        session_id=pid("session/one"),
        org_id=ORG,
        wg_id=wg,
        actor_id=actor,
    )


def context(env: Env, op_env: OpEnv, params: dict[str, Any], **kw: Any) -> OperationContext:
    wg = kw.get("wg", WG)
    return OperationContext(
        context=env.context,
        operation=operation(kw.get("actor", ALICE), wg),
        session=session(wg, kw.get("owner", ALICE)),
        params=params,
        data={},
        attempt=1,
        env=op_env,
    )


async def _fails(env: Env, op_env: OpEnv, params: dict[str, Any] = PARAMS, **kw: Any) -> OperationFailed:
    execute = deploy if "dir" in params else rollback
    with pytest.raises(OperationFailed) as failed:
        await execute(context(env, op_env, params, **kw))
    return failed.value


async def _refused(env: Env, params: dict[str, Any] = PARAMS, **kw: Any) -> CheckFailed:
    wg = kw.get("wg", WG)
    request = PrecheckRequest(
        env.context, operation(kw.get("actor", ALICE), wg), session(wg, kw.get("owner", ALICE)), DEFAULTS, params
    )
    with pytest.raises(CheckFailed) as refused:
        await PRECHECKS["cloudflare.pages_deploy"](request)
    return refused.value


def _hidden(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


def test_a_session_deploys_the_build_of_its_work_vm(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        record_id = store(env, token_body(wgs=[OTHER_WG, WG]))
        request = PrecheckRequest(env.context, operation(), session(), DEFAULTS, PARAMS)
        assert (await PRECHECKS["cloudflare.pages_deploy"](request)).data == {}
        api.stored.add(key_of(BUILD["static/css/main.css"], "static/css/main.css"))  # held from an earlier deployment
        found = await deploy(context(env, op_env, PARAMS))
        js = "static/js/main.1a2b.js"
        assert found == {
            "project": PROJECT,
            "branch": "main",
            "environment": "production",
            "deployment_id": DEPLOYMENT,
            "url": f"https://8f1c2b3a.{PROJECT}.pages.dev",
            "address": f"https://{DOMAIN}",
            "previous_deployment_id": PREVIOUS,
            "files": 3,
            "uploaded": 2,
            "bytes": sum(len(BUILD[path]) for path in ("index.html", "static/css/main.css", js)),
            "digest": found["digest"],
            "functions": True,
            "smoke": {
                "url": f"https://{DOMAIN}",
                "ok": True,
                "status": 200,
                "attempts": 1,
                "probe": js,
                "matched": True,
            },
        }
        env.hub.check("ops/cloudflare.pages_deploy.params.json", PARAMS)
        env.hub.check("ops/cloudflare.pages_deploy.result.json", found)
        assert workvms.packed == ["deploy/build", "deploy/functions"]
        assert api.api_paths()[:5] == [
            f"/accounts/{ACCOUNT}/pages/projects/{PROJECT}",
            f"/accounts/{ACCOUNT}/pages/projects/{PROJECT}/upload-token",
            "/pages/assets/check-missing",
            "/pages/assets/upload",
            "/pages/assets/upsert-hashes",
        ]
        assert sorted(item["metadata"]["contentType"] for item in api.uploaded.values()) == [
            "application/javascript",
            "text/html",
        ]
        assert len(api.upserted) == 3
        (sent,) = api.deployed
        manifest = json.loads(sent["manifest"])
        assert sorted(manifest) == ["/index.html", "/static/css/main.css", "/static/js/main.1a2b.js"]
        assert (sent["branch"], sent["commit_hash"], sent["commit_dirty"]) == ("main", COMMIT, "false")
        assert sent["commit_message"] == PARAMS["commit_message"]
        assert (sent["_headers"], sent["_redirects"], sent["_worker.bundle"]) == (
            BUILD["_headers"],
            BUILD["_redirects"],
            BUNDLE,
        )
        assert sent["_routes.json"] == BUILD["_routes.json"]  # the build's own routes win over the generated ones
        assert sent["functions-filepath-routing-config.json"] == FUNCTIONS["functions-filepath-routing-config.json"]
        (audit,) = op_env.audits()
        assert (audit["action"], audit["result"], audit["target_kind"], audit["target_id"]) == (
            "cloudflare.pages",
            "ok",
            "credential",
            record_id,
        )
        assert audit["detail"] == {
            "operation_id": "0193002d-0000-7000-8000-0000000000b3",
            "owner_id": ALICE,
            "kind": "deploy",
            "project": PROJECT,
            "commit_hash": COMMIT,
            "deployment_id": DEPLOYMENT,
            "previous_deployment_id": PREVIOUS,
            "digest": found["digest"],
            "smoke": "ok",
            "result": "ok",
        }
        env.hub.check("audit/cloudflare.pages.json", audit["detail"])
        token = await access.token_for(env.context, operation(), session(), PROJECT)
        _hidden(json.dumps([found, op_env.outbox.items]) + env.log() + repr(token))
        assert token.secrets() == (TOKEN, ACCOUNT)

    run(store_dsn, monkeypatch, tmp_path, body)


def test_a_preview_a_digest_a_smoke_path_and_a_build_without_functions(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        lean = {key: value for key, value in PARAMS.items() if key != "functions"}
        preview = await deploy(context(env, op_env, {**lean, "branch": "feature/x", "smoke_path": "index.html"}))
        assert (preview["environment"], preview["functions"]) == ("preview", False)
        assert preview["address"] == f"https://preview.{PROJECT}.pages.dev"
        assert preview["smoke"]["probe"] == "index.html"
        assert "_worker.bundle" not in api.deployed[0]
        assert "_routes.json" not in api.deployed[0]
        digest = preview["digest"]
        again = await deploy(context(env, op_env, {**lean, "digest": digest}))
        assert again["uploaded"] == 0  # Cloudflare holds every asset now: nothing new to upload
        assert again["smoke"]["probe"] is None  # and no file only this deployment serves: `/` alone is checked
        assert "/pages/assets/upload" not in api.api_paths()[-6:]
        other = await _fails(env, op_env, {**lean, "digest": "0" * 64})
        assert (other.code, other.message) == (
            "params_invalid",
            f"The files in the work VM have the digest {digest}, not {'0' * 64}.",
        )
        missing = await _fails(env, op_env, {**lean, "smoke_path": "nothing.txt"})
        assert (missing.code, missing.message) == (
            "params_invalid",
            "smoke_path nothing.txt is no deployed file of dir.",
        )
        api.project = {**api.project, "domains": [f"{PROJECT}.pages.dev"]}  # no custom domain: the subdomain
        assert (await deploy(context(env, op_env, lean)))["address"] == f"https://{PROJECT}.pages.dev"
        api.project = {"name": PROJECT}  # neither: the deployment's own URL; no production branch: a preview
        bare = await deploy(context(env, op_env, lean))
        assert (bare["address"], bare["environment"], bare["previous_deployment_id"]) == (
            f"https://preview.{PROJECT}.pages.dev",
            "preview",
            None,
        )
        assert [audit["detail"]["result"] for audit in op_env.audits()] == [
            "ok",
            "ok",
            "params_invalid",
            "params_invalid",
            "ok",
            "ok",
        ]
        assert op_env.audits()[2]["detail"]["deployment_id"] is None  # refused before anything was deployed

    run(store_dsn, monkeypatch, tmp_path, body)


def test_a_deployment_of_functions_and_redirects_alone(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A directory without assets (only `_redirects` and what is never deployed) and a bundle without its routing
    config and routes: nothing to check or upload, the deployment carries the bundle and the redirects only."""

    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        workvms.dirs["deploy/build"] = {"_redirects": BUILD["_redirects"], ".DS_Store": b"x"}
        workvms.dirs["deploy/functions"] = {"_worker.bundle": BUNDLE}
        found = await deploy(context(env, op_env, PARAMS))
        assert (found["files"], found["uploaded"], found["functions"], found["smoke"]["probe"]) == (0, 0, True, None)
        (sent,) = api.deployed
        assert sorted(sent) == ["_redirects", "_worker.bundle", "branch", "commit_dirty", "commit_hash",
                                "commit_message", "manifest"]  # fmt: skip
        assert json.loads(sent["manifest"]) == {}
        assert "/pages/assets/check-missing" not in api.api_paths()
        assert "/pages/assets/upsert-hashes" not in api.api_paths()

    run(store_dsn, monkeypatch, tmp_path, body)


def test_a_probe_is_only_a_file_whose_path_the_answer_can_name(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Pack paths may be longer than `smoke.probe` of the contract: such a file is never the probe, so the answer of a
    deployment that exists always passes the contract (and names the way back)."""

    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        stem = "/".join(["d" * 99] * 10)  # sorts first; ten directories of 99 characters
        long_path = f"{stem}/{'e' * (executors.PROBE_PATH_MAX - len(stem) - 4)}.css"  # one character too long
        assert len(long_path) == executors.PROBE_PATH_MAX + 1
        workvms.dirs["deploy/build"] = {"index.html": b"<html>", long_path: b"x{}", "z.js": b"new();"}
        api.site = {"index.html": b"<html>", "z.js": b"new();"}
        lean = {key: value for key, value in PARAMS.items() if key != "functions"}
        found = await deploy(context(env, op_env, lean))
        assert (found["smoke"]["probe"], found["smoke"]["ok"]) == ("z.js", True)
        env.hub.check("ops/cloudflare.pages_deploy.result.json", found)
        workvms.dirs["deploy/build"] = {"index.html": b"<html>", long_path: b"y{}"}
        alone = await deploy(context(env, op_env, lean))
        assert (alone["smoke"]["probe"], alone["smoke"]["ok"]) == (None, True)  # `/` alone is checked
        env.hub.check("ops/cloudflare.pages_deploy.result.json", alone)

    run(store_dsn, monkeypatch, tmp_path, body)


def test_a_static_site_of_assets_alone_is_deployed_as_multipart(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A plain static site - no `_headers`, `_redirects` or Functions - still creates its deployment as
    `multipart/form-data` (the double refuses any other form, as Cloudflare documents the request)."""

    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        assets = {path: content for path, content in BUILD.items() if not path.startswith("_")}
        workvms.dirs["deploy/build"] = assets
        lean = {key: value for key, value in PARAMS.items() if key != "functions"}
        found = await deploy(context(env, op_env, lean))
        assert (found["files"], found["functions"], found["smoke"]["ok"]) == (len(assets), False, True)
        (sent,) = api.deployed
        assert sorted(sent) == ["branch", "commit_dirty", "commit_hash", "commit_message", "manifest"]
        assert sorted(json.loads(sent["manifest"])) == sorted(f"/{path}" for path in assets)
        assert (sent["branch"], sent["commit_hash"]) == ("main", COMMIT)
        (deploy_request,) = [h for method, url, h in api.requests if method == "POST" and url.endswith("/deployments")]
        assert deploy_request["content-type"].startswith("multipart/form-data; boundary=")

    run(store_dsn, monkeypatch, tmp_path, body)


def test_the_smoke_test_reports_a_deployment_that_is_not_live(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        api.site = {"index.html": b"old"}  # the address still serves the old build: the probe never matches
        found = await deploy(context(env, op_env, PARAMS))
        assert found["smoke"] == {
            "url": f"https://{DOMAIN}",
            "ok": False,
            "status": 200,
            "attempts": client.SMOKE_ATTEMPTS,
            "probe": "static/css/main.css",  # the first new file that is no HTML
            "matched": False,
        }
        assert op_env.audits()[-1]["detail"]["smoke"] == "failed"
        api.site_status = 503
        api.stored.clear()
        down = await deploy(context(env, op_env, PARAMS))
        assert (down["smoke"]["ok"], down["smoke"]["status"], down["smoke"]["matched"]) == (False, 503, None)
        api.site_status = 200

        def unreachable(request: httpx.Request) -> httpx.Response:
            if request.url.host != "api.cloudflare.com":
                raise httpx.ConnectError("refused")
            return api.handle(request)

        monkeypatch.setattr(client, "transport", httpx.MockTransport(unreachable))
        api.stored.clear()
        gone = await deploy(context(env, op_env, PARAMS))
        assert (gone["smoke"]["ok"], gone["smoke"]["status"]) == (False, None)
        # Cloudflare names no address at all
        monkeypatch.setattr(client, "transport", api.transport())
        api.project = {"name": PROJECT}
        monkeypatch.setattr(
            api, "_deployment", lambda stage: {"id": DEPLOYMENT, "latest_stage": {"name": stage[0], "status": stage[1]}}
        )
        none = await deploy(context(env, op_env, PARAMS))
        assert (none["address"], none["url"], none["smoke"]) == (None, None, executors.NO_ADDRESS.result())

    run(store_dsn, monkeypatch, tmp_path, body)


def test_the_device_waits_until_cloudflare_has_deployed(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        api.stages = [("queued", "active"), ("build", "active"), ("deploy", "active"), ("deploy", "success")]
        assert (await deploy(context(env, op_env, PARAMS)))["deployment_id"] == DEPLOYMENT
        assert api.reads == 3
        api.stages = [("deploy", "active"), ("deploy", "failure")]
        api.reads = 0
        failed = await _fails(env, op_env)
        assert (failed.code, failed.retryable) == ("upstream_error", False)
        assert failed.message == (
            f"Cloudflare could not deploy {DEPLOYMENT} (stage deploy failed); production still serves {PREVIOUS}. Fix"
            " the build and deploy again."
        )
        api.stages = [("queued", "active"), ("build", "failure")]  # a failure before the stage deploy ends the wait
        api.reads = 0
        early = await _fails(env, op_env)
        assert (api.reads, "(stage build failed)" in str(early.message)) == (1, True)
        monkeypatch.setattr(client, "STATUS_ATTEMPTS", 2)
        api.stages = [("deploy", "active")]
        stuck = await _fails(env, op_env)
        assert stuck.message == (
            f"Cloudflare had not finished the deployment {DEPLOYMENT} after 4 s (stage deploy, active); it may still go"
            f" live. Check it, and roll back to {PREVIOUS} with cloudflare.pages_rollback if it should not."
        )
        audit = op_env.audits()[-1]["detail"]
        assert (audit["deployment_id"], audit["result"]) == (DEPLOYMENT, "upstream_error")
        api.project = {"name": PROJECT}  # no production deployment before: the text names none by its ID
        assert "roll back to the previous deployment" in str((await _fails(env, op_env)).message)

    run(store_dsn, monkeypatch, tmp_path, body)


def test_the_upload_jwt_is_renewed_before_it_expires_and_after_a_refusal(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Cloudflare's upload JWT lives a few minutes: the client asks for a new one when it expires within
    `JWT_MARGIN`, and once more when an asset request is refused with it - then the request is repeated."""

    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        await deploy(context(env, op_env, PARAMS))
        assert sum(path.endswith("/upload-token") for path in api.api_paths()) == 1  # one JWT for every request
        api.requests.clear()
        api.stored.clear()
        monkeypatch.setattr(client, "wall", lambda: JWT_EXP - client.JWT_MARGIN)  # it expires now: a new one each time
        await deploy(context(env, op_env, PARAMS))
        assert [path.rsplit("/", 1)[-1] for path in api.api_paths()[1:]][:6] == [
            "upload-token",
            "check-missing",
            "upload-token",
            "upload",
            "upload-token",
            "upsert-hashes",
        ]
        monkeypatch.setattr(client, "wall", lambda: 0.0)
        api.requests.clear()
        api.stored.clear()
        refused_once = {"done": False}
        original = api._upload

        def once(request: httpx.Request) -> httpx.Response:
            if not refused_once["done"]:
                refused_once["done"] = True
                return httpx.Response(403, json={"success": False, "errors": [{"message": "Expired JWT"}]})
            return original(request)

        monkeypatch.setattr(api, "_upload", once)
        found = await deploy(context(env, op_env, PARAMS))
        assert found["uploaded"] == 3  # Cloudflare holds none of them: all three are uploaded, after one refusal
        assert [path.rsplit("/", 1)[-1] for path in api.api_paths()[1:]][:5] == [
            "upload-token",
            "check-missing",
            "upload",
            "upload-token",
            "upload",
        ]

    run(store_dsn, monkeypatch, tmp_path, body)


def test_a_named_probe_is_checked_before_anything_is_uploaded(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        missing = await _fails(env, op_env, {**PARAMS, "smoke_path": "static/js/gone.js"})
        assert missing.message == "smoke_path static/js/gone.js is no deployed file of dir."
        monkeypatch.setattr(client, "PROBE_LIMIT", 10)
        large = await _fails(env, op_env, {**PARAMS, "smoke_path": "index.html"})
        size = len(BUILD["index.html"])
        assert large.message == f"smoke_path index.html has {size} bytes; the smoke test reads 5 MiB."
        assert api.requests == []  # refused before the project was read or an asset uploaded

    run(store_dsn, monkeypatch, tmp_path, body)


def test_a_file_that_changes_during_the_upload_deploys_nothing(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))

        def changed(_plan: Any, asset: Any) -> bytes:
            raise files.Refused(f"The asset {asset.path} changed on the device; deploy again.")

        monkeypatch.setattr(files, "read_asset", changed)
        failed = await _fails(env, op_env)
        assert (failed.code, failed.retryable) == ("upstream_error", True)
        message = str(failed.message)
        assert message.startswith("A file of the work VM changed on the device during the upload: The asset ")
        assert message.endswith(" changed on the device; deploy again. Nothing was deployed.")
        assert api.deployed == []
        audit = op_env.audits()[-1]["detail"]
        assert (audit["result"], audit["deployment_id"]) == ("upstream_error", None)

    run(store_dsn, monkeypatch, tmp_path, body)


def test_a_task_without_a_release_is_refused(store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        missing = await _refused(env)
        assert (missing.code, missing.message) == ("not_found", access.MISSING)
        store(env, token_body())  # stored, released nowhere
        assert (await _refused(env)).message == access.NOT_RELEASED
        store(env, token_body(wgs=[WG], projects=["app-stg"]), version=2)
        await forget(env)
        unlisted = await _refused(env)
        assert (unlisted.code, unlisted.message) == ("rights_denied", access.NOT_LISTED.format(project=PROJECT))
        store(env, token_body(wgs=[WG]), version=3)
        await forget(env)
        unknown_owner = await _refused(env, owner=None)
        assert (unknown_owner.code, unknown_owner.message) == ("rights_denied", acting.OWNER_UNKNOWN)
        elsewhere = pid("a/wg/left")  # released, but the owner has no explicit access there
        store(env, token_body(wgs=[WG, elsewhere]), version=4)
        await forget(env)
        assert (await _refused(env, wg=elsewhere)).code == "rights_denied"
        unknown = cast(Any, SimpleNamespace(id=pid("s"), org_id=pid("z/org"), wg_id=WG, owner_id=ALICE))
        with pytest.raises(CheckFailed) as foreign:
            await PRECHECKS["cloudflare.pages_rollback"](
                PrecheckRequest(env.context, operation(), unknown, DEFAULTS, ROLLBACK)
            )
        assert foreign.value.code == "rights_denied"
        failed = await _fails(env, op_env, owner=None)
        assert (failed.code, failed.message, failed.retryable) == ("rights_denied", acting.OWNER_UNKNOWN, False)
        assert (await _fails(env, op_env, ROLLBACK, owner=None)).code == "rights_denied"
        assert api.requests == []  # nothing reached Cloudflare
        assert workvms.packed == []  # and nothing left the VM
        assert op_env.audits() == []
        # who started the turn plays no part (KONZEPT E-72, ADR-636): another writer's prompt and a typed turn
        # (no instructing person) use the owner's released token like the owner's own instruction
        for actor in (BOB, None):
            request = PrecheckRequest(env.context, operation(actor), session(), DEFAULTS, PARAMS)
            assert (await PRECHECKS["cloudflare.pages_deploy"](request)).data == {}
            token = await access.token_for(env.context, operation(actor), session(), PROJECT)
            assert (token.owner_id, token.secrets()) == (ALICE, (TOKEN, ACCOUNT))

    run(store_dsn, monkeypatch, tmp_path, body)


def test_a_token_that_does_not_open_or_is_unusable_is_refused(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]), author="bob")
        assert ((await _refused(env)).code, (await _refused(env)).message) == ("not_found", access.UNUSABLE)
        store(env, token_body(wgs=[WG]), epoch=2)
        await forget(env)
        assert (await _refused(env)).message == access.KEY_MISSING
        for changes in ({"api_token": "with space"}, {"account_id": "ACCOUNT"}, {"api_token": 7}):
            store(env, token_body(wgs=[WG], **changes))
            await forget(env)
            assert (await _refused(env)).message == access.UNUSABLE, changes
        store(env, {**token_body(wgs=[WG]), "projects": PROJECT})  # a list that is no list lists no project
        await forget(env)
        assert (await _refused(env)).message == access.NOT_LISTED.format(project=PROJECT)
        store(env, token_body(wgs=[WG]))
        await forget(env)
        env.hub.get_refusals.append((503, {"error": "unavailable"}))
        assert (await _refused(env)).code == "hub_unreachable"
        env.hub.get_refusals.append((503, {"error": "unavailable"}))
        await forget(env)
        unreachable = await _fails(env, op_env)
        assert (unreachable.code, unreachable.retryable) == ("hub_unreachable", True)
        assert api.requests == []

    run(store_dsn, monkeypatch, tmp_path, body)


def test_the_work_vm_and_its_files(store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        nothing = await _fails(env, op_env, {**PARAMS, "dir": "deploy/missing"})
        assert (nothing.code, nothing.message) == (
            "not_found",
            executors.NO_DIR.format(path="deploy/missing", mib=512, entries=100_000),
        )
        # a pack cut off at the work VM's sync limit: the directory exists, its build output is too large
        workvms.error, workvms.error_name = "workvm_sync_too_large", "size_exceeded"
        large = await _fails(env, op_env)
        assert (large.code, large.message) == (
            "params_invalid",
            executors.TOO_LARGE.format(path="deploy/build", mib=512, entries=100_000),
        )
        workvms.error, workvms.error_name = None, None
        workvms.dirs["deploy/build"]["wrangler.toml"] = b"name = 'app'"
        config = await _fails(env, op_env)
        assert (config.code, "wrangler configuration (wrangler.toml)" in str(config.message)) == (
            "params_invalid",
            True,
        )
        del workvms.dirs["deploy/build"]["wrangler.toml"]
        original = files.plan

        def invalid(*_args: Any) -> Any:
            raise RunnerError("workvm_sync_invalid", "archive_invalid")

        monkeypatch.setattr(files, "plan", invalid)
        broken = await _fails(env, op_env)
        assert (broken.code, broken.message) == (
            "upstream_error",
            "The work VM answered with a pack that is not valid.",
        )
        monkeypatch.setattr(files, "plan", original)
        # the VM of `dir` ended and the session has another one before `functions` is read: no mix of two builds
        workvms.packed, workvms.vms = [], ["wvm-0000000a", "wvm-0000000b"]
        mixed = await _fails(env, op_env)
        assert (mixed.code, mixed.message) == ("workvm_unavailable", executors.NO_VM)
        assert workvms.packed == [PARAMS["dir"], PARAMS["functions"]]
        workvms.error = "workvm_not_running"
        stopped = await _fails(env, op_env)
        assert (stopped.code, stopped.message) == ("workvm_unavailable", executors.NO_VM)
        workvms.error = "workvm_volume_failed"  # the task volume did not open (ADR-776 section 4)
        closed = await _fails(env, op_env)
        assert (closed.code, closed.message) == ("workvm_unavailable", VOLUME_FAILED.format(where="the work VM"))
        assert (closed.retryable, closed.cause) == (False, "volume_failed")
        monkeypatch.setattr(executors, "workvms_for", lambda _context: None)
        absent = await _fails(env, op_env)
        assert absent.code == "workvm_unavailable"
        assert [audit["detail"]["result"] for audit in op_env.audits()] == [
            "not_found",
            "params_invalid",
            "params_invalid",
            "upstream_error",
            "workvm_unavailable",
            "workvm_unavailable",
            "workvm_unavailable",
            "workvm_unavailable",
        ]
        assert api.api_paths() == []

    run(store_dsn, monkeypatch, tmp_path, body)


REFUSALS: list[tuple[str, tuple[int, Any], str, str, bool]] = [
    # (stage, answer, code, message part, retryable)
    (
        "project",
        (404, {"success": False, "errors": [{"message": "Project not found"}]}),
        "not_found",
        "no such Pages project",
        False,
    ),
    ("upload_token", (404, {"success": False, "errors": []}), "not_found", "no such Pages project", False),
    (
        "project",
        (401, {"success": False, "errors": [{"message": "bad token"}]}),
        "upstream_error",
        "Cloudflare Pages: Edit",
        False,
    ),
    # the asset requests: a refused upload JWT is asked for again, and a second refusal names the upload token
    ("upload", (403, {"success": False, "errors": []}), "upstream_error", "upload token of the assets", True),
    ("upsert", (401, {"success": False, "errors": []}), "upstream_error", "upload token of the assets", True),
    (
        "check_missing",
        (400, {"success": False, "errors": [{"message": f"Hashes of {JWT} are invalid"}]}),
        "params_invalid",
        "Cloudflare refused it: Hashes of [hidden] are invalid.",
        False,
    ),
    ("check_missing", (429, {"success": False, "errors": []}), "upstream_error", "not available right now", True),
    ("upsert", (502, b"<html>bad gateway</html>"), "upstream_error", "not available right now", True),
    (
        "deploy",
        (400, {"success": False, "errors": [{"message": f"Invalid branch for {ACCOUNT} with {TOKEN}\nok"}]}),
        "params_invalid",
        "Cloudflare refused it: Invalid branch for [hidden] with [hidden] ok.",
        False,
    ),
    ("deploy", (400, {"success": False, "errors": [{"code": 1}]}), "params_invalid", "Cloudflare refused it.", False),
    ("project", (200, {"success": True, "result": []}), "upstream_error", "no Pages answer", False),
    ("upload_token", (200, {"success": True, "result": {"jwt": ""}}), "upstream_error", "no Pages answer", False),
    ("check_missing", (200, {"success": True, "result": {"x": 1}}), "upstream_error", "no Pages answer", False),
    # a successful answer to the create request without a readable deployment: the deployment may exist
    (
        "deploy",
        (200, {"success": True, "result": {"id": "not-an-id"}}),
        "upstream_error",
        "Check the project's deployments before you deploy again.",
        False,
    ),
    ("project", (418, {"success": False, "errors": "x"}), "upstream_error", "no Pages answer", False),
]


@pytest.mark.parametrize("refusal", REFUSALS, ids=[f"{row[0]}-{row[1][0]}" for row in REFUSALS])
def test_cloudflare_refusals_reach_the_session_in_plain_words(
    store_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    refusal: tuple[str, tuple[int, Any], str, str, bool],
) -> None:
    stage, answer, code, part, retryable = refusal

    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        api.answers[stage] = answer
        failed = await _fails(env, op_env)
        assert (failed.code, part in str(failed.message), failed.retryable) == (code, True, retryable), failed.message
        assert op_env.audits()[-1]["detail"]["result"] == code
        _hidden(json.dumps([str(failed.message), op_env.outbox.items]) + env.log())

    run(store_dsn, monkeypatch, tmp_path, body)


def test_a_failure_after_the_deployment_exists_is_never_retried(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        api.stages = [("deploy", "active")]
        for stage, problem, code in (
            ("status", (503, {"success": False, "errors": []}), "upstream_error"),
            ("status", (400, {"success": False, "errors": [{"message": "gone"}]}), "params_invalid"),
            ("status", (401, {"success": False, "errors": []}), "upstream_error"),
        ):
            api.answers[stage] = problem
            failed = await _fails(env, op_env)
            assert (failed.code, failed.retryable) == (code, False)
            assert f"The deployment {DEPLOYMENT} was created" in str(failed.message)
            api.answers.clear()
        for error, code in ((httpx.ReadTimeout("slow"), "timeout"), (httpx.ConnectError("down"), "upstream_error")):
            api.raises["status"] = error
            late = await _fails(env, op_env)
            assert (late.code, late.retryable) == (code, False)
            api.raises.clear()
            api.raises["project"] = error
            early = await _fails(env, op_env)
            assert (early.code, early.retryable) == (code, True)
            api.raises.clear()
        # the create request itself: an answer lost after it left the device may hide a deployment - no retry,
        # except when the connection was never made or Cloudflare refused it for its rate
        unanswered = executors.UNANSWERED.format(action="deploy")
        cases: list[tuple[httpx.HTTPError, str, bool, str]] = [
            (httpx.ReadTimeout("slow"), "timeout", False, unanswered),
            (httpx.RemoteProtocolError("dropped"), "upstream_error", False, unanswered),
            (httpx.ConnectError("down"), "upstream_error", True, executors.BUSY),
            (httpx.ConnectTimeout("no route"), "timeout", True, executors.SLOW),
        ]
        for lost_answer, code, retryable, message in cases:
            api.raises["deploy"] = lost_answer
            failed = await _fails(env, op_env)
            assert (failed.code, failed.retryable, failed.message) == (code, retryable, message), lost_answer
            api.raises.clear()
        for status, retryable, message in ((502, False, unanswered), (429, True, executors.BUSY)):
            api.answers["deploy"] = (status, {"success": False, "errors": []})
            failed = await _fails(env, op_env)
            assert (failed.code, failed.retryable, failed.message) == ("upstream_error", retryable, message), status
            api.answers.clear()

    run(store_dsn, monkeypatch, tmp_path, body)


def test_an_unexpected_error_still_writes_the_audit_row(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ADR-524 section 6: every attempt that passed the access check is audited, also one that ends on an error of
    no handled kind - before the create request, after it left the device, after the deployment exists and after a
    rollback Cloudflare answered; the message names the error's kind, never its text, and nothing is retried."""

    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        store(env, token_body(wgs=[WG]))
        said = executors.UNEXPECTED.format(kind="RuntimeError")
        api.raises["project"] = RuntimeError(f"secret {TOKEN}")
        early = await _fails(env, op_env)
        assert (early.code, early.retryable, early.message) == ("upstream_error", False, said)
        api.raises.clear()
        api.raises["deploy"] = RuntimeError(TOKEN)
        sent = await _fails(env, op_env)
        assert sent.message == f"{said} {executors.UNANSWERED.format(action='deploy')}"
        api.raises.clear()

        async def broken_smoke(*_args: Any) -> Any:
            raise RuntimeError(ACCOUNT)

        monkeypatch.setattr(client, "smoke", broken_smoke)
        late = await _fails(env, op_env)
        assert (late.retryable, late.message) == (False, said + executors.AFTER.format(deployment=DEPLOYMENT))
        rolled = await _fails(env, op_env, ROLLBACK)
        assert rolled.message == f"{said} {executors.ROLLED_BACK.format(deployment=PREVIOUS)}"
        audits = op_env.audits()
        assert [(a["detail"]["kind"], a["detail"]["result"], a["detail"]["deployment_id"]) for a in audits] == [
            ("deploy", "upstream_error", None),
            ("deploy", "upstream_error", None),
            ("deploy", "upstream_error", DEPLOYMENT),
            ("rollback", "upstream_error", PREVIOUS),
        ]
        _hidden(json.dumps([early.message, sent.message, late.message, rolled.message, op_env.outbox.items]))

    run(store_dsn, monkeypatch, tmp_path, body)


def test_production_rolls_back_to_an_earlier_deployment(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, api: Cloudflare, op_env: OpEnv, workvms: WorkVmsDouble) -> None:
        record_id = store(env, token_body(wgs=[WG]))
        request = PrecheckRequest(env.context, operation(), session(), DEFAULTS, ROLLBACK)
        assert (await PRECHECKS["cloudflare.pages_rollback"](request)).data == {}
        api.project = {**api.project, "canonical_deployment": {"id": DEPLOYMENT}}
        found = await rollback(context(env, op_env, ROLLBACK))
        assert found == {
            "project": PROJECT,
            "deployment_id": PREVIOUS,
            "previous_deployment_id": DEPLOYMENT,
            "url": f"https://8f1c2b3a.{PROJECT}.pages.dev",
            "address": f"https://{DOMAIN}",
            "smoke": {
                "url": f"https://{DOMAIN}",
                "ok": True,
                "status": 200,
                "attempts": 1,
                "probe": None,
                "matched": None,
            },
        }
        env.hub.check("ops/cloudflare.pages_rollback.params.json", ROLLBACK)
        env.hub.check("ops/cloudflare.pages_rollback.result.json", found)
        assert api.api_paths() == [
            f"/accounts/{ACCOUNT}/pages/projects/{PROJECT}",
            f"/accounts/{ACCOUNT}/pages/projects/{PROJECT}/deployments/{PREVIOUS}/rollback",
        ]
        (audit,) = op_env.audits()
        assert (audit["target_id"], audit["detail"]) == (
            record_id,
            {
                "operation_id": "0193002d-0000-7000-8000-0000000000b3",
                "owner_id": ALICE,
                "kind": "rollback",
                "project": PROJECT,
                "commit_hash": None,
                "deployment_id": PREVIOUS,
                "previous_deployment_id": DEPLOYMENT,
                "digest": None,
                "smoke": "ok",
                "result": "ok",
            },
        )
        env.hub.check("audit/cloudflare.pages.json", audit["detail"])
        assert workvms.packed == []  # a rollback takes nothing from the VM
        api.answers["rollback"] = (404, {"success": False, "errors": [{"message": "no such deployment"}]})
        unknown = await _fails(env, op_env, ROLLBACK)
        assert (unknown.code, unknown.message) == ("not_found", "Cloudflare knows no such deployment of the project.")
        api.answers.clear()
        # a lost answer of the rollback request may hide a rollback Cloudflare made: no retry, which would report the
        # target itself as the deployment before it; a connection that was never made is retried
        for error, code, retryable in (
            (httpx.ReadTimeout("slow"), "timeout", False),
            (httpx.ConnectError("down"), "upstream_error", True),
        ):
            api.raises["rollback"] = error
            failed = await _fails(env, op_env, ROLLBACK)
            assert (failed.code, failed.retryable) == (code, retryable)
            if not retryable:
                assert failed.message == executors.UNANSWERED.format(action="roll back")
            api.raises.clear()
        api.answers["rollback"] = (503, {"success": False, "errors": []})
        assert (await _fails(env, op_env, ROLLBACK)).retryable is False
        # a successful answer without a readable deployment: the rollback may have happened
        api.answers["rollback"] = (200, {"success": True, "errors": [], "result": {"id": 7}})
        unreadable = await _fails(env, op_env, ROLLBACK)
        assert (unreadable.code, unreadable.retryable, unreadable.message) == (
            "upstream_error",
            False,
            executors.UNANSWERED.format(action="roll back"),
        )
        api.answers.clear()
        api.project = {"name": PROJECT}
        monkeypatch.setattr(api, "_deployment", lambda _stage: {"id": PREVIOUS})
        bare = await rollback(context(env, op_env, ROLLBACK))
        assert (bare["address"], bare["smoke"]) == (None, executors.NO_ADDRESS.result())
        assert [audit["detail"]["result"] for audit in op_env.audits()] == [
            "ok",
            "not_found",
            "timeout",
            "upstream_error",
            "upstream_error",
            "upstream_error",
            "ok",
        ]

    run(store_dsn, monkeypatch, tmp_path, body)
