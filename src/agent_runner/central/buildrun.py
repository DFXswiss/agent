"""The central executor's pass of the image builds (ADR-538 section 4c points 2 and 9; the steps:
`agent_runner.central.builds`).

- **The setting** `CENTRAL_BUILDS` (`RunnerConfig.central_builds`) and the archive channel (`seams.channel_ready`,
  ADR-538 section 4b point 3): the executor announces `central.builds` only while both are there (`configured`,
  `agent_runner.sync.ws.features`), so the hub orders no step of an executor that cannot carry it out. The channel's
  transport is not built, so no executor announces it yet. Way back: the setting removed; the executor stops
  announcing it and the hub orders nothing any more.
- **The pass** (`builds_step`, reconcile step 74): while this installation acts as a central executor
  (`agent_runner.central.role.acting`), every order of `central.builds` that names a step is carried out once per
  attempt the hub names (`attempt`) and reported to `POST /v1/device/central-builds/steps`; a step whose image archive
  is not complete yet waits for it and reports nothing. Then the spool keeps only the files of the builds still
  ordered, and `seams.keep` forgets the others.
- **The reads at GitHub** (`AppReads`): an installation token of the rule's App (`github_app` record), narrowed at
  GitHub to the rule's repository and the permission Contents read (`agent_runner.github.app.mint`), kept in memory for
  one step only; the branch's head, GitHub's comparison (with its changed files for a rule's `paths`), a rule's
  version file at the head and the head's tarball.
- **The registry** (`registry_of`): `agent_runner.ci.publish.Publisher` with the rule's `registry_token` record.

The verification of a rule against the platform root, its content check and the `registry_token` and `github_app`
records come through `seams` (`agent_runner.central.buildseams`).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import functools
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from agent_runner.central import builds, buildseams, role
from agent_runner.ci import publish
from agent_runner.credentials import cache
from agent_runner.github.app import mint
from agent_runner.github.app_form import app_jwt
from agent_runner.github.client import GitHubClient, GitHubError, RateGate
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/central-builds/steps"
SPOOL = "central-builds"
"""The executor's spool below its home; the building device's is another one (`agent_runner.ci.central_build.SPOOL`)."""
API_URL, WEB_URL = "https://api.github.com", "https://github.com"
CONTENTS_READ = {"contents": "read"}
COMPARE_FILES_CUT = 300
"""The most files GitHub's comparison names: a list of that length may be cut (`AppReads.changed`)."""


def configured(context: Any) -> bool:
    """The setting and the archive channel are there (module docstring)."""
    config = getattr(context, "config", None)
    return bool(getattr(config, "central_builds", False)) and buildseams.channel_ready(context)


@dataclass
class AppReads:
    """GitHub of one rule with a narrowed installation token (module docstring)."""

    app_id: int
    key: bytes
    transport: httpx.AsyncBaseTransport | None = None
    wall: Any = time.time
    token: str | None = None

    def _client(self, token: str) -> GitHubClient:
        return GitHubClient(
            api_url=API_URL,
            web_url=WEB_URL,
            token=token,
            wall=self.wall,
            sleep=asyncio.sleep,
            gate=RateGate(),
            transport=self.transport,
        )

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

    async def _get(self, repo: str, path: str, params: Mapping[str, str] | None = None) -> Any:
        try:
            async with self._client(await self._token(repo)) as client:
                return (await client.request("GET", path, params=params)).data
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

    async def changed(self, repo: str, base: str, head: str) -> tuple[str, list[str]] | None:
        data = await self._get(repo, f"/repos/{repo}/compare/{base}...{head}")
        if not isinstance(data, dict) or not isinstance(data.get("status"), str):
            return None
        files = data.get("files")
        if not isinstance(files, list) or len(files) >= COMPARE_FILES_CUT:
            return None  # GitHub names at most that many files: the list may be cut
        names: list[str] = []
        for entry in files:
            found = [entry.get(key) for key in ("filename", "previous_filename")] if isinstance(entry, dict) else []
            if not found or not isinstance(found[0], str):
                return None
            names.extend(name for name in found if isinstance(name, str))
        return str(data["status"]), names

    async def file(self, repo: str, sha: str, path: str, limit: int) -> bytes | None:
        data = await self._get(repo, f"/repos/{repo}/contents/{quote(path)}", {"ref": sha})
        if not isinstance(data, dict) or data.get("type") != "file" or data.get("encoding") != "base64":
            return None
        size, content = data.get("size"), data.get("content")
        if not isinstance(size, int) or size > limit or not isinstance(content, str):
            return None
        try:
            found = base64.b64decode(content.replace("\n", ""), validate=True)
        except binascii.Error:
            return None
        return found if len(found) == size else None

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


@dataclass
class State:
    """What the executor keeps between passes: the verified rule versions (also in its local store) and the attempts
    it reported."""

    rules: builds.Rules
    reported: set[tuple[str, str, int]] = field(default_factory=set)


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


def spool_of(context: Any) -> Path:
    """The executor's spool directory, made on first use."""
    root = Path(context.config.home) / SPOOL
    root.mkdir(mode=0o700, exist_ok=True)
    return root


def steps_of(context: Any, kept: State, build: str) -> builds.Steps:
    """The steps of the order of `build`, whose records come through `seams` (module docstring)."""
    root = spool_of(context)

    def reads(rule: Mapping[str, Any]) -> builds.Reads:
        app = buildseams.record(context, "github_app", str(rule["app"]), build)
        return AppReads(app_id=int(app["app_id"]), key=str(app["secret"]).encode())

    def registry(rule: Mapping[str, Any]) -> builds.Registry:
        host = str(rule["registry"])
        return registry_of(buildseams.record(context, "registry_token", host, build), host)

    return builds.Steps(rules=kept.rules, spool=builds.Spool(root), reads=reads, registry=registry)


async def builds_step(run: Run) -> None:
    """The pass (module docstring)."""
    context, desired = run.context, run.desired
    if desired is None or not configured(context) or not role.acting(context, desired):
        return
    section = desired.get("central", {})
    orders = list(section.get("builds", []))
    kept = state_of(context)
    kept.rules.listing(section.get("build_rules", []))
    for order in orders:
        key = (str(order["build_id"]), str(order["step"]), int(order["attempt"]))
        if order.get("step") is None or key in kept.reported:
            continue
        outcome, reason = await steps_of(context, kept, key[0]).run(order)
        if outcome == builds.WAITING:
            continue
        body = {"build_id": key[0], "step": key[1], "outcome": outcome, "reason": reason}
        try:
            await cache._sync(context).client.request("POST", TARGET, body)
        except (HubRefusal, HubTransportError):
            continue  # reported again at the next pass
        kept.reported.add(key)
    ordered = [str(order["build_id"]) for order in orders]
    builds.Spool(spool_of(context)).keep(ordered)
    buildseams.keep(context, ordered)
