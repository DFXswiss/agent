"""The central executor's pass of the image builds (ADR-538 section 4c points 2 and 9; the steps:
`agent_runner.central.builds`).

- **The announcement**: the executor announces `central.builds` while its archive channel is there (`configured`,
  `seams.channel_ready`, ADR-538 section 4b point 3; `agent_runner.sync.ws.features`), so the hub orders no step of an
  executor that cannot carry it out. The channel is there only with `ARCHIVE_URL`, `ARCHIVE_LISTEN` and `ARCHIVE_TLS`
  set and its TLS material loading. The runner has no setting that turns the builds on or off: the hub decides whether
  it orders any (its feature switch `central_builds`, rule E-76), and without an order the pass carries out nothing. A
  left-over `CENTRAL_BUILDS` is not read (`agent_runner.config.RETIRED_NAMES`).
- **The channel** (`serve`, `agent_runner.central.archive`): the pass starts the channel's server on `ARCHIVE_LISTEN`
  once per daemon with the executor's own keys and hands it the orders of every newer desired state, so it serves the
  head archive only to the device of a build's current placement and takes the image archive only from it.
- **The pass** (`builds_step`, reconcile step 74): while this installation acts as a central executor
  (`agent_runner.central.role.acting`), every order of `central.builds` that names a step is carried out once per
  state, placement and attempt the hub names (`reported_as`) and reported to `POST /v1/device/central-builds/steps`; a
  step whose image archive is not complete yet waits for it and reports nothing. A report the hub did not take is kept
  (`State.pending`) and sent again by the next pass, without carrying the step out again, until the hub takes it or
  orders something else. Then the spool and the kept orders (`State.forget`) keep only the builds still ordered, and
  `seams.keep` forgets the others.
- **The reads at GitHub** (`AppReads`): an installation token of the rule's App (`github_app` record), narrowed at
  GitHub to the rule's repository and the permission Contents read (`agent_runner.github.app.mint`), kept in memory for
  one step only; the branch's head, GitHub's comparison and the head's tarball. Each request counts in the daemon's
  meter as the type of work `central_build` (`meter_of`, ADR-2032 S0); the Git fetch of an external rule's source
  remotes (`external.Git`, anonymous) is no request of GitHub's API and is not counted.
- **The registry** (`registry_of`): `agent_runner.ci.publish.Publisher` with the rule's `registry_token` record.
- **External image rules** (amendment of #1632): the recipe's files at the head (`AppReads.contents`), the source
  remotes (`agent_runner.central.external.Git`, anonymous `https`); the report of `published` names the signed digest
  and the revision tag (`builds.Steps.images`). Their credentials - the build App's key, the registry's token and
  account and the signing key - come only from the secrets socket of this executor's own device (`socket_access`,
  `agent_runner.central.credsocket`, the setting `BUILD_CREDENTIALS_SOCKET`), read once per step into memory; the
  reads and the registry of the central records refuse such a rule (`records_of`), so nothing falls back to them.

The verification of a rule against the platform root, its content check and the `registry_token` and `github_app`
records of the branch rules come through `seams` (`agent_runner.central.buildseams`).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import os
import time
from collections.abc import AsyncIterator, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from agent_runner.central import archive, builds, buildseams, credsocket, external, role
from agent_runner.central.operations import device_keys
from agent_runner.ci import publish
from agent_runner.credentials import cache
from agent_runner.github import quota
from agent_runner.github.app import mint
from agent_runner.github.app_form import app_jwt
from agent_runner.github.client import GitHubClient, GitHubError, RateGate, settings_for
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/central-builds/steps"
SPOOL = "central-builds"
"""The executor's spool below its home; the building device's is another one (`agent_runner.ci.central_build.SPOOL`)."""
IMAGES = "vm-images"
"""The executor's images of the VMs below its home (`agent_runner.central.imagerun`), never in the spool, whose
`builds.Spool.keep` removes every file of a build no longer ordered in `central.builds`."""
API_URL, WEB_URL = "https://api.github.com", "https://github.com"
CONTENTS_READ = {"contents": "read"}
KIND = "central_build"
"""The type of work of a build's requests at GitHub (`quota.CALLER`, ADR-2032 S0): in no lane set of `quota`, so a read
lane on the client's own rate gate, as before; it only names the requests in the daemon's meter."""


def meter_of(context: Any) -> quota.Meter:
    """The daemon's meter (`client.settings_for`: its one `GitHubSettings`, made on first use), which the runner's
    textfile shows (`AppReads.meter`)."""
    return settings_for(context).meter


def live_of(context: Any) -> dict[str, float]:
    """The owners whose webhooks the hub's feed names live, as the daemon keeps them (`quota.ResponseCache.live` of its
    `GitHubSettings.cache`, `AppReads.live`): read, never written here."""
    return settings_for(context).cache.live


def configured(context: Any) -> bool:
    """The archive channel is there (module docstring, **The announcement**)."""
    return buildseams.channel_ready(context)


def socket_ready(context: Any) -> bool:
    """This executor can take the steps of an external image rule (module docstring): the builds are `configured` and
    `BUILD_CREDENTIALS_SOCKET` names a socket that passes `credsocket.ready`. It then announces
    `builds.SOCKET_FEATURE`, by which alone the hub picks the executor of an external rule, without any central
    record; checked at every connection and heartbeat, so a socket set up later is announced within one heartbeat."""
    path = getattr(getattr(context, "config", None), "build_credentials_socket", None)
    return configured(context) and credsocket.ready(path)


@dataclass
class AppReads:
    """GitHub of one rule with a narrowed installation token (module docstring)."""

    app_id: int
    key: bytes
    transport: httpx.AsyncBaseTransport | None = None
    wall: Any = time.time
    token: str | None = None
    meter: quota.Meter = field(kw_only=True)
    """The daemon's meter (`meter_of`, ADR-2032 S0), required: the build's requests count there with the type of work
    `KIND` and reach the runner's textfile (`agent_runner_github_requests_total{type="central_build"}`); before, each
    client counted into a meter of its own that nobody read."""
    live: dict[str, float] = field(kw_only=True)
    """The daemon's live owners (`live_of`), required: the build's client answers whether a repository's owner is
    hooked from them (`quota.ResponseCache.hooked`, `agent_runner_github_owner_requests_total`), while its kept answers
    stay its own (a response cache of its own, as before)."""

    @contextlib.asynccontextmanager
    async def _client(self, token: str) -> AsyncIterator[GitHubClient]:
        """A client of `token` whose requests count as the type of work `KIND` (`quota.CALLER`)."""
        caller = quota.CALLER.set((KIND, None))
        try:
            async with GitHubClient(
                api_url=API_URL,
                web_url=WEB_URL,
                token=token,
                wall=self.wall,
                sleep=asyncio.sleep,
                gate=RateGate(),
                transport=self.transport,
                meter=self.meter,
                cache=quota.ResponseCache(live=self.live),  # the daemon's live owners, the build's own answers
            ) as client:
                yield client
        finally:
            quota.CALLER.reset(caller)

    async def _token(self, repo: str) -> str:
        if self.token is None:
            async with self._client(app_jwt(str(self.app_id), self.key, self.wall())) as client:
                installation = await client.request("GET", f"/repos/{repo}/installation")
                found = installation.data.get("id") if isinstance(installation.data, dict) else None
                if not isinstance(found, int):
                    raise builds.Refused("invalid_response")
                name = repo.split("/", 1)[1]
                self.token, _until = await mint(client, found, repositories=[name], permissions=CONTENTS_READ)
        return self.token

    async def _get(self, repo: str, path: str) -> Any:
        try:
            async with self._client(await self._token(repo)) as client:
                return (await client.request("GET", path)).data
        except GitHubError as error:
            if error.kind == "not_found":
                return None
            raise builds.Refused(error.kind) from None

    async def head(self, repo: str, branch: str) -> str | None:
        data = await self._get(repo, f"/repos/{repo}/branches/{quote(branch, safe='')}")
        sha = data.get("commit", {}).get("sha") if isinstance(data, dict) else None
        return sha if isinstance(sha, str) else None

    async def compare(self, repo: str, base: str, head: str) -> str | None:
        data = await self._get(repo, f"/repos/{repo}/compare/{base}...{head}")
        status = data.get("status") if isinstance(data, dict) else None
        return status if isinstance(status, str) else None

    async def contents(self, repo: str, sha: str, path: str) -> bytes | None:
        """The file `path` at `sha` (GitHub's contents API, base64), None when it is no file there."""
        data = await self._get(repo, f"/repos/{repo}/contents/{quote(path)}?ref={sha}")
        if not isinstance(data, dict) or data.get("type") != "file" or data.get("encoding") != "base64":
            return None
        try:
            return base64.b64decode("".join(str(data.get("content", "")).split()), validate=True)
        except ValueError:
            return None

    async def tarball(self, repo: str, sha: str, target: Path, limit: int) -> int:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:

                def write(chunk: bytes) -> None:
                    handle.write(chunk)

                async with self._client(await self._token(repo)) as client:
                    return await client.download(f"/repos/{repo}/tarball/{sha}", write, max_bytes=limit)
        except GitHubError as error:
            raise builds.Refused(error.kind) from None


def registry_of(record: Mapping[str, Any], host: str) -> publish.Publisher:
    """The publisher of a rule's registry with its `registry_token` record (`{secret, username, token_host}`)."""
    return publish.Publisher(
        host=host,
        token_host=str(record["token_host"]),
        credential=lambda: (str(record["username"]), str(record["secret"])),
    )


RULES = "rules.json"
"""The executor's local store of the verified rule versions (`builds.Rules`), beside the spool."""

Reported = tuple[str, str, str, int, int]
"""An order the executor reported (`reported_as`): the build, its state, the step, the attempt and the placement."""


def reported_as(order: Mapping[str, Any]) -> Reported:
    """What makes an order of `central.builds` another one than the order reported before. The state belongs to it: the
    states `upload` and `publish` both order the step `publish` with the same attempt, the first for the archive's
    `received`, the second for the push. So does the placement: a build whose device was lost during the upload is
    built again elsewhere and uploads once more with the same attempt."""
    placement = int(order.get("placement") or 0)
    return str(order["build_id"]), str(order["state"]), str(order["step"]), int(order["attempt"]), placement


@dataclass
class State:
    """What the executor keeps between passes: the verified rule versions (also in its local store), the orders it
    reported and the reports the hub did not take yet."""

    rules: builds.Rules
    reported: set[Reported] = field(default_factory=set)
    pending: dict[Reported, dict[str, str | None]] = field(default_factory=dict)
    """The report of every order carried out that the hub did not acknowledge yet: sent again as it is, so a step whose
    report failed is never carried out twice (a second push or signature, or a later failure in place of its success)."""
    images: dict[str, tuple[str, str]] = field(default_factory=dict)
    """Build ID -> the digest and the revision tag an external build published, until its report names them."""
    channel: archive.Channel | None = None
    server: archive.Server | None = None

    def forget(self, ordered: Collection[str]) -> None:
        """Keep the reported orders and the pending reports of the builds still ordered alone (`ordered`, their IDs):
        the hub never orders an ended build again, so its keys would only grow for the daemon's lifetime."""
        self.reported = {key for key in self.reported if key[0] in ordered}
        self.pending = {key: body for key, body in self.pending.items() if key[0] in ordered}


_state: dict[int, State] = {}


def state_of(context: Any) -> State:
    """The executor's state, made on the first pass: the verified rule versions are read from its local store before
    the first order."""
    found = _state.get(id(context))
    if found is None:
        home = Path(context.config.home)
        home.mkdir(parents=True, exist_ok=True)
        rules = builds.Rules(
            functools.partial(buildseams.verify, context),
            path=home / RULES,
            refusal=buildseams.refusal,
            conflict=buildseams.conflict,
        )
        found = _state.setdefault(id(context), State(rules))
    return found


def existing(context: Any) -> State | None:
    """The executor's state if a pass made it already, without making one."""
    return _state.get(id(context))


def spool_of(context: Any) -> Path:
    """The executor's spool directory, made on first use."""
    root = Path(context.config.home) / SPOOL
    root.mkdir(mode=0o700, exist_ok=True)
    return root


def socket_access(context: Any, rule: Mapping[str, Any]) -> builds.Access:
    """The calls of an external rule for one step with the credentials of this executor's device's secrets socket
    (module docstring; `credsocket.external` refuses with `credential_socket_unavailable`,
    `credential_socket_invalid` or `credential_missing`), in memory only."""
    from agent_runner.ci import signing  # noqa: PLC0415 - only the external rules sign

    named = rule["credentials"]
    path = getattr(context.config, "build_credentials_socket", None)
    found = credsocket.external(path, named)
    username, token = found.registry_username, found.registry_token
    registry = publish.Publisher(
        host=str(rule["registry"]), token_host=str(named["token_host"]), credential=lambda: (username, token)
    )
    reads = AppReads(
        app_id=int(named["app_id"]), key=found.app_key.encode(), meter=meter_of(context), live=live_of(context)
    )
    return builds.Access(reads=reads, registry=registry, key=signing.load_key(found.signing_key))


def records_of(context: Any, build: str) -> tuple[Any, Any]:
    """The reads and the registry of a branch rule from its central records (`seams.record`); an external rule is
    refused here (`credential_socket_unavailable`), so its credentials never come from a central record."""

    def refuse_external(rule: Mapping[str, Any]) -> None:
        if rule.get("kind") == builds.EXTERNAL:
            raise builds.Refused(credsocket.UNAVAILABLE)

    def reads(rule: Mapping[str, Any]) -> builds.Reads:
        refuse_external(rule)
        app = buildseams.record(context, "github_app", str(rule["app"]), build)
        return AppReads(
            app_id=int(app["app_id"]), key=str(app["secret"]).encode(), meter=meter_of(context), live=live_of(context)
        )

    def registry(rule: Mapping[str, Any]) -> builds.Registry:
        refuse_external(rule)
        host = str(rule["registry"])
        return registry_of(buildseams.record(context, "registry_token", host, build), host)

    return reads, registry


def steps_of(context: Any, kept: State, build: str) -> builds.Steps:
    """The steps of the order of `build`: a branch rule's records through `seams`, an external rule's credentials from
    the secrets socket (module docstring)."""
    reads, registry = records_of(context, build)
    return builds.Steps(
        rules=kept.rules,
        spool=builds.Spool(spool_of(context)),
        reads=reads,
        registry=registry,
        git=external.Git(),
        credentials=functools.partial(socket_access, context),
        images=kept.images,
    )


def images_of(context: Any) -> Path:
    """The executor's directory of the images of the VMs (`archive.ImageStore`), beside the spool, made on first use."""
    root = Path(context.config.home) / IMAGES
    root.mkdir(mode=0o700, exist_ok=True)
    return root


def image_store(context: Any) -> archive.ImageStore:
    """The store the executor's archive channel takes and serves the images of the VMs in, without a touch of the disk:
    the pass of the images makes its directory (`images_of`, `agent_runner.central.imagerun`), so a channel started for
    the image builds alone makes none."""
    return archive.ImageStore(Path(context.config.home) / IMAGES)


def set_up(config: Any) -> bool:
    """The archive channel is set up (`ARCHIVE_LISTEN`, `ARCHIVE_TLS`)."""
    return getattr(config, "archive_listen", None) is not None and getattr(config, "archive_tls", None) is not None


def channel_of(context: Any, kept: State) -> archive.Channel:
    """The archive channel of this executor (module docstring, **The channel**), started on its first use; the caller
    checks that it is set up (`set_up`, `buildseams.channel_ready`)."""
    config = context.config
    if kept.channel is None:
        identity = context.identity
        devices = device_keys(context)

        def keys(device: str) -> archive.Keys | None:
            found = devices(device)
            return None if found is None else archive.Keys(found.kem, found.sig)

        channel = archive.Channel(
            executor=identity.device.device_id,
            signing=identity.keys.signing_key(),
            kem=identity.keys.kem_key(),
            devices=keys,
            spool=builds.Spool(spool_of(context)),
            verify_rule=functools.partial(buildseams.verify, context),
            images=image_store(context),
            host=archive.signed_host(getattr(config, "archive_url", None)),
        )
        host, port = config.archive_listen
        server = archive.Server(channel, host, port, archive.tls_context(Path(config.archive_tls)))
        server.start()
        kept.channel, kept.server = channel, server
        context.log.write(f"runner.central archive_listening port={server.port}\n")
        context.log.flush()
    return kept.channel


def serve(context: Any, kept: State, orders: list[Mapping[str, Any]]) -> None:
    """The archive channel of this executor (`channel_of`), handed the orders of every pass."""
    if kept.channel is None and not set_up(context.config):
        return  # no channel set up: `configured` announced nothing, so the hub ordered nothing to carry
    channel_of(context, kept).update(orders)


async def builds_step(run: Run) -> None:
    """The pass (module docstring)."""
    context, desired = run.context, run.desired
    if desired is None or not configured(context) or not role.acting(context, desired):
        return
    section = desired.get("central", {})
    orders = list(section.get("builds", []))
    kept = state_of(context)
    kept.rules.listing(section.get("build_rules", []))
    # in a thread, as the pass of the images does: the channel's lock is held by an upload thread while it opens,
    # writes, cuts or renames a partial file of up to 64 GiB, and the first call starts the channel
    await asyncio.to_thread(serve, context, kept, orders)
    for order in orders:
        key, build = reported_as(order), str(order["build_id"])
        if order["step"] is None or key in kept.reported:
            continue
        if key not in kept.pending:
            outcome, reason = await steps_of(context, kept, build).run(order)
            if outcome == builds.WAITING:
                continue
            body = {"build_id": build, "step": str(order["step"]), "outcome": outcome, "reason": reason}
            published = kept.images.pop(build, None) if outcome == "published" else None
            if published is not None:  # an external rule's image: the digest a consumer pins and its revision tag
                body.update({"digest": published[0], "tag": published[1]})
            kept.pending[key] = body
        try:
            await cache._sync(context).client.request("POST", TARGET, kept.pending[key])
        except (HubRefusal, HubTransportError):
            continue  # the same report again at the next pass, the step is not carried out again
        kept.reported.add(key)
        del kept.pending[key]
    ordered = [str(order["build_id"]) for order in orders]
    kept.forget(ordered)
    await asyncio.to_thread(keep_spool, context, ordered)
    buildseams.keep(context, ordered)


def keep_spool(context: Any, ordered: list[str]) -> None:
    """The spool keeps the files of the ordered builds alone (`builds.Spool.keep`), made on first use (`spool_of`); in a
    thread, since it lists the spool and removes archives of up to 64 GiB."""
    builds.Spool(spool_of(context)).keep(ordered)
