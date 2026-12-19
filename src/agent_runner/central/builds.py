"""The central executor's steps of the image builds (ADR-538 section 4c points 1, 2, 4 and 5, step P4, question Q3).

The hub orders each step in `central.builds` of the executor's desired state (`agent_hub.centralbuilds.store`); the
executor keeps no time of its own and decides no order (rule E-76). `Steps.run` carries one order out and answers the
outcome the executor reports (`POST /v1/device/central-builds/steps`):

- **The rule** (`Rules.check`): the root's signature over the rule's item is verified (`verify`, the format of
  04-crypto.md section 4.15i, #1397), and per label the highest verified version is kept. An order of a lower version,
  or of a label whose highest version is `removed`, is refused `rule_stale`, so the hub cannot replay a replaced or
  removed rule; an item that does not verify is refused `rule_invalid`. The newest item of every rule
  (`central.build_rules`) is verified and kept the same way each pass, and a conflict is judged against it.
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
- **The optional fields of a rule** (ADR-865 amendment of 2026-12-18; a rule without them is published as above,
  except that **publish** refuses an image with build-input labels, and its **judge** reads the labels of the commit
  tag's image in addition, see the build inputs):
  - The build inputs: the device builds from the context directory and Dockerfile path of the hub's order, which
    nobody signs, and writes both into image labels (`agent_runner.ci.build.inputs`). **publish** refuses an image whose
    labels are not those of the signed rule (`failed` with `archive_inputs`), and **judge** builds again when the image
    of the commit tag carries other ones than the rule (`build`), so neither the hub nor an older rule version decides
    which Dockerfile of the head is published under the rule's tags. A rule without a context or Dockerfile path
    expects no such label, as every image built before.
  - `paths`: before the registry's state, **judge** compares the commit the channel tag names (its revision label,
    `Registry.revision`) with the head; when the head is ahead of it and GitHub's complete list of the changed files
    names no file at or below one of the rule's paths, and the image the channel tag names carries the rule's build
    inputs, the head is not built: `unchanged` with the reason
    `paths_unchanged`, and the channel tag stays where it is. Without such a commit, with another comparison or a list
    GitHub may have cut (`Reads.changed` None), the head is judged as without the filter.
  - `version_file` and `version_key`: **judge** and **publish** read the file at the head (in the rule's `context`,
    `Reads.file`, at most `VERSION_BYTES`) and take its version tag (`buildrule.version_tag`); a file or key that
    gives none is `error` with `version_invalid`, and a version tag that is the channel tag of another rule in force
    of the same image is `error` with `version_taken`. The version tag is written wherever the channel tag names the
    head - after the channel tag of a publish or a retag, and by **judge** when the channel tag already names the head
    but the version tag does not (`retagged`) - so it moves only with the channel tag, forward along the branch.
- **The channel tag moves only forward** (`may_move`): right before it is written the branch is read again and must
  still contain the built head (GitHub's comparison of the current head with it is `identical` or `behind`), and the
  commit the channel tag names now (the label `org.opencontainers.image.revision` of its image,
  `agent_runner.ci.build.REVISION_LABEL`) must be no newer than the built head: the built head contains it, or it is
  no commit of the branch.
- **Failures**: a GitHub or registry call that did not answer (`unreachable`, a server error) is reported
  `unreachable`, which the hub orders again; every other refusal is `error` with its code.

The spool (`Spool`) holds at most one head archive and one image archive per build; both are removed once the build is
no longer ordered (`Spool.keep`). It is the executor's own directory `<home>/central-builds` (`buildrun.SPOOL`); a
runner device that builds keeps its files apart in `<home>/central-device-builds` (`agent_runner.ci.central_build`).
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_runner.central import handover
from agent_runner.ci import publish
from agent_runner.ci.build import CONTEXT_LABEL, DOCKERFILE_LABEL, inputs
from agent_runner.crypto.centralsecrets import buildrule

FEATURE = "central.builds"
HEAD_BYTES = 512 * 1024 * 1024
"""The largest head archive (ADR-538 section 4c point 4)."""
HEAD_MOVED, UNREACHABLE = "head_moved", "unreachable"
RULE_STALE = "rule_stale"
"""The refusal of an order of a replaced or removed rule (module docstring, **The rule**; registered in
15-prerequisites.md, whose check reads constants of this form only)."""
RULE_INVALID = "rule_invalid"
"""The refusal of an order whose rule the platform root did not sign (module docstring, **The rule**)."""
VERSION_INVALID = "version_invalid"
"""The refusal of a rule whose version file or key at the head gives no version tag (module docstring)."""
VERSION_TAKEN = "version_taken"
"""The refusal of a version tag that is the channel tag of another rule in force of the same image."""
PATHS_UNCHANGED = "paths_unchanged"
"""The reason of `unchanged` when the rule's path filter leaves the head unbuilt (module docstring)."""
VERSION_BYTES = 64 * 1024
"""The largest version file a rule names."""
ARCHIVE_INPUTS = "archive_inputs"
"""The reason of `failed` for an image whose build-input labels are not those of the signed rule (module docstring)."""
INPUT_LABELS = (CONTEXT_LABEL, DOCKERFILE_LABEL)


