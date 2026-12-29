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
  `failed` with the check's reason. While the device uploads (the state `upload`) the step waits for the image
  archive only as long as the spool holds the build's head archive, which stays there while the build is ordered:
  without both the spool dropped the build's files, the device may have dropped its image as well, and the step ends
  `error` with `image_missing` instead of waiting forever and keeping its rule from the next head.
- **The channel tag moves only forward** (`may_move`): right before it is written the branch is read again and must
  still contain the built head (GitHub's comparison of the current head with it is `identical` or `behind`), and the
  commit the channel tag names now (the label `org.opencontainers.image.revision` of its image,
  `agent_runner.ci.build.REVISION_LABEL`) must be no newer than the built head: the built head contains it, or it is
  no commit of the branch.
- **Failures**: a GitHub or registry call that did not answer (`unreachable`, a server error) is reported
  `unreachable`, which the hub orders again; every other refusal is `error` with its code.
- **External image rules** (`kind` `external`, ADR-538 section 4c, amendment of #1632; the checks:
  `agent_runner.central.external`): every step that calls GitHub or the registry first reads the rule's credentials
  from the secrets socket of the executor's own device (`Steps.credentials`, `Access`;
  `agent_runner.central.credsocket`) and uses only them - never `Steps.reads` or `Steps.registry`, which hold the
  central records of the branch rules. Without that socket's answer the step is refused
  (`credential_socket_unavailable`, `credential_socket_invalid`, `credential_missing`) and nothing is read, built or
  written. `judge` reads the recipe at the head
  (`Reads.contents`), checks it and the source tag on its remote (`Steps.git`), then answers `unchanged` when the
  registry names the revision tag already (an immutable tag is never built or written again) and `build` otherwise;
  `fetch` assembles the head archive of the source at the verified `COMMIT` and the recipe; `publish` runs
  `publish.check_archive` and `external.check_image`, then pushes by digest (`Registry.publish_digest`), signs the
  digest and writes the signature (`agent_runner.ci.signing.push`), reads the signature and the digest back and
  verifies them, and only then writes the revision tag (`Registry.bind`) and reads it back. A revision tag that names
  another digest is `revision_tag_bound`; a digest the registry does not name back is `digest_mismatch`. The published
  digest and tag are kept in `Steps.images` for the report to the hub. An external rule writes no channel tag and no
  commit tag.

The spool (`Spool`) holds at most one head archive and one image archive per build; both are removed once the build is
no longer ordered (`Spool.keep`). It is the executor's own directory `<home>/central-builds` (`buildrun.SPOOL`); a
runner device that builds keeps its files apart in `<home>/central-device-builds` (`agent_runner.ci.central_build`).
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_runner.central import handover
from agent_runner.ci import publish
from agent_runner.ci.publish import Image as CheckedImage

FEATURE = "central.builds"
SOCKET_FEATURE = "central.builds.socket"
"""Announced next to `FEATURE` while the executor's secrets socket for the external rules is set up
(`buildrun.socket_ready`): the hub's only signal to give it an external rule (`agent_hub.centralbuilds.store`)."""
HEAD_BYTES = 512 * 1024 * 1024
"""The largest head archive (ADR-538 section 4c point 4)."""
HEAD_MOVED, UNREACHABLE = "head_moved", "unreachable"
RULE_STALE = "rule_stale"
"""The refusal of an order of a replaced or removed rule (module docstring, **The rule**; registered in
15-prerequisites.md, whose check reads constants of this form only)."""
RULE_INVALID = "rule_invalid"
"""The refusal of an order whose rule the platform root did not sign (module docstring, **The rule**)."""
EXTERNAL = "external"
"""The `kind` of an external image rule (module docstring, **External image rules**)."""
DIGEST_MISMATCH = "digest_mismatch"
"""The refusal of an external image whose digest the registry does not name back after the push."""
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

    async def contents(self, repo: str, sha: str, path: str) -> bytes | None:
        """The content of the file `path` at the commit `sha`; None when it is no file there (an external rule's
        recipe, module docstring)."""


