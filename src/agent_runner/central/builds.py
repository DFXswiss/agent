"""The central executor's steps of the image builds (ADR-538 section 4c points 1, 2, 4 and 5, step P4, question Q3).

The hub orders each step in `central.builds` of the executor's desired state (`agent_hub.centralbuilds.store`); the
executor keeps no time of its own and decides no order (rule E-76). `Steps.run` carries one order out and answers the
outcome the executor reports (`POST /v1/device/central-builds/steps`):

- **The rule** (`Rules.check`): the root's signature over the rule's item is verified (`verify`, the format of
  04-crypto.md section 4.15i, #1397), and per label the highest verified version is kept. An order of a lower version,
  or of a label whose highest version is `removed`, is refused `rule_stale`, so the hub cannot replay a replaced or
  removed rule; an item that does not verify is refused `rule_invalid`.
- **The head** (`judge`, `fetch`): the executor reads the head of the rule's branch itself, with an installation token
  of the rule's App narrowed to the rule's repository and the permission Contents read (`Reads`), and refuses an order
  whose head is not that head (`head_moved`).
- **judge**: the registry's state of the head (`publish.Publisher.state`): both tags name the same manifest -
  `unchanged`; only the commit tag exists - the channel tag is moved (`retagged`) when it may move, else `head_moved`;
  else `build`.
- **fetch**: the head's tarball into the spool, at most `HEAD_BYTES` (`spooled`), then `fetched`.
- **publish**: once the device's image archive is in the spool (`received`), the checks of `publish.check_archive`
  with the size and SHA-256 the device reported, the push of the blobs and the commit tag, and the channel tag only
  when it may move; then `published`, or `head_moved` when only the commit tag was written. A refused archive is
  `failed` with the check's reason.
- **The channel tag moves only forward** (`may_move`): right before it is written the branch is read again and must
  still contain the built head (GitHub's comparison of the current head with it is `identical` or `behind`), and the
  commit the channel tag names now (the label `org.opencontainers.image.revision` of its image,
  `agent_runner.ci.build.REVISION_LABEL`) must be no newer than the built head: the built head contains it, or it is
  no commit of the branch.
- **Failures**: a GitHub or registry call that did not answer (`unreachable`, a server error) is reported
  `unreachable`, which the hub orders again; every other refusal is `error` with its code.

The spool (`Spool`) holds at most one head archive and one image archive per build; both are removed once the build is
no longer ordered (`Spool.keep`).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_runner.central import handover
from agent_runner.ci import publish

FEATURE = "central.builds"
HEAD_BYTES = 512 * 1024 * 1024
"""The largest head archive (ADR-538 section 4c point 4)."""
HEAD_MOVED, RULE_STALE, RULE_INVALID, UNREACHABLE = "head_moved", "rule_stale", "rule_invalid", "unreachable"
WAITING = "waiting"
"""No outcome yet: the image archive is not complete; nothing is reported."""
CONTAINED = frozenset({"identical", "behind"})
"""GitHub's comparison of the branch's current head (base) with the built head: the branch still contains it."""
FAILING = frozenset({"unreachable", "server_error", "rate_limited", "timeout"})
"""The codes of a call that did not answer: the hub orders the step again."""


class Refused(Exception):
    """A step that cannot be carried out, with the code the executor reports (`error` or `unreachable`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Reads(Protocol):
    """The GitHub reads of one rule, with an installation token of its App narrowed to its repository and Contents
    read; each raises `Refused` with GitHub's code."""

    async def head(self, repo: str, branch: str) -> str | None:
        """The branch's head; None for a branch that does not exist."""

    async def compare(self, repo: str, base: str, head: str) -> str | None:
        """GitHub's comparison status of `base...head`; None when one of them is no commit of the repository."""

    async def tarball(self, repo: str, sha: str, target: Path, limit: int) -> int:
        """The head's tarball into `target`, at most `limit` bytes; the bytes written."""


class Registry(Protocol):
    """The registry calls of a rule (`publish.Publisher` with the rule's `registry_token` record)."""

    def state(self, image: str, sha: str, tag: str) -> str: ...

    def retag(self, image: str, sha: str, tag: str) -> None: ...

    def publish(
        self, image: str, archive: Path, checked: publish.Image, sha: str, tag: str, *, channel: bool
    ) -> None: ...

    def revision(self, image: str, tag: str) -> str | None: ...


@dataclass
class Rules:
    """The highest verified version per label (module docstring, **The rule**)."""

    verify: Callable[[Mapping[str, Any]], Mapping[str, Any]]
    seen: dict[str, tuple[int, bool]] = field(default_factory=dict)

    def check(self, item: Mapping[str, Any]) -> Mapping[str, Any]:
        """The verified rule of an order; `Refused` with `rule_invalid` or `rule_stale`."""
        try:
            verified = self.verify(item)
        except Exception:  # every refusal of the format is one code here
            raise Refused(RULE_INVALID) from None
        label, version, removed = str(verified["label"]), int(verified["version"]), bool(verified["removed"])
        highest = self.seen.get(label)
        if highest is not None and (version < highest[0] or (version == highest[0] and highest[1])):
            raise Refused(RULE_STALE)
        if highest is None or version > highest[0]:
            self.seen[label] = (version, removed)
        if removed:
            raise Refused(RULE_STALE)
        return verified


@dataclass
class Spool:
    """The executor's spool of the builds (module docstring)."""

    root: Path

    def head(self, build_id: str) -> Path:
        return self.root / f"{build_id}.head"

    def image(self, build_id: str) -> Path:
        """The complete image archive (`received` renames it here only after its last part)."""
        return self.root / f"{build_id}.image"

    def partial(self, build_id: str) -> Path:
        return self.root / f"{build_id}.image.part"

    def keep(self, ordered: Iterable[str]) -> list[str]:
        """Remove every file of a build no longer ordered; the names removed."""
        wanted = {name for build in ordered for name in (f"{build}.head", f"{build}.image", f"{build}.image.part")}
        removed = []
        for path in sorted(self.root.iterdir()):
            if path.is_file() and path.name not in wanted:
                path.unlink()
                removed.append(path.name)
        return removed


@dataclass
class Steps:
    """The steps of one executor (module docstring)."""

    rules: Rules
    spool: Spool
    reads: Callable[[Mapping[str, Any]], Reads]
    registry: Callable[[Mapping[str, Any]], Registry]

    async def run(self, order: Mapping[str, Any]) -> tuple[str, str | None]:  # noqa: PLR0911 - one per outcome
        """Carry out the step of `order` (`central.builds[]`); `(outcome, reason)` for the report."""
        try:
            verified = self.rules.check(order["rule"])
            rule = verified["rule"]
            step = order["step"]
            if step == "judge":
                return await self._judge(rule, order)
            if step == "fetch":
                return await self._fetch(rule, order)
            return await self._publish(rule, order)
        except Refused as refused:
            if refused.code == HEAD_MOVED:
                return HEAD_MOVED, None
            return (UNREACHABLE, None) if refused.code in FAILING else ("error", refused.code)
        except publish.PublishError as failed:
            if failed.reason in FAILING:
                return UNREACHABLE, None
            return "error", f"{failed.call}_{failed.reason}"

    async def _current(self, rule: Mapping[str, Any], head: str) -> Reads:
        reads = self.reads(rule)
        if await reads.head(str(rule["repo"]), str(rule["branch"])) != head:
            raise Refused(HEAD_MOVED)
        return reads

    async def may_move(self, rule: Mapping[str, Any], head: str) -> bool:
        """The channel tag may move to `head` (module docstring, **The channel tag moves only forward**)."""
        reads, repo = self.reads(rule), str(rule["repo"])
        current = await reads.head(repo, str(rule["branch"]))
        if current is None:
            return False
        if current != head and await reads.compare(repo, current, head) not in CONTAINED:
            return False
        tagged = await asyncio.to_thread(self.registry(rule).revision, str(rule["image"]), str(rule["tag"]))
        if tagged is None or tagged == head:
            return True
        newer = await reads.compare(repo, head, tagged)  # the tagged commit against the built head
        if newer in ("identical", "behind"):
            return True  # the built head contains it
        return await reads.compare(repo, current, tagged) not in CONTAINED  # no commit of the branch

    async def _judge(self, rule: Mapping[str, Any], order: Mapping[str, Any]) -> tuple[str, str | None]:
        head = str(order["head"])
        await self._current(rule, head)
        registry, image, tag = self.registry(rule), str(rule["image"]), str(rule["tag"])
        state = await asyncio.to_thread(registry.state, image, head, tag)
        if state == publish.UNCHANGED:
            return "unchanged", None
        if state == publish.BUILD:
            return "build", None
        if not await self.may_move(rule, head):
            return HEAD_MOVED, None
        await asyncio.to_thread(registry.retag, image, head, tag)
        return "retagged", None

    async def _fetch(self, rule: Mapping[str, Any], order: Mapping[str, Any]) -> tuple[str, str | None]:
        head = str(order["head"])
        reads = await self._current(rule, head)
        target = self.spool.head(str(order["build_id"]))
        try:
            await reads.tarball(str(rule["repo"]), head, target, HEAD_BYTES)
        except Refused:
            target.unlink(missing_ok=True)
            raise
        return "fetched", None

    async def _publish(self, rule: Mapping[str, Any], order: Mapping[str, Any]) -> tuple[str, str | None]:
        archive = self.spool.image(str(order["build_id"]))
        if not archive.is_file():
            if order["state"] == "upload":
                return WAITING, None  # the device still uploads it over the archive channel
            raise Refused("image_missing")
        if order["state"] == "upload":
            return "received", None
        try:
            checked = await asyncio.to_thread(
                publish.check_archive, archive, size=int(order["size"]), sha256=str(order["sha256"])
            )
        except publish.ArchiveRefused as refused:
            return "failed", refused.reason
        head, image, tag = str(order["head"]), str(rule["image"]), str(rule["tag"])
        moves = await self.may_move(rule, head)
        registry = self.registry(rule)
        await asyncio.to_thread(lambda: registry.publish(image, archive, checked, head, tag, channel=moves))
        return ("published", None) if moves else (HEAD_MOVED, None)


def build_header(*, kind: str, build_id: str, device: str, size: int, parts: int, sha256: str) -> dict[str, object]:
    """The header of a transfer of the archive channel of a build (ADR-538 section 4c point 4, 04-crypto.md section
    4.15f): `ci_head` down to the device of the build's placement, `ci_image` up from it; the build ID in place of the
    operation, the device in place of the session (`handover.transfer_header`)."""
    direction = "down" if kind == "ci_head" else "up"
    return handover.transfer_header(
        direction=direction, kind=kind, operation_id=build_id, session_id=device, size=size, parts=parts, sha256=sha256
    )


def received(spool: Spool, build_id: str, data: Iterable[bytes], *, size: int, limit: int) -> int:
    """Write the image archive of a build into the spool as it arrives over the archive channel: into
    `<build>.image.part`, at most `limit` bytes (the rule's `max_bytes`, `Refused` with `oversized` beyond it), and
    renamed to its final name only after the last part when it holds exactly the `size` the device declared
    (`image_incomplete` otherwise), so a step never takes a partial archive for a complete one; a refused part file is
    removed."""
    partial, written = spool.partial(build_id), 0
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            for chunk in data:
                written += len(chunk)
                if written > limit:
                    raise Refused("oversized")
                handle.write(chunk)
        if written != size:
            raise Refused("image_incomplete")
    except Refused:
        partial.unlink(missing_ok=True)
        raise
    os.replace(partial, spool.image(build_id))
    return written