def _inputs(labels: Mapping[str, str]) -> dict[str, str]:
    """The build-input labels of an image (`agent_runner.ci.build.inputs`), the others left out."""
    return {key: labels[key] for key in INPUT_LABELS if key in labels}


def _wanted(rule: Mapping[str, Any]) -> dict[str, str]:
    """The build-input labels an image of `rule` carries: none for a rule without a context or Dockerfile path."""
    return inputs(rule.get("context"), rule.get("dockerfile"))


WAITING = "waiting"
"""No outcome yet: the image archive is not complete; nothing is reported."""
CONTAINED = frozenset({"identical", "behind"})
"""GitHub's comparison of the branch's current head (base) with the built head: the branch still contains it."""
FAILING = frozenset({"unreachable", "server_error", "server", "rate_limited", "timeout"})
"""The codes of a call that did not answer: GitHub's (`agent_runner.github.client.KINDS`) and the publisher's
(`publish._status_reason`: `server` for a 5xx, `unreachable` for a transport failure); the hub orders the step again."""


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

    async def changed(self, repo: str, base: str, head: str) -> tuple[str, list[str]] | None:
        """GitHub's comparison status of `base...head` with every file it names as changed (renamed files with their
        former path too); None when one of them is no commit of the repository or the list may be cut."""

    async def file(self, repo: str, sha: str, path: str, limit: int) -> bytes | None:
        """The content of the regular file `path` at `sha`; None when it is missing, no regular file or above `limit`
        bytes."""


class Registry(Protocol):
    """The registry calls of a rule (`publish.Publisher` with the rule's `registry_token` record)."""

    def state(self, image: str, sha: str, tag: str) -> str: ...

    def retag(self, image: str, sha: str, tag: str) -> None: ...

    def publish(
        self, image: str, archive: Path, checked: publish.Image, sha: str, tag: str, *, channel: bool
    ) -> None: ...

    def revision(self, image: str, tag: str) -> str | None: ...

    def labels(self, image: str, tag: str) -> dict[str, str] | None: ...


def _no_refusal(*args: Any) -> str | None:
    del args
    return None