class Registry(Protocol):
    """The registry calls of a rule (`publish.Publisher`: for a branch rule with its `registry_token` record, for an
    external rule with the token of its device's secrets socket); the last seven only for an external rule (module
    docstring)."""

    def state(self, image: str, sha: str, tag: str) -> str: ...

    def retag(self, image: str, sha: str, tag: str) -> None: ...

    def publish(
        self, image: str, archive: Path, checked: publish.Image, sha: str, tag: str, *, channel: bool
    ) -> None: ...

    def revision(self, image: str, tag: str) -> str | None: ...

    def digest_of(self, image: str, reference: str) -> str | None: ...

    def publish_digest(self, image: str, archive: Path, checked: CheckedImage) -> None: ...

    def bind(self, image: str, digest: str, tag: str) -> None: ...

    def put_blob(self, image: str, data: bytes) -> str: ...

    def put_manifest(self, image: str, reference: str, media: str, body: bytes) -> str: ...

    def manifest(self, image: str, reference: str) -> tuple[bytes, str, str] | None: ...

    def blob(self, image: str, digest: str, limit: int = ...) -> bytes | None: ...


@dataclass(frozen=True)
class Access:
    """The calls of an external rule for one step, made with the credentials of the executor device's secrets socket
    (module docstring, **External image rules**; `agent_runner.central.buildrun.socket_access`)."""

    reads: Reads
    registry: Registry
    key: Any = field(repr=False)
    """The signing key of the image's digest (`agent_runner.ci.signing.load_key`)."""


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
    git: Any = None
    """The source remotes of the external rules (`agent_runner.central.external.Git`)."""
    credentials: Callable[[Mapping[str, Any]], Access] | None = None
    """An external rule's calls with the credentials of the executor device's secrets socket, read when the step first
    needs them (blocking; `buildrun.socket_access`); without it every such step is `credential_socket_unavailable`."""
    images: dict[str, tuple[str, str]] = field(default_factory=dict)
    """Build ID -> the digest and the revision tag an external rule's build published (module docstring)."""
    held: Access | None = field(default=None, repr=False)
    """The `Access` of this step, read once (`_access`)."""

    async def _access(self, rule: Mapping[str, Any]) -> Access:
        """The external rule's calls (`credentials`), read once per step and never from the central records."""
        if self.held is None:
            if self.credentials is None:
                from agent_runner.central import credsocket  # noqa: PLC0415 - it imports this module's refusal

                raise Refused(credsocket.UNAVAILABLE)
            self.held = await asyncio.to_thread(self.credentials, rule)
        return self.held

    async def run(self, order: Mapping[str, Any]) -> tuple[str, str | None]:  # noqa: PLR0911 - one per outcome
        """Carry out the step of `order` (`central.builds[]`); `(outcome, reason)` for the report."""
        try:
            verified = self.rules.check(order["rule"])
            rule = verified["rule"]
            step = order["step"]
            external = rule.get("kind") == EXTERNAL
            if step == "judge":
                return await (self._judge_external if external else self._judge)(rule, order)
            if step == "fetch":
                return await (self._fetch_external if external else self._fetch)(rule, order)
            return await self._publish(rule, order)
        except Refused as refused:
            if refused.code == HEAD_MOVED:
                return HEAD_MOVED, None
            return (UNREACHABLE, None) if refused.code in FAILING else ("error", refused.code)
        except publish.PublishError as failed:
            if failed.reason in FAILING:
                return UNREACHABLE, None
            return "error", f"{failed.call}_{failed.reason}"

    async def _current(self, rule: Mapping[str, Any], head: str, reads: Reads | None = None) -> Reads:
        reads = self.reads(rule) if reads is None else reads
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
            if order["state"] == "upload" and self.spool.head(str(order["build_id"])).is_file():
                return WAITING, None  # the device still uploads it over the archive channel
            raise Refused("image_missing")  # in `upload` without the head archive: the spool dropped the build's files
        if order["state"] == "upload":
            return "received", None
        try:
            checked = await asyncio.to_thread(
                publish.check_archive, archive, size=int(order["size"]), sha256=str(order["sha256"])
            )
        except publish.ArchiveRefused as refused:
            return "failed", refused.reason
        if rule.get("kind") == EXTERNAL:
            return await self._publish_external(rule, order, archive, checked)
        head, image, tag = str(order["head"]), str(rule["image"]), str(rule["tag"])
        moves = await self.may_move(rule, head)
        registry = self.registry(rule)
        await asyncio.to_thread(lambda: registry.publish(image, archive, checked, head, tag, channel=moves))
        return ("published", None) if moves else (HEAD_MOVED, None)

    # -- the external image rules (module docstring) --------------------------------------------------------------

    async def _recipe(self, reads: Reads, rule: Mapping[str, Any], head: str) -> Any:
        """The checked values of the recipe at `head` (`external.check_recipe`)."""
        from agent_runner.central import external  # noqa: PLC0415 - the external rules import this module's refusal

        repo, base = str(rule["repo"]), str(rule["path"])
        conf = await reads.contents(repo, head, f"{base}/{external.CONF}")
        dockerfile = await reads.contents(repo, head, f"{base}/{external.DOCKERFILE}")
        return external.check_recipe(conf, dockerfile, rule)

    async def _judge_external(self, rule: Mapping[str, Any], order: Mapping[str, Any]) -> tuple[str, str | None]:
        from agent_runner.central import external  # noqa: PLC0415 - the external rules import this module's refusal

        head = str(order["head"])
        access = await self._access(rule)  # nothing is judged, built or published without the socket's answer
        reads = await self._current(rule, head, access.reads)
        conf = await self._recipe(reads, rule, head)
        await asyncio.to_thread(external.verify_tag, self.git, conf)
        bound = await asyncio.to_thread(access.registry.digest_of, str(rule["image"]), external.revision_tag(conf))
        return ("unchanged", None) if bound is not None else ("build", None)

    async def _fetch_external(self, rule: Mapping[str, Any], order: Mapping[str, Any]) -> tuple[str, str | None]:
        from agent_runner.central import external  # noqa: PLC0415 - the external rules import this module's refusal

        head, build_id = str(order["head"]), str(order["build_id"])
        reads = await self._current(rule, head, (await self._access(rule)).reads)
        target, tarball = self.spool.head(build_id), self.spool.root / f"{build_id}.recipe"
        try:
            await reads.tarball(str(rule["repo"]), head, tarball, HEAD_BYTES)
            work = self.spool.root / f"{build_id}.work"
            await asyncio.to_thread(
                functools.partial(external.assemble, work=work, target=target, limit=HEAD_BYTES),
                self.git,
                tarball,
                rule,
            )
        except Refused:
            target.unlink(missing_ok=True)
            raise
        finally:
            tarball.unlink(missing_ok=True)
        return "fetched", None

    async def _publish_external(
        self, rule: Mapping[str, Any], order: Mapping[str, Any], archive: Path, checked: publish.Image
    ) -> tuple[str, str | None]:
        from agent_runner.central import external  # noqa: PLC0415 - the external rules import this module's refusal
        from agent_runner.ci import signing  # noqa: PLC0415 - only the external rules sign

        access = await self._access(rule)
        conf = await self._recipe(access.reads, rule, str(order["head"]))
        try:
            await asyncio.to_thread(external.check_image, archive, checked, conf, str(rule["fail_on"]))
        except Refused as refused:
            return "failed", refused.code
        key, registry = access.key, access.registry
        image, tag = str(rule["image"]), external.revision_tag(conf)
        bound = await asyncio.to_thread(registry.digest_of, image, tag)
        external.check_bound(bound, checked.digest)
        await asyncio.to_thread(registry.publish_digest, image, archive, checked)
        await asyncio.to_thread(signing.push, registry, str(rule["registry"]), image, checked.digest, key)
        try:
            await asyncio.to_thread(signing.verify, registry, image, checked.digest, key.public_key())
        except signing.SignatureInvalid:
            raise Refused(signing.SIGNATURE_INVALID) from None
        if await asyncio.to_thread(registry.digest_of, image, checked.digest) != checked.digest:
            raise Refused(DIGEST_MISMATCH)
        try:
            await asyncio.to_thread(registry.bind, image, checked.digest, tag)
        except publish.PublishError as failed:
            if failed.reason == "bound":  # another publication bound it since the read above
                raise Refused(external.TAG_BOUND) from None
            raise
        if await asyncio.to_thread(registry.digest_of, image, tag) != checked.digest:
            raise Refused(DIGEST_MISMATCH)
        self.images[str(order["build_id"])] = (checked.digest, tag)
        return "published", None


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