@dataclass
class Rules:
    """The highest verified version per label with its rule (module docstring, **The rule**), kept in the executor's
    local store (`path`, written atomically on every change and read before the first order), so a restart forgets no
    removal and the hub cannot replay an older version after it. `refusal` and `conflict` are the content check and
    the check across the rules of the format (`buildrule.rule_refusal`, `buildrule.conflict`, #1397): an order of a
    rule they refuse, or that conflicts with a rule in force of another label of the hub's newest listing (`listing`,
    verified like an order), is refused with their code."""

    verify: Callable[[Mapping[str, Any]], Mapping[str, Any]]
    path: Path | None = None
    refusal: Callable[[Mapping[str, Any]], str | None] = _no_refusal
    conflict: Callable[[Mapping[str, Any], list[Mapping[str, Any]]], str | None] = _no_refusal
    seen: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Label -> `{version, removed, rule}` of the highest version verified."""
    listed: set[str] = field(default_factory=set)
    """The labels of the newest listing of the rules (`listing`): only they count for a conflict."""

    def __post_init__(self) -> None:
        if self.path is not None and self.path.is_file():
            self.seen = dict(json.loads(self.path.read_text(encoding="utf-8")))

    def _save(self) -> None:
        if self.path is None:
            return
        partial = self.path.with_suffix(".part")
        partial.write_text(json.dumps(self.seen, sort_keys=True), encoding="utf-8")
        os.replace(partial, self.path)

    def _verified(self, item: Mapping[str, Any]) -> Mapping[str, Any]:
        try:
            return self.verify(item)
        except Exception:  # every refusal of the format is one code here
            raise Refused(RULE_INVALID) from None

    def _keep(self, verified: Mapping[str, Any]) -> bool:
        """Keep a verified version that is higher than the one kept for its label; whether it was kept."""
        label, version = str(verified["label"]), int(verified["version"])
        highest = self.seen.get(label)
        if highest is not None and version <= highest["version"]:
            return False
        self.seen[label] = {"version": version, "removed": bool(verified["removed"]), "rule": verified["rule"]}
        return True

    def listing(self, items: Iterable[Mapping[str, Any]]) -> None:
        """The newest signed item of every rule, removed ones included (`central.build_rules`): each that verifies is
        kept like an order's, and its labels are the rules a conflict is judged against; one that does not verify is
        left out."""
        listed, changed = set(), False
        for item in items:
            try:
                verified = self._verified(item)
            except Refused:
                continue
            listed.add(str(verified["label"]))
            changed = self._keep(verified) or changed
        self.listed = listed
        if changed:
            self._save()

    def check(self, item: Mapping[str, Any]) -> Mapping[str, Any]:
        """The verified rule of an order; `Refused` with `rule_invalid`, `rule_stale` or the code of the content check
        or the conflict."""
        verified = self._verified(item)
        label, version = str(verified["label"]), int(verified["version"])
        highest = self.seen.get(label)
        if highest is not None and (
            version < highest["version"] or (version == highest["version"] and highest["removed"])
        ):
            raise Refused(RULE_STALE)
        if self._keep(verified):
            self._save()
        if verified["removed"]:
            raise Refused(RULE_STALE)
        rule = verified["rule"]
        others = [
            held["rule"]
            for name, held in sorted(self.seen.items())
            if name != label and name in self.listed and not held["removed"]
        ]
        reason = self.refusal(rule) or self.conflict(rule, others)
        if reason is not None:
            raise Refused(reason)
        return verified

    def channel_tags(self, image: str, label: str) -> set[str]:
        """The channel tags of the other rules in force of `image` in the newest listing: no version tag may be one of
        them (module docstring, `version_taken`)."""
        return {
            str(held["rule"]["tag"])
            for name, held in self.seen.items()
            if name != label and name in self.listed and not held["removed"] and held["rule"]["image"] == image
        }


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
                return await self._judge(rule, order, str(verified["label"]))
            if step == "fetch":
                return await self._fetch(rule, order)
            return await self._publish(rule, order, str(verified["label"]))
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

    async def version(self, rule: Mapping[str, Any], head: str, label: str) -> str | None:
        """The rule's version tag at `head`, None for a rule without `version_file` (module docstring, **The optional
        fields of a rule**); `Refused` with `version_invalid` or `version_taken`."""
        if "version_file" not in rule:
            return None
        context, name = rule.get("context"), str(rule["version_file"])
        path = f"{context}/{name}" if context is not None else name
        data = await self.reads(rule).file(str(rule["repo"]), head, path, VERSION_BYTES)
        try:
            found = None if data is None else buildrule.version_tag(data.decode("utf-8"), str(rule["version_key"]))
        except UnicodeDecodeError:
            found = None
        if found is None:
            raise Refused(VERSION_INVALID)
        if found in self.rules.channel_tags(str(rule["image"]), label):
            raise Refused(VERSION_TAKEN)
        return found

    async def untouched(self, rule: Mapping[str, Any], head: str) -> bool:
        """The rule's path filter leaves `head` unbuilt (module docstring, **The optional fields of a rule**)."""
        if "paths" not in rule:
            return False
        image, tag = str(rule["image"]), str(rule["tag"])
        tagged = await asyncio.to_thread(self.registry(rule).revision, image, tag)
        if tagged is None or tagged == head:
            return False
        found = await self.reads(rule).changed(str(rule["repo"]), tagged, head)
        if found is None or found[0] != "ahead":
            return False
        paths = [str(path) for path in rule["paths"]]
        if any(file == path or file.startswith(path + "/") for file in found[1] for path in paths):
            return False
        # the image the channel tag names must be one of this rule's build inputs, else the head is built
        built = await asyncio.to_thread(self.registry(rule).labels, image, tag)
        return _inputs(built or {}) == _wanted(rule)

    async def _judge(  # noqa: PLR0911 - one return per outcome
        self, rule: Mapping[str, Any], order: Mapping[str, Any], label: str
    ) -> tuple[str, str | None]:
        head = str(order["head"])
        await self._current(rule, head)
        version = await self.version(rule, head, label)
        if await self.untouched(rule, head):
            return "unchanged", PATHS_UNCHANGED
        registry, image, tag = self.registry(rule), str(rule["image"]), str(rule["tag"])
        state = await asyncio.to_thread(registry.state, image, head, tag)
        if state != publish.BUILD:
            built = await asyncio.to_thread(registry.labels, image, head)
            if _inputs(built or {}) != _wanted(rule):
                return "build", None  # the image of the commit was built from another context or Dockerfile
        if state == publish.UNCHANGED:
            if version is None or await asyncio.to_thread(registry.state, image, head, version) == publish.UNCHANGED:
                return "unchanged", None
            await asyncio.to_thread(registry.retag, image, head, version)  # the channel tag names the head already
            return "retagged", None
        if state == publish.BUILD:
            return "build", None
        if not await self.may_move(rule, head):
            return HEAD_MOVED, None
        await asyncio.to_thread(registry.retag, image, head, tag)
        if version is not None:
            await asyncio.to_thread(registry.retag, image, head, version)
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

    async def _publish(self, rule: Mapping[str, Any], order: Mapping[str, Any], label: str) -> tuple[str, str | None]:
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
        if _inputs(checked.labels) != _wanted(rule):
            return "failed", ARCHIVE_INPUTS  # built from another context or Dockerfile than the signed rule names
        head, image, tag = str(order["head"]), str(rule["image"]), str(rule["tag"])
        version = await self.version(rule, head, label)  # before any push: a refused version pushes nothing
        moves = await self.may_move(rule, head)
        registry = self.registry(rule)
        await asyncio.to_thread(lambda: registry.publish(image, archive, checked, head, tag, channel=moves))
        if moves and version is not None:
            await asyncio.to_thread(registry.retag, image, head, version)  # after the channel tag, with it
        return ("published", None) if moves else (HEAD_MOVED, None)


def build_header(*, kind: str, build_id: str, device: str, size: int, parts: int, sha256: str) -> dict[str, object]:
    """The header of a transfer of the archive channel of a build (ADR-538 section 4c point 4, 04-crypto.md section
    4.15f): `ci_head` down to the device of the build's placement, `ci_image` up from it; the build ID in place of the
    operation, the device in place of the session (`handover.transfer_header`)."""
    direction = "down" if kind == "ci_head" else "up"
    return handover.transfer_header(
        direction=direction, kind=kind, operation_id=build_id, session_id=device, size=size, parts=parts, sha256=sha256
    )


CHANNEL_STATES = {"ci_head": "building", "ci_image": "upload"}
"""The state of the build in which the executor serves each kind over its archive channel."""


def placed(orders: Iterable[Mapping[str, Any]], build_id: str, device: str, kind: str) -> Mapping[str, Any]:
    """The executor's check of a transfer of its archive channel (ADR-538 section 4c point 4), by the placement in its
    own desired state (`central.builds`): it gives the head archive (`ci_head`) only to the device of the build's
    current placement while that device builds, and takes the image archive (`ci_image`) only from it while it
    uploads; the order, else `Refused` with `not_placed`. The channel's transport calls it with the device that signed
    the request (#1384)."""
    wanted = CHANNEL_STATES[kind]
    for order in orders:
        if order["build_id"] == build_id and order.get("device") == device and order["state"] == wanted:
            return order
    raise Refused("not_placed")


def placement_header(order: Mapping[str, Any], kind: str, *, size: int, parts: int, sha256: str) -> dict[str, object]:
    """The header of a transfer of `order`'s build, bound to its current placement (`build_header` with the order's
    device)."""
    return build_header(
        kind=kind, build_id=str(order["build_id"]), device=str(order["device"]), size=size, parts=parts, sha256=sha256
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
